"""Create durable Moyin notification events at business state boundaries.

This module records facts in the original audit log for JSON ingestion.  It never sends messages and
does not read AstrBot state.  Delivery is handled by the AstrBot worker.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from datetime import UTC, datetime
from typing import Any

from app.core.database import get_connection
from app.repositories.bot_outbox import enqueue_event, enqueue_event_for_user
from app.repositories.flow_roster import student_roster_match_sql
from app.repositories.flow_runtime_state import effective_deadline

logger = logging.getLogger(__name__)

_ACTIVE_NODE_STATUSES = {
    "available",
    "draft",
    "in_progress",
    "rejected",
    "audit_error",
    "scheduled",
}


def _apply_affect_best_effort(
    account_id: int | None,
    *,
    user_id: str | None = None,
    user_generation: str | None = None,
    event_type: str,
    source_ref: str,
    reason: dict[str, Any],
    connection: Any | None = None,
) -> None:
    """Project committed business facts into the student expression state.

    Notification creation remains the transaction of record.  A failed state
    projection is logged and can be replayed from the idempotent event key.
    """
    from app.core.extension_state import subject_key
    def append(conn):
        if user_id is not None or user_generation is not None:
            rows = conn.execute(
                """SELECT 'student' AS kind,id FROM student_accounts
                   WHERE user_id=? AND user_generation=? AND status='active' AND account_kind='normal'
                   UNION ALL SELECT 'teacher' AS kind,id FROM teacher_accounts
                   WHERE user_id=? AND user_generation=? AND status='active'""",
                (user_id, user_generation, user_id, user_generation),
            ).fetchall()
            if len(rows) != 1:
                raise ValueError("表达状态目标用户代次已失效")
            subject = subject_key(rows[0]["kind"], rows[0]["id"], conn)
        else:
            subject = subject_key("student", account_id, conn)
        from app.repositories.bot_outbox import _canonical_subject

        pair = _canonical_subject(subject, conn)
        key = hashlib.sha256(json.dumps([subject,event_type,source_ref]).encode()).hexdigest()
        if conn.execute("SELECT 1 FROM audit_logs WHERE action='extension.affect' AND entity_type='bot_event' AND entity_id=?", (key,)).fetchone():
            return
        value = {"subjectKey": subject, "canonicalSubject": pair,
                 "eventType": event_type, "sourceRef": source_ref, "reason": reason}
        conn.execute("INSERT INTO audit_logs(actor_id,action,entity_type,entity_id,after_data,created_at) VALUES ('system','extension.affect','bot_event',?,?,?)",
            (key, json.dumps(value, ensure_ascii=False), datetime.now(UTC).isoformat()))
    if connection is not None:
        append(connection)
    else:
        with get_connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            append(conn)


def _parse_datetime(value: object) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))  # noqa: FURB162
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def enqueue_published_events(
    connection: Any,
    *,
    flow_id: str,
    flow_version_id: str,
    flow_name: str,
) -> int:
    """Record one publish event for every active, registered student.

    Roster entries may exist before a student account is registered.  Those
    students are picked up by a later binding-time/backfill job; this function
    never invents an account identity from a roster name.
    """
    rows = connection.execute(
        f"""
        SELECT DISTINCT a.id AS account_id, r.receiver_user_id, r.receiver_user_generation,
               r.id AS assignment_id,r.assignment_revision,r.binding_state
        FROM flow_roster_entries r
        LEFT JOIN student_accounts a
          ON {student_roster_match_sql()}
         AND a.account_kind = 'normal' AND a.status = 'active'
        WHERE r.flow_id = ? AND r.status = 'active'
          AND (a.id IS NOT NULL OR (r.binding_state='bound' AND r.receiver_user_id IS NOT NULL
               AND r.receiver_user_generation IS NOT NULL))
        """,
        (flow_id,),
    ).fetchall()
    created = 0
    for row in rows:
        account_id = row["account_id"]
        user_id, generation = row["receiver_user_id"], row["receiver_user_generation"]
        payload = {
                "flowId": flow_id,
                "flowVersionId": flow_version_id,
                "flowName": flow_name,
            }
        if row["binding_state"] == "bound":
            payload.update(assignmentId=row["assignment_id"], assignmentRevision=row["assignment_revision"])
        if account_id is not None:
            account_id = int(account_id)
            event = enqueue_event("published", f"published:{flow_version_id}:{account_id}", "student", account_id, payload, connection=connection)
        else:
            event = enqueue_event_for_user("published", f"published:{flow_version_id}:{user_id}:{generation}", user_id, generation, payload, connection=connection)
        if event.get("created"):
            created += 1
        _apply_affect_best_effort(account_id, event_type="published",
            user_id=user_id if account_id is None else None,
            user_generation=generation if account_id is None else None,
            source_ref=(f"published:{flow_version_id}:{account_id}" if account_id is not None
                        else f"published:{flow_version_id}:{user_id}:{generation}"),
            reason={"flowId": flow_id, "flowVersionId": flow_version_id}, connection=connection)
    return created


def enqueue_review_event(
    connection: Any,
    *,
    submission_id: str,
    status: str,
) -> bool:
    """Record an approved/rejected event after the status was committed in-memory.

    The caller must invoke this before committing its current transaction so
    the notification and review result are atomic.
    """
    if status not in {"approved", "rejected"}:
        return False
    row = connection.execute(
        """
        SELECT s.id AS submission_id, s.attempt_no, s.status AS submission_status,
               n.id AS node_instance_id, n.node_key,
               i.id AS flow_instance_id, i.student_account_id,
               v.id AS flow_version_id, v.flow_id, f.name AS flow_name,
               a.status AS account_status, a.account_kind,
               i.receiver_user_id, i.receiver_user_generation
        FROM node_submissions s
        JOIN node_instances n ON n.id = s.node_instance_id
        JOIN flow_instances i ON i.id = n.flow_instance_id
        JOIN flow_versions v ON v.id = i.flow_version_id
        JOIN flows f ON f.id = v.flow_id
        LEFT JOIN student_accounts a ON a.id = i.student_account_id
        WHERE s.id = ? AND s.attempt_no = n.attempt_no
        """,
        (submission_id,),
    ).fetchone()
    if row is None or (row["student_account_id"] is not None and row["account_kind"] != "normal"):
        return False
    event_type = "review_approved" if status == "approved" else "review_rejected"
    payload = {
            "flowId": row["flow_id"],
            "flowVersionId": row["flow_version_id"],
            "flowInstanceId": row["flow_instance_id"],
            "flowName": row["flow_name"],
            "nodeInstanceId": row["node_instance_id"],
            "nodeKey": row["node_key"],
            "submissionId": row["submission_id"],
            "attemptNo": int(row["attempt_no"]),
            "status": status,
        }
    business_key = f"{event_type}:{submission_id}:{int(row['attempt_no'])}"
    if row["student_account_id"] is not None:
        enqueue_event(event_type, business_key, "student", int(row["student_account_id"]), payload, connection=connection)
        _apply_affect_best_effort(int(row["student_account_id"]), event_type="approved" if status == "approved" else "review_rejected", source_ref=business_key, reason={"submissionId": submission_id, "status": status}, connection=connection)
    else:
        enqueue_event_for_user(event_type, business_key, row["receiver_user_id"], row["receiver_user_generation"], payload, connection=connection)
        _apply_affect_best_effort(None, user_id=row["receiver_user_id"],
            user_generation=row["receiver_user_generation"],
            event_type="approved" if status == "approved" else "review_rejected",
            source_ref=business_key, reason={"submissionId": submission_id, "status": status},
            connection=connection)
    return True


def generate_deadline_events(now: datetime | None = None) -> int:
    """Generate one idempotent reminder per existing active node instance.

    Instances are currently created lazily when a student enters a flow, so a
    student who has never opened a flow first receives the publish event.  A
    later binding/enter backfill can create the reminder for that student.
    """
    current = (now or datetime.now(UTC)).astimezone(UTC)
    now_iso = current.isoformat()
    created = 0
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        rows = connection.execute(
            """
            SELECT n.id AS node_instance_id, n.node_key, n.status AS node_status,
                   i.id AS flow_instance_id, i.student_account_id,
                   i.flow_version_id, v.flow_id, f.name AS flow_name,
                   a.account_kind, a.status AS account_status,
                   i.receiver_user_id, i.receiver_user_generation
            FROM node_instances n
            JOIN flow_instances i ON i.id = n.flow_instance_id
            JOIN flow_versions v ON v.id = i.flow_version_id AND v.status = 'published'
            JOIN flows f ON f.id = v.flow_id AND f.status = 'published'
            LEFT JOIN student_accounts a
              ON a.id = i.student_account_id
             AND a.account_kind = 'normal' AND a.status = 'active'
            WHERE n.status IN ('available', 'draft', 'in_progress', 'rejected',
                               'audit_error', 'scheduled')
              AND (a.id IS NOT NULL OR (i.student_account_id IS NULL
                   AND i.receiver_user_id IS NOT NULL AND i.receiver_user_generation IS NOT NULL))
            """
        ).fetchall()
        for row in rows:
            deadline = effective_deadline(
                connection,
                str(row["flow_instance_id"]),
                str(row["flow_version_id"]),
                str(row["node_key"]),
            )
            deadline_dt = _parse_datetime(deadline)
            if deadline_dt is None:
                continue
            remaining = (deadline_dt - current).total_seconds()
            if remaining <= 0:
                window = "overdue"
            elif remaining <= 3600:
                window = "1h"
            elif remaining <= 86400:
                window = "24h"
            else:
                continue
            event_type = "deadline_overdue" if window == "overdue" else "deadline_reminder"
            payload = {
                    "flowId": row["flow_id"],
                    "flowVersionId": row["flow_version_id"],
                    "flowInstanceId": row["flow_instance_id"],
                    "flowName": row["flow_name"],
                    "nodeInstanceId": row["node_instance_id"],
                    "nodeKey": row["node_key"],
                    "deadlineAt": deadline,
                    "window": window,
                    "observedAt": now_iso,
                }
            business_key = f"deadline:{row['node_instance_id']}:{deadline}:{window}"
            if row["student_account_id"] is not None:
                event = enqueue_event(event_type, business_key, "student", int(row["student_account_id"]), payload, connection=connection)
            else:
                event = enqueue_event_for_user(event_type, business_key, row["receiver_user_id"], row["receiver_user_generation"], payload, connection=connection)
            if event.get("created"):
                created += 1
            _apply_affect_best_effort(row["student_account_id"],
                user_id=row["receiver_user_id"] if row["student_account_id"] is None else None,
                user_generation=row["receiver_user_generation"] if row["student_account_id"] is None else None,
                event_type="overdue" if window == "overdue" else "due_soon",
                source_ref=business_key,
                reason={"nodeInstanceId": row["node_instance_id"], "deadlineAt": deadline,
                        "window": window, "overdueHours": max(0.0, -remaining / 3600.0)}, connection=connection)
    return created


async def run_notification_scheduler(stop: asyncio.Event, interval_seconds: float = 30.0) -> None:
    """Persist deadline events while the Moyin process is alive."""
    while not stop.is_set():
        try:
            await asyncio.to_thread(generate_deadline_events)
        except Exception:
            logger.exception("Notification deadline scan failed")
        try:
            await asyncio.wait_for(stop.wait(), timeout=interval_seconds)
        except TimeoutError:
            pass
