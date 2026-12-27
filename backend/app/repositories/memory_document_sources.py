"""Owner-issued, source-located attachment evidence for Memory extraction."""
from contextlib import closing, nullcontext
from pathlib import PurePosixPath

from app.core.database import get_connection
from app.core.extension_state import command, current_state

FORMATS = {"doc", "docx", "xlsx", "xls", "md", "markdown", "csv", "tsv", "txt"}
FRAGMENT_TYPE = "flow.document_fragment"
MAX_FRAGMENTS = 200


def approved_event(event, *, connection=None, completed_only=False, retained_oa=False):
    """The ledger preserves rejected history; only current approvals are evidence."""
    if event.get("sessionType") != "moyin_flow_task":
        return True
    source = event.get("sourceRef", {})
    event_type = event.get("eventType", "")
    if event_type in {"flow.node_context", "flow.node_draft_saved", "flow.node_rejected"}:
        return False
    if event_type == "attachment.registered" and event.get("payload", {}).get("attachment", {}).get("resourceType") not in {
        "student_upload", "user_upload",
    }:
        return False
    if not source.get("submissionId"):
        return event_type in {"flow.entered", "task.entered", "flow.completed", "task.completed"}
    with (closing(get_connection()) if connection is None else nullcontext(connection)) as conn:
        row = conn.execute(
            """SELECT s.id FROM node_submissions s
               JOIN node_instances n ON n.id=s.node_instance_id
               JOIN flow_instances i ON i.id=n.flow_instance_id
               JOIN flow_versions v ON v.id=i.flow_version_id JOIN flows f ON f.id=v.flow_id
               WHERE s.id=? AND n.id=? AND n.node_key=? AND i.id=? AND f.id=?
                 AND s.attempt_no=? AND s.attempt_no=n.attempt_no AND s.attempt_no>n.attempt_reset_no
                 AND s.acceptance_kind != 'self_submitted'
                 AND s.status='approved' AND n.status='approved'
                 AND i.status IN ('completed','in_progress') AND (?=0 OR i.status='completed')
                 AND ((? AND i.status='completed' AND i.completed_at IS NOT NULL AND v.status IN ('published','disabled'))
                      OR (NOT ? AND v.status='published' AND f.status='published')) AND f.kind='normal'""",
            (source.get("submissionId"), source.get("nodeInstanceId"), source.get("nodeKey"),
             source.get("flowInstanceId"), source.get("flowId"), source.get("attemptNo"), int(completed_only),
             int(retained_oa), int(retained_oa)),
        ).fetchone()
        if row is None:
            return False
        attachment = event.get("payload", {}).get("attachment")
        if attachment is None:
            return True
        from app.repositories.effective_files import effective_files
        if attachment.get("resourceType") == "user_upload":
            file = conn.execute(
                """SELECT u.* FROM receiver_uploaded_files u
                   JOIN node_submissions s ON s.id=u.submission_id AND s.node_instance_id=u.node_instance_id
                   JOIN node_instances n ON n.id=u.node_instance_id
                   WHERE u.id=? AND u.submission_id=? AND u.node_instance_id=?
                     AND n.flow_instance_id=?
                     AND u.receiver_user_id=? AND u.receiver_user_generation=?""",
                (attachment.get("resourceId"), source["submissionId"],
                 source["nodeInstanceId"], source["flowInstanceId"],
                 source.get("receiverUserId"), source.get("receiverUserGeneration")),
            ).fetchone()
        else:
            file = conn.execute(
                "SELECT * FROM student_uploaded_files WHERE id=? AND submission_id=? AND node_instance_id=?",
                (attachment.get("resourceId"), source["submissionId"], source["nodeInstanceId"]),
            ).fetchone()
        return bool(file and file["sha256"] == attachment.get("sha256")
                    and file["size_bytes"] == attachment.get("sizeBytes")
                    and not effective_files(conn, [file])[0].get("content_version"))


def _prefix(subject):
    return f"subjects/{subject}/memoryAgent/documentEvidence/"


def _parent(scope, reference):
    from app.repositories import memory_agent_queries as q
    found = []
    for session in scope["authorizedSessionRefs"]:
        snapshot = q.load_session(scope, session)
        for event in snapshot["events"]:
            if event["eventId"] == reference and event["eventType"] == "attachment.registered":
                found.append((snapshot, event))
    if len(found) != 1:
        raise q.MemoryAccessError("forbidden")
    snapshot, event = found[0]
    if not approved_event(event, completed_only=True):
        raise q.MemoryAccessError("stale_reference")
    filename = event["payload"]["attachment"].get("originalName", "")
    if PurePosixPath(filename.replace("\\", "/")).suffix.lower().lstrip(".") not in FORMATS:
        raise q.MemoryAccessError("unavailable", "unsupported_format")
    return snapshot, event


@command
def prepare_document_read(scope, reference):
    from app.repositories import memory_agent_queries as q
    subject = q.authorize_scope(scope)
    snapshot, event = _parent(scope, reference)
    issued = current_state().get(f"subjects/{subject}/memoryAgent/issued/" + q.digest(scope), {})
    if reference not in issued.get("evidence", {}) or issued.get("expiresAt", "") <= q.now():
        raise q.MemoryAccessError("forbidden", "unissued_attachment")
    return {"context": {"sessionId": snapshot["meta"]["sessionId"], "subject": scope["subject"],
                        "flow": snapshot["meta"]["flow"], "purpose": "memory_extraction",
                        "asOfSessionSeq": snapshot["asOfSessionSeq"]},
            "sourceVersion": snapshot["sourceVersion"], "parentHash": q.digest(event)}


@command
def issue_document_read(scope, reference, prepared, result, *, action="read", offset=0, next_offset=None, locator=None):
    from app.repositories import memory_agent_queries as q
    subject = q.authorize_scope(scope)
    snapshot, parent = _parent(scope, reference)
    if (snapshot["sourceVersion"] != prepared["sourceVersion"] or q.digest(parent) != prepared["parentHash"]
            or result.get("sha256") != parent["payload"]["attachment"]["sha256"]):
        raise q.MemoryAccessError("stale_reference")
    if result.get("format") not in FORMATS:
        raise q.MemoryAccessError("unavailable", "unsupported_format")
    fragments = result.get("fragments", []) if action == "read" else []
    if not isinstance(fragments, list) or len(fragments) > MAX_FRAGMENTS:
        raise q.MemoryAccessError("limit_exceeded")
    output = []
    refs = []
    for fragment in fragments:
        # Code, quotations and formula/error cells remain readable context, not
        # eligible facts. Their existence must not certify computed values.
        usable = (isinstance(fragment, dict) and isinstance(fragment.get("locator"), dict)
                  and fragment.get("kind") not in {"code", "quote"}
                  and fragment.get("valueType") not in {"formula", "error"}
                  and any(isinstance(fragment.get(k), (str, int, float, bool)) for k in ("text", "value")))
        if not usable:
            output.append(fragment)
            continue
        identity = {"parent": reference, "parentHash": prepared["parentHash"], "sha256": result["sha256"],
                    "parserVersion": result["parserVersion"], "fragment": fragment}
        ref = q.digest(identity)
        event = {**parent, "eventId": ref, "eventType": FRAGMENT_TYPE,
                 "payload": {"fragment": fragment, "document": {
                     "attachmentEventRef": reference, **parent["payload"]["attachment"],
                     "parserVersion": result["parserVersion"]}}}
        item = {"event": event, "parentHash": prepared["parentHash"], "parentRef": reference,
                "sessionRef": snapshot["meta"]["sessionId"], "eventId": ref,
                "eventHash": q.digest(event), "sourceWatermark": snapshot["asOfSessionSeq"]}
        existing = current_state().get(_prefix(subject) + ref)
        if existing and existing["eventHash"] != item["eventHash"]:
            raise q.MemoryAccessError("stale_reference")
        current_state().put(_prefix(subject) + ref, item)
        output.append({**fragment, "memoryEvidenceRef": ref})
        refs.append(ref)
    data = {**result, **({"fragments": output} if action == "read" else {})}
    if action == "read" and not locator:
        key = f"subjects/{subject}/memoryAgent/documentProgress/{q.digest(scope)}/{reference}"
        progress = current_state().get(key, {"nextOffset": 0, "coverage": "partial"})
        if offset == progress["nextOffset"]:
            current_state().put(key, {"nextOffset": next_offset or offset + len(fragments),
                                     "coverage": "complete" if next_offset is None and result.get("coverage") == "complete" else "partial",
                                     "fileSha256": result["sha256"], "updatedAt": q.now(),
                                     "issues": result.get("issues", [])})
    response = q.result("ok" if result.get("status") == "ok" else "unavailable", data,
                        coverage=result.get("coverage", "partial"), evidence_refs=refs,
                        source_versions=[snapshot["sourceVersion"]])
    if result.get("status") == "ok":
        q.issue_result_evidence(response, scope)
    return response


def resolve_fragment(scope, reference, snapshots=None, *, connection=None, retained_oa=False):
    from app.repositories import memory_agent_queries as q
    subject = q.authorize_scope(scope, connection=connection)
    item = current_state().get(_prefix(subject) + reference)
    if not isinstance(item, dict) or item.get("sessionRef") not in scope["authorizedSessionRefs"]:
        return None
    session = item["sessionRef"]
    snapshot = snapshots.get(session) if snapshots else None
    snapshot = snapshot or q.load_session(scope, session, connection=connection, retained_oa=retained_oa)
    parent = next((e for e in snapshot["events"] if e["eventId"] == item["parentRef"]), None)
    if (parent is None or q.digest(parent) != item["parentHash"] or not approved_event(parent, connection=connection, retained_oa=retained_oa)
            or scope["sourceWatermarks"][session] < item["event"]["sessionSeq"]
            or q.digest(item["event"]) != item["eventHash"]):
        raise q.MemoryAccessError("stale_reference")
    return {**item, "sessionHash": snapshot["sessionHash"], "sourceVersion": snapshot["sourceVersion"],
            "sourceWatermark": snapshot["asOfSessionSeq"], "evidenceEligible": True}


def supported_value(value, events):
    """Model output may select literal text, never invent an attachment value."""
    fragments = [e["payload"]["fragment"] for e in events if e.get("eventType") == FRAGMENT_TYPE]
    if not fragments:
        return True
    values = [fragment[k] for fragment in fragments for k in ("text", "value", "displayValue") if k in fragment]
    if isinstance(value, str):
        return bool(value.strip()) and any(isinstance(raw, str) and value in raw for raw in values)
    if type(value) in {int, float, bool}:
        return any(type(raw) is type(value) and raw == value for raw in values)
    if isinstance(value, list):
        return bool(value) and all(supported_value(item, events) for item in value)
    return False


def source_description(event):
    document = event["payload"]["document"]
    locator = event["payload"]["fragment"]["locator"]
    if locator.get("sheet"):
        location = f"{locator['sheet']} {locator.get('cell', '')}".strip()
    elif locator.get("block"):
        location = f"第 {locator['block']} 块"
        if locator.get("row"):
            location += f"，表格第 {locator['row']} 行第 {locator.get('column', '?')} 列"
    else:
        location = f"第 {locator.get('line', locator.get('row', '?'))} 行"
        if locator.get("column"):
            location += f"第 {locator['column']} 列"
    return f"{document.get('originalName', '提交附件')} · {location}"


@command
def reconcile_source_memories(limit=100):
    """Bounded deterministic sweep; source reads already fail closed immediately."""
    from app.repositories import memory_agent_queries as q
    tx = current_state()
    cursor = tx.get("control/memorySourceValidityCursor", "")
    page = tx.scan("subjects/", after=cursor or None, limit=max(1, min(limit, 200)))
    invalidated = 0
    for key, record in page:
        if ("/memories/" not in key or record.get("sourceType") not in {"business_event", "unified_task_extraction"}
                or record.get("status") not in {"active", "proposed"} or not record.get("evidenceRefs")):
            continue
        subject = key.split("/")[1]
        _, user, generation = subject.split(":", 2)
        scope = {"taskId": "source-maintenance", "operationId": "source-maintenance", "taskKind": "extract",
                 "purpose": "memory_extraction",
                 "subject": record.get("sourceSubject", {"userId": user, "accountGeneration": generation}),
                 "authorizedSessionRefs": record.get("sourceSessionRefs", []),
                 "sourceWatermarks": record.get("sourceWatermarks", {}),
                 "callBudget": {"maxCalls": 1, "maxReferences": 64, "maxResultBytes": 32768}}
        try:
            if q.authorize_scope(scope) != subject:
                raise q.MemoryAccessError("forbidden")
            q.collect_evidence(scope, record["evidenceRefs"])
        except q.MemoryAccessError as error:
            if error.status not in {"forbidden", "stale_reference", "insufficient_evidence"}:
                continue
            tx.put(key, {**record, "status": "superseded", "version": int(record.get("version", 1)) + 1,
                         "updatedAt": q.now(), "sourceInvalidatedAt": q.now(),
                         "sourceInvalidationReason": error.status})
            invalidated += 1
    tx.put("control/memorySourceValidityCursor", page[-1][0] if len(page) == limit else "")
    return {"invalidated": invalidated}
