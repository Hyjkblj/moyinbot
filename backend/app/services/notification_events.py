"""Create durable Moyin notification events at business state boundaries.

This module only records facts in ``bot_outbox``.  It never sends messages and
does not read AstrBot state.  Delivery is handled by the AstrBot worker.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime
from typing import Any

from app.core.database import get_connection
from app.repositories.bot_outbox import enqueue_event
from app.repositories.flow_runtime_state import effective_deadline
from app.repositories.student_companion import apply_personality_event
from app.repositories.student_progress import refresh_student_progress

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
    account_id: int,
    *,
    event_type: str,
    source_ref: str,
    reason: dict[str, Any],
    connection: Any | None = None,
) -> None:
    """Project committed business facts into the student expression state.

    Notification creation remains the transaction of record.  A failed state
    projection is logged and can be replayed from the idempotent event key.
    """
    try:
        apply_personality_event(
            account_id,
            event_type=event_type,
            source_ref=source_ref,
            reason=reason,
            connection=connection,
        )
    except Exception:
        logger.exception("Student affect projection failed for %s/%s", account_id, source_ref)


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
        """
        SELECT DISTINCT a.id AS account_id
        FROM flow_roster_entries r
        JOIN student_accounts a
          ON a.student_no = r.student_no AND a.name = r.name
         AND a.account_kind = 'normal' AND a.status = 'active'
        WHERE r.flow_id = ? AND r.status = 'active'
        """,
        (flow_id,),
    ).fetchall()
    created = 0
    for row in rows:
        account_id = int(row["account_id"])
        event = enqueue_event(
            "published",
            f"published:{flow_version_id}:{account_id}",
            "student",
            account_id,
            {
                "flowId": flow_id,
                "flowVersionId": flow_version_id,
                "flowName": flow_name,
                "openCommand": f"/moyin open {flow_id}",
            },
            connection=connection,
        )
        if event.get("created_at") == event.get("updated_at"):
            created += 1
        _apply_affect_best_effort(
            account_id,
            event_type="published",
            source_ref=f"published:{flow_version_id}:{account_id}",
            reason={"flowId": flow_id, "flowVersionId": flow_version_id},
            connection=connection,
        )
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
               a.status AS account_status, a.account_kind
        FROM node_submissions s
        JOIN node_instances n ON n.id = s.node_instance_id
        JOIN flow_instances i ON i.id = n.flow_instance_id
        JOIN flow_versions v ON v.id = i.flow_version_id
        JOIN flows f ON f.id = v.flow_id
        JOIN student_accounts a ON a.id = i.student_account_id
        WHERE s.id = ? AND s.attempt_no = n.attempt_no
        """,
        (submission_id,),
    ).fetchone()
    if row is None or row["account_kind"] != "normal":
        return False
    event_type = "review_approved" if status == "approved" else "review_rejected"
    enqueue_event(
        event_type,
        f"{event_type}:{submission_id}:{int(row['attempt_no'])}",
        "student",
        int(row["student_account_id"]),
        {
            "flowId": row["flow_id"],
            "flowVersionId": row["flow_version_id"],
            "flowInstanceId": row["flow_instance_id"],
            "flowName": row["flow_name"],
            "nodeInstanceId": row["node_instance_id"],
            "nodeKey": row["node_key"],
            "submissionId": row["submission_id"],
            "attemptNo": int(row["attempt_no"]),
            "status": status,
            "openCommand": f"/moyin open {row['flow_id']}",
        },
        connection=connection,
    )
    _apply_affect_best_effort(
        int(row["student_account_id"]),
        event_type="approved" if status == "approved" else "review_rejected",
        source_ref=f"{event_type}:{submission_id}:{int(row['attempt_no'])}",
        reason={"submissionId": submission_id, "status": status},
        connection=connection,
    )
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
    projections: list[tuple[int, str, str, dict[str, Any]]] = []
    progress_accounts: set[int] = set()
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        rows = connection.execute(
            """
            SELECT n.id AS node_instance_id, n.node_key, n.status AS node_status,
                   i.id AS flow_instance_id, i.student_account_id,
                   i.flow_version_id, v.flow_id, f.name AS flow_name,
                   a.account_kind, a.status AS account_status
            FROM node_instances n
            JOIN flow_instances i ON i.id = n.flow_instance_id
            JOIN flow_versions v ON v.id = i.flow_version_id AND v.status = 'published'
            JOIN flows f ON f.id = v.flow_id AND f.status = 'published'
            JOIN student_accounts a
              ON a.id = i.student_account_id
             AND a.account_kind = 'normal' AND a.status = 'active'
            WHERE n.status IN ('available', 'draft', 'in_progress', 'rejected',
                               'audit_error', 'scheduled')
            """
        ).fetchall()
        for row in rows:
            progress_accounts.add(int(row["student_account_id"]))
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
            event = enqueue_event(
                event_type,
                f"deadline:{row['node_instance_id']}:{window}",
                "student",
                int(row["student_account_id"]),
                {
                    "flowId": row["flow_id"],
                    "flowVersionId": row["flow_version_id"],
                    "flowInstanceId": row["flow_instance_id"],
                    "flowName": row["flow_name"],
                    "nodeInstanceId": row["node_instance_id"],
                    "nodeKey": row["node_key"],
                    "deadlineAt": deadline,
                    "window": window,
                    "openCommand": f"/moyin open {row['flow_id']}",
                    "observedAt": now_iso,
                },
                connection=connection,
            )
            if event.get("created_at") == event.get("updated_at"):
                created += 1
            projections.append(
                (
                    int(row["student_account_id"]),
                    "overdue" if window == "overdue" else "due_soon",
                    f"deadline:{row['node_instance_id']}:{window}",
                    {
                        "nodeInstanceId": row["node_instance_id"],
                        "deadlineAt": deadline,
                        "window": window,
                        "overdueHours": max(0.0, -remaining / 3600.0),
                    },
                )
            )
    for account_id, affect_event, source_ref, reason in projections:
        _apply_affect_best_effort(
            account_id,
            event_type=affect_event,
            source_ref=source_ref,
            reason=reason,
        )
    for account_id in progress_accounts:
        try:
            refresh_student_progress(account_id, current)
        except Exception:
            logger.exception("Student progress refresh failed for account %s", account_id)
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
