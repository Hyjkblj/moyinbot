"""Student-scoped memory, affect, personality and notification state.

This repository is the narrow persistence boundary for chat integrations.  It
keeps the account id resolved by the signed binding on every query and leaves
semantic retrieval to a derived third-party index (for example Persistent
Memory's LanceDB/BM25 implementation).
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from typing import Any

from app.core.database import get_connection

ALLOWED_MEMORY_TYPES = {"preference", "fact", "learning_event", "goal", "support_signal"}
ALLOWED_SOURCE_TYPES = {
    "explicit_command",
    "confirmed_chat",
    "business_event",
    "manual",
    "legacy_json",
    "chat_extraction",
}
EVENT_DELTAS: dict[str, tuple[str, float, int]] = {
    "published": ("focused", 0.25, 24),
    "due_soon": ("focused", 0.40, 24),
    "overdue": ("concerned", 0.55, 48),
    "review_rejected": ("concerned", 0.50, 36),
    "submitted": ("supportive", 0.20, 12),
    "approved": ("supportive", 0.10, 8),
    "student_feedback": ("supportive", 0.15, 12),
    "manual_reset": ("steady", 0.0, 0),
}


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _decode(value: str | None, default: Any) -> Any:
    try:
        return json.loads(value or "")
    except (TypeError, ValueError):
        return default


def _memory_row(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "accountId": int(row["account_id"]),
        "memoryType": str(row["memory_type"]),
        "content": _decode(row["content_json"], {}),
        "sourceType": str(row["source_type"]),
        "sourceRef": row["source_ref"],
        "confidence": float(row["confidence"]),
        "status": str(row["status"]),
        "validFrom": row["valid_from"],
        "validUntil": row["valid_until"],
        "consentScope": row["consent_scope"],
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
        "version": int(row["version"]),
    }


def list_memories(
    account_id: int, *, include_proposed: bool = False, limit: int = 50,
    connection: sqlite3.Connection | None = None,
) -> list[dict[str, Any]]:
    statuses = ("active", "proposed") if include_proposed else ("active",)
    bounded = max(1, min(int(limit), 100))
    placeholders = ",".join("?" for _ in statuses)
    now = _now()
    with (get_connection() if connection is None else nullcontext(connection)) as connection:  # noqa: PLR1704
        rows = connection.execute(
            f"""
            SELECT * FROM student_memory
            WHERE account_id = ? AND status IN ({placeholders})
              AND (valid_until IS NULL OR valid_until > ?)
            ORDER BY updated_at DESC, created_at DESC
            LIMIT ?
            """,
            (account_id, *statuses, now, bounded),
        ).fetchall()
    return [_memory_row(row) for row in rows]


def create_memory(
    account_id: int,
    *,
    content: Any,
    memory_type: str = "preference",
    source_type: str = "explicit_command",
    source_ref: str | None = None,
    confidence: float = 1.0,
    status: str = "proposed",
    consent_scope: str = "assistant_context",
    valid_until: str | None = None,
    connection: sqlite3.Connection | None = None,
) -> dict[str, Any]:
    if memory_type not in ALLOWED_MEMORY_TYPES:
        raise ValueError("记忆类型无效")
    if source_type not in ALLOWED_SOURCE_TYPES:
        raise ValueError("记忆来源无效")
    if status not in {"proposed", "active"}:
        raise ValueError("记忆状态无效")
    if not isinstance(content, (dict, list, str, int, float, bool)):
        raise TypeError("记忆内容格式无效")
    bounded_confidence = max(0.0, min(1.0, float(confidence)))
    now = _now()
    memory_id = str(uuid.uuid4())
    with (get_connection() if connection is None else nullcontext(connection)) as connection:  # noqa: PLR1704
        try:
            connection.execute(
                """
                INSERT INTO student_memory
                    (id, account_id, memory_type, content_json, source_type, source_ref,
                     confidence, status, valid_from, valid_until, consent_scope,
                     created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    memory_id,
                    account_id,
                    memory_type,
                    _json(content),
                    source_type,
                    source_ref,
                    bounded_confidence,
                    status,
                    now,
                    valid_until,
                    consent_scope[:120],
                    now,
                    now,
                ),
            )
        except sqlite3.IntegrityError as exc:
            if "idx_student_memory_dedupe" in str(exc) or "UNIQUE constraint" in str(exc):
                row = connection.execute(
                    """
                    SELECT * FROM student_memory
                    WHERE account_id = ? AND memory_type = ? AND content_json = ?
                      AND status <> 'deleted'
                    ORDER BY updated_at DESC LIMIT 1
                    """,
                    (account_id, memory_type, _json(content)),
                ).fetchone()
                if row is not None:
                    return _memory_row(row)
            raise
        row = connection.execute("SELECT * FROM student_memory WHERE id = ?", (memory_id,)).fetchone()
    assert row is not None
    return _memory_row(row)


def set_memory_status(
    account_id: int, memory_id: str, status: str,
    connection: sqlite3.Connection | None = None,
) -> dict[str, Any] | None:
    if status not in {"proposed", "active", "superseded", "deleted"}:
        raise ValueError("记忆状态无效")
    now = _now()
    with (get_connection() if connection is None else nullcontext(connection)) as connection:  # noqa: PLR1704
        cursor = connection.execute(
            """
            UPDATE student_memory
            SET status = ?, updated_at = ?, deleted_at = CASE WHEN ? = 'deleted' THEN ? ELSE deleted_at END,
                version = version + 1
            WHERE id = ? AND account_id = ? AND status <> 'deleted'
            """,
            (status, now, status, now, memory_id, account_id),
        )
        if cursor.rowcount == 0:
            return None
        if status == "deleted":
            # Discard recent source text as well: an in-flight or later
            # reflection must not reconstruct a deleted fact from old chat.
            connection.execute("DELETE FROM student_companion_turns WHERE account_id = ?", (account_id,))
            connection.execute(
                "UPDATE student_interaction_profiles SET version = version + 1, updated_at = ? WHERE account_id = ?",
                (now, account_id),
            )
        row = connection.execute("SELECT * FROM student_memory WHERE id = ?", (memory_id,)).fetchone()
    return _memory_row(row) if row is not None else None


def update_memory(
    account_id: int,
    memory_id: str,
    *,
    content: Any,
    confidence: float | None = None,
    connection: sqlite3.Connection | None = None,
) -> dict[str, Any] | None:
    if not isinstance(content, (dict, list, str, int, float, bool)):
        raise TypeError("记忆内容格式无效")
    now = _now()
    fields = ["content_json = ?", "updated_at = ?", "version = version + 1"]
    params: list[Any] = [_json(content), now]
    if confidence is not None:
        fields.append("confidence = ?")
        params.append(max(0.0, min(1.0, float(confidence))))
    params.extend([memory_id, account_id])
    with (get_connection() if connection is None else nullcontext(connection)) as connection:  # noqa: PLR1704
        try:
            cursor = connection.execute(
                f"UPDATE student_memory SET {', '.join(fields)} "
                "WHERE id = ? AND account_id = ? AND status <> 'deleted'",
                params,
            )
        except sqlite3.IntegrityError as exc:
            raise ValueError("已存在相同的学生记忆") from exc
        if cursor.rowcount == 0:
            return None
        row = connection.execute("SELECT * FROM student_memory WHERE id = ?", (memory_id,)).fetchone()
    return _memory_row(row) if row is not None else None


def get_affect_state(
    account_id: int, connection: sqlite3.Connection | None = None,
) -> dict[str, Any]:
    now = _now()
    with (get_connection() if connection is None else nullcontext(connection)) as connection:  # noqa: PLR1704
        row = connection.execute(
            "SELECT * FROM student_affect_state WHERE account_id = ?", (account_id,)
        ).fetchone()
        if row is None:
            connection.execute(
                """
                INSERT INTO student_affect_state
                    (account_id, mode, intensity, last_transition_at, updated_at)
                VALUES (?, 'steady', 0, ?, ?)
                """,
                (account_id, now, now),
            )
            row = connection.execute(
                "SELECT * FROM student_affect_state WHERE account_id = ?", (account_id,)
            ).fetchone()
        if row is not None and not bool(row["manual_override"]) and row["expires_at"]:
            try:
                expired = datetime.fromisoformat(str(row["expires_at"])) <= datetime.now(UTC)
            except ValueError:
                expired = True
            if expired:
                connection.execute(
                    """
                    UPDATE student_affect_state
                    SET mode = 'steady', intensity = 0, expires_at = NULL,
                        cooldown_until = NULL, version = version + 1, updated_at = ?
                    WHERE account_id = ?
                    """,
                    (now, account_id),
                )
                row = connection.execute(
                    "SELECT * FROM student_affect_state WHERE account_id = ?", (account_id,)
                ).fetchone()
    assert row is not None
    return _affect_row(row)


def _affect_row(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "accountId": int(row["account_id"]),
        "mode": str(row["mode"]),
        "intensity": float(row["intensity"]),
        "reasonEventId": row["reason_event_id"],
        "lastTransitionAt": row["last_transition_at"],
        "expiresAt": row["expires_at"],
        "cooldownUntil": row["cooldown_until"],
        "manualOverride": bool(row["manual_override"]),
        "version": int(row["version"]),
        "updatedAt": row["updated_at"],
    }


def apply_personality_event(
    account_id: int,
    *,
    event_type: str,
    source_ref: str | None,
    reason: dict[str, Any] | None = None,
    actor_type: str = "moyin_rule",
    connection: sqlite3.Connection | None = None,
) -> dict[str, Any]:
    if event_type not in EVENT_DELTAS:
        raise ValueError("性格事件类型无效")
    if actor_type not in {"moyin_rule", "student", "teacher", "operator"}:
        raise ValueError("性格事件操作者无效")
    now_dt = datetime.now(UTC)
    now = now_dt.isoformat()
    owned_connection = connection is None
    active_connection = connection or get_connection()
    context = active_connection if owned_connection else nullcontext(active_connection)
    with context as connection:  # noqa: PLR1704
        if owned_connection:
            connection.execute("BEGIN IMMEDIATE")
        existing = connection.execute(
            "SELECT id FROM personality_events WHERE account_id = ? AND event_type = ? AND source_ref IS ?",
            (account_id, event_type, source_ref),
        ).fetchone()
        current = connection.execute(
            "SELECT * FROM student_affect_state WHERE account_id = ?", (account_id,)
        ).fetchone()
        if current is None:
            connection.execute(
                """
                INSERT INTO student_affect_state
                    (account_id, mode, intensity, last_transition_at, updated_at)
                VALUES (?, 'steady', 0, ?, ?)
                """,
                (account_id, now, now),
            )
            current = connection.execute(
                "SELECT * FROM student_affect_state WHERE account_id = ?", (account_id,)
            ).fetchone()
        assert current is not None
        if existing is not None:
            return {"eventId": str(existing["id"]), "state": _affect_row(current), "duplicate": True}

        from_mode = str(current["mode"])
        before = float(current["intensity"])
        target_mode, target_intensity, ttl_hours = EVENT_DELTAS[event_type]
        if event_type == "overdue" and float((reason or {}).get("overdueHours", 0) or 0) >= 24:
            target_mode, target_intensity, ttl_hours = "firm", 0.65, 72
        if bool(current["manual_override"]):
            target_mode = from_mode
            target_intensity = before
        elif event_type in {"submitted", "approved", "student_feedback"}:
            target_intensity = min(before, target_intensity)
        else:
            target_intensity = min(1.0, max(before, target_intensity))
        event_id = str(uuid.uuid4())
        expires_at = (
            (now_dt + timedelta(hours=ttl_hours)).isoformat() if ttl_hours else None
        )
        connection.execute(
            """
            INSERT INTO personality_events
                (id, account_id, event_type, source_ref, from_mode, to_mode,
                 intensity_before, intensity_after, reason_json, actor_type, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                event_id,
                account_id,
                event_type,
                source_ref,
                from_mode,
                target_mode,
                before,
                target_intensity,
                _json(reason or {}),
                actor_type,
                now,
            ),
        )
        connection.execute(
            """
            UPDATE student_affect_state
            SET mode = ?, intensity = ?, reason_event_id = ?, last_transition_at = ?,
                expires_at = ?, cooldown_until = ?, version = version + 1, updated_at = ?
            WHERE account_id = ?
            """,
            (
                target_mode,
                target_intensity,
                event_id,
                now,
                expires_at,
                expires_at,
                now,
                account_id,
            ),
        )
        state = connection.execute(
            "SELECT * FROM student_affect_state WHERE account_id = ?", (account_id,)
        ).fetchone()
    assert state is not None
    return {"eventId": event_id, "state": _affect_row(state), "duplicate": False}


def get_notification_preferences(account_id: int) -> list[dict[str, Any]]:
    with get_connection() as connection:
        rows = connection.execute(
            "SELECT * FROM notification_preferences WHERE account_id = ? ORDER BY channel",
            (account_id,),
        ).fetchall()
    return [_preference_row(row) for row in rows]


def _preference_row(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "accountId": int(row["account_id"]),
        "channel": str(row["channel"]),
        "enabled": bool(row["enabled"]),
        "eventTypes": _decode(row["event_types_json"], []),
        "quietStart": row["quiet_start"],
        "quietEnd": row["quiet_end"],
        "timezone": row["timezone"],
        "maxPerDay": int(row["max_per_day"]),
        "escalationPolicy": _decode(row["escalation_policy_json"], {}),
        "optOutAt": row["opt_out_at"],
        "updatedAt": row["updated_at"],
    }


def upsert_notification_preferences(
    account_id: int,
    *,
    channel: str,
    enabled: bool,
    event_types: list[str],
    quiet_start: str | None,
    quiet_end: str | None,
    timezone: str,
    max_per_day: int,
    escalation_policy: dict[str, Any] | None = None,
) -> dict[str, Any]:
    channel = channel.strip()
    if not channel or len(channel) > 80:
        raise ValueError("通知渠道无效")
    bounded = max(0, min(int(max_per_day), 100))
    now = _now()
    opt_out_at = now if not enabled else None
    with get_connection() as connection:
        connection.execute(
            """
            INSERT INTO notification_preferences
                (account_id, channel, enabled, event_types_json, quiet_start, quiet_end,
                 timezone, max_per_day, escalation_policy_json, opt_out_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(account_id, channel) DO UPDATE SET
                enabled = excluded.enabled,
                event_types_json = excluded.event_types_json,
                quiet_start = excluded.quiet_start,
                quiet_end = excluded.quiet_end,
                timezone = excluded.timezone,
                max_per_day = excluded.max_per_day,
                escalation_policy_json = excluded.escalation_policy_json,
                opt_out_at = excluded.opt_out_at,
                updated_at = excluded.updated_at
            """,
            (
                account_id,
                channel,
                int(enabled),
                _json(sorted({str(item)[:80] for item in event_types})),
                quiet_start,
                quiet_end,
                timezone[:80],
                bounded,
                _json(escalation_policy or {}),
                opt_out_at,
                now,
            ),
        )
        row = connection.execute(
            "SELECT * FROM notification_preferences WHERE account_id = ? AND channel = ?",
            (account_id, channel),
        ).fetchone()
    assert row is not None
    return _preference_row(row)


def set_notification_enabled(
    account_id: int,
    *,
    channel: str,
    enabled: bool,
    binding_id: str,
    bound_at: str,
    request_id: str | None = None,
) -> dict[str, Any]:
    """Atomically toggle one channel while preserving all other preferences."""
    channel = channel.strip()
    if not channel or len(channel) > 80:
        raise ValueError("通知渠道无效")
    now = _now()
    # Import locally to avoid coupling the general memory repository lifecycle
    # to bot authentication. The idempotency row shares this write transaction.
    from app.services.bot_integration import _hash, _idempotent_response, _save_idempotent_response
    scope = _json(["notification_enabled", binding_id, bound_at, channel])
    request_hash = _hash(_json({"enabled": enabled}))
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        binding = connection.execute(
            """SELECT account_role, account_id, status, bound_at
               FROM wecom_identity_bindings WHERE id = ?""", (binding_id,)
        ).fetchone()
        if (binding is None or binding["status"] != "active"
                or binding["account_role"] != "student"
                or int(binding["account_id"]) != account_id
                or str(binding["bound_at"]) != bound_at):
            raise ValueError("学生绑定已变更，请重新读取个人上下文")
        replay = _idempotent_response(connection, scope=scope, request_id=request_id, request_hash=request_hash)
        if replay is not None:
            return replay
        row = connection.execute(
            "SELECT * FROM notification_preferences WHERE account_id = ? AND channel = ?",
            (account_id, channel),
        ).fetchone()
        if row is None:
            connection.execute(
                """INSERT INTO notification_preferences
                   (account_id, channel, enabled, event_types_json, quiet_start, quiet_end,
                    timezone, max_per_day, escalation_policy_json, opt_out_at, updated_at)
                   VALUES (?, ?, ?, '[]', '22:00', '07:00', 'Asia/Shanghai', 3, '{}', ?, ?)""",
                (account_id, channel, int(enabled), now if not enabled else None, now),
            )
        else:
            connection.execute(
                """UPDATE notification_preferences
                   SET enabled = ?, opt_out_at = ?, updated_at = ?
                   WHERE account_id = ? AND channel = ?""",
                (int(enabled), now if not enabled else None, now, account_id, channel),
            )
        result = connection.execute(
            "SELECT * FROM notification_preferences WHERE account_id = ? AND channel = ?",
            (account_id, channel),
        ).fetchone()
        assert result is not None
        response = _preference_row(result)
        _save_idempotent_response(connection, scope=scope, request_id=request_id,
                                  request_hash=request_hash, response=response)
    return response


def clear_student_companion_state(account_id: int, connection: sqlite3.Connection | None = None) -> None:
    """Delete personal state during explicit account deletion.

    Binding revocation only cancels delivery; account deletion calls this
    helper so a future re-created account cannot inherit old memories.
    """
    owned = connection is None
    connection = connection or get_connection()
    try:
        connection.execute("DELETE FROM student_memory WHERE account_id = ?", (account_id,))
        connection.execute("DELETE FROM student_affect_state WHERE account_id = ?", (account_id,))
        connection.execute("DELETE FROM personality_events WHERE account_id = ?", (account_id,))
        connection.execute("DELETE FROM notification_preferences WHERE account_id = ?", (account_id,))
        connection.execute("DELETE FROM student_companion_turns WHERE account_id = ?", (account_id,))
        connection.execute("DELETE FROM student_reflections WHERE account_id = ?", (account_id,))
        connection.execute("DELETE FROM student_interaction_profiles WHERE account_id = ?", (account_id,))
        if owned:
            connection.commit()
    finally:
        if owned:
            connection.close()

