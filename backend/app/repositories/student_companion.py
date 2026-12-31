"""Student-scoped companion state in the single-writer JSON store."""
from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.core.extension_state import StateConflict, command, current_state, subject_key

ALLOWED_MEMORY_TYPES = {"preference", "fact", "learning_event", "goal", "support_signal"}
ALLOWED_SOURCE_TYPES = {"explicit_command", "confirmed_chat", "business_event", "manual", "legacy_json", "chat_extraction"}
EVENT_DELTAS = {
    "published": ("focused", .25, 24), "due_soon": ("focused", .40, 24),
    "overdue": ("concerned", .55, 48), "review_rejected": ("concerned", .50, 36),
    "submitted": ("supportive", .20, 12), "approved": ("supportive", .10, 8),
    "student_feedback": ("supportive", .15, 12), "manual_reset": ("steady", 0., 0),
}
MAX_MEMORY_BYTES = 32768
MAX_MEMORY_ITEMS = 1000
MAX_MEMORY_TOTAL_BYTES = 2_000_000


def personal_subject(account_id, user_id=None, user_generation=None, *, connection=None):
    if user_id is None and user_generation is None:
        return subject_key("student", account_id, connection=connection)
    from app.repositories.users import resolve_user_subject

    if not user_id or not user_generation:
        raise StateConflict("用户主体不完整")
    mapping = resolve_user_subject(user_id, user_generation)
    if int(mapping["subjectKey"].split(":", 2)[1]) != int(account_id):
        raise StateConflict("账号映射已变化")
    return mapping["subjectKey"]


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True, allow_nan=False)


def _memory_prefix(subject: str) -> str:
    return f"subjects/{subject}/memories/"


def _affect_dedupe_key(subject: str, event_type: str, source_ref: str | None) -> str:
    return "affectDedupe/" + hashlib.sha256(_json([subject, event_type, source_ref]).encode()).hexdigest()


def _memories(subject: str) -> list[tuple[str, dict[str, Any]]]:
    return [(key.rsplit("/", 1)[-1], value) for key, value in current_state().scan(_memory_prefix(subject))]


def _memory_row(memory_id: str, value: dict[str, Any], account_id: int) -> dict[str, Any]:
    return {"id": memory_id, "accountId": account_id, **value}


def _content(value: Any) -> Any:
    if not isinstance(value, (dict, list, str, int, float, bool)):
        raise TypeError("记忆内容格式无效")
    encoded = _json(value)
    if len(encoded.encode("utf-8")) > MAX_MEMORY_BYTES:
        raise ValueError("单条记忆内容过长")
    return json.loads(encoded)


def _confidence(value: Any) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("记忆置信度无效")
    return max(0., min(1., number))


def _expires(value: str | None) -> str | None:
    if value is None:
        return None
    try:
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is None:
            raise ValueError
        return parsed.astimezone(UTC).isoformat()
    except (TypeError, ValueError) as exc:
        raise ValueError("记忆有效期必须包含时区") from exc


def _check_capacity(subject: str, memory_id: str, value: dict[str, Any]) -> None:
    # Deleted and superseded memories remain as tombstones/history, but neither
    # is part of the active memory budget. This also lets a merge retire its
    # inputs and create the replacement in one JSON transaction.
    items = {
        key: row for key, row in _memories(subject)
        if row.get("status") not in {"deleted", "superseded"}
    }
    items[memory_id] = value
    if len(items) > MAX_MEMORY_ITEMS or sum(len(_json(row).encode("utf-8")) for row in items.values()) > MAX_MEMORY_TOTAL_BYTES:
        raise ValueError("个人记忆已达到容量上限，请整理后重试")


@command
def list_memories(account_id: int, *, include_proposed: bool = False, limit: int = 50,
                  connection: sqlite3.Connection | None = None, user_id=None, user_generation=None) -> list[dict[str, Any]]:
    subject = personal_subject(account_id, user_id, user_generation, connection=connection)
    statuses = {"active", "proposed"} if include_proposed else {"active"}
    now = _now()
    rows = [(key, value) for key, value in _memories(subject)
            if value["status"] in statuses and (not value.get("validUntil") or value["validUntil"] > now)]
    rows.sort(key=lambda item: (item[1]["updatedAt"], item[1]["createdAt"], item[0]), reverse=True)
    return [_memory_row(key, value, account_id) for key, value in rows[:max(1, min(int(limit), 100))]]


@command
def create_memory(account_id: int, *, content: Any, memory_type: str = "preference",
                  source_type: str = "explicit_command", source_ref: str | None = None,
                  confidence: float = 1., status: str = "proposed", consent_scope: str = "assistant_context",
                  valid_until: str | None = None, connection: sqlite3.Connection | None = None, user_id=None, user_generation=None) -> dict[str, Any]:
    subject = personal_subject(account_id, user_id, user_generation, connection=connection)
    if memory_type not in ALLOWED_MEMORY_TYPES or source_type not in ALLOWED_SOURCE_TYPES:
        raise ValueError("记忆类型或来源无效")
    if status not in {"active", "proposed"}:
        raise ValueError("记忆状态无效")
    content = _content(content)
    for memory_id, value in _memories(subject):
        if value["status"] in {"active", "proposed"} and value["memoryType"] == memory_type and _json(value["content"]) == _json(content):
            return _memory_row(memory_id, value, account_id)
    now = _now()
    value = {"memoryType": memory_type, "content": content, "sourceType": source_type,
             "sourceRef": source_ref, "confidence": _confidence(confidence), "status": status,
             "validFrom": now, "validUntil": _expires(valid_until), "consentScope": consent_scope[:120],
             "createdAt": now, "updatedAt": now, "version": 1}
    memory_id = str(uuid.uuid4())
    _check_capacity(subject, memory_id, value)
    current_state().put(_memory_prefix(subject) + memory_id, value)
    return _memory_row(memory_id, value, account_id)


def _discard_turns(subject: str, binding_id: str | None = None) -> None:
    tx = current_state()
    for key, row in tx.scan("turns/"):
        if row.get("subjectKey") == subject and (binding_id is None or row.get("bindingId") == binding_id):
            tx.delete(key)


def _retire_memory_parts(subject: str, parent_ref: str, status: str, at: str) -> None:
    """Retire only parts still linked to this record, leaving independent evidence alone."""
    for ref, part in _memories(subject):
        if part.get("derivedFromMemoryRef") != parent_ref or part["status"] == "deleted":
            continue
        if status == "superseded" and part["status"] == "superseded":
            continue
        retired = {**part, "status": status, "updatedAt": at, "version": int(part["version"]) + 1}
        if status == "deleted":
            retired.update(content="[erased]", deletedAt=at)
        current_state().put(_memory_prefix(subject) + ref, retired)


@command
def set_memory_status(account_id: int, memory_id: str, status: str,
                      connection: sqlite3.Connection | None = None, *, user_id=None, user_generation=None) -> dict[str, Any] | None:
    if status not in {"proposed", "active", "superseded", "deleted"}:
        raise ValueError("记忆状态无效")
    subject = personal_subject(account_id, user_id, user_generation, connection=connection)
    tx = current_state()
    key = _memory_prefix(subject) + memory_id
    old = tx.get(key)
    if old is None or old["status"] == "deleted":
        return None
    if status == "active" and old.get("sourceSessionRefs"):
        from app.repositories.stubuddy import can_confirm_memory
        if not can_confirm_memory(subject, old):
            return None
    now = _now()
    value = {**old, "status": status, "updatedAt": now, "version": int(old["version"]) + 1}
    if status in {"deleted", "superseded"}:
        _retire_memory_parts(subject, memory_id, status, now)
    if status == "active" and old.get("consentScope") == "memory_extraction":
        allowed_uses = old.get("allowedUses", ["memory_extraction"])
        if isinstance(allowed_uses, list) and "student_assistant" not in allowed_uses:
            value["allowedUses"] = [*allowed_uses, "student_assistant"]
    if status == "deleted":
        value["content"] = "[erased]"
        value["deletedAt"] = now
        _discard_turns(subject)
        profile_key = f"subjects/{subject}/profile"
        profile = tx.get(profile_key)
        if profile is not None:
            tx.put(profile_key, {**profile, "version": int(profile["version"]) + 1, "updatedAt": now})
    tx.put(key, value)
    return _memory_row(memory_id, value, account_id)


@command
def update_memory(account_id: int, memory_id: str, *, content: Any, confidence: float | None = None,
                  connection: sqlite3.Connection | None = None, user_id=None, user_generation=None) -> dict[str, Any] | None:
    subject = personal_subject(account_id, user_id, user_generation, connection=connection)
    content = _content(content)
    tx = current_state()
    key = _memory_prefix(subject) + memory_id
    old = tx.get(key)
    if old is None or old["status"] == "deleted":
        return None
    for other_id, other in _memories(subject):
        if (other_id != memory_id and other["status"] in {"active", "proposed"} and other["memoryType"] == old["memoryType"]
                and _json(other["content"]) == _json(content)):
            raise ValueError("已存在相同的学生记忆")
    value = {**old, "content": content, "updatedAt": _now(), "version": int(old["version"]) + 1}
    if content != old["content"]:
        _retire_memory_parts(subject, memory_id, "superseded", value["updatedAt"])
        value.pop("derivedFromMemoryRef", None)
    if old.get("sourceType") == "business_event" and old.get("evidenceRefs") and content != old["content"]:
        # A personal edit starts a new basis for the value. Its original OA
        # evidence still exists in the Session, and MemoryAgent can extract it again.
        value.update(sourceType="manual", sourceRef=None)
        for field in ("evidenceRefs", "evidenceDigests", "sourceSessionRefs", "sourceVersions",
                      "sourceWatermarks", "comparisonKey", "aliases", "conflicts"):
            value.pop(field, None)
    if confidence is not None:
        value["confidence"] = _confidence(confidence)
    _check_capacity(subject, memory_id, value)
    tx.put(key, value)
    return _memory_row(memory_id, value, account_id)


def _affect(subject: str) -> dict[str, Any]:
    tx = current_state()
    key = f"subjects/{subject}/affect"
    value = tx.get(key)
    now = _now()
    if value is None:
        value = {"mode": "steady", "intensity": 0., "reasonEventId": None, "lastTransitionAt": now,
                 "expiresAt": None, "cooldownUntil": None, "manualOverride": False, "version": 1, "updatedAt": now}
        tx.put(key, value)
    if not value["manualOverride"] and value.get("expiresAt"):
        try:
            expired = datetime.fromisoformat(value["expiresAt"]) <= datetime.now(UTC)
        except (TypeError, ValueError):
            expired = True
        if expired:
            value = {**value, "mode": "steady", "intensity": 0., "expiresAt": None, "cooldownUntil": None,
                     "version": int(value["version"]) + 1, "updatedAt": now}
            tx.put(key, value)
    return value


@command
def get_affect_state(account_id: int, connection: sqlite3.Connection | None = None, *, user_id=None, user_generation=None) -> dict[str, Any]:
    subject = personal_subject(account_id, user_id, user_generation, connection=connection)
    return {"accountId": account_id, **_affect(subject)}


@command
def apply_personality_event(account_id: int, *, event_type: str, source_ref: str | None,
                            reason: dict[str, Any] | None = None, actor_type: str = "moyin_rule",
                            connection: sqlite3.Connection | None = None, user_id=None, user_generation=None) -> dict[str, Any]:
    if event_type not in EVENT_DELTAS:
        raise ValueError("性格事件类型无效")
    if actor_type not in {"moyin_rule", "student", "teacher", "operator"}:
        raise ValueError("性格事件操作者无效")
    subject = personal_subject(account_id, user_id, user_generation, connection=connection)
    tx = current_state()
    current = _affect(subject)
    prior = tx.get(_affect_dedupe_key(subject, event_type, source_ref))
    if prior is not None:
        return {"eventId": prior["eventId"], "state": {"accountId": account_id, **current}, "duplicate": True}
    for key, row in tx.scan("affectEvents/"):
        if row.get("subjectKey") == subject and row["type"] == event_type and row.get("sourceRef") == source_ref:
            return {"eventId": key.rsplit("/", 1)[-1], "state": {"accountId": account_id, **current}, "duplicate": True}
    now_dt = datetime.now(UTC)
    now = now_dt.isoformat()
    target_mode, intensity, ttl = EVENT_DELTAS[event_type]
    if event_type == "overdue" and float((reason or {}).get("overdueHours", 0) or 0) >= 24:
        target_mode, intensity, ttl = "firm", .65, 72
    if current["manualOverride"]:
        target_mode, intensity = current["mode"], current["intensity"]
    elif event_type in {"submitted", "approved", "student_feedback"}:
        intensity = min(current["intensity"], intensity)
    else:
        intensity = min(1., max(current["intensity"], intensity))
    event_id = str(uuid.uuid4())
    tx.put("affectEvents/" + event_id, {
        "subjectKey": subject, "type": event_type, "sourceRef": source_ref, "fromMode": current["mode"],
        "toMode": target_mode, "intensityBefore": current["intensity"], "intensityAfter": intensity,
        "reason": reason or {}, "actor": actor_type, "createdAt": now,
    })
    expires = (now_dt + timedelta(hours=ttl)).isoformat() if ttl else None
    state = {**current, "mode": target_mode, "intensity": intensity, "reasonEventId": event_id,
             "lastTransitionAt": now, "expiresAt": expires, "cooldownUntil": expires,
             "version": int(current["version"]) + 1, "updatedAt": now}
    tx.put(f"subjects/{subject}/affect", state)
    return {"eventId": event_id, "state": {"accountId": account_id, **state}, "duplicate": False}


def _preference_row(channel: str, value: dict[str, Any], account_id: int) -> dict[str, Any]:
    return {"accountId": account_id, "channel": channel, **value, "escalationPolicy": {}}


def _channel(channel: str) -> str:
    channel = channel.strip()
    if not channel or len(channel) > 80 or "/" in channel:
        raise ValueError("通知渠道无效")
    return channel


@command
def get_notification_preferences(account_id: int, *, user_id=None, user_generation=None) -> list[dict[str, Any]]:
    subject = personal_subject(account_id, user_id, user_generation)
    rows = current_state().scan(f"subjects/{subject}/notifications/")
    return [_preference_row(key.rsplit("/", 1)[-1], row, account_id) for key, row in sorted(rows)]


@command
def upsert_notification_preferences(account_id: int, *, channel: str, enabled: bool, event_types: list[str],
                                    quiet_start: str | None, quiet_end: str | None, timezone: str, max_per_day: int,
                                    escalation_policy: dict[str, Any] | None = None, user_id=None, user_generation=None) -> dict[str, Any]:
    channel = _channel(channel)
    for value in (quiet_start, quiet_end):
        if value is not None and not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", value):
            raise ValueError("静默时间无效")
    if (quiet_start is None) != (quiet_end is None):
        raise ValueError("静默时间需要同时设置开始和结束")
    try:
        ZoneInfo(timezone)
    except (ValueError, ZoneInfoNotFoundError) as exc:
        raise ValueError("通知时区无效") from exc
    subject = personal_subject(account_id, user_id, user_generation)
    now = _now()
    value = {"enabled": bool(enabled), "eventTypes": sorted({str(item)[:80] for item in event_types}),
             "quietStart": quiet_start, "quietEnd": quiet_end, "timezone": timezone,
             "maxPerDay": max(0, min(int(max_per_day), 100)), "optOutAt": now if not enabled else None, "updatedAt": now}
    current_state().put(f"subjects/{subject}/notifications/{channel}", value)
    return _preference_row(channel, value, account_id)


@command
def set_notification_enabled(account_id: int, *, channel: str, enabled: bool, binding_id: str,
                              bound_at: str, request_id: str | None = None, user_id=None, user_generation=None) -> dict[str, Any]:
    channel = _channel(channel)
    subject = personal_subject(account_id, user_id, user_generation)
    tx = current_state()
    binding = tx.get("bindings/" + binding_id)
    if (binding is None or binding["status"] != "active" or binding["subjectKey"] != subject or binding["boundAt"] != bound_at):
        raise ValueError("学生绑定已变更，请重新读取个人上下文")
    scope = ["notification_enabled", subject, binding_id, binding["generation"], channel]
    request_hash = hashlib.sha256(_json({"enabled": bool(enabled)}).encode()).hexdigest()
    request_key = "requests/notificationEnabled/" + hashlib.sha256(_json([scope, request_id]).encode()).hexdigest()
    previous = tx.get(request_key) if request_id else None
    now = _now()
    if previous is not None and previous["expiresAt"] > now:
        if previous["requestHash"] != request_hash:
            raise ValueError("同一请求编号不能用于不同内容")
        return previous["response"]
    key = f"subjects/{subject}/notifications/{channel}"
    old = tx.get(key) or {"eventTypes": [], "quietStart": "22:00", "quietEnd": "07:00", "timezone": "Asia/Shanghai", "maxPerDay": 3}
    value = {**old, "enabled": bool(enabled), "optOutAt": now if not enabled else None, "updatedAt": now}
    tx.put(key, value)
    response = _preference_row(channel, value, account_id)
    if request_id:
        tx.put(request_key, {"subjectKey": subject, "bindingId": binding_id, "bindingGeneration": binding["generation"],
                            "requestHash": request_hash, "response": response,
                            "expiresAt": (datetime.now(UTC) + timedelta(days=7)).isoformat()})
    return response


def _clear_subject(subject: str) -> None:
    tx = current_state()
    for key, _ in tx.scan(f"subjects/{subject}/"):
        tx.delete(key)
    for prefix in ("turns/", "reflections/", "affectEvents/", "requests/"):
        for key, value in tx.scan(prefix):
            if value.get("subjectKey") == subject:
                tx.delete(key)


@command
def clear_student_companion_state(account_id: int, connection: sqlite3.Connection | None = None) -> None:
    """Cleanup before the original account is removed; deletion may be frozen."""
    subject = subject_key("student", account_id, connection=connection, allow_frozen=True, allow_inactive=True)
    _clear_subject(subject)


def import_legacy_companion(connection: sqlite3.Connection, tx: Any) -> None:
    """Import old companion rows without dropping tables or discarding orphans."""
    tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}

    def rows(table: str) -> list[sqlite3.Row]:
        return list(connection.execute('SELECT * FROM "' + table + '"')) if table in tables else []

    def owner(row: sqlite3.Row) -> str:
        return subject_key("student", int(row["account_id"]), connection=connection, allow_inactive=True)

    def decode(value: str | None, fallback: Any) -> Any:
        return json.loads(value) if value is not None else fallback

    mappings = {
        "student_memory": ("memories/", {
            "memoryType": "memory_type", "content": "content_json", "sourceType": "source_type", "sourceRef": "source_ref",
            "confidence": "confidence", "status": "status", "validFrom": "valid_from", "validUntil": "valid_until",
            "consentScope": "consent_scope", "createdAt": "created_at", "updatedAt": "updated_at", "version": "version"}),
        "student_affect_state": ("affect", {
            "mode": "mode", "intensity": "intensity", "reasonEventId": "reason_event_id", "lastTransitionAt": "last_transition_at",
            "expiresAt": "expires_at", "cooldownUntil": "cooldown_until", "manualOverride": "manual_override", "version": "version", "updatedAt": "updated_at"}),
        "student_interaction_profiles": ("profile", {
            "warmth": "warmth", "directness": "directness", "initiative": "initiative", "detail": "detail", "enabled": "enabled",
            "version": "version", "lastStyleSeq": "last_style_seq", "updatedAt": "updated_at"}),
        "notification_preferences": ("notifications/", {
            "enabled": "enabled", "eventTypes": "event_types_json", "quietStart": "quiet_start", "quietEnd": "quiet_end",
            "timezone": "timezone", "maxPerDay": "max_per_day", "optOutAt": "opt_out_at", "updatedAt": "updated_at"}),
    }
    for table, (suffix, mapping) in mappings.items():
        for row in rows(table):
            subject = owner(row)
            value = {key: (decode(row[column], [] if key == "eventTypes" else {}) if column.endswith("_json")
                           else bool(row[column]) if key in {"enabled", "manualOverride"} else row[column])
                     for key, column in mapping.items()}
            if table == "student_memory":
                key = f"subjects/{subject}/{suffix}{row['id']}"
                if row["deleted_at"] is not None:
                    value["deletedAt"] = row["deleted_at"]
            elif table == "notification_preferences":
                key = f"subjects/{subject}/{suffix}{_channel(str(row['channel']))}"
            else:
                key = f"subjects/{subject}/{suffix}"
            tx.put(key, value)
    for table, prefix in (("student_companion_turns", "turns/"), ("student_reflections", "reflections/")):
        for row in rows(table):
            subject = owner(row)
            binding = tx.get("bindings/" + str(row["binding_id"]))
            if binding is None or binding["subjectKey"] != subject:
                raise ValueError("陪伴迁移存在缺失或跨账号的绑定引用")
            base = {"subjectKey": subject, "bindingId": str(row["binding_id"]),
                    "bindingGeneration": binding["generation"], "createdAt": row["created_at"]}
            if table == "student_companion_turns":
                value = {**base, "sourceRef": row["source_ref"], "seq": row["seq"], "userText": row["user_text"],
                         "assistantText": row["assistant_text"], "processed": bool(row["processed"]), "discardedReason": row["discarded_reason"]}
            else:
                value = {**base, "sourceKey": row["source_key"], "sourceTurnIds": decode(row["source_turn_ids_json"], []),
                         "evidence": decode(row["evidence_json"], {}), "profileBefore": decode(row["profile_before_json"], {}),
                         "profileAfter": decode(row["profile_after_json"], {}), "result": decode(row["result_json"], {})}
            tx.put(prefix + str(row["id"]), value)
    for row in rows("personality_events"):
        tx.put("affectEvents/" + str(row["id"]), {
            "subjectKey": owner(row), "type": row["event_type"], "sourceRef": row["source_ref"], "fromMode": row["from_mode"],
            "toMode": row["to_mode"], "intensityBefore": row["intensity_before"], "intensityAfter": row["intensity_after"],
            "reason": decode(row["reason_json"], {}), "actor": row["actor_type"], "createdAt": row["created_at"],
        })
