"""Private JSON P1 inputs/results. Expensive inference runs outside the writer."""
from __future__ import annotations

import hashlib
from datetime import datetime, timedelta

from app.core.database import get_connection
from app.core.extension_state import StateConflict, command, current_state
from app.domain.assessment_signals import EMOTIONS, POLICY
from app.domain.sequence_contract import digest, now, timestamp
from app.repositories.cognitive_sequence import _event, prefix
from app.repositories.personal_observation_scope import subject as resolve_subject


def assessment_prefix(subject):
    return "subjects/" + subject + "/assessment/"


def invalidate_assessment(subject):
    tx = current_state()
    for key, _ in tx.scan(assessment_prefix(subject)):
        tx.delete(key)


def _preferences(subject):
    return current_state().get("subjects/" + subject + "/assessmentPreferences",
        {"assessmentEnabled": False, "emotionEnabled": False, "trainingAllowed": False, "version": 0})


@command
def assessment_preference_projection(account_id=None, *, user_id=None, user_generation=None):
    value = _preferences(resolve_subject(account_id, user_id=user_id, user_generation=user_generation))
    return {"enabled": value["assessmentEnabled"], "emotionEnabled": value["emotionEnabled"],
        "trainingAllowed": False, "version": value["version"]}


@command
def set_assessment_preference(account_id, enabled, *, user_id=None, user_generation=None):
    if type(enabled) is not bool:
        raise ValueError("个人评估开关无效")
    subject = resolve_subject(account_id, user_id=user_id, user_generation=user_generation)
    previous = _preferences(subject)
    value = {**previous, "assessmentEnabled": enabled, "version": previous["version"] + 1,
        "updatedAt": now(), "scope": "private_task_and_learning_analysis", "trainingAllowed": False}
    if not enabled:
        value["emotionEnabled"] = False
        invalidate_assessment(subject)
    current_state().put("subjects/" + subject + "/assessmentPreferences", value)
    return {"enabled": enabled, "emotionEnabled": value["emotionEnabled"], "trainingAllowed": False}


@command
def set_emotion_preference(account_id, enabled, *, user_id=None, user_generation=None):
    if type(enabled) is not bool:
        raise ValueError("个人评估开关无效")
    subject = resolve_subject(account_id, user_id=user_id, user_generation=user_generation)
    previous = _preferences(subject)
    if enabled and not previous["assessmentEnabled"]:
        raise ValueError("请先开启个人学习评估")
    value = {**previous, "emotionEnabled": enabled, "version": previous["version"] + 1,
        "updatedAt": now(), "scope": "private_emotion_inference", "trainingAllowed": False}
    current_state().put("subjects/" + subject + "/assessmentPreferences", value)
    invalidate_assessment(subject)
    return {"enabled": enabled}


def _plain_text(payload):
    """Only intact plain student text. Quotes/media/unknown components abstain."""
    message = payload.get("message")
    if not isinstance(message, dict) or message.get("quote") or message.get("reply"):
        return None
    components = message.get("message")
    if not isinstance(components, list) or not components:
        return None
    parts = []
    for component in components:
        data = component.get("data") if isinstance(component, dict) else None
        text = (data.get("text") if isinstance(data, dict) else component.get("text")) if isinstance(component, dict) else None
        if (not isinstance(component, dict) or component.get("type") not in {"Plain", "plain", "text"}
                or not isinstance(text, str)):
            return None
        parts.append(text)
    text = "".join(parts)
    return text if isinstance(payload.get("message_str"), str) and text.strip() == payload["message_str"].strip() else None


@command
def next_assessment_account():
    """Select an enabled canonical user, regardless of credential namespace.

    Numeric student callers remain supported by prepare/save as explicit
    compatibility adapters. The actual worker always receives a canonical pair.
    """
    from app.repositories.users import ACTIVE_USER_DIRECTORY, resolve_user_subject
    tx = current_state()
    cursor = tx.get("control/assessmentUserCursor", "")
    with get_connection() as conn:
        rows = conn.execute("SELECT user_id,user_generation FROM (" + ACTIVE_USER_DIRECTORY
                            + ") WHERE user_id>? ORDER BY user_id LIMIT 100", (cursor,)).fetchall()
    for row in rows:
        identity = resolve_user_subject(row["user_id"], row["user_generation"])
        if _preferences(identity["subjectKey"])["assessmentEnabled"]:
            tx.put("control/assessmentUserCursor", row["user_id"])
            return {"user_id": row["user_id"], "user_generation": row["user_generation"]}
    tx.put("control/assessmentUserCursor", "" if len(rows) < 100 else rows[-1]["user_id"])
    return None


@command
def prepare_assessment(account_id, release_fingerprint, *, user_id=None, user_generation=None):
    tx = current_state()
    subject = resolve_subject(account_id, user_id=user_id, user_generation=user_generation)
    preferences = _preferences(subject)
    if not preferences["assessmentEnabled"]:
        return None
    signal_prefix = assessment_prefix(subject) + "signals/"
    expired_before = None
    pruned = 0
    while pruned < 1000:
        page = tx.scan(signal_prefix, after=expired_before, limit=1)
        if not page:
            break
        key, signal = page[0]
        if signal["expiresAt"] > now():
            break
        tx.delete(key)
        expired_before = key
        pruned += 1
    previous = tx.get(assessment_prefix(subject) + "latest")
    cutoff = now()
    if (previous and previous["expiresAt"] > cutoff and previous.get("releaseFingerprint") == release_fingerprint
            and previous.get("policyVersion") == POLICY
            and previous.get("archiveRevision") == int(tx.get(prefix(subject) + "revision", 0))
            and previous.get("privateErasureAt") == tx.get(prefix(subject) + "privateErasureAt")
            and previous.get("preferenceVersion") == preferences["version"]):
        return None
    start = (datetime.fromisoformat(cutoff) - timedelta(days=7)).isoformat()
    base = prefix(subject)
    private_erasure = tx.get(base + "privateErasureAt")
    indices = tx.scan(base + "time/", after=base + "time/" + cutoff + "/" + "9" * 20, limit=401, reverse=True)
    messages, refs, excluded, inspected = {}, [], {}, 0
    for _, item in (indices[:400] if preferences["emotionEnabled"] else []):
        if item["occurredAt"] < start:
            break
        if private_erasure and item["occurredAt"] <= private_erasure:
            continue  # Removed private derivatives cannot be rebuilt from old intake.
        inspected += 1
        if not item["eventId"]:
            continue
        entry = tx.get(base + "events/" + hashlib.sha256(item["eventId"].encode()).hexdigest())
        if not entry or entry["eventType"] != "chat.received" or entry["ingestedAt"] > cutoff:
            continue
        event = _event(subject, entry)
        if event["actor"].get("role") not in {"user", "student", "teacher"}:
            continue
        context, payload = event["context"], event["payload"]
        group = digest([event["sourceMetadata"].get("platform"), event["sourceMetadata"].get("adapterId"),
            event["sourceMetadata"].get("channelId"), context.get("umo"),
            context.get("messageId") or context.get("receiptId") or event["eventId"]])
        original = payload.get("original")
        source = original if isinstance(original, dict) else {}
        text = _plain_text(source)
        if not isinstance(text, str) or not text.strip():
            excluded["no_text"] = excluded.get("no_text", 0) + 1
            continue
        if len(text) > 600:
            excluded["input_too_long"] = excluded.get("input_too_long", 0) + 1
            continue  # Model selection does not truncate or alter the P0 archive.
        previous_message = messages.get(group)
        if previous_message:
            continue
        messages[group] = {"eventId": event["eventId"],
            "text": text, "evidenceGroup": group, "occurredAt": event["occurredAt"],
            "availableAt": event["ingestedAt"]}
    ordered = sorted((m for m in messages.values() if start <= m["occurredAt"] <= cutoff),
        key=lambda v: (v["occurredAt"], v["eventId"]))[-32:]
    refs = [{"eventId": m["eventId"], "textHash": digest(m["text"])} for m in ordered]
    fence = {"archiveRevision": int(tx.get(base + "revision", 0)),
        "privateErasureAt": tx.get(base + "privateErasureAt"), "subjectKey": subject,
        "preferenceVersion": preferences["version"]}
    return {**fence, "accountId": account_id, "userId": user_id, "userGeneration": user_generation,
        "windowStart": start, "windowEnd": cutoff,
        "featureCutoffAt": cutoff, "messages": ordered, "inputSnapshotHash": digest([fence, refs, cutoff]),
        "sourceWatermark": int(tx.get("control/sequences/cognitiveEvents", 0)),
        "coverage": {"status": "partial", "inspectedEvents": inspected, "selectedMessages": len(ordered),
            "boundedSelection": len(indices) > 400 or len(messages) > 32, "excluded": excluded}}


@command
def save_assessment(snapshot, result, release_fingerprint, objective_signals):
    tx = current_state()
    subject = resolve_subject(snapshot.get("accountId"), user_id=snapshot.get("userId"),
                              user_generation=snapshot.get("userGeneration"))
    base = prefix(subject)
    if (subject != snapshot["subjectKey"] or int(tx.get(base + "revision", 0)) != snapshot["archiveRevision"]
            or tx.get(base + "privateErasureAt") != snapshot["privateErasureAt"]
            or not _preferences(subject)["assessmentEnabled"]
            or _preferences(subject)["version"] != snapshot["preferenceVersion"]):
        raise StateConflict("评估期间发生账号变更、删除或保留期清理，结果已丢弃")
    # Only machine-constructed signals/results; raw model input is never cached.
    if result.get("status") not in {"observed", "insufficient_evidence", "not_available", "conflicting_evidence"}:
        raise ValueError("评估结果状态无效")
    if any(not isinstance(item, dict) or item.get("authority") != "objective_outcome"
            for item in objective_signals):
        raise ValueError("客观评估信号格式无效")
    from app.core.config import settings
    preferences = _preferences(subject)
    signals = [*result.get("signals", []), *objective_signals]
    for signal in signals:
        if not isinstance(signal, dict):
            raise ValueError("评估信号格式无效")
        signal_kind = "emotion" if signal.get("signalType") == "weak_emotion" else "objective"
        signal_id = signal.get("signalId") or signal.get("outcomeId")
        if not isinstance(signal_id, str) or not signal_id or len(signal_id) > 128:
            raise ValueError("评估信号标识无效")
        occurred = timestamp(signal.get("occurredAt"))
        expires = (datetime.fromisoformat(occurred) + timedelta(days=settings.cognitive_archive_retention_days)).isoformat()
        key = assessment_prefix(subject) + "signals/" + expires + "/" + signal_kind + "/" + signal_id
        previous = tx.get(key)
        if previous and signal_kind == "objective":
            signal = {**signal, "availableAt": previous["signal"]["availableAt"],
                "disclosedAt": previous["signal"]["disclosedAt"]}
        value = {"schemaVersion": 1, "signalId": signal_id, "signalKind": signal_kind,
            "revision": (previous["revision"] + 1) if previous else 1, "expiresAt": expires,
            "firstObservedAt": previous["firstObservedAt"] if previous else now(),
            "generatedAt": now(), "policyVersion": POLICY, "releaseFingerprint": release_fingerprint,
            "trainingEligible": preferences["trainingAllowed"],
            "trainingAuthorizationVersion": preferences.get("trainingAuthorizationVersion"),
            "signal": signal}
        tx.put(key, value)
    record = {"subjectKey": subject, "policyVersion": POLICY, "resultType": "assessment_snapshot",
        "releaseFingerprint": release_fingerprint, "preferenceVersion": snapshot["preferenceVersion"],
        "windowStart": snapshot["windowStart"],
        "windowEnd": snapshot["windowEnd"], "featureCutoffAt": snapshot["featureCutoffAt"],
        "inputSnapshotHash": snapshot["inputSnapshotHash"], "archiveRevision": snapshot["archiveRevision"],
        "privateErasureAt": snapshot["privateErasureAt"], "sourceWatermark": snapshot["sourceWatermark"],
        "generatedAt": now(), "expiresAt": (datetime.fromisoformat(now()) + timedelta(minutes=15)).isoformat(),
        "coverage": snapshot["coverage"], "emotion": result,
        "objectiveSignals": objective_signals, "calibrated": False}
    tx.put(assessment_prefix(subject) + "latest", record)
    return {"saved": True, "inputSnapshotHash": snapshot["inputSnapshotHash"]}


@command
def emotion_projection(account_id, release_fingerprint, model_approved, *, user_id=None, user_generation=None):
    subject = resolve_subject(account_id, user_id=user_id, user_generation=user_generation)
    enabled = _preferences(subject)["emotionEnabled"]
    record = current_state().get(assessment_prefix(subject) + "latest")
    if not _preferences(subject)["assessmentEnabled"]:
        return {"status": "disabled", "message": "开启个人学习评估后，可单独开启情绪观察。",
            "observations": [], "enabled": False, "available": model_approved}
    if not model_approved:
        return {"status": "not_available", "message": "情绪观察仍在验证，暂时无法判断。", "observations": [], "enabled": enabled, "available": False}
    if not enabled:
        return {"status": "disabled", "message": "开启后，系统会依据你本人的近期表达生成私人的情绪观察。",
            "observations": [], "enabled": False, "available": True}
    if (not record or record["expiresAt"] <= now() or record.get("releaseFingerprint") != release_fingerprint
            or record.get("preferenceVersion") != _preferences(subject)["version"]
            or record.get("archiveRevision") != int(current_state().get(prefix(subject) + "revision", 0))
            or record.get("privateErasureAt") != current_state().get(prefix(subject) + "privateErasureAt")):
        return {"status": "insufficient_evidence", "message": "近期表达信息不足，暂时无法判断。", "observations": [], "enabled": True, "available": True}
    result = record["emotion"]
    if result["status"] != "observed":
        return {"status": result["status"], "message": "近期表达存在不同变化，暂不形成确定判断。" if result["status"] == "conflicting_evidence"
            else "近期表达信息不足，暂时无法判断。", "observations": [], "enabled": True, "available": True}
    # Strict allowlist: no signal IDs, source references, spans, raw text or scores.
    return {"status": "observed", "message": "这些是近期表达的观察，不能代表持续的心理状态。", "enabled": True, "available": True,
        "windowStart": record["windowStart"], "windowEnd": record["windowEnd"],
        "observations": [{"label": EMOTIONS[d["dimension"]][0], "summary": "近期有" + EMOTIONS[d["dimension"]][0] + "的表达。"}
            for d in result.get("dimensions", []) if d.get("observed") is True]}
