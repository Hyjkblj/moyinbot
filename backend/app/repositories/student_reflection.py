"""Atomic JSON reflection with account, binding, version and quote checks."""
from __future__ import annotations

import hashlib
import math
import re
import sqlite3
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from app.core.extension_state import command, current_state, subject_key
from app.repositories.student_companion import (
    ALLOWED_MEMORY_TYPES,
    _affect_dedupe_key,
    _check_capacity,
    _discard_turns,
    _json,
    _memories,
    _memory_prefix,
    create_memory,
    get_affect_state,
    list_memories,
    personal_subject,
    set_memory_status,
)

PROFILE_FIELDS = ("warmth", "directness", "initiative", "detail")
SENSITIVE = re.compile(
    r"密码|验证码|口令|密钥|私钥|身份证|银行卡|手机号|手机号码|"
    r"(?i:password|api[_ -]?key|access[_ -]?token|refresh[_ -]?token|secret)|"
    r"(?<!\d)1[3-9]\d{9}(?!\d)|[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}"
)
DIAGNOSTIC = re.compile(r"抑郁症|焦虑症|双相|精神分裂|人格障碍|认知障碍|心理诊断|(?i:ADHD)")
REPLAY_DAYS = 7


class ReflectionConflictError(ValueError):
    """The source binding, memory or profile changed during generation."""


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _binding(account_id: int, binding_id: str, expected_bound_at: str | None = None, *, user_id=None, user_generation=None) -> dict[str, Any]:
    subject = personal_subject(account_id, user_id, user_generation)
    row = current_state().get("bindings/" + binding_id)
    if (row is None or row["status"] != "active" or row["subjectKey"] != subject
            or (expected_bound_at is not None and row["boundAt"] != expected_bound_at)):
        raise ReflectionConflictError("学生绑定已变更，请重新读取个人上下文")
    return row


def _ensure_profile(subject: str) -> dict[str, Any]:
    tx = current_state()
    key = f"subjects/{subject}/profile"
    row = tx.get(key)
    if row is None:
        row = {**{field: .5 for field in PROFILE_FIELDS}, "version": 1, "enabled": True,
               "lastStyleSeq": 0, "updatedAt": _now()}
        tx.put(key, row)
    return row


def _profile(row: dict[str, Any]) -> dict[str, Any]:
    return {**{field: float(row[field]) for field in PROFILE_FIELDS},
            "version": int(row["version"]), "enabled": bool(row["enabled"]), "updatedAt": row["updatedAt"]}


def _turns(subject: str) -> list[tuple[str, dict[str, Any]]]:
    return [(key, row) for key, row in current_state().scan("turns/") if row["subjectKey"] == subject]


def _receipt_key(subject: str, binding_id: str, generation: str, source_key: str) -> str:
    digest = hashlib.sha256(_json([binding_id, generation, source_key]).encode()).hexdigest()
    return f"subjects/{subject}/reflectionReceipts/{digest}"


def _prune(subject: str) -> None:
    tx = current_state()
    now = datetime.now(UTC)
    cutoff = (now - timedelta(days=30)).isoformat()
    rows = sorted(_turns(subject), key=lambda item: int(item[1]["seq"]), reverse=True)
    kept: list[tuple[str, dict[str, Any]]] = []
    for position, (key, row) in enumerate(rows):
        reason = "evidence_expired" if row["createdAt"] < cutoff else "evidence_capacity" if position >= 100 else None
        if reason:
            if not row["processed"]:
                tx.put(f"subjects/{subject}/discardedTurns/{key.rsplit('/', 1)[-1]}", {
                    "reason": reason, "createdAt": now.isoformat(),
                    "expiresAt": (now + timedelta(days=REPLAY_DAYS)).isoformat(),
                })
            tx.delete(key)
        else:
            kept.append((key, row))
    positions: dict[tuple[str, str], int] = {}
    for key, row in kept:
        scope = (row["bindingId"], row["bindingGeneration"])
        positions[scope] = positions.get(scope, 0) + 1
        if positions[scope] > 24 and not row["processed"]:
            tx.put(key, {**row, "processed": True, "discardedReason": "context_window_exceeded"})
    reflections = [(key, row) for key, row in tx.scan("reflections/") if row["subjectKey"] == subject]
    reflections.sort(key=lambda item: (item[1]["createdAt"], item[0]), reverse=True)
    for key, row in reflections[500:]:
        expires = datetime.fromisoformat(row["createdAt"]) + timedelta(days=REPLAY_DAYS)
        if expires > now:
            tx.put(_receipt_key(subject, row["bindingId"], row["bindingGeneration"], row["sourceKey"]), {
                "result": row["result"], "expiresAt": expires.isoformat(),
            })
        tx.delete(key)
    for prefix in (f"subjects/{subject}/reflectionReceipts/", f"subjects/{subject}/discardedTurns/"):
        for key, row in tx.scan(prefix):
            if row["expiresAt"] <= now.isoformat():
                tx.delete(key)
    current_affect = tx.get(f"subjects/{subject}/affect", {})
    history_cutoff = (now - timedelta(days=90)).isoformat()
    for key, row in tx.scan("affectEvents/"):
        if (row["subjectKey"] == subject and row["createdAt"] < history_cutoff
                and key[13:] != current_affect.get("reasonEventId")):
            tx.put(_affect_dedupe_key(subject, row["type"], row.get("sourceRef")),
                   {"subjectKey": subject, "eventId": key[13:]})
            tx.delete(key)


def _context(account_id: int, binding_id: str, *, user_id=None, user_generation=None) -> dict[str, Any]:
    binding = _binding(account_id, binding_id, user_id=user_id, user_generation=user_generation)
    subject = binding["subjectKey"]
    profile = _profile(_ensure_profile(subject))
    result: dict[str, Any] = {
        "bindingId": binding_id, "boundAt": binding["boundAt"], "bindingGeneration": binding["generation"],
        "moyinUserId": user_id, "moyinUserGeneration": user_generation, "profile": profile,
        "affect": get_affect_state(account_id, user_id=user_id, user_generation=user_generation), "memories": [], "turns": [],
        "pendingTurnIds": [], "deletedMemories": [],
    }
    if not profile["enabled"]:
        result["affect"] = {"mode": "steady", "intensity": 0}
        return result
    result["memories"] = [
        item for item in list_memories(account_id, include_proposed=True, limit=100,
                                       user_id=user_id, user_generation=user_generation)
        if item.get("consentScope", "assistant_context") == "assistant_context"
    ]
    rows = [(key, row) for key, row in _turns(subject)
            if row["bindingId"] == binding_id and row["bindingGeneration"] == binding["generation"]]
    rows.sort(key=lambda item: int(item[1]["seq"]), reverse=True)
    result["turns"] = [
        {"id": key.rsplit("/", 1)[-1], "userText": row["userText"], "assistantText": row["assistantText"],
         "createdAt": row["createdAt"], "processed": row["processed"], "discardedReason": row.get("discardedReason")}
        for key, row in reversed(rows[:24])
    ]
    result["pendingTurnIds"] = [row["id"] for row in result["turns"] if not row["processed"]]
    deleted = [(key, row) for key, row in _memories(subject) if row["status"] == "deleted"
               and row.get("consentScope", "assistant_context") == "assistant_context"]
    deleted.sort(key=lambda item: item[1]["updatedAt"], reverse=True)
    result["deletedMemories"] = [{"id": key, "content": row["content"]} for key, row in deleted[:50]]
    return result


@command
def get_companion_context(account_id: int, binding_id: str, *, user_id=None, user_generation=None) -> dict[str, Any]:
    binding = _binding(account_id, binding_id, user_id=user_id, user_generation=user_generation)
    _prune(binding["subjectKey"])
    return _context(account_id, binding_id, user_id=user_id, user_generation=user_generation)


@command
def append_companion_turn(account_id: int, binding_id: str, *, source_ref: str, user_text: str,
                          assistant_text: str = "", expected_bound_at: str | None = None, user_id=None, user_generation=None) -> dict[str, Any]:
    if not source_ref.strip() or len(source_ref) > 200 or not user_text.strip() or len(user_text) > 8000:
        raise ValueError("对话轮次格式无效")
    if len(assistant_text) > 8000:
        raise ValueError("助手回复过长")
    binding = _binding(account_id, binding_id, expected_bound_at, user_id=user_id, user_generation=user_generation)
    subject = binding["subjectKey"]
    profile = _ensure_profile(subject)
    if not profile["enabled"] or SENSITIVE.search(user_text):
        return {**_context(account_id, binding_id, user_id=user_id, user_generation=user_generation), "skipped": True, "duplicate": False}
    if SENSITIVE.search(assistant_text):
        assistant_text = ""
    tx = current_state()
    rows = _turns(subject)
    prior = next((row for _, row in rows if row["bindingId"] == binding_id
                  and row["bindingGeneration"] == binding["generation"] and row["sourceRef"] == source_ref), None)
    if prior is None:
        sequence = max(tx.next_seq("companionTurns"), int(profile["lastStyleSeq"]) + 1,
                       max((int(row["seq"]) + 1 for _, row in rows), default=1))
        tx.put("turns/" + str(uuid.uuid4()), {
            "subjectKey": subject, "bindingId": binding_id, "bindingGeneration": binding["generation"],
            "sourceRef": source_ref, "seq": sequence, "userText": user_text.strip(),
            "assistantText": assistant_text.strip(), "processed": False, "discardedReason": None, "createdAt": _now(),
        })
    elif prior["userText"] != user_text.strip() or prior["assistantText"] != assistant_text.strip():
        raise ReflectionConflictError("同一对话来源不能重复提交不同内容")
    _prune(subject)
    return {**_context(account_id, binding_id, user_id=user_id, user_generation=user_generation), "duplicate": prior is not None, "skipped": False}


@command
def set_companion_enabled(account_id: int, binding_id: str, enabled: bool, *,
                           expected_bound_at: str | None = None, user_id=None, user_generation=None) -> dict[str, Any]:
    binding = _binding(account_id, binding_id, expected_bound_at, user_id=user_id, user_generation=user_generation)
    subject = binding["subjectKey"]
    row = _ensure_profile(subject)
    if bool(row["enabled"]) != bool(enabled):
        current_state().put(f"subjects/{subject}/profile", {
            **row, "enabled": bool(enabled), "version": int(row["version"]) + 1, "updatedAt": _now(),
        })
    if not enabled:
        _discard_turns(subject)
    return _context(account_id, binding_id, user_id=user_id, user_generation=user_generation)


def _evidence(subject: str, binding_id: str, generation: str, evidence: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not evidence or len(evidence) > 24:
        raise ValueError("反思必须包含用户原话证据")
    rows = []
    for item in evidence:
        quote = str(item.get("quote") or "").strip()
        row = current_state().get("turns/" + str(item.get("turnId") or ""))
        if (row is None or row["subjectKey"] != subject or row["bindingId"] != binding_id
                or row["bindingGeneration"] != generation or not quote or len(quote) > 2000 or quote not in row["userText"]):
            raise ValueError("反思证据必须引用当前学生的用户原话")
        rows.append(row)
    return rows


def _number(value: Any) -> float:
    result = float(value)
    if not math.isfinite(result) or not 0 <= result <= 1:
        raise ValueError("表达维度必须在0至1之间")
    return result


def _target(subject: str, memory_id: str, expected_version: int | None) -> dict[str, Any]:
    row = current_state().get(_memory_prefix(subject) + memory_id)
    if (row is None or row["status"] not in {"active", "proposed"}
            or (row.get("validUntil") and row["validUntil"] <= _now())):
        raise ReflectionConflictError("目标记忆不存在、已过期或已删除")
    if expected_version is None or row["version"] != expected_version:
        raise ReflectionConflictError("个人记忆已更新，请重新反思")
    return {"id": memory_id, **row}


def _memory_action(account_id: int, binding: dict[str, Any], binding_id: str,
                   reflection_id: str, action: dict[str, Any], *, user_id=None, user_generation=None) -> tuple[list[str], list[str]]:
    subject = binding["subjectKey"]
    _evidence(subject, binding_id, binding["generation"], action.get("evidence") or [])
    kind = str(action.get("action") or "")
    if kind not in {"create", "update", "merge", "retire"}:
        raise ValueError("记忆维护动作无效")
    targets = []
    if kind in {"update", "retire"}:
        targets = [_target(subject, str(action.get("memoryId") or ""), action.get("memoryVersion"))]
    elif kind == "merge":
        ids = list(dict.fromkeys(action.get("memoryIds") or []))
        if not 2 <= len(ids) <= 10:
            raise ValueError("合并需要至少两条本人记忆")
        versions = action.get("memoryVersions") or {}
        targets = [_target(subject, item, versions.get(item)) for item in ids]
    if kind == "retire":
        memory_id = targets[0]["id"]
        set_memory_status(account_id, memory_id, "superseded", user_id=user_id, user_generation=user_generation)
        return [memory_id], []
    content = str(action.get("content") or "").strip()
    if not content or len(content) > 1000 or SENSITIVE.search(content) or DIAGNOSTIC.search(content):
        raise ValueError("自动记忆内容无效或不适合保存")
    memory_type = str(action.get("memoryType") or "fact")
    if memory_type not in ALLOWED_MEMORY_TYPES:
        raise ValueError("记忆类型无效")
    confidence = _number(action.get("confidence", .5))
    status = "active" if confidence >= .85 else "proposed"
    if any(row["status"] == "deleted" and _json(row["content"]) == _json(content) for _, row in _memories(subject)):
        raise ReflectionConflictError("学生已删除该内容，自动反思不能重新保存")
    expires = (datetime.now(UTC) + timedelta(hours=48)).isoformat() if memory_type == "support_signal" else None
    if kind == "update":
        memory_id = targets[0]["id"]
        if any(other_id != memory_id and row["status"] in {"active", "proposed"} and row["memoryType"] == memory_type
               and _json(row["content"]) == _json(content) for other_id, row in _memories(subject)):
            raise ValueError("已存在相同的学生记忆")
        value = {key: value for key, value in targets[0].items() if key != "id"}
        value.update(content=content, memoryType=memory_type, confidence=confidence, status=status,
                     sourceType="chat_extraction", sourceRef=reflection_id, validUntil=expires,
                     updatedAt=_now(), version=int(value["version"]) + 1)
        _check_capacity(subject, memory_id, value)
        current_state().put(_memory_prefix(subject) + memory_id, value)
        return [memory_id], [memory_id]
    if kind == "merge":
        # Retire merge inputs before creating the replacement. The surrounding
        # JSON command is atomic, so a later validation failure rolls these
        # status changes back together with the new memory.
        for target in targets:
            set_memory_status(account_id, target["id"], "superseded", user_id=user_id, user_generation=user_generation)
    record = create_memory(account_id, content=content, memory_type=memory_type, source_type="chat_extraction",
                           source_ref=reflection_id, confidence=confidence, status=status, valid_until=expires, user_id=user_id, user_generation=user_generation)
    memory_id = record["id"]
    if record["status"] == "proposed" and status == "active":
        set_memory_status(account_id, memory_id, "active", user_id=user_id, user_generation=user_generation)
    invalidated = []
    if kind == "merge":
        for target in targets:
            if target["id"] != memory_id:
                invalidated.append(target["id"])
    return invalidated, [memory_id]


@command
def apply_chat_reflection(account_id: int, binding_id: str, *, source_turn_ids: list[str], expected_version: int,
                           memory_actions: list[dict[str, Any]], affect: dict[str, Any] | None = None,
                           profile: dict[str, Any] | None = None, expected_bound_at: str | None = None,
                           expected_affect_version: int | None = None, user_id=None, user_generation=None) -> dict[str, Any]:
    ids = sorted(set(source_turn_ids))
    if not ids or len(ids) > 24 or len(ids) != len(source_turn_ids) or len(memory_actions) > 12:
        raise ValueError("反思来源轮次无效")
    binding = _binding(account_id, binding_id, expected_bound_at, user_id=user_id, user_generation=user_generation)
    subject = binding["subjectKey"]
    tx = current_state()
    current = _ensure_profile(subject)
    _prune(subject)
    if not current["enabled"]:
        raise ReflectionConflictError("个人记忆已暂停")
    source_key = hashlib.sha256(_json(ids).encode()).hexdigest()
    previous = next((row["result"] for _, row in tx.scan("reflections/")
                     if row["subjectKey"] == subject and row["bindingId"] == binding_id
                     and row["bindingGeneration"] == binding["generation"] and row["sourceKey"] == source_key), None)
    receipt = tx.get(_receipt_key(subject, binding_id, binding["generation"], source_key))
    if previous is None and receipt is not None:
        previous = receipt["result"]
    if previous is not None:
        context = _context(account_id, binding_id, user_id=user_id, user_generation=user_generation)
        changed = {item["id"]: item for item in context["memories"]}
        return {**context, "duplicate": True, "applied": False,
                "invalidatedMemoryIds": previous["invalidatedMemoryIds"],
                "changedMemories": [changed[item] for item in previous["changedIds"] if item in changed]}
    if current["version"] != expected_version:
        raise ReflectionConflictError("个人状态已更新，请重新反思")
    sources = []
    for turn_id in ids:
        row = tx.get("turns/" + turn_id)
        if (row is None or row["subjectKey"] != subject or row["bindingId"] != binding_id
                or row["bindingGeneration"] != binding["generation"] or row["processed"]):
            raise ReflectionConflictError("反思来源已经处理、失效或不属于当前学生")
        sources.append(row)
    reflection_id = str(uuid.uuid4())
    invalidated: list[str] = []
    changed_ids: list[str] = []
    for action in memory_actions:
        removed, changed = _memory_action(account_id, binding, binding_id, reflection_id, action, user_id=user_id, user_generation=user_generation)
        invalidated.extend(removed)
        changed_ids.extend(changed)
    before = _profile(current)
    style = {field: float(current[field]) for field in PROFILE_FIELDS}
    style_changed = False
    last_style_seq = int(current["lastStyleSeq"])
    if profile is not None:
        evidence_rows = _evidence(subject, binding_id, binding["generation"], profile.get("evidence") or [])
        fresh = sum(1 for _, row in _turns(subject) if int(row["seq"]) > last_style_seq)
        distinct = {row["userText"] for row in evidence_rows if int(row["seq"]) > last_style_seq}
        requested = {field: _number(profile[field]) for field in PROFILE_FIELDS}
        if fresh >= 6 and len(distinct) >= 3:
            for field in PROFILE_FIELDS:
                style[field] = round(style[field] + max(-.05, min(.05, requested[field] - style[field])), 6)
            style_changed = style != {field: float(current[field]) for field in PROFILE_FIELDS}
            if style_changed:
                last_style_seq = max(int(row["seq"]) for row in sources + evidence_rows)
    if affect is not None:
        _evidence(subject, binding_id, binding["generation"], affect.get("evidence") or [])
        mode = str(affect.get("mode") or "")
        if mode not in {"steady", "supportive", "gentle", "encouraging", "focused", "concerned"}:
            raise ValueError("对话表达模式无效")
        intensity = _number(affect.get("intensity", .2))
        state = get_affect_state(account_id, user_id=user_id, user_generation=user_generation)
        if expected_affect_version is not None and state["version"] != expected_affect_version:
            raise ReflectionConflictError("情绪状态已更新，请重新反思")
        # Older clients do not identify the affect snapshot used by their
        # planner. Preserve the current state instead of applying stale output.
        if not state["manualOverride"] and expected_affect_version is not None:
            now = _now()
            tx.put("affectEvents/" + reflection_id, {
                "subjectKey": subject, "bindingId": binding_id, "bindingGeneration": binding["generation"],
                "type": "student_feedback", "sourceRef": reflection_id, "fromMode": state["mode"], "toMode": mode,
                "intensityBefore": state["intensity"], "intensityAfter": intensity,
                "reason": {"source": "chat_reflection", "evidence": affect["evidence"]}, "actor": "moyin_rule", "createdAt": now,
            })
            value = {key: value for key, value in state.items() if key != "accountId"}
            value.update(mode=mode, intensity=intensity, reasonEventId=reflection_id, lastTransitionAt=now,
                         expiresAt=(datetime.now(UTC) + timedelta(hours=12)).isoformat(),
                         version=int(state["version"]) + 1, updatedAt=now)
            tx.put(f"subjects/{subject}/affect", value)
    updated_profile = {**current, **style, "lastStyleSeq": last_style_seq,
                       "version": int(current["version"]) + 1, "updatedAt": _now()}
    tx.put(f"subjects/{subject}/profile", updated_profile)
    for turn_id, row in zip(ids, sources):
        tx.put("turns/" + turn_id, {**row, "processed": True})
    result = {"invalidatedMemoryIds": sorted(set(invalidated)), "changedIds": sorted(set(changed_ids)), "styleChanged": style_changed}
    tx.put("reflections/" + reflection_id, {
        "subjectKey": subject, "bindingId": binding_id, "bindingGeneration": binding["generation"], "sourceKey": source_key,
        "sourceTurnIds": ids, "evidence": {"memoryActions": memory_actions, "affect": affect, "profile": profile},
        "profileBefore": before, "profileAfter": _profile(updated_profile), "result": result, "createdAt": _now(),
    })
    _prune(subject)
    context = _context(account_id, binding_id, user_id=user_id, user_generation=user_generation)
    changed = {item["id"]: item for item in context["memories"]}
    return {**context, "applied": True, "duplicate": False, "styleChanged": style_changed,
            "invalidatedMemoryIds": result["invalidatedMemoryIds"],
            "changedMemories": [changed[item] for item in result["changedIds"] if item in changed]}


@command
def clear_binding_turns(connection: sqlite3.Connection | None, account_id: int, binding_id: str | None) -> None:
    subject = subject_key("student", account_id, connection=connection, allow_frozen=True, allow_inactive=True)
    _discard_turns(subject, binding_id)
