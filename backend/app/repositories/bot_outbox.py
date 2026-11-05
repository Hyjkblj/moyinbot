"""Persistent notification outbox for AstrBot delivery workers.

Moyin owns notification facts and delivery state.  AstrBot only claims an
event, sends it through its configured adapter, and acknowledges or fails the
claim.  No caller should read the SQLite database directly.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.core.database import get_connection

RETRY_BASE_SECONDS = 30
RETRY_MAX_SECONDS = 6 * 60 * 60


class OutboxConflictError(ValueError):
    """Raised when a claim acknowledgement is no longer owned by the worker."""


def _now() -> datetime:
    return datetime.now(UTC)


def _iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat()


def _payload(value: dict[str, Any]) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    item = dict(row)
    raw = item.pop("payload_json", "{}")
    try:
        item["payload"] = json.loads(raw)
    except (TypeError, ValueError):
        item["payload"] = {}
    return item


def enqueue_event(
    event_type: str,
    business_key: str,
    account_role: str,
    account_id: int,
    payload: dict[str, Any],
    *,
    available_at: datetime | None = None,
    max_attempts: int = 8,
    connection: sqlite3.Connection | None = None,
) -> dict[str, Any]:
    """Insert one idempotent event and return its current representation.

    When a transaction connection is provided, the caller controls commit and
    can write the event atomically with its business state change.
    """
    if not event_type or len(event_type) > 100:
        raise ValueError("event_type 无效")
    if not business_key or len(business_key) > 240:
        raise ValueError("business_key 无效")
    if account_role not in {"student", "teacher"} or account_id <= 0:
        raise ValueError("通知接收账号无效")
    if not isinstance(payload, dict):
        raise ValueError("通知正文必须是对象")  # noqa: TRY004
    if not 1 <= max_attempts <= 100:
        raise ValueError("max_attempts 超出范围")
    now = _now()
    next_attempt_at = _iso(available_at or now)
    values = (
        str(uuid.uuid4()),
        event_type,
        business_key,
        account_role,
        account_id,
        _payload(payload),
        max_attempts,
        next_attempt_at,
        _iso(now),
        _iso(now),
    )

    def _insert(conn: sqlite3.Connection) -> dict[str, Any]:
        conn.execute(
            """
            INSERT INTO bot_outbox
                (id, event_type, business_key, account_role, account_id,
                 payload_json, max_attempts, next_attempt_at, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(event_type, business_key, account_role, account_id) DO NOTHING
            """,
            values,
        )
        row = conn.execute(
            """
            SELECT id, event_type, business_key, account_role, account_id,
                   payload_json, status, attempts, max_attempts, next_attempt_at,
                   lease_owner, lease_until, sent_at, last_error, created_at, updated_at
            FROM bot_outbox
            WHERE event_type = ? AND business_key = ?
              AND account_role = ? AND account_id = ?
            """,
            (event_type, business_key, account_role, account_id),
        ).fetchone()
        if row is None:
            raise RuntimeError("通知事件写入失败")
        return _row_to_dict(row)

    if connection is not None:
        return _insert(connection)
    with get_connection() as conn:
        return _insert(conn)


def _recover_expired_leases(conn: sqlite3.Connection, now_iso: str) -> None:
    conn.execute(
        """
        UPDATE bot_outbox
        SET status = 'pending', lease_owner = NULL, lease_until = NULL, updated_at = ?
        WHERE status = 'leased' AND lease_until IS NOT NULL AND lease_until <= ?
        """,
        (now_iso, now_iso),
    )


def _notification_allowed(
    conn: sqlite3.Connection,
    row: sqlite3.Row,
    *,
    platform: str,
    now: datetime,
) -> bool:
    """Apply an explicitly configured student's quiet hours and daily cap.

    Existing accounts without a preference row retain the legacy business
    notification path; once a student saves preferences, those settings become
    authoritative for the selected channel.
    """
    preference = conn.execute(
        "SELECT * FROM notification_preferences WHERE account_id = ? AND channel = ?",
        (row["account_id"], platform),
    ).fetchone()
    if preference is None:
        return True
    if not bool(preference["enabled"]) or preference["opt_out_at"]:
        return False
    try:
        event_types = json.loads(preference["event_types_json"] or "[]")
    except (TypeError, ValueError):
        event_types = []
    if event_types and row["event_type"] not in event_types:
        return False

    try:
        local_now = now.astimezone(ZoneInfo(str(preference["timezone"] or "UTC")))
    except (ValueError, ZoneInfoNotFoundError):
        local_now = now
    current_minutes = local_now.hour * 60 + local_now.minute

    def parse_minutes(value: object) -> int | None:
        if not value:
            return None
        try:
            hour, minute = str(value).split(":", 1)
            hour_int, minute_int = int(hour), int(minute)
            if not 0 <= hour_int <= 23 or not 0 <= minute_int <= 59:
                return None
            return hour_int * 60 + minute_int
        except (TypeError, ValueError):
            return None

    start = parse_minutes(preference["quiet_start"])
    end = parse_minutes(preference["quiet_end"])
    if start is not None and end is not None:
        in_quiet = current_minutes >= start and current_minutes < end if start < end else (
            current_minutes >= start or current_minutes < end
        )
        if in_quiet:
            return False

    max_per_day = int(preference["max_per_day"])
    if max_per_day <= 0:
        return False
    day_start = local_now.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(UTC).isoformat()
    sent_today = conn.execute(
        """
        SELECT COUNT(*) FROM bot_outbox
        WHERE account_role = 'student' AND account_id = ?
          AND status = 'sent' AND sent_at >= ?
        """,
        (row["account_id"], day_start),
    ).fetchone()[0]
    return int(sent_today) < max_per_day


def claim_events(
    *,
    channel_id: str,
    worker_id: str,
    platform: str | None = None,
    limit: int = 20,
    lease_seconds: int = 120,
) -> list[dict[str, Any]]:
    """Atomically lease pending events for one Bot channel.

    Events without an active identity binding are left pending so binding a
    student later can deliver an unexpired publish/reminder event.
    """
    if not channel_id or not worker_id:
        raise ValueError("通知 Worker 标识不能为空")
    limit = max(1, min(int(limit), 100))
    lease_seconds = max(15, min(int(lease_seconds), 900))
    now = _now()
    now_iso = _iso(now)
    lease_until = _iso(now + timedelta(seconds=lease_seconds))
    with get_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        _recover_expired_leases(conn, now_iso)
        rows = conn.execute(
            """
            SELECT o.id, o.event_type, o.business_key, o.account_role, o.account_id,
                   o.payload_json, o.status, o.attempts, o.max_attempts,
                   o.next_attempt_at, o.lease_owner, o.lease_until, o.sent_at,
                   o.last_error, o.created_at, o.updated_at,
                   b.id AS binding_id, b.platform AS binding_platform,
                   b.corp_id AS channel_id, b.wecom_user_id AS user_id
            FROM bot_outbox AS o
            JOIN wecom_identity_bindings AS b
              ON b.account_role = o.account_role
             AND b.account_id = o.account_id
             AND b.status = 'active'
             AND b.corp_id = ?
             AND (? IS NULL OR b.platform = ?)
            WHERE o.status = 'pending' AND o.next_attempt_at <= ?
              AND (
                    (o.account_role = 'student' AND EXISTS (
                        SELECT 1 FROM student_accounts sa
                        WHERE sa.id = o.account_id
                          AND sa.status = 'active'
                          AND sa.account_kind = 'normal'
                    ))
                 OR (o.account_role = 'teacher' AND EXISTS (
                        SELECT 1 FROM teacher_accounts ta
                        WHERE ta.id = o.account_id
                          AND ta.status = 'active'
                    ))
              )
            ORDER BY o.next_attempt_at, o.created_at, o.id
            LIMIT ?
            """,
            (channel_id, platform, platform, now_iso, limit),
        ).fetchall()
        claimed: list[dict[str, Any]] = []
        for row in rows:
            if row["account_role"] == "student" and not _notification_allowed(
                conn, row, platform=str(row["binding_platform"]), now=now
            ):
                continue
            updated = conn.execute(
                """
                UPDATE bot_outbox
                SET status = 'leased', attempts = attempts + 1,
                    lease_owner = ?, lease_until = ?, updated_at = ?
                WHERE id = ? AND status = 'pending' AND next_attempt_at <= ?
                """,
                (worker_id, lease_until, now_iso, row["id"], now_iso),
            )
            if updated.rowcount != 1:
                continue
            item = _row_to_dict(row)
            item.update(
                {
                    "status": "leased",
                    "attempts": int(row["attempts"]) + 1,
                    "lease_owner": worker_id,
                    "lease_until": lease_until,
                    "bindingId": row["binding_id"],
                    "platform": row["binding_platform"],
                    "channelId": row["channel_id"],
                    "userId": row["user_id"],
                }
            )
            claimed.append(item)
        return claimed


def ack_event(event_id: str, worker_id: str) -> dict[str, Any]:
    now_iso = _iso(_now())
    with get_connection() as conn:
        row = conn.execute(
            "SELECT * FROM bot_outbox WHERE id = ? AND status = 'leased' AND lease_owner = ?",
            (event_id, worker_id),
        ).fetchone()
        if row is None:
            raise OutboxConflictError("通知租约已失效或不属于当前 Worker")
        conn.execute(
            """
            UPDATE bot_outbox
            SET status = 'sent', sent_at = ?, lease_owner = NULL, lease_until = NULL,
                last_error = NULL, updated_at = ?
            WHERE id = ? AND status = 'leased' AND lease_owner = ?
            """,
            (now_iso, now_iso, event_id, worker_id),
        )
        result = conn.execute("SELECT * FROM bot_outbox WHERE id = ?", (event_id,)).fetchone()
        return _row_to_dict(result) if result is not None else {"id": event_id, "status": "sent"}


def fail_event(
    event_id: str,
    worker_id: str,
    error: str,
    *,
    retryable: bool = True,
) -> dict[str, Any]:
    now = _now()
    now_iso = _iso(now)
    with get_connection() as conn:
        row = conn.execute(
            "SELECT * FROM bot_outbox WHERE id = ? AND status = 'leased' AND lease_owner = ?",
            (event_id, worker_id),
        ).fetchone()
        if row is None:
            raise OutboxConflictError("通知租约已失效或不属于当前 Worker")
        attempts = int(row["attempts"])
        should_retry = retryable and attempts < int(row["max_attempts"])
        if should_retry:
            delay = min(RETRY_MAX_SECONDS, RETRY_BASE_SECONDS * (2 ** min(attempts - 1, 12)))
            next_at = _iso(now + timedelta(seconds=delay))
            status = "pending"
        else:
            next_at = str(row["next_attempt_at"])
            status = "dead_letter"
        conn.execute(
            """
            UPDATE bot_outbox
            SET status = ?, next_attempt_at = ?, lease_owner = NULL, lease_until = NULL,
                last_error = ?, updated_at = ?
            WHERE id = ? AND status = 'leased' AND lease_owner = ?
            """,
            (status, next_at, str(error)[:1000], now_iso, event_id, worker_id),
        )
        result = conn.execute("SELECT * FROM bot_outbox WHERE id = ?", (event_id,)).fetchone()
        return _row_to_dict(result) if result is not None else {"id": event_id, "status": status}


def cancel_account_events(
    account_role: str,
    account_id: int,
    *,
    reason: str = "account_revoked",
    connection: sqlite3.Connection | None = None,
) -> int:
    """Cancel events that must not be delivered after unbind/revocation."""
    sql = """
        UPDATE bot_outbox
        SET status = 'cancelled', lease_owner = NULL, lease_until = NULL,
            last_error = ?, updated_at = ?
        WHERE account_role = ? AND account_id = ?
          AND status IN ('pending', 'leased')
    """
    params = (str(reason)[:1000], _iso(_now()), account_role, account_id)
    if connection is not None:
        return int(connection.execute(sql, params).rowcount)
    with get_connection() as conn:
        return int(conn.execute(sql, params).rowcount)


def list_events(*, account_role: str, account_id: int, limit: int = 50) -> list[dict[str, Any]]:
    limit = max(1, min(int(limit), 200))
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT * FROM bot_outbox WHERE account_role = ? AND account_id = ? ORDER BY created_at DESC LIMIT ?",
            (account_role, account_id, limit),
        ).fetchall()
        return [_row_to_dict(row) for row in rows]
