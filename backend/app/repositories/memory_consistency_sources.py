"""Build authorized student variable collections inside the JSONL owner."""

import json
from typing import Literal, TypedDict

from app.core.extension_state import current_state, subject_key
from app.domain.form_fields import normalize_form_fields
from app.domain.memory_semantic_parts import label_for, normalize_predicate, verified_part
from app.domain.sequence_contract import digest
from app.repositories import memory_agent_queries as queries
from app.repositories.branch_state import resolve_routes
from app.repositories.flow_runtime_state import version_config

MAX_RECORDS = 256
MAX_CANDIDATES = 96
MAX_SESSIONS = 48
MAX_SESSION_BYTES = 32 * 1024 * 1024
_EVIDENCE_TYPES = {"flow.node_submitted", "flow.node_approved", "attachment.registered", "flow.document_fragment"}
_VALUE_TYPES = {str: "text", int: "number", float: "number", bool: "boolean", list: "text[]"}
VariablePurpose = Literal["audit", "form_prefill", "workbook_prefill", "content_display"]


class GlobalVariableCollection(TypedDict):
    collectionType: Literal["student_global_variables"]
    schemaVersion: Literal[1]
    purpose: VariablePurpose
    items: list[dict]
    coverage: Literal["complete", "partial"]
    snapshotFingerprint: str
    complete: bool
    fingerprint: str


def _approved_source(connection, target, source, *, historical=False, cross_teacher=False):
    source_id = source.get("submissionId")
    if not source_id or source_id == target["submission_id"]:
        return None
    row = connection.execute(
        """SELECT n.node_key, i.id AS instance_id, i.flow_version_id, f.id AS flow_id,
                  f.publisher_user_id, f.publisher_user_generation, older.config_snapshot,
                  f.name AS flow_title, s.submitted_at
           FROM node_submissions s JOIN node_instances n ON n.id=s.node_instance_id
           JOIN flow_instances i ON i.id=n.flow_instance_id
           JOIN flow_versions v ON v.id=i.flow_version_id JOIN flows f ON f.id=v.flow_id
           JOIN flow_versions older ON older.flow_id=f.id AND older.version_no<=v.version_no
           WHERE s.id=? AND s.attempt_no=? AND s.attempt_no=n.attempt_no
             AND s.attempt_no>n.attempt_reset_no AND n.id=? AND n.node_key=? AND n.id!=?
             AND i.id=? AND older.id=? AND f.id=?
             AND (
                 i.student_account_id=?
                 OR (
                     i.student_account_id IS NULL
                     AND i.receiver_user_id=? AND i.receiver_user_generation=?
                     AND EXISTS (
                         SELECT 1 FROM flow_roster_entries source_roster
                         WHERE source_roster.id=i.assignment_id AND source_roster.flow_id=f.id
                           AND source_roster.status='active' AND source_roster.binding_state='bound'
                           AND source_roster.receiver_user_id=i.receiver_user_id
                           AND source_roster.receiver_user_generation=i.receiver_user_generation
                     )
                 )
             )
             AND (? OR (
                 (f.publisher_user_id=? AND f.publisher_user_generation=?)
                 OR (f.publisher_user_id IS NULL AND f.owner_id=?)))
             AND older.status IN ('published','disabled')
             AND ((? AND i.status='completed' AND i.completed_at IS NOT NULL AND v.status IN ('published','disabled'))
                  OR (NOT ? AND i.status IN ('in_progress','completed') AND v.status='published' AND f.status='published'))
             AND f.kind='normal' AND n.status='approved' AND s.status='approved'""",
        (source_id, source.get("attemptNo"), source.get("nodeInstanceId"), source.get("nodeKey"),
         target["node_instance_id"], source.get("flowInstanceId"),
         source.get("publishedFlowVersionId", source.get("flowVersionId")),
        source.get("flowId"), target.get("student_account_id"),
        target.get("receiver_user_id"), target.get("receiver_user_generation"),
        int(cross_teacher),
         target.get("publisher_user_id"), target.get("publisher_user_generation"), target.get("owner_id"),
         int(historical), int(historical)),
    ).fetchone()
    if row is None:
        return None
    config = version_config(connection, row["flow_version_id"])
    _, _, ready = resolve_routes(connection, row["instance_id"], config)
    if row["node_key"] not in ready:
        return None
    node = next((node for node in json.loads(row["config_snapshot"])["nodes"] if node["id"] == row["node_key"]), None)
    return (node, row) if node is not None else None


def _eligible_attachment(connection, event):
    from app.repositories.effective_files import effective_files

    attachment = event["payload"].get("attachment", {})
    if attachment.get("resourceType") not in {"student_upload", "user_upload"} or not attachment.get("sha256"):
        return False
    source = event["sourceRef"]
    if attachment.get("resourceType") == "user_upload":
        if not source.get("receiverUserId") or not source.get("receiverUserGeneration"):
            return False
        row = connection.execute(
            """SELECT id, sha256 FROM receiver_uploaded_files
               WHERE id=? AND submission_id=? AND node_instance_id=?
                 AND receiver_user_id=? AND receiver_user_generation=?""",
            (attachment.get("resourceId"), source.get("submissionId"), source.get("nodeInstanceId"),
             source.get("receiverUserId"), source.get("receiverUserGeneration")),
        ).fetchone()
    else:
        row = connection.execute(
            """SELECT id, sha256 FROM student_uploaded_files
               WHERE id=? AND submission_id=? AND node_instance_id=?""",
            (attachment.get("resourceId"), source.get("submissionId"), source.get("nodeInstanceId")),
        ).fetchone()
    return bool(row and effective_files(connection, [row])[0]["sha256"] == attachment["sha256"])


def _entity_value(value):
    if isinstance(value, dict):
        value = value.get("normalized", value.get("value"))
    if isinstance(value, str):
        return value if value.strip() else None
    if type(value) in {int, float, bool}:
        return value
    if isinstance(value, list) and value and all(isinstance(item, str) and item.strip() for item in value):
        return value
    return None


def _fact_label(content):
    predicate = content.get("predicate")
    if not isinstance(predicate, str) or not predicate.strip():
        return None
    qualifiers = content.get("qualifiers")
    if isinstance(qualifiers, dict):
        if qualifiers.get("derivedFrom"):
            return label_for(predicate)
        label = qualifiers.get("label")
        if isinstance(label, str) and label.strip() and len(label) <= 128:
            return label.strip()
    return label_for(predicate) or predicate


def _project(content, node):
    category = content["category"]
    label = content.get("entityType") if category == "entity" else content.get("predicate")
    value = _entity_value(content.get("name") if category == "entity" else content.get("value"))
    if not isinstance(label, str) or not label.strip() or value is None:
        return None
    item = {"label": label, "value": value}
    if category == "entity":
        item["entityType"] = label
    else:
        display = _fact_label(content)
        if display and display != label:
            item["fieldLabel"] = display
        if node["kind"] == "form":
            for field in normalize_form_fields(node.get("infoFields", [])):
                if label in {field["id"], field["answerKey"], field["label"]}:
                    item["fieldLabel"] = field["label"]
                    break
    if isinstance(content.get("qualifiers"), dict) and content["qualifiers"]:
        item["qualifiers"] = content["qualifiers"]
    if isinstance(content.get("aliases"), list):
        item["aliases"] = [alias for alias in content["aliases"] if isinstance(alias, str)]
    if node.get("title"):
        item["context"] = node["title"]
    return item


def _form_source(connection, content, evidence, source, ledger_events, submissions):
    node, row = source
    if node["kind"] != "form":
        return None
    submission_id = evidence["sourceRef"]["submissionId"]
    submitted = next((event["payload"].get("payloadSnapshot") for event in ledger_events.values()
                      if event["eventType"] == "flow.node_submitted"
                      and event["sourceRef"]["submissionId"] == submission_id), None)
    if not isinstance(submitted, dict):
        return None
    value = content.get("value") if content["category"] == "fact" else content.get("name")
    if not isinstance(value, str) or not value.strip() or len(value) > 2000:
        return None

    fields = normalize_form_fields(node.get("infoFields", []))
    qualifiers = content.get("qualifiers") or {}
    if not isinstance(qualifiers, dict):
        return None
    derived = "derivedFrom" in qualifiers or "sourcePredicate" in qualifiers
    predicate = qualifiers.get("sourcePredicate") if derived else content.get("predicate")
    if predicate is not None and not isinstance(predicate, str):
        return None
    named = [field for field in fields if predicate in {
        field["id"], field["label"], field["answerKey"],
    }]
    if derived:
        canonical = normalize_predicate(predicate)
        if not named and canonical:
            named = [field for field in fields if normalize_predicate(field["label"]) == canonical]
        if len(named) != 1 or not verified_part(content, submitted.get(named[0]["answerKey"])):
            return None
        matches = named
    else:
        matches = [field for field in (named or fields) if submitted.get(field["answerKey"]) == value]
    if len(matches) != 1 or matches[0]["type"] not in {"text", "textarea"}:
        return None
    field = matches[0]
    if submission_id not in submissions:
        submission = connection.execute("SELECT payload_snapshot FROM node_submissions WHERE id=?",
                                        (submission_id,)).fetchone()
        submissions[submission_id] = json.loads(submission["payload_snapshot"])
    if (sum(item["answerKey"] == field["answerKey"] for item in fields) != 1
            or submissions[submission_id].get(field["answerKey"]) != submitted[field["answerKey"]]):
        return None
    return {"label": label_for(content["predicate"]) if derived else field["label"],
            "value": value, "flowTitle": row["flow_title"],
            "nodeTitle": node.get("title") or row["node_key"], "submittedAt": row["submitted_at"],
            "submissionId": submission_id, "fieldId": field["id"]}


def _document_source(content, evidence, source):
    from app.repositories.memory_document_sources import (
        FRAGMENT_TYPE,
        source_description,
        supported_value,
    )
    events = list(evidence.values())
    fragments = [event for event in events if event["eventType"] == FRAGMENT_TYPE]
    if not fragments or content.get("category") != "fact":
        return None
    literal = content.get("value")
    if not supported_value(literal, fragments):
        return None
    value = literal if isinstance(literal, str) else json.dumps(literal, ensure_ascii=False, allow_nan=False)
    if not value.strip() or len(value) > 2000:
        return None
    node, row = source
    label = _fact_label(content)
    if not isinstance(label, str) or not label.strip():
        return None
    return {"label": label, "value": value, "flowTitle": row["flow_title"],
            "nodeTitle": node.get("title") or row["node_key"], "submittedAt": row["submitted_at"],
            "submissionId": fragments[0]["sourceRef"]["submissionId"],
            "fieldId": fragments[0]["eventId"],
            "documentSource": "；".join(dict.fromkeys(source_description(event) for event in fragments))}


def _prefill_candidates(items):
    """Prefer the verified field fact when its entity repeats the same answer."""
    def answer(item):
        label = normalize_predicate(item["label"]) or item["label"]
        return (item["sourceRefs"][0], item["submissionId"], item["fieldId"], label, item["value"])

    facts = {answer(item) for item in items if item["memoryKind"] == "fact"}
    return [item for item in items if item["memoryKind"] != "entity" or answer(item) not in facts]


def read_global_variable_collection(
    connection, subject, target, *, purpose: VariablePurpose,
) -> GlobalVariableCollection:
    """Read one snapshot for a server-authorized OA target and purpose."""
    if purpose not in {"audit", "form_prefill", "workbook_prefill", "content_display"}:
        raise ValueError("Unsupported global variable collection purpose")
    if target["student_account_id"] is None:
        user_id = target["receiver_user_id"]
        generation = target["receiver_user_generation"]
        if not isinstance(user_id, str) or not isinstance(generation, str):
            raise queries.MemoryAccessError("forbidden")
        from app.repositories.content_template_sources import _unified_candidates
        from app.repositories.users import resolve_user_subject

        try:
            subject_record = resolve_user_subject(user_id, generation)
        except (ValueError, KeyError) as exc:
            raise queries.MemoryAccessError("forbidden") from exc
        subject = subject_record["subjectKey"]
        identity = {
            "subject": subject,
            "account": {"id": None, "user_id": user_id, "user_generation": generation},
            "version": {"owner_id": target["owner_id"], "flow_id": target["flow_id"],
                        "flow_name": target["flow_title"]},
        }
        items, complete = _unified_candidates(connection, identity)
        if purpose in {"form_prefill", "workbook_prefill"}:
            current_flow = target["flow_id"]
            items = [item for item in items if current_flow not in {
                location[0] for location in item.get("sourceLocations", []) if isinstance(location, (list, tuple))
            }]
        fingerprint = digest([subject, purpose, items, complete, target["assignment_revision"]])
        return {
            "collectionType": "student_global_variables", "schemaVersion": 1, "purpose": purpose,
            "items": items, "coverage": "complete" if complete else "partial",
            "snapshotFingerprint": fingerprint, "complete": complete, "fingerprint": fingerprint,
        }
    try:
        current_subject = subject_key("student", target["student_account_id"], connection)
    except ValueError as exc:
        raise queries.MemoryAccessError("forbidden") from exc
    if subject != current_subject:
        raise queries.MemoryAccessError("forbidden")
    for_prefill = purpose in {"form_prefill", "workbook_prefill", "content_display"}
    records = current_state().scan(f"subjects/{subject}/memories/")
    complete = True
    checked_at = queries._time(queries.now())
    ledgers = {}
    sources = {}
    submissions = {}
    eligible = []
    entity_refs = {}
    fact_subjects = []
    provenance = []
    total_bytes = 0
    inspected = 0
    scope = {
        "taskId": "oa-consistency", "operationId": "oa-consistency",
        "taskKind": "extract", "purpose": "memory_extraction",
        "subject": {"userId": str(target["student_account_id"]),
                    "accountGeneration": subject.rsplit(":", 1)[-1]},
        "callBudget": {"maxCalls": 1, "maxReferences": 64, "maxResultBytes": 32768},
    }
    for key, record in records:
        if (not isinstance(record, dict) or record.get("sourceType") != "business_event"
                or record.get("status") not in {"active", "proposed"}
                or record.get("subjectKey", subject) != subject):
            continue
        content = record.get("content")
        if not isinstance(content, dict) or content.get("category") not in {"entity", "fact"}:
            continue
        sessions = record.get("sourceSessionRefs")
        watermarks = record.get("sourceWatermarks")
        hashes = record.get("evidenceDigests")
        refs = record.get("evidenceRefs")
        if (not isinstance(sessions, list) or not 1 <= len(sessions) <= 12
                or not all(queries._ref(ref) for ref in sessions) or len(set(sessions)) != len(sessions)
                or not isinstance(watermarks, dict) or set(sessions) != watermarks.keys()
                or not isinstance(hashes, dict) or not isinstance(refs, list)
                or not 1 <= len(refs) <= 64 or not all(queries._ref(ref) for ref in refs)):
            continue
        if for_prefill and (len(sessions) != 1 or record.get("consentScope", "assistant_context") not in {
            "assistant_context", "memory_extraction", "student_assistant",
        }):
            continue
        try:
            if ((record.get("validFrom") and queries._time(record["validFrom"]) > checked_at)
                    or (record.get("validUntil") and queries._time(record["validUntil"]) <= checked_at)):
                continue
            inspected += 1
            if inspected > MAX_RECORDS:
                complete = False
                break
            evidence = {}
            versions = []
            for session in sessions:
                watermark = watermarks[session]
                if type(watermark) is not int or watermark < 1:
                    raise queries.MemoryAccessError("invalid_request")
                cache_key = (session, watermark)
                if cache_key not in ledgers:
                    path = queries.state_root() / "sessions" / "flow" / (session + ".jsonl")
                    try:
                        size = path.stat().st_size
                    except FileNotFoundError as exc:
                        raise queries.MemoryAccessError("stale_reference") from exc
                    if len(ledgers) >= MAX_SESSIONS or total_bytes + size > MAX_SESSION_BYTES:
                        raise queries.MemoryAccessError("limit_exceeded")
                    total_bytes += size
                    ledger = queries.load_session({**scope, "authorizedSessionRefs": [session],
                                                   "sourceWatermarks": {session: watermark}},
                                                  session, connection=connection, flow_only=True)
                    ledgers[cache_key] = (ledger["sourceVersion"], {
                        event["eventId"]: event for event in ledger["events"]
                        if event["eventType"] in _EVIDENCE_TYPES and queries._eligible(event)
                    })
                version, events = ledgers[cache_key]
                versions.append(version)
                evidence.update({ref: events[ref] for ref in refs if ref in events})
                if set(evidence) != set(refs):
                    from app.repositories.memory_document_sources import resolve_fragment
                    fragment_scope = {**scope, "authorizedSessionRefs": sessions, "sourceWatermarks": watermarks}
                    for ref in set(refs) - evidence.keys():
                        item = resolve_fragment(fragment_scope, ref)
                        if item is not None:
                            evidence[ref] = item["event"]
            if set(evidence) != set(refs) or any(hashes.get(ref) != digest(event) for ref, event in evidence.items()):
                continue
            authorized_sources = []
            has_content_evidence = False
            for event in evidence.values():
                if for_prefill and ((purpose != "content_display" and event["sourceRef"].get("flowId") == target["flow_id"])
                                    or event["eventType"] == "attachment.registered"):
                    break
                event_ref = event["eventId"]
                if event_ref not in sources:
                    source = _approved_source(connection, target, event["sourceRef"], cross_teacher=purpose == "content_display")
                    if source and event["eventType"] == "attachment.registered" and not _eligible_attachment(connection, event):
                        source = None
                    sources[event_ref] = source
                source = sources[event_ref]
                if source is None or (purpose in {"workbook_prefill", "content_display"} and source[0]["kind"] == "answer_sheet"):
                    break
                authorized_sources.append(source)
                has_content_evidence |= event["eventType"] == "flow.document_fragment" or (
                    event["eventType"] == "flow.node_submitted" and bool(event["payload"].get("payloadSnapshot"))
                )
            if len(authorized_sources) != len(evidence) or (not for_prefill and not has_content_evidence):
                continue
        except queries.MemoryAccessError as exc:
            if exc.status in {"limit_exceeded", "unavailable"}:
                complete = False
            continue
        if for_prefill:
            if len({event["sourceRef"].get("submissionId") for event in evidence.values()}) != 1:
                continue
            session = sessions[0]
            item = _document_source(content, evidence, authorized_sources[0])
            if item is None:
                item = _form_source(connection, content, next(iter(evidence.values())), authorized_sources[0],
                                    ledgers[(session, watermarks[session])][1], submissions)
            if item is not None:
                if isinstance(content.get("qualifiers"), dict) and content["qualifiers"]:
                    item["qualifiers"] = content["qualifiers"]
                if isinstance(content.get("aliases"), list):
                    item["aliases"] = [alias for alias in content["aliases"] if isinstance(alias, str)]
        else:
            item = _project(content, authorized_sources[0][0])
        if item is None:
            continue
        if purpose == "content_display":
            item["sourceLocations"] = sorted({(event["sourceRef"]["flowId"], event["sourceRef"]["nodeKey"])
                                               for event in evidence.values()})
        if not for_prefill and len(eligible) == MAX_CANDIDATES:
            complete = False
            break
        item.update(
            ref=f"m{len(eligible) + 1}", memoryRef=key.rsplit("/", 1)[-1],
            revision=record.get("version", 1), status=record["status"],
            memoryType=record.get("memoryType"), memoryKind=content["category"],
            valueType=_VALUE_TYPES[type(item["value"])],
            validFrom=record.get("validFrom"), validUntil=record.get("validUntil"),
            sourceRefs=sessions, sourceVersions=versions, evidenceRefs=refs,
        )
        eligible.append(item)
        if not for_prefill:
            if content["category"] == "entity":
                entity_refs[item["memoryRef"]] = item["ref"]
            elif isinstance(content.get("subjectMemoryRef"), str):
                fact_subjects.append((item, content["subjectMemoryRef"]))
        provenance.append([key, record.get("version"), record["status"], content, hashes, versions])

    if for_prefill:
        # A matching fact may occur after its entity in the bounded record scan.
        # Keep all verified provenance in the fingerprint, including hidden entities.
        eligible = _prefill_candidates(eligible)
        if len(eligible) > MAX_CANDIDATES:
            complete = False
            eligible = eligible[:MAX_CANDIDATES]
        for index, item in enumerate(eligible, 1):
            item["ref"] = f"m{index}"

    for item, subject_memory_ref in fact_subjects:
        if subject_memory_ref in entity_refs:
            item["subjectRef"] = entity_refs[subject_memory_ref]
    fingerprint = digest([subject, purpose, eligible, provenance, complete])
    return {
        "collectionType": "student_global_variables", "schemaVersion": 1, "purpose": purpose,
        "items": eligible, "coverage": "complete" if complete else "partial",
        "snapshotFingerprint": fingerprint, "complete": complete, "fingerprint": fingerprint,
    }


def audit_memories(connection, audit):
    """Resolve Memory content from the owner. Use SQL only to authorize its cited events."""
    return read_global_variable_collection(connection, audit["subject"], audit["row"], purpose="audit")


def form_prefill_memories(connection, subject, target):
    return read_global_variable_collection(connection, subject, target, purpose="form_prefill")
