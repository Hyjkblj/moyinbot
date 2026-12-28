"""Transactional SQL outbox for memory prefill and accepted-use events."""
from __future__ import annotations

import json
import sqlite3
import uuid

from app.domain.sequence_contract import digest
from app.services.security import utc_now_iso

_PAYLOAD_KEYS = {
    "memoryRefs", "memoryRevisions", "sourceSessionRefs", "target", "fields",
    "useKind", "countsAsAcceptedUse", "relationRefs", "changeKind", "operationId",
}
_TARGET_KEYS = {
    "kind", "flowInstanceId", "nodeInstanceId", "submissionId", "attemptNo",
    "draftRevision", "fileSha256",
}


def _safe_payload(value):
    if not isinstance(value, dict) or set(value) - _PAYLOAD_KEYS:
        raise ValueError("Invalid memory flow event payload")
    if any(key in {"content", "value", "excerpt", "name", "studentId", "accountGeneration"}
           for key in value):
        raise ValueError("Memory flow events cannot contain source text or student identity")
    result = dict(value)
    target = result.get("target")
    if target is not None and (not isinstance(target, dict) or set(target) - _TARGET_KEYS):
        raise ValueError("Invalid memory flow event target")
    fields = result.get("fields", [])
    if (not isinstance(fields, list) or len(fields) > 32
            or any(not isinstance(item, dict) or set(item) - {
                "fieldId", "valueHash", "memoryRef", "memoryRevision", "sourceSessionRef",
            }
                   for item in fields)):
        raise ValueError("Invalid memory flow event fields")
    for item in fields:
        if "fieldId" in item and (not isinstance(item["fieldId"], str) or not item["fieldId"] or len(item["fieldId"]) > 100):
            raise ValueError("Invalid memory flow event field id")
        if "valueHash" in item and (not isinstance(item["valueHash"], str) or len(item["valueHash"]) != 64):
            raise ValueError("Invalid memory flow event value hash")
        if "memoryRef" in item and (not isinstance(item["memoryRef"], str) or not item["memoryRef"] or len(item["memoryRef"]) > 256):
            raise ValueError("Invalid memory flow event Memory reference")
        if "memoryRevision" in item and (type(item["memoryRevision"]) is not int or item["memoryRevision"] < 1):
            raise ValueError("Invalid memory flow event Memory revision")
        if "sourceSessionRef" in item and (
            not isinstance(item["sourceSessionRef"], str) or not item["sourceSessionRef"]
            or len(item["sourceSessionRef"]) > 256
        ):
            raise ValueError("Invalid memory flow event source Session")
    for key in ("memoryRefs", "relationRefs", "sourceSessionRefs"):
        items = result.get(key, [])
        if (not isinstance(items, list) or len(items) > 128
                or any(not isinstance(item, str) or not item or len(item) > 256 for item in items)):
            raise ValueError("Invalid memory flow event references")
        result[key] = sorted(set(items))
    for item in fields:
        if (item.get("memoryRef") is not None and item["memoryRef"] not in result["memoryRefs"]
                or item.get("sourceSessionRef") is not None
                and item["sourceSessionRef"] not in result["sourceSessionRefs"]):
            raise ValueError("Memory flow event field reference is outside the event scope")
    return result


def enqueue_event(connection, *, account_id: int, flow_instance_id: str, node_instance_id: str,
                  event_type: str, operation_id: str, occurred_at: str, payload: dict) -> str | None:
    if event_type not in {"memory.prefill_applied", "memory.prefill_replaced", "memory.reference_accepted"}:
        raise ValueError("Unsupported memory flow event type")
    if not isinstance(operation_id, str) or not operation_id or len(operation_id) > 256:
        raise ValueError("Invalid memory flow event operation")
    payload = _safe_payload(payload)
    student = connection.execute(
        """SELECT i.id,
                  (SELECT r.assignment_revision FROM flow_roster_entries r
                    WHERE r.id=i.assignment_id AND r.status='active' AND r.binding_state='bound') AS assignment_revision
             FROM flow_instances i
           WHERE i.id=? AND i.student_account_id=?
             AND NOT EXISTS(SELECT 1 FROM flow_preview_sessions p WHERE p.flow_instance_id=i.id)""",
        (flow_instance_id, int(account_id)),
    ).fetchone()
    node = connection.execute(
        "SELECT id FROM node_instances WHERE id=? AND flow_instance_id=?",
        (node_instance_id, flow_instance_id),
    ).fetchone()
    if student is None or node is None:
        return None
    created_at = utc_now_iso()
    event_id = digest([int(account_id), flow_instance_id, node_instance_id,
                       event_type, operation_id, payload])
    connection.execute(
        """INSERT OR IGNORE INTO memory_flow_event_outbox
           (id,event_id,student_account_id,assignment_revision,flow_instance_id,node_instance_id,event_type,
            occurred_at,payload_json,status,attempts,created_at)
           VALUES (?,?,?, ?,?,?,?,?,?,'pending',0,?)""",
        (uuid.uuid4().hex, event_id, int(account_id), student["assignment_revision"], flow_instance_id, node_instance_id,
         event_type, occurred_at, json.dumps(payload, ensure_ascii=False, sort_keys=True,
                                               separators=(",", ":"), allow_nan=False), created_at),
    )
    return event_id


def enqueue_event_for_user(connection, *, user_id: str, user_generation: str,
                           flow_instance_id: str, node_instance_id: str,
                           event_type: str, operation_id: str, occurred_at: str, payload: dict,
                           assignment_revision: int | None = None) -> str | None:
    """Insert a memory event for a canonical receiver without a legacy FK."""
    if not isinstance(user_id, str) or not user_id or not isinstance(user_generation, str) or not user_generation:
        raise ValueError("Invalid canonical user identity")
    if event_type not in {"memory.prefill_applied", "memory.prefill_replaced", "memory.reference_accepted"}:
        raise ValueError("Unsupported memory flow event type")
    if not isinstance(operation_id, str) or not operation_id or len(operation_id) > 256:
        raise ValueError("Invalid memory flow event operation")
    payload = _safe_payload(payload)
    row = connection.execute(
        """SELECT i.student_account_id,r.assignment_revision FROM flow_instances i
             JOIN flow_roster_entries r ON r.id=i.assignment_id
            WHERE i.id=? AND (i.student_account_id IS NULL OR EXISTS (
                    SELECT 1 FROM student_accounts a WHERE a.id=i.student_account_id
                      AND a.user_id=i.receiver_user_id AND a.user_generation=i.receiver_user_generation
                      AND a.status='active' AND a.account_kind='normal'))
              AND i.receiver_user_id=? AND i.receiver_user_generation=?
              AND r.receiver_user_id=? AND r.receiver_user_generation=?
              AND r.status='active' AND r.binding_state='bound'
              AND NOT EXISTS(SELECT 1 FROM flow_preview_sessions p WHERE p.flow_instance_id=i.id)""",
        (flow_instance_id, user_id, user_generation, user_id, user_generation),
    ).fetchone()
    node = connection.execute(
        "SELECT id FROM node_instances WHERE id=? AND flow_instance_id=?", (node_instance_id, flow_instance_id),
    ).fetchone()
    if row is None or node is None or (assignment_revision is not None and row["assignment_revision"] != assignment_revision):
        return None
    created_at = utc_now_iso()
    event_id = digest([user_id, user_generation, flow_instance_id, node_instance_id, event_type, operation_id, payload])
    connection.execute(
        """INSERT OR IGNORE INTO memory_flow_event_outbox
           (id,event_id,student_account_id,user_id,user_generation,assignment_revision,
            flow_instance_id,node_instance_id,event_type,occurred_at,payload_json,status,attempts,created_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,'pending',0,?)""",
        (uuid.uuid4().hex, event_id, row["student_account_id"], user_id, user_generation,
         int(row["assignment_revision"]), flow_instance_id, node_instance_id, event_type,
         occurred_at, json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False),
         created_at),
    )
    return event_id


def dispatch_pending(limit: int = 50) -> dict[str, int]:
    """Persist pending SQL rows in the JSON owner before acknowledging SQL delivery."""
    from app.core.database import get_connection as open_connection
    from app.core.extension_state import StateConflict, StateUnavailable, subject_key
    from app.repositories import memory_flow_sessions

    batch = max(1, min(int(limit), 200))
    with open_connection() as connection:
        rows = connection.execute(
            """SELECT * FROM memory_flow_event_outbox WHERE status='pending'
               ORDER BY created_at,id LIMIT ?""", (batch,),
        ).fetchall()
        pending = [dict(row) for row in rows]

    delivered = deferred = 0
    for row in pending:
        try:
            with open_connection() as connection:
                if row["user_id"] and row["user_generation"]:
                    identity = None
                    scope = memory_flow_sessions._session_scope(
                        connection, None, row["flow_instance_id"],
                        user_id=row["user_id"], user_generation=row["user_generation"],
                    )
                    current_assignment = connection.execute(
                        """SELECT r.assignment_revision FROM flow_instances i
                             JOIN flow_roster_entries r ON r.id=i.assignment_id
                            WHERE i.id=? AND (i.student_account_id IS NULL OR EXISTS (
                                SELECT 1 FROM student_accounts a WHERE a.id=i.student_account_id
                                  AND a.user_id=i.receiver_user_id AND a.user_generation=i.receiver_user_generation
                                  AND a.status='active' AND a.account_kind='normal'))
                              AND i.receiver_user_id=? AND i.receiver_user_generation=?
                              AND r.status='active' AND r.binding_state='bound'
                              AND r.receiver_user_id=i.receiver_user_id
                              AND r.receiver_user_generation=i.receiver_user_generation""",
                        (row["flow_instance_id"], row["user_id"], row["user_generation"]),
                    ).fetchone()
                    if (current_assignment is None
                            or current_assignment["assignment_revision"] != row["assignment_revision"]):
                        raise ValueError("Memory flow event assignment is stale")
                else:
                    identity = subject_key("student", row["student_account_id"], connection)
                    scope = memory_flow_sessions._session_scope(
                        connection, int(row["student_account_id"]), row["flow_instance_id"])
                    current_assignment = connection.execute(
                        """SELECT r.assignment_revision FROM flow_instances i
                             JOIN flow_roster_entries r ON r.id=i.assignment_id
                            WHERE i.id=? AND i.student_account_id=?
                              AND r.status='active' AND r.binding_state='bound'""",
                        (row["flow_instance_id"], row["student_account_id"]),
                    ).fetchone()
                    if (current_assignment is None or row["assignment_revision"] is not None
                            and current_assignment["assignment_revision"] != row["assignment_revision"]):
                        raise ValueError("Memory flow event assignment is stale")
                if scope is None or scope[2] != identity:
                    if not (row["user_id"] and row["user_generation"] and scope is not None
                            and scope[0].get("userId") == row["user_id"]
                            and scope[0].get("accountGeneration") == row["user_generation"]):
                        raise ValueError("Memory flow event identity is stale")
                session_ref, _path = memory_flow_sessions._session_path(scope[1], scope[0])
            if row["user_id"] and row["user_generation"]:
                memory_flow_sessions.enqueue_memory_graph_event_for_user(
                    row["user_id"], row["user_generation"], session_ref, row["event_id"],
                    row["event_type"], row["occurred_at"], json.loads(row["payload_json"]),
                )
            else:
                memory_flow_sessions.enqueue_memory_graph_event(
                    int(row["student_account_id"]), identity, session_ref, row["event_id"],
                    row["event_type"], row["occurred_at"], json.loads(row["payload_json"]),
                )
            with open_connection() as connection:
                connection.execute("BEGIN IMMEDIATE")
                connection.execute(
                    """UPDATE memory_flow_event_outbox SET status='delivered',delivered_at=?,
                       attempts=attempts+1 WHERE event_id=? AND status='pending'""",
                    (utc_now_iso(), row["event_id"]),
                )
                connection.commit()
            delivered += 1
        except (OSError, sqlite3.Error, StateConflict, StateUnavailable, TypeError, ValueError, KeyError):
            with open_connection() as connection:
                connection.execute(
                    "UPDATE memory_flow_event_outbox SET attempts=attempts+1 WHERE event_id=? AND status='pending'",
                    (row["event_id"],),
                )
            deferred += 1
    return {"delivered": delivered, "deferred": deferred}
