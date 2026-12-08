"""Student web conversations and Memory Session sources in the JSON owner."""
from __future__ import annotations

import os
import re
import secrets
import uuid
import logging
from datetime import UTC, datetime, timedelta

from app.core.extension_state import StateConflict, command, current_state, subject_key
from app.repositories import memory_agent_queries as queries
from app.repositories.student_reflection import DIAGNOSTIC, SENSITIVE

MAX_TURNS = 24
MAX_EPISODES = 64
MAX_EPISODE_TURNS = 32
IDLE_SECONDS = 1800
LEASE_SECONDS = 120
_COMMAND_OR_LINK = re.compile(r"^\s*(?:[/／]|moyin\b)|https?://|绑定码|配对码|\b(?:bind|pair)\s*code\b", re.I)
logger = logging.getLogger(__name__)


def _base(subject):
    return f"subjects/{subject}/stubuddy/"


def _identity(account_id, expected=None):
    try:
        subject = subject_key("student", account_id)
    except ValueError as exc:
        raise StateConflict("学生账号已变化，请重新登录") from exc
    if expected is not None and subject != expected:
        raise StateConflict("学生账号已变化，请刷新后重试")
    return subject


def _capture_allowed(subject):
    return bool(current_state().get(f"subjects/{subject}/profile", {}).get("enabled", True))


def _capture_enabled(subject):
    return _capture_allowed(subject) and current_state().get(_base(subject) + "settings", {}).get("captureEnabled", True)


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
    adapter_id = binding.get("platformId") or os.environ.get("MOYIN_MEMORY_CHAT_PLATFORM_ID", "").strip()
    allowed = bool(binding_id and adapter_id and binding.get("generation"))
    consent = current_state().get(_base(subject) + "settings", {}).get("continuation")
    active = (allowed and isinstance(consent, dict)
              and consent.get("bindingId") == binding_id
              and consent.get("bindingGeneration") == binding["generation"]
              and consent.get("adapterId") == adapter_id)
    return allowed, consent if active else None, binding


def _astrbot_events(subject, consent, binding):
    _, user, generation = subject.split(":", 2)
    owner = {"userId": user, "accountGeneration": generation}
    adapter_id = consent["adapterId"]
    chat = {"bindingId": consent["bindingId"], "bindingGeneration": consent["bindingGeneration"],
            "platformId": adapter_id, "messageType": "FriendMessage",
            "peerKey": queries.chat_peer(adapter_id, binding["externalUserId"])}
    root = queries.chat_root()
    directory = root / queries.chat_directory_key(owner, chat)
    if root.is_symlink() or directory.is_symlink() or not directory.is_dir():
        return []
    events = []
    recent = datetime.now(UTC).timestamp() - IDLE_SECONDS
    files = []
    for index, path in enumerate(directory.iterdir()):
        if index >= 4096:
            return []
        if (re.fullmatch(r"[a-f0-9]{64}\.jsonl", path.name)
                and not path.is_symlink() and path.is_file()):
            stat = path.stat()
            if stat.st_mtime >= recent:
                files.append((stat.st_mtime_ns, path))
    if len(files) > 8:
        return []
    for _, path in files:
        meta, rows, partial = queries._read_records(path, max_bytes=256 * 1024)
        if (partial or meta.get("recordType") != "session_meta" or meta.get("schemaVersion") != 1
                or meta.get("sessionId") != path.stem or meta.get("sessionType") != "astrbot_chat"
                or meta.get("subject") != owner or meta.get("purpose") != "student_assistant"
                or meta.get("status") != "active" or not isinstance(meta.get("chat"), dict)
                or any(meta["chat"].get(key) != value for key, value in chat.items())):
            return []
        for sequence, event in enumerate(rows, 1):
            source = event.get("sourceRef")
            if (event.get("recordType") != "session_event" or event.get("schemaVersion") != 1
                    or event.get("sessionId") != path.stem or event.get("sessionType") != "astrbot_chat"
                    or event.get("sessionSeq") != sequence or not queries._ref(event.get("eventId"))
                    or not isinstance(event.get("payload"), dict) or not isinstance(source, dict)
                    or source.get("system") != "astrbot"
                    or any(source.get(key) != value for key, value in chat.items())):
                return []
        events.extend(rows)
    return events


@command(read_only=True)
def continuation_context(account_id, direction, expected_subject=None, expected_binding_id=None,
                         before=None, expected_binding_generation=None, adapter_id=None):
    subject = _identity(account_id, expected_subject)
    _, consent, binding = _continuation(subject)
    if not consent:
        logger.warning("StuBuddy cross-channel context unavailable because consent is inactive")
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
            events = _astrbot_events(subject, consent, binding)
        elif (direction == "wecom" and expected_binding_id == consent["bindingId"]
                and expected_binding_generation == consent["bindingGeneration"]
                and adapter_id == consent["adapterId"]):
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
        withdrawn = {
            event["payload"].get("targetEventId")
            for event in events
            if event["eventType"] in {"chat.message_retracted", "chat.message_deleted", "chat.message_edited"}
        }
        eligible = {}
        for event in events:
            if (event["eventType"] != "chat.user_message" or event["actor"] != "student"
                    or event["eventId"] in withdrawn or not event["quality"]["sourceConfirmed"]
                    or event["quality"]["time"] != "source"
                    or "student_assistant" not in event.get("allowedUses", [])):
                continue
            at = queries._time(event["occurredAt"])
            if not floor < at < ceiling:
                continue
            message = event["payload"].get("text")
            if (not isinstance(message, str) or not message.strip()
                    or _COMMAND_OR_LINK.search(message) or SENSITIVE.search(message) or DIAGNOSTIC.search(message)):
                continue
            event_id = event["eventId"]
            original_id = event["sourceRef"].get("messageId", event_id)
            if isinstance(original_id, str):
                eligible[original_id] = (at, event_id, message.strip()[:500])
        return [{"id": event_id, "text": message} for _, event_id, message in sorted(eligible.values())[-4:]]
    except (OSError, ValueError, KeyError, TypeError, queries.MemoryAccessError) as error:
        logger.warning("StuBuddy cross-channel context read skipped (%s)", type(error).__name__)
        return []


@command(read_only=True)
def continuation_status(account_id, expected_binding_id=None, expected_binding_generation=None, adapter_id=None):
    subject = _identity(account_id)
    _, consent, _ = _continuation(subject)
    return bool(consent and consent.get("bindingId") == expected_binding_id
                and consent.get("bindingGeneration") == expected_binding_generation
                and consent.get("adapterId") == adapter_id)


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
def read_conversation(account_id):
    subject = _identity(account_id)
    row = _conversation(subject)
    allowed, consent, _ = _continuation(subject)
    return {**row, "pending": None, "subjectKey": subject, "captureEnabled": _capture_enabled(subject),
            "captureAllowed": _capture_allowed(subject), "continuationAllowed": allowed,
            "continuationEnabled": consent is not None}


@command
def begin_turn(account_id, conversation_id, revision, request_id, message, context, selected_text):
    subject = _identity(account_id)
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


def _capture(subject, row, pending):
    if not _capture_enabled(subject) or SENSITIVE.search(pending["message"]) or DIAGNOSTIC.search(pending["message"]):
        return
    tx = current_state()
    prefix = _base(subject) + "sessions/"
    source = tx.get(prefix + row["episodeId"]) if row.get("episodeId") else None
    at = pending["receivedAt"]
    idle = source and queries._time(at) - queries._time(source["events"][-1]["occurredAt"]) >= timedelta(seconds=IDLE_SECONDS)
    if source is None or source["meta"]["chat"].get("closedAt") or idle:
        _close_episode(subject, row)
        if len(tx.scan(prefix, limit=MAX_EPISODES)) >= MAX_EPISODES:
            row["sourceCapacityReached"] = True
            return
        ref = "stubuddy-" + uuid.uuid4().hex
        _, user, generation = subject.split(":", 2)
        source = {"meta": {"recordType": "session_meta", "schemaVersion": 1, "sessionId": ref,
                    "sessionType": "stubuddy_chat", "subject": {"userId": user, "accountGeneration": generation},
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
    for actor, event_type, payload in (
        ("student", "chat.user_message", {"text": pending["message"]}),
        ("assistant", "chat.assistant_reply", {"replyToEventId": user_event_id, "deliveryStatus": "generated"}),
    ):
        events.append({"recordType": "session_event", "schemaVersion": 1, "sessionId": ref,
            "sessionType": "stubuddy_chat", "sessionSeq": len(events) + 1,
            "eventId": user_event_id if actor == "student" else "stubuddy-reply-" + turn_id,
            "eventType": event_type, "actor": actor, "occurredAt": at, "recordedAt": queries.now(),
            "allowedUses": ["memory_extraction"] if actor == "student" else [],
            "quality": {"sourceConfirmed": True, "time": "source"},
            "sourceRef": {"system": "moyin_stubuddy", "requestId": pending["requestId"],
                          "conversationId": row["conversationId"], "turnId": turn_id}, "payload": payload})
    tx.put(prefix + ref, source)
    if len(events) >= 2 * MAX_EPISODE_TURNS:
        _close_episode(subject, row)


@command
def finish_turn(account_id, expected_subject, conversation_id, revision, lease, reply, verification_key, memories,
                cross_channel=None):
    subject = _identity(account_id, expected_subject)
    row = _conversation(subject)
    _check(row, conversation_id, revision)
    pending = row.get("pending")
    if pending is None or pending["lease"] != lease or pending["expiresAt"] <= queries.now():
        raise StateConflict("StuBuddy 请求已过期，请重新读取对话")
    if (cross_channel
            and continuation_context(account_id, "web", subject, before=pending["receivedAt"]) != cross_channel):
        raise StateConflict("跨端对话来源已变化，请重新提问")
    if memories:
        from app.repositories.student_chat_memory import revalidate
        if not _capture_allowed(subject) or not revalidate(account_id, subject, memories):
            raise StateConflict("个人记忆已变化，请重新提问")
    _capture(subject, row, pending)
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
def cancel_turn(account_id, expected_subject, conversation_id, lease):
    subject = _identity(account_id, expected_subject)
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
def reset_conversation(account_id, conversation_id, revision, action, capture_enabled=None, continuation_enabled=None):
    subject = _identity(account_id)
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
                "adapterId": binding.get("platformId") or os.environ["MOYIN_MEMORY_CHAT_PLATFORM_ID"].strip(),
                "enabledAt": queries.now(),
            }
        if not continuation_enabled:
            settings.pop("continuation", None)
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
    for key, value in tx.scan("subjects/student:", key_segment="/stubuddy/sessions/"):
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
                       "meta": meta, "events": events, "subject": meta["subject"]})
    return result


def erase_private(subject, cutoff):
    tx = current_state()
    for key, source in tx.scan(_base(subject) + "sessions/"):
        if source["meta"]["createdAt"] <= cutoff:
            tx.delete(key)
    row = tx.get(_base(subject) + "conversation")
    if row and row["createdAt"] <= cutoff:
        tx.delete(_base(subject) + "conversation")
