"""Read a student's OA-backed Memory values inside the JSONL owner."""

import json

from app.core.extension_state import current_state
from app.domain.form_fields import normalize_form_fields
from app.domain.sequence_contract import digest
from app.repositories import memory_agent_queries as queries
from app.repositories.branch_state import resolve_routes
from app.repositories.flow_runtime_state import version_config

MAX_RECORDS = 256
MAX_CANDIDATES = 48
MAX_SESSIONS = 48
MAX_SESSION_BYTES = 32 * 1024 * 1024
_EVIDENCE_TYPES = {"flow.node_submitted", "flow.node_approved", "attachment.registered"}


def _approved_source(connection, audit, source):
    target = audit["row"]
    source_id = source.get("submissionId")
    if not source_id or source_id == target["submission_id"]:
        return None
    row = connection.execute(
        """SELECT n.node_key, i.id AS instance_id, i.flow_version_id, older.config_snapshot
           FROM node_submissions s JOIN node_instances n ON n.id=s.node_instance_id
           JOIN flow_instances i ON i.id=n.flow_instance_id
           JOIN flow_versions v ON v.id=i.flow_version_id JOIN flows f ON f.id=v.flow_id
           JOIN flow_versions older ON older.flow_id=f.id AND older.version_no<=v.version_no
           WHERE s.id=? AND s.attempt_no=? AND s.attempt_no=n.attempt_no
             AND s.attempt_no>n.attempt_reset_no AND n.id=? AND n.node_key=? AND n.id!=?
             AND i.id=? AND older.id=? AND f.id=? AND i.student_account_id=? AND f.owner_id=?
             AND older.status IN ('published','disabled')
             AND i.status IN ('in_progress','completed') AND v.status='published'
             AND f.status='published' AND f.kind='normal' AND n.status='approved' AND s.status='approved'""",
        (source_id, source.get("attemptNo"), source.get("nodeInstanceId"), source.get("nodeKey"),
         target["node_instance_id"], source.get("flowInstanceId"),
         source.get("publishedFlowVersionId", source.get("flowVersionId")),
         source.get("flowId"), target["student_account_id"], target["owner_id"]),
    ).fetchone()
    if row is None:
        return None
    config = version_config(connection, row["flow_version_id"])
    _, _, ready = resolve_routes(connection, row["instance_id"], config)
    if row["node_key"] not in ready:
        return None
    return next((node for node in json.loads(row["config_snapshot"])["nodes"] if node["id"] == row["node_key"]), None)


def _eligible_attachment(connection, event):
    from app.repositories.effective_files import effective_files

    attachment = event["payload"].get("attachment", {})
    if attachment.get("resourceType") != "student_upload" or not attachment.get("sha256"):
        return False
    row = connection.execute(
        "SELECT id, sha256 FROM student_uploaded_files WHERE id=? AND submission_id=?",
        (attachment.get("resourceId"), event["sourceRef"]["submissionId"]),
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


def _project(content, node):
    category = content["category"]
    label = content.get("entityType") if category == "entity" else content.get("predicate")
    value = _entity_value(content.get("name") if category == "entity" else content.get("value"))
    if not isinstance(label, str) or not label.strip() or value is None:
        return None
    item = {"label": label, "value": value}
    if category == "entity":
        item["entityType"] = label
    elif node["kind"] == "form":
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


def audit_memories(connection, audit):
    """Resolve Memory content from the owner. Use SQL only to authorize its cited events."""
    subject = audit["subject"]
    records = current_state().scan(f"subjects/{subject}/memories/")
    complete = True
    checked_at = queries._time(queries.now())
    ledgers = {}
    sources = {}
    eligible = []
    entity_refs = {}
    fact_subjects = []
    provenance = []
    total_bytes = 0
    inspected = 0
    scope = {
        "taskId": "oa-consistency", "operationId": "oa-consistency",
        "taskKind": "extract", "purpose": "memory_extraction",
        "subject": {"userId": str(audit["row"]["student_account_id"]),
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
            if set(evidence) != set(refs) or any(hashes.get(ref) != digest(event) for ref, event in evidence.items()):
                continue
            nodes = []
            has_content_evidence = False
            for event in evidence.values():
                event_ref = event["eventId"]
                if event_ref not in sources:
                    node = _approved_source(connection, audit, event["sourceRef"])
                    if node and event["eventType"] == "attachment.registered" and not _eligible_attachment(connection, event):
                        node = None
                    sources[event_ref] = node
                node = sources[event_ref]
                if node is None:
                    break
                nodes.append(node)
                has_content_evidence |= event["eventType"] == "attachment.registered" or (
                    event["eventType"] == "flow.node_submitted" and bool(event["payload"].get("payloadSnapshot"))
                )
            if len(nodes) != len(evidence) or not has_content_evidence:
                continue
        except queries.MemoryAccessError as exc:
            if exc.status in {"limit_exceeded", "unavailable"}:
                complete = False
            continue
        item = _project(content, nodes[0])
        if item is None:
            continue
        if len(eligible) == MAX_CANDIDATES:
            complete = False
            break
        item.update({field: record[field] for field in ("validFrom", "validUntil") if record.get(field)})
        item["ref"] = f"m{len(eligible) + 1}"
        eligible.append(item)
        if content["category"] == "entity":
            entity_refs[key.rsplit("/", 1)[-1]] = item["ref"]
        elif isinstance(content.get("subjectMemoryRef"), str):
            fact_subjects.append((item, content["subjectMemoryRef"]))
        provenance.append([key, record.get("version"), record["status"], content, hashes, versions])

    for item, subject_memory_ref in fact_subjects:
        if subject_memory_ref in entity_refs:
            item["subjectRef"] = entity_refs[subject_memory_ref]
    return {"items": eligible, "complete": complete, "fingerprint": digest([eligible, provenance, complete])}
