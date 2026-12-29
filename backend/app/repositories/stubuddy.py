"""Student web conversations and Memory Session sources in the JSON owner."""
from __future__ import annotations

import logging
import secrets
import uuid
from datetime import UTC, datetime, timedelta

from app.core.extension_state import (
    StateConflict,
    StateUnavailable,
    command,
    current_state,
    subject_key,
)
from app.repositories import cognitive_sequence
from app.repositories import memory_agent_queries as queries
from app.repositories.student_reflection import DIAGNOSTIC, SENSITIVE

MAX_TURNS = 24
MAX_EPISODES = 64
MAX_EPISODE_TURNS = 32
IDLE_SECONDS = 1800
LEASE_SECONDS = 120
_COMMAND_OR_LINK = cognitive_sequence.CHAT_COMMAND_OR_LINK
logger = logging.getLogger(__name__)


def _base(subject):
    return f"subjects/{subject}/stubuddy/"


def _identity(account_id, expected=None, *, user_id=None, user_generation=None):
    try:
        if user_id is not None or user_generation is not None:
            from app.repositories.users import resolve_user_subject
            if not user_id or not user_generation:
                raise ValueError("incomplete user identity")
            subject = resolve_user_subject(user_id, user_generation)["subjectKey"]
            if int(subject.split(":", 2)[1]) != int(account_id):
                raise ValueError("account adapter changed")
        else:
            subject = subject_key("student", account_id)
    except (ValueError, KeyError, TypeError) as exc:
        raise StateConflict("用户账号已变化，请重新登录") from exc
    if expected is not None and subject != expected:
        raise StateConflict("用户账号已变化，请刷新后重试")
    return subject


def _capture_allowed(subject):
    return bool(current_state().get(f"subjects/{subject}/profile", {}).get("enabled", True))


@command(read_only=True)
def personalization_allowed(account_id, *, user_id=None, user_generation=None):
    return _capture_allowed(_identity(account_id, user_id=user_id, user_generation=user_generation))


def _capture_enabled(subject):
    return (_capture_allowed(subject)
            and current_state().get(_base(subject) + "settings", {}).get("captureEnabled", True) is not False)


def _wecom_binding(subject):
    matches = [
        (key.removeprefix("bindings/"), binding)
        for key, binding in current_state().scan("bindings/")
        if binding.get("subjectKey") == subject and binding.get("status") == "active"
        and binding.get("platform") == "wecom_ai_bot"
    ]
    return matches[0] if len(matches) == 1 else (None, {})


def _continuation(subject):
    if not _capture_allowed(subject):
        return False, None, {}
    binding_id, binding = _wecom_binding(subject)
    if not binding_id or not binding.get("generation"):
        return False, None, {}
    preference = current_state().get(_base(subject) + "settings", {}).get("continuation")
    if preference is False:
        return True, None, binding
    if (isinstance(preference, dict) and preference.get("bindingId") == binding_id
            and preference.get("bindingGeneration") == binding["generation"]):
        return True, preference, binding
    return True, None, binding


@command(read_only=True)
def continuation_context(account_id, direction, expected_subject=None, expected_binding_id=None,
                         before=None, expected_binding_generation=None, *, user_id=None, user_generation=None):
    subject = _identity(account_id, expected_subject, user_id=user_id, user_generation=user_generation)
    _, consent, binding = _continuation(subject)
    if not consent:
        return []
    tx = current_state()
    row = tx.get(_base(subject) + "conversation")
    if not row:
        logger.warning("StuBuddy cross-channel context unavailable because there is no active conversation")
        return []
    try:
        ceiling = min(queries._time(before), datetime.now(UTC)) if before else datetime.now(UTC)
        bounds = [ceiling - timedelta(seconds=IDLE_SECONDS)]
        for value in (consent["enabledAt"], binding["boundAt"], row["createdAt"],
                      tx.get(f"subjects/{subject}/sequence/privateErasureAt")):
            if value:
                bounds.append(queries._time(value))
        floor = max(bounds)
        if direction == "web":
            return cognitive_sequence.recent_wecom_student_messages(
                subject, binding, since=floor.isoformat(), before=ceiling.isoformat(), limit=4,
            )
        elif (direction == "wecom" and expected_binding_id == consent["bindingId"]
                and expected_binding_generation == consent["bindingGeneration"]):
            eligible = {}
            for turn in row.get("turns", []):
                if not turn.get("crossChannelEnabled"):
                    continue
                at = queries._time(turn["receivedAt"])
                message = turn.get("message")
                if (floor < at < ceiling and isinstance(message, str) and message.strip()
                        and not _COMMAND_OR_LINK.search(message)
                        and not SENSITIVE.search(message) and not DIAGNOSTIC.search(message)):
                    request_id = turn["reply"].get("requestId")
                    if isinstance(request_id, str):
                        eligible[request_id] = (at, request_id, message.strip()[:500])
            return [{"id": event_id, "text": message}
                    for _, event_id, message in sorted(eligible.values())[-4:]]
        else:
            return []
    except (OSError, ValueError, KeyError, TypeError, StateUnavailable, queries.MemoryAccessError) as error:
        logger.warning("StuBuddy cross-channel context read skipped (%s)", type(error).__name__)
        return []


@command(read_only=True)
def continuation_status(account_id, expected_binding_id=None, expected_binding_generation=None, *,
                        user_id=None, user_generation=None):
    subject = _identity(account_id, user_id=user_id, user_generation=user_generation)
    _, consent, _ = _continuation(subject)
    return bool(consent and consent.get("bindingId") == expected_binding_id
                and consent.get("bindingGeneration") == expected_binding_generation)


def _new():
    return {"conversationId": uuid.uuid4().hex, "revision": 1, "createdAt": queries.now(),
            "turns": [], "episodeId": None, "pending": None, "sourceCapacityReached": False}


def _conversation(subject):
    tx = current_state()
    key = _base(subject) + "conversation"
    row = tx.get(key)
    cutoff = tx.get(f"subjects/{subject}/sequence/privateErasureAt")
    if row is None or cutoff and row["createdAt"] <= cutoff:
        row = _new()
        tx.put(key, row)
    return row


def _check(row, conversation_id, revision):
    if row["conversationId"] != conversation_id or row["revision"] != revision:
        raise StateConflict("StuBuddy 对话已更新，请重新读取")


def _history(turns, context):
    history = []
    size = 0
    for turn in reversed(turns):
        if turn["context"] != context:
            continue
        reply = turn["reply"]
        if (SENSITIVE.search(turn["message"]) or DIAGNOSTIC.search(turn["message"])
                or SENSITIVE.search(reply["answer"]) or DIAGNOSTIC.search(reply["answer"])):
            continue
        answer = (reply["answer"][:2000] if reply.get("historyMode") == "ordinary"
                  else "请重新查询当前业务或个人记忆来源。")
        pair = [{"role": "user", "content": turn["message"]},
                {"role": "assistant", "content": answer}]
        cost = len(turn["message"]) + len(answer)
        if size + cost > 8000 or len(history) >= 8:
            break
        history[0:0] = pair
        size += cost
    return history


@command
def read_conversation(account_id, *, user_id=None, user_generation=None):
    subject = _identity(account_id, user_id=user_id, user_generation=user_generation)
    row = _conversation(subject)
    allowed, consent, _ = _continuation(subject)
    return {**row, "pending": None, "subjectKey": subject, "captureEnabled": _capture_enabled(subject),
            "captureAllowed": _capture_allowed(subject), "continuationAllowed": allowed,
            "continuationEnabled": consent is not None}


@command
def begin_turn(account_id, conversation_id, revision, request_id, message, context, selected_text, *,
               user_id=None, user_generation=None):
    subject = _identity(account_id, user_id=user_id, user_generation=user_generation)
    row = _conversation(subject)
    fingerprint = queries.digest([message, context, selected_text])
    prior = next((turn for turn in row["turns"] if turn["reply"]["requestId"] == request_id), None)
    if prior is not None and row["conversationId"] == conversation_id:
        if prior["requestFingerprint"] != fingerprint:
            raise StateConflict("相同请求编号不能用于不同问题")
        return {"replay": True, "subjectKey": subject}
    _check(row, conversation_id, revision)
    if request_id in row.get("recentRequestIds", []):
        raise StateConflict("此请求已处理，请重新发起")
    pending = row.get("pending")
    if pending and pending["expiresAt"] > queries.now():
        raise StateConflict("StuBuddy 正在处理上一条消息，请稍后重试")
    lease = secrets.token_hex(16)
    history = _history(row["turns"], context)
    row["pending"] = {"requestId": request_id, "fingerprint": fingerprint, "lease": lease, "history": history,
                      "expiresAt": (datetime.now(UTC) + timedelta(seconds=LEASE_SECONDS)).isoformat(),
                      "message": message, "context": context, "receivedAt": queries.now(),
                      "crossChannelEnabled": _continuation(subject)[1] is not None}
    current_state().put(_base(subject) + "conversation", row)
    return {"lease": lease, "subjectKey": subject, "history": history, "conversationId": conversation_id,
            "personalizationAllowed": _capture_allowed(subject),
            "continuationBefore": row["pending"]["receivedAt"] if row["pending"]["crossChannelEnabled"] else None}


def _close_episode(subject, row):
    ref = row.get("episodeId")
    if not ref:
        return
    key = _base(subject) + "sessions/" + ref
    source = current_state().get(key)
    if source is not None and not source["meta"]["chat"].get("closedAt"):
        source["meta"]["chat"]["closedAt"] = queries.now()
        current_state().put(key, source)


def _capture(subject, row, pending, public_subject=None):
    if not _capture_enabled(subject) or SENSITIVE.search(pending["message"]) or DIAGNOSTIC.search(pending["message"]):
        return
    tx = current_state()
    prefix = _base(subject) + "sessions/"
    source = tx.get(prefix + row["episodeId"]) if row.get("episodeId") else None
    at = pending["receivedAt"]
    idle = source and queries._time(at) - queries._time(source["events"][-1]["occurredAt"]) >= timedelta(seconds=IDLE_SECONDS)
    if public_subject is None:
        _, user, generation = subject.split(":", 2)
        public_subject = {"userId": user, "accountGeneration": generation}
    if (source is None or source["meta"]["chat"].get("closedAt") or idle
            or source["meta"]["subject"] != public_subject):
        _close_episode(subject, row)
        if len(tx.scan(prefix, limit=MAX_EPISODES)) >= MAX_EPISODES:
            row["sourceCapacityReached"] = True
            return
        ref = "stubuddy-" + uuid.uuid4().hex
        source = {"meta": {"recordType": "session_meta", "schemaVersion": 1, "sessionId": ref,
                    "sessionType": "stubuddy_chat", "subject": public_subject,
                    "purpose": "student_assistant", "status": "active", "createdAt": at,
                    "allowedUses": ["memory_extraction"], "chat": {"conversationId": row["conversationId"],
                    "boundary": "idle" if idle else "size" if source else "initial", "boundaryAt": at,
                    "previousEpisodeId": row.get("episodeId")}}, "events": []}
        row["episodeId"] = ref
        row["sourceCapacityReached"] = False
    events = source["events"]
    ref = source["meta"]["sessionId"]
    turn_id = queries.digest([row["conversationId"], pending["requestId"]])
    user_event_id = "stubuddy-user-" + turn_id
    user_actor = "user" if public_subject["userId"].startswith("u_") else "student"
    for actor, event_type, payload in (
        (user_actor, "chat.user_message", {"text": pending["message"]}),
        ("assistant", "chat.assistant_reply", {"replyToEventId": user_event_id, "deliveryStatus": "generated"}),
    ):
        events.append({"recordType": "session_event", "schemaVersion": 1, "sessionId": ref,
            "sessionType": "stubuddy_chat", "sessionSeq": len(events) + 1,
            "eventId": user_event_id if actor == user_actor else "stubuddy-reply-" + turn_id,
            "eventType": event_type, "actor": actor, "occurredAt": at, "recordedAt": queries.now(),
            "allowedUses": ["memory_extraction"] if actor == user_actor else [],
            "quality": {"sourceConfirmed": True, "time": "source"},
            "sourceRef": {"system": "moyin_stubuddy", "requestId": pending["requestId"],
                          "conversationId": row["conversationId"], "turnId": turn_id}, "payload": payload})
    tx.put(prefix + ref, source)
    if len(events) >= 2 * MAX_EPISODE_TURNS:
        _close_episode(subject, row)


@command
def finish_turn(account_id, expected_subject, conversation_id, revision, lease, reply, verification_key, memories,
                cross_channel=None, *, user_id=None, user_generation=None):
    subject = _identity(account_id, expected_subject, user_id=user_id, user_generation=user_generation)
    row = _conversation(subject)
    _check(row, conversation_id, revision)
    pending = row.get("pending")
    if pending is None or pending["lease"] != lease or pending["expiresAt"] <= queries.now():
        raise StateConflict("StuBuddy 请求已过期，请重新读取对话")
    if (cross_channel
            and continuation_context(account_id, "web", subject, before=pending["receivedAt"],
                                     user_id=user_id, user_generation=user_generation) != cross_channel):
        raise StateConflict("跨端对话来源已变化，请重新提问")
    if memories:
        from app.repositories.student_chat_memory import revalidate
        if not _capture_allowed(subject) or not revalidate(account_id, subject, memories,
                                                                  user_id=user_id, user_generation=user_generation):
            raise StateConflict("个人记忆已变化，请重新提问")
    _capture(subject, row, pending, {"userId": user_id, "accountGeneration": user_generation}
             if user_id is not None else None)
    row["revision"] += 1
    public = {**reply, "conversationId": conversation_id, "conversationRevision": row["revision"],
              "sourceCapacityReached": row["sourceCapacityReached"]}
    row["turns"] = [*row["turns"][-(MAX_TURNS - 1):], {"message": pending["message"], "reply": public,
        "context": pending["context"], "verificationKey": verification_key,
        "memoryFingerprints": memories, "requestFingerprint": pending["fingerprint"],
        "history": [item for item in pending["history"] if item["role"] == "user"][-2:],
        "receivedAt": pending["receivedAt"], "crossChannelEnabled": pending.get("crossChannelEnabled", False)}]
    row["recentRequestIds"] = [*row.get("recentRequestIds", [])[-(MAX_EPISODES * MAX_EPISODE_TURNS - 1):],
                               pending["requestId"]]
    row["pending"] = None
    current_state().put(_base(subject) + "conversation", row)
    return public


@command
def cancel_turn(account_id, expected_subject, conversation_id, lease, *, user_id=None, user_generation=None):
    subject = _identity(account_id, expected_subject, user_id=user_id, user_generation=user_generation)
    row = _conversation(subject)
    if row["conversationId"] == conversation_id and (row.get("pending") or {}).get("lease") == lease:
        row["pending"] = None
        current_state().put(_base(subject) + "conversation", row)


def _invalidate_sources(subject, references):
    tx = current_state()
    memories = tx.scan(f"subjects/{subject}/memories/")
    retained = {}
    for _, memory in memories:
        if memory.get("status") == "active":
            for ref in references.intersection(memory.get("sourceSessionRefs", [])):
                retained.setdefault(ref, set()).update(memory.get("evidenceRefs", []))
    discarded = references - retained.keys()
    for ref in discarded:
        tx.delete(_base(subject) + "sessions/" + ref)
    for ref, evidence in retained.items():
        key = _base(subject) + "sessions/" + ref
        source = tx.get(key)
        source["meta"]["chat"]["extractionDisabled"] = True
        for event in source["events"]:
            if event["eventId"] not in evidence:
                event.update(payload={}, allowedUses=[])
        tx.put(key, source)
    for key, memory in memories:
        if memory.get("status") == "proposed" and references.intersection(memory.get("sourceSessionRefs", [])):
            tx.put(key, {**memory, "content": "[cleared]", "status": "superseded", "updatedAt": queries.now()})
    for key, job in tx.scan(f"subjects/{subject}/memoryAgent/jobs/"):
        if job.get("status") in {"queued", "leased"} and references.intersection(job.get("scope", {}).get("authorizedSessionRefs", [])):
            job.update(status="cancelled", outcome="web_chat_cleared", cancelledAt=queries.now())
            for field in ("leaseToken", "leaseUntil", "workerId", "pendingCommit"):
                job.pop(field, None)
            tx.put(key, job)
    for key, validation in tx.scan(f"subjects/{subject}/memoryAgent/validations/"):
        if references.intersection(validation.get("sourceSessionRefs", [])):
            tx.delete(key)


@command
def reset_conversation(account_id, conversation_id, revision, action, capture_enabled=None, continuation_enabled=None, *,
                       user_id=None, user_generation=None):
    subject = _identity(account_id, user_id=user_id, user_generation=user_generation)
    row = _conversation(subject)
    _check(row, conversation_id, revision)
    if action not in {"new", "clear", "capture", "continuation"}:
        raise ValueError("无效的 StuBuddy 操作")
    settings_key = _base(subject) + "settings"
    if action == "continuation":
        allowed, consent, binding = _continuation(subject)
        if type(continuation_enabled) is not bool or continuation_enabled and not allowed:
            raise StateConflict("请先绑定企业微信并启用个人化")
        settings = current_state().get(settings_key, {})
        if continuation_enabled and consent is None:
            binding_id, _ = _wecom_binding(subject)
            settings["continuation"] = {
                "bindingId": binding_id, "bindingGeneration": binding["generation"],
                "enabledAt": queries.now(),
            }
        if not continuation_enabled:
            settings["continuation"] = False
        current_state().put(settings_key, settings)
        row.update(revision=row["revision"] + 1, pending=None)
        current_state().put(_base(subject) + "conversation", row)
        return subject
    if action == "capture":
        if type(capture_enabled) is not bool or capture_enabled and not _capture_allowed(subject):
            raise StateConflict("当前个人化设置不允许采集")
        if capture_enabled == _capture_enabled(subject) and _capture_allowed(subject):
            return subject
    _close_episode(subject, row)
    if action == "clear" or (action == "capture" and capture_enabled is False):
        sources = {key.rsplit("/", 1)[-1] for key, value in current_state().scan(_base(subject) + "sessions/")
                   if action == "capture" or value["meta"]["chat"]["conversationId"] == conversation_id}
        _invalidate_sources(subject, sources)
        current_state().checkpoint_requested = True
    if action == "clear":
        tx = current_state()
        for key, receipt in tx.scan("receipts/"):
            result = receipt.get("result")
            if subject in receipt.get("subjects", []) and isinstance(result, dict) and result.get("conversationId") == conversation_id:
                tx.delete(key)
    if action == "capture":
        current_state().put(settings_key, {**current_state().get(settings_key, {}), "captureEnabled": capture_enabled})
        row.update(revision=row["revision"] + 1, pending=None, episodeId=None, sourceCapacityReached=False)
    else:
        row = _new()
    current_state().put(_base(subject) + "conversation", row)
    return subject


def source_records(subject, session_ref):
    source = current_state().get(_base(subject) + "sessions/" + session_ref)
    if source is None or source["meta"].get("status") != "active":
        raise queries.MemoryAccessError("stale_reference")
    return source["meta"], source["events"], False


def authorize_source(subject, chat, *, retained_web_evidence):
    if not retained_web_evidence and (chat.get("extractionDisabled") or not _capture_enabled(subject)):
        raise queries.MemoryAccessError("stale_reference")


def can_confirm_memory(subject, memory):
    web_sources = [ref for ref in memory.get("sourceSessionRefs", []) if ref.startswith("stubuddy-")]
    if not web_sources or memory.get("status") == "active":
        return True
    if memory.get("status") != "proposed":
        return False
    try:
        for ref in web_sources:
            meta, _, _ = source_records(subject, ref)
            if meta.get("chat", {}).get("extractionDisabled"):
                return False
    except queries.MemoryAccessError:
        return False
    return True


def source_candidates(started_after):
    tx = current_state()
    result = []
    for key, value in tx.scan("subjects/", key_segment="/stubuddy/sessions/"):
        if len(result) >= 4096:
            break
        meta, events = value["meta"], value["events"]
        subject = key.split("/", 2)[1]
        if (not events or meta["createdAt"] < started_after or meta.get("status") != "active"
                or meta["chat"].get("extractionDisabled") or not _capture_enabled(subject)):
            continue
        if not meta["chat"].get("closedAt"):
            if queries._time(events[-1]["occurredAt"]) > datetime.now(UTC) - timedelta(seconds=IDLE_SECONDS):
                continue
            meta["chat"]["closedAt"] = queries.now()
            tx.put(key, value)
        result.append({"sessionRef": meta["sessionId"], "sessionType": "stubuddy_chat",
                       "meta": meta, "events": events, "subject": meta["subject"], "subjectKey": subject})
    return result


def erase_private(subject, cutoff):
    tx = current_state()
    for key, source in tx.scan(_base(subject) + "sessions/"):
        if source["meta"]["createdAt"] <= cutoff:
            tx.delete(key)
    row = tx.get(_base(subject) + "conversation")
    if row and row["createdAt"] <= cutoff:
        tx.delete(_base(subject) + "conversation")
