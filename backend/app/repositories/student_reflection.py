"""Atomic, evidence-backed personal memory updates from ordinary conversation.

The AstrBot adapter runs the model. This boundary owns identity, versions,
quote validation and slow profile changes; model output is never authority.
Canonical memory operations reuse student_companion rather than a second store.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from app.core.database import get_connection
from app.repositories.student_companion import (
    ALLOWED_MEMORY_TYPES,
    _json,
    create_memory,
    get_affect_state,
    list_memories,
    set_memory_status,
    update_memory,
)

PROFILE_FIELDS = ("warmth", "directness", "initiative", "detail")
SENSITIVE = re.compile(
    r"密码|验证码|口令|密钥|私钥|身份证|银行卡|手机号|手机号码|"
    r"(?i:password|api[_ -]?key|access[_ -]?token|refresh[_ -]?token|secret)|"
    r"(?<!\d)1[3-9]\d{9}(?!\d)|[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}"
)
DIAGNOSTIC = re.compile(r"抑郁症|焦虑症|双相|精神分裂|人格障碍|认知障碍|心理诊断|(?i:ADHD)")


class ReflectionConflictError(ValueError):
    """The source binding, memory or profile changed during generation."""


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _binding(
    connection: sqlite3.Connection, account_id: int, binding_id: str,
    expected_bound_at: str | None = None,
) -> sqlite3.Row:
    row = connection.execute(
        """SELECT b.* FROM wecom_identity_bindings b
        JOIN student_accounts a ON a.id = b.account_id
        WHERE b.id = ? AND b.account_id = ? AND b.account_role = 'student'
          AND b.status = 'active' AND a.status = 'active' AND a.account_kind = 'normal'""",
        (binding_id, account_id),
    ).fetchone()
    if row is None or (expected_bound_at is not None and row["bound_at"] != expected_bound_at):
        raise ReflectionConflictError("学生绑定已变更，请重新读取个人上下文")
    return row


def _ensure_profile(connection: sqlite3.Connection, account_id: int) -> sqlite3.Row:
    connection.execute(
        "INSERT OR IGNORE INTO student_interaction_profiles(account_id,updated_at) VALUES (?,?)",
        (account_id, _now()),
    )
    return connection.execute(
        "SELECT * FROM student_interaction_profiles WHERE account_id = ?", (account_id,),
    ).fetchone()


def _profile(row: sqlite3.Row) -> dict[str, Any]:
    return {
        **{field: float(row[field]) for field in PROFILE_FIELDS},
        "version": int(row["version"]), "enabled": bool(row["enabled"]),
        "updatedAt": str(row["updated_at"]),
    }


def _prune(connection: sqlite3.Connection, account_id: int) -> None:
    cutoff = (datetime.now(UTC) - timedelta(days=30)).isoformat()
    connection.execute(
        "DELETE FROM student_companion_turns WHERE account_id = ? AND created_at < ?",
        (account_id, cutoff),
    )
    connection.execute(
        """DELETE FROM student_companion_turns WHERE account_id = ? AND seq NOT IN
        (SELECT seq FROM student_companion_turns WHERE account_id = ? ORDER BY seq DESC LIMIT 100)""",
        (account_id, account_id),
    )
    connection.execute(
        """DELETE FROM student_reflections WHERE account_id = ? AND id NOT IN
        (SELECT id FROM student_reflections WHERE account_id = ? ORDER BY created_at DESC LIMIT 500)""",
        (account_id, account_id),
    )
    # At most the newest 24 turns per binding are given to the planner. Mark
    # older unprocessed turns as discarded rather than leaving hidden work pending.
    connection.execute(
        """UPDATE student_companion_turns SET processed = 1, discarded_reason = 'context_window_exceeded'
        WHERE account_id = ? AND processed = 0 AND seq NOT IN (
            SELECT seq FROM (
                SELECT seq,ROW_NUMBER() OVER (PARTITION BY binding_id ORDER BY seq DESC) AS position
                FROM student_companion_turns WHERE account_id = ?
            ) WHERE position <= 24
        )""", (account_id, account_id),
    )


def _context(connection: sqlite3.Connection, account_id: int, binding_id: str) -> dict[str, Any]:
    binding = _binding(connection, account_id, binding_id)
    profile = _profile(_ensure_profile(connection, account_id))
    result: dict[str, Any] = {
        "bindingId": binding_id, "boundAt": str(binding["bound_at"]), "profile": profile,
        "affect": get_affect_state(account_id, connection=connection),
        "memories": [], "turns": [], "pendingTurnIds": [], "deletedMemories": [],
    }
    if not profile["enabled"]:
        result["affect"] = {"mode": "steady", "intensity": 0}
        return result
    result["memories"] = list_memories(account_id, include_proposed=True, limit=100, connection=connection)
    rows = connection.execute(
        """SELECT * FROM student_companion_turns WHERE account_id = ? AND binding_id = ?
        ORDER BY seq DESC LIMIT 24""", (account_id, binding_id),
    ).fetchall()
    result["turns"] = [
        {"id": str(row["id"]), "userText": row["user_text"], "assistantText": row["assistant_text"],
         "createdAt": row["created_at"], "processed": bool(row["processed"]), "discardedReason": row["discarded_reason"]}
        for row in reversed(rows)
    ]
    result["pendingTurnIds"] = [item["id"] for item in result["turns"] if not item["processed"]]
    deleted = connection.execute(
        """SELECT id, content_json FROM student_memory WHERE account_id = ? AND status = 'deleted'
        ORDER BY updated_at DESC LIMIT 50""", (account_id,),
    ).fetchall()
    result["deletedMemories"] = [
        {"id": str(row["id"]), "content": json.loads(row["content_json"])} for row in deleted
    ]
    return result


def get_companion_context(account_id: int, binding_id: str) -> dict[str, Any]:
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        _binding(connection, account_id, binding_id)
        _prune(connection, account_id)
        return _context(connection, account_id, binding_id)


def append_companion_turn(
    account_id: int, binding_id: str, *, source_ref: str, user_text: str,
    assistant_text: str = "", expected_bound_at: str | None = None,
) -> dict[str, Any]:
    if not source_ref.strip() or len(source_ref) > 200 or not user_text.strip() or len(user_text) > 8000:
        raise ValueError("对话轮次格式无效")
    if len(assistant_text) > 8000:
        raise ValueError("助手回复过长")
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        _binding(connection, account_id, binding_id, expected_bound_at)
        profile = _ensure_profile(connection, account_id)
        if not profile["enabled"] or SENSITIVE.search(user_text):
            return {**_context(connection, account_id, binding_id), "skipped": True, "duplicate": False}
        # Assistant output is context only and never admissible as evidence.
        if SENSITIVE.search(assistant_text):
            assistant_text = ""
        prior = connection.execute(
            "SELECT id FROM student_companion_turns WHERE binding_id = ? AND source_ref = ?",
            (binding_id, source_ref),
        ).fetchone()
        if prior is None:
            connection.execute(
                """INSERT INTO student_companion_turns
                (id,account_id,binding_id,source_ref,user_text,assistant_text,created_at)
                VALUES (?,?,?,?,?,?,?)""",
                (str(uuid.uuid4()), account_id, binding_id, source_ref, user_text.strip(), assistant_text.strip(), _now()),
            )
        _prune(connection, account_id)
        return {**_context(connection, account_id, binding_id), "duplicate": prior is not None, "skipped": False}


def set_companion_enabled(
    account_id: int, binding_id: str, enabled: bool, *, expected_bound_at: str | None = None,
) -> dict[str, Any]:
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        _binding(connection, account_id, binding_id, expected_bound_at)
        row = _ensure_profile(connection, account_id)
        if bool(row["enabled"]) != enabled:
            connection.execute(
                "UPDATE student_interaction_profiles SET enabled = ?, version = version + 1, updated_at = ? WHERE account_id = ?",
                (int(enabled), _now(), account_id),
            )
        if not enabled:
            # Remove source text so re-enabling cannot revive an old queued reflection.
            connection.execute("DELETE FROM student_companion_turns WHERE account_id = ?", (account_id,))
        return _context(connection, account_id, binding_id)


def _evidence(
    connection: sqlite3.Connection, account_id: int, binding_id: str, evidence: list[dict[str, Any]],
) -> list[sqlite3.Row]:
    if not evidence or len(evidence) > 24:
        raise ValueError("反思必须包含用户原话证据")
    rows = []
    for item in evidence:
        quote = str(item.get("quote") or "").strip()
        row = connection.execute(
            """SELECT * FROM student_companion_turns WHERE id = ? AND account_id = ? AND binding_id = ?""",
            (str(item.get("turnId") or ""), account_id, binding_id),
        ).fetchone()
        if row is None or not quote or len(quote) > 2000 or quote not in row["user_text"]:
            raise ValueError("反思证据必须引用当前学生的用户原话")
        rows.append(row)
    return rows


def _number(value: Any) -> float:
    result = float(value)
    if not math.isfinite(result) or not 0 <= result <= 1:
        raise ValueError("表达维度必须在0至1之间")
    return result


def _target(
    connection: sqlite3.Connection, account_id: int, memory_id: str, expected_version: int | None,
) -> sqlite3.Row:
    row = connection.execute(
        """SELECT * FROM student_memory WHERE id = ? AND account_id = ?
        AND status IN ('active','proposed') AND (valid_until IS NULL OR valid_until > ?)""",
        (memory_id, account_id, _now()),
    ).fetchone()
    if row is None:
        raise ReflectionConflictError("目标记忆不存在、已过期或已删除")
    if expected_version is not None and row["version"] != expected_version:
        raise ReflectionConflictError("个人记忆已更新，请重新反思")
    return row


def _memory_action(
    connection: sqlite3.Connection, account_id: int, binding_id: str, reflection_id: str,
    action: dict[str, Any],
) -> tuple[list[str], list[str]]:
    _evidence(connection, account_id, binding_id, action.get("evidence") or [])
    kind = str(action.get("action") or "")
    if kind not in {"create", "update", "merge", "retire"}:
        raise ValueError("记忆维护动作无效")
    targets = []
    if kind in {"update", "retire"}:
        targets = [_target(connection, account_id, str(action.get("memoryId") or ""), action.get("memoryVersion"))]
    elif kind == "merge":
        ids = list(dict.fromkeys(action.get("memoryIds") or []))
        if not 2 <= len(ids) <= 10:
            raise ValueError("合并需要至少两条本人记忆")
        versions = action.get("memoryVersions") or {}
        targets = [_target(connection, account_id, item, versions.get(item)) for item in ids]
    if kind == "retire":
        memory_id = str(targets[0]["id"])
        set_memory_status(account_id, memory_id, "superseded", connection=connection)
        return [memory_id], []
    content = str(action.get("content") or "").strip()
    if not content or len(content) > 1000 or SENSITIVE.search(content) or DIAGNOSTIC.search(content):
        raise ValueError("自动记忆内容无效或不适合保存")
    memory_type = str(action.get("memoryType") or "fact")
    if memory_type not in ALLOWED_MEMORY_TYPES:
        raise ValueError("记忆类型无效")
    confidence = _number(action.get("confidence", .5))
    status = "active" if confidence >= .85 else "proposed"
    tombstone = connection.execute(
        "SELECT 1 FROM student_memory WHERE account_id = ? AND status = 'deleted' AND content_json = ? LIMIT 1",
        (account_id, _json(content)),
    ).fetchone()
    if tombstone:
        raise ReflectionConflictError("学生已删除该内容，自动反思不能重新保存")
    expires = (datetime.now(UTC) + timedelta(hours=48)).isoformat() if memory_type == "support_signal" else None
    if kind == "update":
        memory_id = str(targets[0]["id"])
        updated = update_memory(account_id, memory_id, content=content, confidence=confidence, connection=connection)
        assert updated is not None
        set_memory_status(account_id, memory_id, status, connection=connection)
        connection.execute(
            "UPDATE student_memory SET source_type = 'chat_extraction', source_ref = ?, valid_until = ?, memory_type = ? WHERE id = ?",
            (reflection_id, expires, memory_type, memory_id),
        )
        return [memory_id], [memory_id]
    record = create_memory(
        account_id, content=content, memory_type=memory_type, source_type="chat_extraction",
        source_ref=reflection_id, confidence=confidence, status=status, valid_until=expires, connection=connection,
    )
    memory_id = str(record["id"])
    # An automatically corroborated proposal can become active; superseded facts remain retired.
    if record["status"] == "proposed" and status == "active":
        set_memory_status(account_id, memory_id, "active", connection=connection)
    invalidated = []
    if kind == "merge":
        for target in targets:
            if target["id"] != memory_id:
                set_memory_status(account_id, str(target["id"]), "superseded", connection=connection)
                invalidated.append(str(target["id"]))
    return invalidated, [memory_id]


def apply_chat_reflection(
    account_id: int, binding_id: str, *, source_turn_ids: list[str], expected_version: int,
    memory_actions: list[dict[str, Any]], affect: dict[str, Any] | None = None,
    profile: dict[str, Any] | None = None, expected_bound_at: str | None = None,
) -> dict[str, Any]:
    ids = sorted(set(source_turn_ids))
    if not ids or len(ids) > 24 or len(ids) != len(source_turn_ids) or len(memory_actions) > 12:
        raise ValueError("反思来源轮次无效")
    source_key = hashlib.sha256(_json(ids).encode()).hexdigest()
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        _binding(connection, account_id, binding_id, expected_bound_at)
        current = _ensure_profile(connection, account_id)
        _prune(connection, account_id)
        if not current["enabled"]:
            raise ReflectionConflictError("个人记忆已暂停")
        duplicate = connection.execute(
            "SELECT result_json FROM student_reflections WHERE account_id = ? AND binding_id = ? AND source_key = ?",
            (account_id, binding_id, source_key),
        ).fetchone()
        if duplicate is not None:
            previous = json.loads(duplicate["result_json"])
            context = _context(connection, account_id, binding_id)
            changed = {item["id"]: item for item in context["memories"]}
            return {**context, "duplicate": True, "applied": False,
                    "invalidatedMemoryIds": previous["invalidatedMemoryIds"],
                    "changedMemories": [changed[item] for item in previous["changedIds"] if item in changed]}
        if current["version"] != expected_version:
            raise ReflectionConflictError("个人状态已更新，请重新反思")
        sources = []
        for turn_id in ids:
            row = connection.execute(
                "SELECT * FROM student_companion_turns WHERE id = ? AND account_id = ? AND binding_id = ? AND processed = 0",
                (turn_id, account_id, binding_id),
            ).fetchone()
            if row is None:
                raise ReflectionConflictError("反思来源已经处理、失效或不属于当前学生")
            sources.append(row)
        reflection_id = str(uuid.uuid4())
        invalidated: list[str] = []
        changed_ids: list[str] = []
        for action in memory_actions:
            removed, changed = _memory_action(connection, account_id, binding_id, reflection_id, action)
            invalidated.extend(removed)
            changed_ids.extend(changed)
        before = _profile(current)
        style = {field: float(current[field]) for field in PROFILE_FIELDS}
        style_changed = False
        last_style_seq = int(current["last_style_seq"])
        if profile is not None:
            evidence_rows = _evidence(connection, account_id, binding_id, profile.get("evidence") or [])
            fresh = connection.execute(
                "SELECT COUNT(*) FROM student_companion_turns WHERE account_id = ? AND seq > ?",
                (account_id, last_style_seq),
            ).fetchone()[0]
            distinct = {row["user_text"] for row in evidence_rows if row["seq"] > last_style_seq}
            requested = {field: _number(profile[field]) for field in PROFILE_FIELDS}
            if fresh >= 6 and len(distinct) >= 3:
                for field in PROFILE_FIELDS:
                    style[field] = round(style[field] + max(-.05, min(.05, requested[field] - style[field])), 6)
                style_changed = style != {field: float(current[field]) for field in PROFILE_FIELDS}
                if style_changed:
                    last_style_seq = max(row["seq"] for row in sources + evidence_rows)
        if affect is not None:
            _evidence(connection, account_id, binding_id, affect.get("evidence") or [])
            mode = str(affect.get("mode") or "")
            if mode not in {"steady", "supportive", "gentle", "encouraging", "focused", "concerned"}:
                raise ValueError("对话表达模式无效")
            intensity = _number(affect.get("intensity", .2))
            state = get_affect_state(account_id, connection=connection)
            if not state["manualOverride"]:
                connection.execute(
                    """INSERT INTO personality_events
                    (id,account_id,event_type,source_ref,from_mode,to_mode,intensity_before,intensity_after,
                     reason_json,actor_type,created_at)
                    VALUES (?,?,'student_feedback',?,?,?,?,?,?,'moyin_rule',?)""",
                    (reflection_id, account_id, reflection_id, state["mode"], mode, state["intensity"], intensity,
                     _json({"source": "chat_reflection", "evidence": affect["evidence"]}), _now()),
                )
                connection.execute(
                    """UPDATE student_affect_state SET mode = ?, intensity = ?, reason_event_id = ?,
                    last_transition_at = ?, expires_at = ?, version = version + 1, updated_at = ? WHERE account_id = ?""",
                    (mode, intensity, reflection_id, _now(),
                     (datetime.now(UTC) + timedelta(hours=12)).isoformat(), _now(), account_id),
                )
        connection.execute(
            """UPDATE student_interaction_profiles SET warmth = ?,directness = ?,initiative = ?,detail = ?,
            last_style_seq = ?,version = version + 1,updated_at = ? WHERE account_id = ?""",
            (*(style[field] for field in PROFILE_FIELDS), last_style_seq, _now(), account_id),
        )
        for turn_id in ids:
            connection.execute("UPDATE student_companion_turns SET processed = 1 WHERE id = ?", (turn_id,))
        after = _profile(_ensure_profile(connection, account_id))
        result = {"invalidatedMemoryIds": sorted(set(invalidated)), "changedIds": sorted(set(changed_ids)),
                  "styleChanged": style_changed}
        connection.execute(
            """INSERT INTO student_reflections
            (id,account_id,binding_id,source_key,source_turn_ids_json,evidence_json,
             profile_before_json,profile_after_json,result_json,created_at) VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (reflection_id, account_id, binding_id, source_key, _json(ids),
             _json({"memoryActions": memory_actions, "affect": affect, "profile": profile}),
             _json(before), _json(after), _json(result), _now()),
        )
        _prune(connection, account_id)
        context = _context(connection, account_id, binding_id)
        changed = {item["id"]: item for item in context["memories"]}
        return {**context, "applied": True, "duplicate": False, "styleChanged": style_changed,
                "invalidatedMemoryIds": result["invalidatedMemoryIds"],
                "changedMemories": [changed[item] for item in result["changedIds"] if item in changed]}


def clear_binding_turns(connection: sqlite3.Connection, account_id: int, binding_id: str | None) -> None:
    if binding_id is None:
        connection.execute("DELETE FROM student_companion_turns WHERE account_id = ?", (account_id,))
    else:
        connection.execute("DELETE FROM student_companion_turns WHERE account_id = ? AND binding_id = ?", (account_id, binding_id))
