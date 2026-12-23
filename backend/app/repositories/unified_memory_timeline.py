"""Personally scoped memory activity and live authorization of its sources."""

import base64
import json
from contextlib import contextmanager
from hashlib import sha256

from app.core.config import settings
from app.core.extension_state import StateConflict, StateUnavailable
from app.domain.task_access import TaskError, may_show_publisher_result, task_not_found
from app.repositories import personal_drive, task_files, unified_memory_owner
from app.repositories.private_tasks import load_task, published_version, task_transaction
from app.repositories.workflows import canonical_json

_ACTIVITY = """
    FROM unified_memory_event_delivery d JOIN audit_logs a ON a.id=d.audit_id
    WHERE d.user_id=:user AND d.user_generation=:generation AND d.session_ref IS NOT NULL
"""


def record_file_registration(db, operation_id, file_id, owner, now):
    event_id = sha256(canonical_json([operation_id, "drive.file_registered", *owner, file_id]).encode()).hexdigest()
    event = {
        "schemaVersion": 2, "eventId": event_id, "eventType": "drive.file_registered",
        "actorUserId": owner[0], "subjectUserId": owner[0], "subjectGeneration": owner[1],
        "fileId": file_id, "sourceRevision": 1, "permissionRevision": 1,
        "operationId": operation_id, "occurredAt": now,
    }
    db.execute(
        """INSERT INTO audit_logs(actor_id,action,entity_type,entity_id,after_data,created_at)
           VALUES (?,'drive.file_registered','unified_task_event',?,?,?)""",
        (owner[0], event_id, canonical_json(event), now),
    )


@contextmanager
def memory_errors():
    try:
        yield
    except unified_memory_owner.MemoryDisabled as exc:
        raise TaskError(403, "MEMORY_DISABLED", str(exc)) from exc
    except unified_memory_owner.LegacySourceNotFound as exc:
        raise TaskError(404, "RESOURCE_NOT_FOUND", str(exc)) from exc
    except StateConflict as exc:
        raise TaskError(409, "AUTHORIZATION_CHANGED", str(exc)) from exc
    except StateUnavailable as exc:
        raise TaskError(503, "SOURCE_UNAVAILABLE", "记忆服务暂不可用，请稍后重试") from exc


def _catalog(db):
    return db.execute("SELECT revision FROM unified_task_catalog WHERE id=1").fetchone()[0]


def _read_owner(user, rows):
    with memory_errors():
        return unified_memory_owner.view_context(
            user["sessionHash"], user["userId"], user["userGeneration"], [row["entity_id"] for row in rows],
        )


def _params(user):
    return {"user": user["userId"], "generation": user["userGeneration"]}


def _decode_cursor(cursor, scope):
    if not cursor:
        return None, 2**63 - 1
    try:
        previous, stamp, position = json.loads(base64.urlsafe_b64decode(cursor))
        if previous != scope or type(position) is not int or not 0 < position <= 2**63 - 1:
            raise ValueError
        return stamp, position
    except (ValueError, TypeError, UnicodeError) as exc:
        raise TaskError(422, "INVALID_CURSOR", "记忆列表游标无效，请刷新") from exc


def list_activity(user, cursor, session_ref, limit):
    params = _params(user)
    scope = [params["user"], params["generation"], session_ref]
    previous_stamp, position = _decode_cursor(cursor, scope)
    with task_transaction(user) as db:
        catalog = _catalog(db)
        records = db.execute(
            f"""SELECT a.entity_id,a.after_data,d.audit_id,d.session_ref {_ACTIVITY}
                AND d.audit_id<:position AND (:session IS NULL OR d.session_ref=:session)
                ORDER BY d.audit_id DESC LIMIT :limit""",
            {**params, "position": position, "session": session_ref, "limit": limit + 1},
        ).fetchall()
        pending = db.execute(
            """SELECT 1 FROM unified_memory_event_delivery
               WHERE user_id=:user AND user_generation=:generation AND session_ref IS NULL LIMIT 1""",
            params,
        ).fetchone() is not None
    owner = _read_owner(user, records[:limit])
    stamp = [catalog, owner["organizationRevision"], owner["privacyRevision"]]
    if cursor and previous_stamp != stamp:
        raise TaskError(409, "AUTHORIZATION_CHANGED", "记忆来源已变化，请从第一页开始")

    items = []
    partial = False
    with task_transaction(user) as db:
        if _catalog(db) != catalog:
            raise TaskError(409, "AUTHORIZATION_CHANGED", "任务权限已变化，请刷新记忆")
        for row in records[:limit]:
            if owner["events"].get(row["entity_id"]) != row["session_ref"]:
                partial = True
                continue
            event = json.loads(row["after_data"])
            source = _live_source(db, user, event)
            items.append({
                "eventId": event["eventId"], "eventType": event["eventType"], "occurredAt": event["occurredAt"],
                "relation": event.get("taskRelation", "drive"), "sessionRef": row["session_ref"],
                "sourceAvailable": source is not None, **({"title": source["title"]} if source else {}),
            })
    next_cursor = None
    if len(records) > limit:
        next_cursor = base64.urlsafe_b64encode(
            canonical_json([scope, stamp, records[limit - 1]["audit_id"]]).encode(),
        ).decode()
    status = "syncing" if pending and settings.unified_memory_events else "paused" if pending else "ready"
    return {
        "items": items, "nextCursor": next_cursor, "sessionRef": session_ref,
        "status": status, "coverage": "partial" if pending or partial else "complete",
        # Availability follows the active server-side account mapping. The
        # timeline must not choose a memory path from the credential label.
        "legacyAvailable": bool(user.get("accountId")) and user.get("accountStatus") == "active",
    }


def read_source(user, event_id):
    params = {**_params(user), "event": event_id}
    with task_transaction(user) as db:
        row = db.execute(
            f"""SELECT a.entity_id,a.after_data,d.session_ref {_ACTIVITY} AND a.entity_id=:event
                AND a.entity_type='unified_task_event'""",
            params,
        ).fetchone()
    if row is None:
        raise task_not_found()
    owner = _read_owner(user, [row])
    if owner["events"].get(event_id) != row["session_ref"]:
        raise task_not_found()
    with task_transaction(user) as db:
        current = db.execute(
            f"""SELECT a.after_data {_ACTIVITY}
                AND a.entity_type='unified_task_event' AND a.entity_id=:event AND d.session_ref=:session""",
            {**params, "session": row["session_ref"]},
        ).fetchone()
        source = _live_source(db, user, json.loads(current["after_data"]), detail=True) if current else None
    if source is None:
        raise task_not_found()
    return source


def _live_source(db, user, event, *, detail=False):
    event_type = event["eventType"]
    if event_type == "task.access_revoked":
        return None
    try:
        if event_type == "drive.file_registered":
            file = personal_drive.get_owned_file(db, user, event["fileId"])
            return {"title": file["original_name"], "kind": "drive", "file": personal_drive.serialize_file(file)}
        task, publisher, receiver, _ = load_task(db, user, event["taskId"])
        if task["status"] != "published":
            return None
        if event["taskRelation"] == "publisher":
            if not publisher:
                return None
        elif receiver is None or (receiver["id"], receiver["assignment_revision"]) != (
            event.get("assignmentId"), event.get("assignmentRevision"),
        ):
            return None
        version = published_version(db, task["id"])
    except TaskError as exc:
        if exc.status == 404:
            return None
        raise
    if version["id"] != event["taskVersionId"]:
        return None
    source = {"title": task["name"], "taskId": task["id"], "kind": "task"}
    if detail:
        source.update(description=task["description"], taskRelation=event["taskRelation"])
    if event_type == "task.submission_received":
        assignment = db.execute(
            """SELECT 1 FROM flow_roster_entries
               WHERE id=? AND flow_id=? AND assignment_revision=? AND status='active' AND received_at IS NOT NULL""",
            (event.get("assignmentId"), task["id"], event.get("assignmentRevision")),
        ).fetchone()
        if assignment is None:
            return None
        if not event.get("submissionId"):
            return source
    if event_type in {"task.submitted", "task.completed", "task.submission_received"}:
        result = _authorized_submission(db, version, event)
        if result is None:
            return None
        if detail:
            source.update(
                kind="submission", acceptanceKind=result["acceptance_kind"],
                submission=json.loads(result["payload_snapshot"]),
                attachments=task_files.submissions(db, result["node_instance_id"], result["id"]),
            )
    return source


def _authorized_submission(db, version, event):
    result = db.execute(
        """SELECT s.* FROM node_submissions s
           JOIN node_instances n ON n.id=s.node_instance_id
           JOIN flow_instances i ON i.id=n.flow_instance_id
           WHERE s.id=? AND s.node_instance_id=? AND i.id=? AND i.flow_version_id=? AND i.assignment_id=?
             AND s.attempt_no=? AND s.attempt_no=n.attempt_no AND n.status='approved'
             AND s.status='approved' AND s.acceptance_kind='self_submitted'""",
        (event["submissionId"], event.get("nodeInstanceId"), event.get("instanceId"), version["id"],
         event["assignmentId"], event.get("attemptNo")),
    ).fetchone()
    if result is not None and event["taskRelation"] == "publisher":
        node = json.loads(version["config_snapshot"])["nodes"][0]
        disclosure = json.loads(result["result_disclosure_json"])
        if not (may_show_publisher_result(node) and may_show_publisher_result(disclosure)):
            return None
    return result
