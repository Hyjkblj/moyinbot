"""Persist and authorize unified activity through the existing JSON owner."""

from contextlib import closing
from hashlib import sha256

from app.core.database import get_connection
from app.core.extension_state import StateConflict, command, current_state
from app.repositories import organizations, users
from app.repositories.workflows import canonical_json
from app.services.user_identity import recheck_user_session


TASK_EVENTS = {
    "task.published", "task.received", "task.entered", "task.submitted",
    "task.completed", "task.submission_received", "task.access_revoked",
}

# The source API reads text and attachments from the live business records.
_EVENT_REFS = (
    "schemaVersion", "eventId", "eventType", "actorUserId", "subjectUserId", "subjectGeneration",
    "taskRelation", "taskId", "taskVersionId", "assignmentId", "assignmentRevision",
    "instanceId", "nodeInstanceId", "submissionId", "attemptNo", "acceptanceKind",
    "fileId", "occurredAt", "sourceRevision", "permissionRevision", "operationId",
)


class MemoryDisabled(ValueError):
    pass


class LegacySourceNotFound(ValueError):
    pass


def _prefix(subject):
    return f"subjects/{subject}/unifiedMemory/"


def _enabled(tx, subject):
    return tx.get(f"subjects/{subject}/profile", {}).get("enabled", True) is not False


def _person(record):
    return record["userId"], record["userGeneration"]


def _write_event(tx, subject, raw, related):
    event = {key: raw[key] for key in _EVENT_REFS if key in raw}
    event_type = event["eventType"]
    person = [event["subjectUserId"], event["subjectGeneration"]]
    if event_type == "drive.file_registered":
        scope = ["drive", *person, event["fileId"]]
        relation = "drive"
    elif event_type in TASK_EVENTS:
        relation = event["taskRelation"]
        assignment = event["assignmentId"] if relation == "receiver" else None
        scope = ["task", *person, event["taskId"], relation, assignment]
    else:
        raise ValueError("不支持的统一记忆事件")
    session_ref = "activity-" + sha256(canonical_json(scope).encode()).hexdigest()
    prefix = _prefix(subject)
    event_key = prefix + "events/" + event["eventId"]
    record = {**event, "sessionRef": session_ref, "allowedUses": ["personal_timeline"]}
    existing = tx.get(event_key)
    if existing is not None:
        # Preserve delivery replays for records written by the interim build.
        comparable = {key: value for key, value in record.items()
                      if key not in {"allowedUses", "storageSubject"}}
        if any(existing.get(key) != value for key, value in comparable.items()):
            raise StateConflict("统一记忆事件编号与原记录不一致")
        return session_ref
    tx.put(event_key, {**record, "subjects": related})
    session_key = prefix + "sessions/" + session_ref
    if tx.get(session_key) is None:
        tx.put(session_key, {
            "schemaVersion": 2, "sessionRef": session_ref, "scope": scope, "relation": relation,
            "subjects": related,
        })
    return session_ref


@command
def record_events(batch):
    tx = current_state()
    resolved, delivered = {}, {}
    for item in batch:
        event = item["event"]
        person = (event["subjectUserId"], event["subjectGeneration"])
        if person not in resolved:
            try:
                mapping = users.resolve_user_subject(*person)
                subject = mapping["subjectKey"]
                resolved[person] = subject if _enabled(tx, subject) else None
            except (StateConflict, ValueError):
                resolved[person] = None
        subject = resolved[person]
        if subject is None:
            continue
        related = {subject}
        for user_id in (event["actorUserId"], item.get("publisherId")):
            mapping = tx.get("users/" + user_id) if user_id else None
            if mapping:
                related.add(mapping["subjectKey"])
        # A frozen source actor or publisher may be in account cleanup.
        if any(tx.get("deletions/" + key) is not None for key in related):
            continue
        delivered[event["eventId"]] = _write_event(tx, subject, event, sorted(related))
    return delivered


def _view_subject(tx, session_hash, user_id, generation):
    session = users.read_session(session_hash)
    if session is None or _person(session) != (user_id, generation):
        raise StateConflict("当前记忆会话已变化，请重新登录")
    subject = session["subjectKey"]
    users.resolve_mapping(user_id, generation, subject)
    if not _enabled(tx, subject):
        raise MemoryDisabled("个人记忆已关闭")
    return session, subject


@command(read_only=True)
def view_context(session_hash, user_id, generation, event_ids):
    tx = current_state()
    _, subject = _view_subject(tx, session_hash, user_id, generation)
    prefix = _prefix(subject)
    profile = tx.get(f"subjects/{subject}/profile", {})
    events = {}
    for event_id in event_ids:
        record = tx.get(prefix + "events/" + event_id)
        if record and (record["subjectUserId"], record["subjectGeneration"]) == (user_id, generation):
            events[event_id] = record["sessionRef"]
    return {
        "events": events,
        "organizationRevision": organizations.revision(),
        "privacyRevision": [
            profile.get("version", 0),
            tx.get(f"subjects/{subject}/contentRendering/privacyFenceRevision", 0),
        ],
    }


_LEGACY_SESSIONS = """
    SELECT i.id,f.id AS flow_id,f.name,i.last_active_at
    FROM flow_instances i JOIN flow_versions v ON v.id=i.flow_version_id
    JOIN flows f ON f.id=v.flow_id JOIN student_accounts a ON a.id=i.student_account_id
    WHERE a.id=? AND f.authoring_mode='legacy' AND f.status='published' AND f.kind='normal'
      AND v.status='published' AND NOT EXISTS(SELECT 1 FROM flow_preview_sessions p WHERE p.flow_instance_id=i.id)
      AND EXISTS(SELECT 1 FROM flow_roster_entries r WHERE r.flow_id=f.id AND r.status='active'
                 AND ((r.binding_state='legacy' AND r.student_no=a.student_no AND r.name=a.name)
                   OR (r.binding_state='bound' AND r.receiver_user_id=a.user_id
                       AND r.receiver_user_generation=a.user_generation)))
"""


def _legacy_subject(session_hash, user_id, generation, db):
    session, subject = _view_subject(current_state(), session_hash, user_id, generation)
    # An owner read can happen after the HTTP dependency's original SQL check.
    from fastapi import HTTPException
    try:
        recheck_user_session(db, session)
    except HTTPException as exc:
        raise StateConflict("当前记忆会话已变化，请重新登录") from exc
    # Legacy workflow rows are keyed by a student FK. Resolve that FK from the
    # unified subject anchor so a mapped teacher session can read the same
    # historical receiver history without using accountType as a capability
    # switch. An absent or inactive mapping remains a clean source miss.
    row = db.execute(
        """SELECT id FROM student_accounts
           WHERE user_id=? AND user_generation=? AND status='active'
             AND account_kind='normal' ORDER BY id LIMIT 1""",
        (user_id, generation),
    ).fetchone()
    if row is None:
        raise LegacySourceNotFound("历史流程记忆不存在")
    return row["id"], subject


@command(read_only=True)
def legacy_sessions(session_hash, user_id, generation, before, limit):
    from app.repositories import memory_flow_sessions as sessions

    with closing(get_connection()) as db:
        db.execute("BEGIN")
        account_id, _ = _legacy_subject(session_hash, user_id, generation, db)
        position = db.execute(_LEGACY_SESSIONS + " AND i.id=?", (account_id, before)).fetchone() if before else None
        if before and position is None:
            raise StateConflict("历史流程权限已变化，请从第一页开始")
        rows = db.execute(
            _LEGACY_SESSIONS + """ AND (? IS NULL OR (i.last_active_at,i.id)<(?,?))
                ORDER BY i.last_active_at DESC,i.id DESC LIMIT ?""",
            (account_id, before, position["last_active_at"] if position else None, before, limit + 1),
        ).fetchall()
        items = []
        for row in rows[:limit]:
            scope = sessions._session_scope(db, account_id, row["id"])
            if scope is None:
                continue
            subject, flow, _ = scope
            session_ref, path = sessions._session_path(flow, subject)
            items.append({
                "instanceId": row["id"], "sessionRef": session_ref, "title": row["name"],
                "lastActiveAt": row["last_active_at"], "hasHistory": path.is_file(),
            })
    return {"items": items, "nextBefore": rows[limit - 1]["id"] if len(rows) > limit else None}


@command(read_only=True)
def legacy_session(session_hash, user_id, generation, instance_id):
    from app.repositories import memory_agent_queries as queries
    from app.repositories import memory_flow_sessions as sessions

    with closing(get_connection()) as db:
        db.execute("BEGIN")
        account_id, identity = _legacy_subject(session_hash, user_id, generation, db)
        row = db.execute(_LEGACY_SESSIONS + " AND i.id=?", (account_id, instance_id)).fetchone()
        resolved = sessions._session_scope(db, account_id, instance_id) if row else None
        if resolved is None or resolved[2] != identity:
            raise LegacySourceNotFound("历史流程记忆不存在")
        subject, flow, _ = resolved
        session_ref, path = sessions._session_path(flow, subject)
        result = {"sessionRef": session_ref, "title": row["name"], "flowId": row["flow_id"],
                  "events": [], "memories": [], "coverage": "partial"}
        if not path.is_file():
            return result
        try:
            _, events, _ = queries._read_records(path)
            scope = _legacy_read_scope(subject, {session_ref: len(events)})
            snapshot = queries.load_session(scope, session_ref, connection=db, flow_only=True)
        except queries.MemoryAccessError as exc:
            if exc.code == "forbidden":
                raise LegacySourceNotFound("历史流程记忆不存在") from exc
            return result
        result["events"] = [
            {"eventRef": event["eventId"], "eventType": event["eventType"], "occurredAt": event["occurredAt"]}
            for event in snapshot["events"][-50:]
        ]
        result["sourceVersion"] = snapshot["sourceVersion"]
        memories, capped = _legacy_memories(identity, subject, session_ref)
        result["memories"] = memories
        if snapshot["coverage"] == "complete" and len(snapshot["events"]) <= 50 and not capped:
            result["coverage"] = "complete"
        return result


def _legacy_read_scope(subject, watermarks):
    return {
        "taskId": "unified-legacy-memory", "operationId": "unified-legacy-memory",
        "taskKind": "extract", "purpose": "memory_extraction", "subject": subject,
        "authorizedSessionRefs": sorted(watermarks), "sourceWatermarks": watermarks,
        "callBudget": {"maxCalls": 1, "maxReferences": 64, "maxResultBytes": 196608},
    }


def _legacy_memories(identity, subject, session_ref):
    from app.repositories import memory_agent_queries as queries

    prefix = f"subjects/{identity}/memories/"
    records = current_state().scan(prefix, limit=501)
    result, partial = [], len(records) > 500
    for key, row in records[:500]:
        session_refs = row.get("sourceSessionRefs") or []
        if row.get("status") != "active" or session_ref not in session_refs or not row.get("evidenceRefs"):
            continue
        if len(result) == 20:
            partial = True
            break
        watermarks = row.get("sourceWatermarks") or {}
        if not set(session_refs) <= set(watermarks):
            partial = True
            continue
        try:
            memory = queries.memory_record(
                _legacy_read_scope(subject, {ref: watermarks[ref] for ref in session_refs}), key[len(prefix):],
            )
        except queries.MemoryAccessError:
            partial = True
            continue
        if memory and memory.get("evidenceVerified"):
            result.append({key: memory[key] for key in ("memoryRef", "content", "sourceSessionRefs", "evidenceRefs")})
    return result, partial
