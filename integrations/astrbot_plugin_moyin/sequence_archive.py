"""Independent durable chat archive delivery; never uses the reflection window.

Only an identity verified for this receipt may own an event. A later binding
lookup must never reassign a queued message to the currently bound account.
"""
from __future__ import annotations

import asyncio
import dataclasses
import datetime as dt
import enum
import hashlib
import json
import math
import os
import re
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlsplit, urlunsplit

from .client import MoyinApiError, SenderContext

VERSION = "moyin-sequence-1"
_SECRET = re.compile(r"^(?:.*(?:password|passwd|secret|api_?key|authorization|cookie|signature)|(?:access|refresh|auth|session|sso|id)[_-]?token|token|binding_?code|pairing_?code|bindCode|ssoCode)$", re.I)
_PRIVATE_THOUGHT = re.compile(r"^(?:reasoning(?:_content|Content|_delta)?|chain_of_thought|thoughts?|thinking)$", re.I)
_URL = re.compile(r"https?://[^\s<>\"']+")
_CODE = re.compile(r"((?:/moyin\s+(?:bind|notify|pair)\s+)|(?:(?:绑定码|配对码|验证码|密码)\s*(?:是|为|[:：=])?\s*))[A-Za-z0-9_-]{4,}", re.I)


def now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


def _url(value: str) -> str:
    try:
        parsed = urlsplit(value)
        signed = any(re.search(r"token|signature|credential|access.?key|^key$|^code$|^sig$", key, re.I)
                     for key, _ in parse_qsl(parsed.query + "&" + parsed.fragment))
        if parsed.username or parsed.password or signed:
            host = parsed.netloc.rsplit("@", 1)[-1]
            return urlunsplit((parsed.scheme, host, parsed.path, "", ""))
    except ValueError:
        return "[invalid_url]"
    return value


def safe_snapshot(value: Any) -> Any:
    """Keep available unknown fields, marking cycles and unsupported values.

    Credentials and unpublished reasoning are excluded before any local disk
    write. Binary content is represented by hash/size; media stays in its
    original attachment store, never copied into a JSON base64 blob.
    """
    active: set[int] = set()

    def convert(item: Any, key: str = "") -> Any:
        if _SECRET.search(key):
            return {"excluded": "credential"}
        if _PRIVATE_THOUGHT.match(key):
            return {"excluded": "unpublished_reasoning"}
        if item is None or isinstance(item, (bool, int)):
            return item
        if isinstance(item, float):
            return item if math.isfinite(item) else {"unavailable": "non_finite_number"}
        if isinstance(item, str):
            if item.lstrip().startswith(("{", "[")):
                try:
                    parsed = json.loads(item)
                except (ValueError, RecursionError):
                    pass
                else:
                    return {"format": "json_text", "value": convert(parsed)}
            text = _CODE.sub(lambda m: m.group(1) + "[credential_excluded]", item)
            text = re.sub(r"(?i)\b(?:Bearer\s+)[A-Za-z0-9._~+/-]+=*", "Bearer [credential_excluded]", text)
            text = re.sub(r"(?i)((?:api[_-]?key|access[_-]?token|password|secret|authorization)\s*[:=]\s*)[^\s,;]+", lambda m: m.group(1) + "[credential_excluded]", text)
            if text.startswith("data:") and ";base64," in text:
                return {"excluded": "embedded_binary", "sha256": hashlib.sha256(text.encode()).hexdigest(), "sizeCharacters": len(text)}
            if key in {"data", "b64_json", "base64", "audio_data", "image_data"} and len(text) > 256 and re.fullmatch(r"[A-Za-z0-9+/=\r\n]+", text):
                return {"excluded": "embedded_binary", "sha256": hashlib.sha256(text.encode()).hexdigest(), "sizeCharacters": len(text)}
            return _URL.sub(lambda m: _url(m.group(0)), text)
        if isinstance(item, bytes):
            return {"excluded": "binary", "sha256": hashlib.sha256(item).hexdigest(), "sizeBytes": len(item)}
        if isinstance(item, (dt.datetime, dt.date)):
            return item.isoformat()
        if isinstance(item, enum.Enum):
            return convert(item.value, key)
        if isinstance(item, Path):
            return str(item)
        if callable(item):
            return {"unavailable": "callable", "type": type(item).__name__}
        ref = id(item)
        if ref in active:
            return {"unavailable": "cyclic_reference", "type": type(item).__name__}
        active.add(ref)
        try:
            if isinstance(item, dict):
                if item.get("thought") is True or item.get("type") in ("thinking", "redacted_thinking", "reasoning", "reasoning_text", "reasoning_delta"):
                    return {"excluded": "unpublished_reasoning", "type": item.get("type")}
                return {str(k): convert(v, str(k)) for k, v in item.items()}
            if isinstance(item, (list, tuple, set)):
                return [convert(v) for v in item]
            if dataclasses.is_dataclass(item):
                return {f.name: convert(getattr(item, f.name), f.name) for f in dataclasses.fields(item)}
            # Pydantic raw messages/components include provider extension fields.
            dump = getattr(item, "model_dump", None)
            if callable(dump):
                try:
                    return convert(dump(mode="python"))
                except Exception:
                    pass
            if hasattr(item, "__dict__"):
                return {str(k): convert(v, str(k)) for k, v in vars(item).items() if not str(k).startswith("_")}
            return {"unavailable": "unsupported_object", "type": type(item).__name__}
        finally:
            active.remove(ref)

    return convert(value)


def _sync_dir(path: Path) -> None:
    if os.name != "nt":
        fd = os.open(path, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _write(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.parent.is_symlink() or path.is_symlink():
        raise OSError("archive queue path cannot be a symlink")
    tmp = path.with_suffix(".tmp-" + uuid.uuid4().hex)
    try:
        with tmp.open("x", encoding="utf-8", newline="\n") as stream:
            os.chmod(tmp, 0o600)
            json.dump(payload, stream, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
        _sync_dir(path.parent)
    finally:
        tmp.unlink(missing_ok=True)


class SequenceArchive:
    """One fsync'd immutable envelope per receipt, acknowledged by event ID."""

    def __init__(self, client: Any, path: Path, report_error: Any):
        self.client, self.path, self.report_error = client, path, report_error
        self._available = False
        try:
            self.path.mkdir(parents=True, exist_ok=True)
            if self.path.is_symlink():
                raise OSError("sequence queue cannot be a symlink")
            self._available = True
        except OSError:
            self.report_error("认知序列队列不可用，聊天业务继续，采集覆盖未确认。")
        self._task: asyncio.Task | None = None
        self._wake = asyncio.Event()
        self._closed = False

    def start(self) -> None:
        if not self._available:
            return
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run(), name="moyin-sequence-delivery")

    def failure(self, reason: str, *, ref: str = "") -> None:
        self.report_error("认知序列采集异常：" + reason)
        if not self._available:
            return
        try:
            _write(self.path / "coverage.json", {"status": "partial", "lastFailureAt": now(), "reason": reason, "reference": ref})
        except OSError:
            # A full disk cannot persist a disk-failure marker; keep an explicit
            # process log without including message content or credentials.
            self.report_error("认知序列异常状态无法落盘，请检查磁盘容量。")

    def capture(self, sender: SenderContext, identity: dict[str, Any], event_type: str,
                payload: Any, *, context: dict[str, Any] | None = None,
                occurred_at: str | None = None, actor: str = "system",
                metadata: dict[str, Any] | None = None, event_id: str | None = None) -> str | None:
        if not all(identity.get(k) for k in (
            "moyinUserId", "moyinUserGeneration", "bindingId", "boundAt", "bindingGeneration",
        )):
            return None
        if not self._available:
            self.report_error("认知序列未持久化：本地队列不可用。")
            return None
        if self._blocked(identity):
            return None
        item_id = event_id or "chat-" + uuid.uuid4().hex
        try:
            event = {
                "eventId": item_id, "eventType": event_type, "occurredAt": occurred_at or now(),
                "timeBasis": "collector_observed", "source": {"system": "astrbot", "recordId": item_id, "collectorVersion": VERSION, "backfilled": False},
                "actor": {"role": actor}, "context": safe_snapshot(context or {}),
                "payload": safe_snapshot(payload) if isinstance(payload, dict) else {"value": safe_snapshot(payload)}, "metadata": safe_snapshot(metadata or {}),
                "sourceMetadata": {"platform": self.client.platform, "adapterId": self.client.adapter_id, "channelId": sender.channel_id},
                "quality": {"coverage": "unverified", "deliveryGuarantee": "adapter_return_is_not_recipient_receipt"},
            }
        except Exception as exc:
            self.failure(type(exc).__name__ + ": serialization failed", ref=item_id)
            return None
        envelope = {
            "sender": {"userId": sender.user_id, "channelId": sender.channel_id},
            "identity": {k: identity.get(k) for k in (
                "moyinUserId", "moyinUserGeneration", "subjectKey",
                "bindingId", "boundAt", "bindingGeneration",
            )},
            "createdAt": now(), "events": [event],
        }
        try:
            digest = hashlib.sha256(item_id.encode()).hexdigest()
            _write(self.path / (digest + ".json"), envelope)
            self.start()
            self._wake.set()
            return item_id
        except Exception as exc:
            self.failure(type(exc).__name__ + ": durable enqueue failed", ref=item_id)
            return None

    def _body(self, envelope: dict[str, Any], events: list[dict[str, Any]]) -> dict[str, Any]:
        identity = envelope["identity"]
        return {"bindingId": identity["bindingId"], "expectedBoundAt": identity["boundAt"],
                "bindingGeneration": identity.get("bindingGeneration"), "events": events}

    def _blocked(self, identity: dict[str, Any]) -> bool:
        digest = hashlib.sha256(str(identity.get("bindingId", "")).encode()).hexdigest()
        return (self.path / "deletion-barriers" / (digest + ".json")).exists()

    async def _deliver(self, path: Path) -> None:
        if path.is_symlink():
            raise ValueError("symlink queue entry")
        envelope = json.loads(path.read_text(encoding="utf-8"))
        if self._blocked(envelope["identity"]):
            path.unlink()
            _sync_dir(path.parent)
            return
        sender = SenderContext(envelope["sender"]["userId"], envelope["sender"]["channelId"])
        # Never resolve me() here: the persisted binding is authoritative for
        # retry. The server reauthorizes this exact generation atomically.
        for event in envelope["events"]:
            serialized = json.dumps(event, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
            batches = [event]
            if len(json.dumps(self._body(envelope, batches), ensure_ascii=False).encode()) > 800_000:
                # A fixed character limit is safe under worst-case UTF-8 and
                # JSON quoting; every request remains below 1 MiB.
                digest = hashlib.sha256(serialized.encode("utf-8")).hexdigest()
                chunks = [serialized[i:i + 80_000] for i in range(0, len(serialized), 80_000)]
                batches = [{
                    "eventId": event["eventId"] + ":fragment:" + str(index), "eventType": "archive.fragment",
                    "occurredAt": event["occurredAt"], "timeBasis": "collector_observed", "source": event["source"],
                    "actor": {"role": "system"}, "context": event["context"],
                    "payload": {"fragmentId": event["eventId"], "index": index, "total": len(chunks), "contentHash": digest, "data": chunk},
                } for index, chunk in enumerate(chunks)]
            for batch in batches:
                response = await self.client._request("POST", "/api/bot/student/sequence-events", sender,
                                                      json=self._body(envelope, [batch]))
                acked = (response or {}).get("accepted", []) + (response or {}).get("duplicates", [])
                if batch["eventId"] not in acked:
                    raise ValueError("archive acknowledgement missing")
        path.unlink()
        _sync_dir(path.parent)

    async def _run(self) -> None:
        delay = 1
        while not self._closed:
            failed = False
            self._wake.clear()
            for path in sorted(self.path.glob("*.json")):
                if path.name == "coverage.json":
                    continue
                try:
                    await self._deliver(path)
                except asyncio.CancelledError:
                    raise
                except MoyinApiError as exc:
                    failed = True
                    status = getattr(exc, "status_code", None)
                    if status in {403, 409, 422}:
                        # A stale identity/conflicting ID must not block other
                        # accounts or be retried under a new binding.
                        target = self.path / "quarantine" / path.name
                        target.parent.mkdir(parents=True, exist_ok=True)
                        os.replace(path, target)
                        _sync_dir(target.parent)
                        self.failure("binding/schema/conflict rejected; isolated", ref=path.stem)
                    else:
                        self.failure("delivery unavailable; queued for retry", ref=path.stem)
                        break
                except (OSError, ValueError, KeyError, TypeError):
                    failed = True
                    self.failure("queue or acknowledgement invalid; retained", ref=path.stem)
                    break
            delay = min(60, delay * 2) if failed else 5
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=delay)
            except TimeoutError:
                pass

    async def close(self) -> None:
        self._closed = True
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass


class ChatSequenceObserver:
    """Collect plugin-observable lifecycle without changing business outcomes."""

    def __init__(self, plugin: Any, archive: SequenceArchive):
        self.plugin, self.archive = plugin, archive
        self._timers: set[asyncio.Task] = set()

    def matches(self, event: Any) -> bool:
        try:
            return bool(event.get_platform_name() == self.plugin.client.platform
                        and event.is_private_chat()
                        and (not self.plugin.client.adapter_id or event.get_platform_id() == self.plugin.client.adapter_id))
        except (AttributeError, TypeError):
            return False

    def before_preprocess(self, event: Any) -> None:
        if not self.matches(event) or hasattr(event, "_moyin_archive_received_at"):
            return
        event._moyin_archive_received_at = now()
        event._moyin_archive_receipt_id = "receipt-" + uuid.uuid4().hex
        try:
            event._moyin_archive_before = safe_snapshot({
                "message": getattr(event, "message_obj", None),
                "message_str": getattr(event, "message_str", ""),
                "platformMetadata": getattr(event, "platform_meta", None),
            })
        except (ValueError, RecursionError, TypeError):
            event._moyin_archive_before = {"unavailable": "serialization_failed"}
            self.archive.failure("preprocess snapshot unavailable", ref=event._moyin_archive_receipt_id)

    async def ensure(self, event: Any) -> bool:
        if hasattr(event, "_moyin_archive_resolved"):
            return event._moyin_archive_resolved is not None
        event._moyin_archive_resolved = None
        if not self.matches(event):
            return False
        self.before_preprocess(event)
        receipt_at = event._moyin_archive_received_at
        resolved = await self.plugin._bound_user(event)
        if resolved is None:
            # Do not retry identity later: a later bind could belong to a
            # different student. No unbound user's content is persisted.
            event._moyin_archive_before = None
            self.archive.failure("receipt identity unavailable; not attributed", ref=event._moyin_archive_receipt_id)
            return False
        sender, identity = resolved
        try:
            bound_at = dt.datetime.fromisoformat(str(identity["boundAt"]).replace("Z", "+00:00"))
            received = dt.datetime.fromisoformat(receipt_at)
            if bound_at.tzinfo is None:
                bound_at = bound_at.replace(tzinfo=dt.timezone.utc)
            if bound_at > received:
                raise ValueError("binding starts after receipt")
        except (KeyError, ValueError, TypeError):
            event._moyin_archive_before = None
            self.archive.failure("binding time unavailable or newer than receipt; not attributed", ref=event._moyin_archive_receipt_id)
            return False
        context = {
            "receiptId": event._moyin_archive_receipt_id,
            "receivedAt": receipt_at,
            "messageId": str(getattr(getattr(event, "message_obj", None), "message_id", "") or ""),
            "umo": str(getattr(event, "unified_msg_origin", "") or ""),
            "adapterId": event.get_platform_id(),
            "traceId": str(getattr(getattr(event, "trace", None), "trace_id", "") or ""),
        }
        manager = getattr(self.plugin.context, "conversation_manager", None)
        try:
            if manager and context["umo"]:
                context["conversationId"] = await manager.get_curr_conversation_id(context["umo"])
        except Exception:
            context["conversationIdUnavailable"] = True
        event._moyin_archive_resolved = (sender, dict(identity), context)
        self.record(event, "chat.received", {
            "original": event._moyin_archive_before,
            "originalTimestamp": getattr(getattr(event, "message_obj", None), "timestamp", None),
            "captureBoundary": "waking_check_before_STT_not_platform_wire",
            "preIdentityCrashWindow": True,
        }, actor="student", occurred_at=receipt_at)
        event._moyin_archive_before = None
        self.record(event, "chat.preprocessed", {"message": getattr(event, "message_obj", None), "message_str": getattr(event, "message_str", "")}, actor="student")
        self._wrap_send(event)
        timer = asyncio.create_task(self._terminal_unknown(event), name="moyin-sequence-terminal")
        self._timers.add(timer)
        timer.add_done_callback(self._timers.discard)
        return True

    def record(self, event: Any, event_type: str, payload: Any, *, actor: str = "system", occurred_at: str | None = None) -> None:
        resolved = getattr(event, "_moyin_archive_resolved", None)
        if resolved:
            sender, identity, context = resolved
            self.archive.capture(sender, identity, event_type, payload, context=context, actor=actor, occurred_at=occurred_at)

    async def _terminal_unknown(self, event: Any) -> None:
        await asyncio.sleep(300)
        self.record(event, "chat.observation.closed", {
            "status": "observation_window_elapsed", "sendObserved": bool(getattr(event, "_moyin_archive_send_seen", False)),
            "terminalStatus": "unknown", "reason": "plugin_has_no_pipeline_finally_hook_or_recipient_receipt",
        })

    def _wrap_send(self, event: Any) -> None:
        if getattr(event, "_moyin_archive_send_wrapped", False):
            return
        event._moyin_archive_send_wrapped = True
        send = event.send
        streaming = event.send_streaming

        async def observed_send(message: Any, *args: Any, **kwargs: Any) -> Any:
            attempt = "send-" + uuid.uuid4().hex
            event._moyin_archive_send_seen = True
            self.record(event, "chat.send.attempt", {"attemptId": attempt, "message": message}, actor="assistant")
            try:
                result = await send(message, *args, **kwargs)
            except BaseException as exc:
                self.record(event, "chat.send.failed", {"attemptId": attempt, "status": "cancelled" if isinstance(exc, asyncio.CancelledError) else "exception", "errorType": type(exc).__name__, "delivery": "unknown"})
                raise
            self.record(event, "chat.send.returned", {"attemptId": attempt, "result": result, "delivery": "not_confirmed"})
            return result

        async def observed_stream(generator: Any, *args: Any, **kwargs: Any) -> Any:
            attempt = "stream-" + uuid.uuid4().hex
            event._moyin_archive_send_seen = True
            self.record(event, "chat.send.attempt", {"attemptId": attempt, "streaming": True}, actor="assistant")
            index = 0

            async def observed_chunks():
                nonlocal index
                async for chunk in generator:
                    # Preserve every public chunk, not only AstrBot's bounded
                    # trace outline. Explicit reasoning chunks are excluded.
                    kind = getattr(chunk, "type", None)
                    self.record(event, "chat.stream.chunk", {
                        "attemptId": attempt, "index": index, "chunk": {"excluded": "unpublished_reasoning"} if kind == "reasoning" else chunk,
                    }, actor="assistant")
                    index += 1
                    yield chunk

            try:
                result = await streaming(observed_chunks(), *args, **kwargs)
            except BaseException as exc:
                self.record(event, "chat.send.failed", {"attemptId": attempt, "chunksObserved": index, "errorType": type(exc).__name__, "delivery": "unknown"})
                raise
            self.record(event, "chat.send.returned", {"attemptId": attempt, "chunksObserved": index, "result": result, "delivery": "not_confirmed"})
            return result

        event.send = observed_send
        event.send_streaming = observed_stream

    async def close(self) -> None:
        timers = tuple(self._timers)
        for timer in timers:
            timer.cancel()
        if timers:
            await asyncio.gather(*timers, return_exceptions=True)
