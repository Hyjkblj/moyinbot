"""Subject-scoped deterministic MemoryAgent reads inside the JSON owner.

Opaque references are looked up only in the host's allowlist. Cursors are signed
by a durable owner key and bind the job, filters and exact source snapshot.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import unicodedata
from contextlib import closing, nullcontext
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from app.core.database import get_connection
from app.core.extension_state import current_state, state_root, subject_key
from app.domain.form_fields import FormFieldConfigError, normalize_form_fields
from app.domain.memory_entity_graph import (
    EntityGraphError,
    taxonomy_snapshot,
    validate_taxonomy_scope,
)
from app.domain.memory_semantic_parts import normalize_predicate
from app.repositories import memory_flow_sessions, unified_memory_sources, users
from app.repositories.flow_roster import RosterAccessError, assert_student_roster_access

MAX_RESPONSE_BYTES = 32768
PAGE_SIZE = 20
MAX_LEDGER_BYTES = 64 * 1024 * 1024
_REF = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,255}\Z")
_TYPES = {"preference", "fact", "learning_event", "goal", "support_signal"}


class MemoryAccessError(Exception):
    """A public status, deliberately containing no backend path or identity."""

    def __init__(self, status: str, code: str | None = None):
        self.status = status
        self.code = code or status
        super().__init__(status)


def canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")


def digest(value: Any) -> str:
    return hashlib.sha256(canonical(value)).hexdigest()


def now() -> str:
    return datetime.now(UTC).isoformat()


def result(status: str, data: Any = None, *, issues=None, evidence_refs=None,
           source_versions=None, coverage=None, **extra) -> dict[str, Any]:
    value = {"status": status, "coverage": coverage or ("complete" if status == "ok" else "partial"),
             "evidenceRefs": sorted(set(evidence_refs or [])),
             "sourceVersions": sorted(set(source_versions or [])),
             "retryable": status in {"retryable", "unavailable"}}
    if data is not None:
        value["data"] = data
    if issues:
        value["issues"] = issues
    value.update(extra)
    return value


def _ref(value):
    return isinstance(value, str) and _REF.fullmatch(value) is not None


def _time(value):
    if not isinstance(value, str) or len(value) > 64:
        raise MemoryAccessError("invalid_request")
    try:
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is None:
            raise ValueError
        return parsed.astimezone(UTC)
    except ValueError as exc:
        raise MemoryAccessError("invalid_request") from exc


def authorize_scope(scope, *, connection=None) -> str:
    if not isinstance(scope, dict) or scope.get("taskKind") != "extract" or scope.get("purpose") != "memory_extraction":
        raise MemoryAccessError("forbidden")
    if not _ref(scope.get("taskId")) or not _ref(scope.get("operationId")):
        raise MemoryAccessError("invalid_request")
    try:
        validate_taxonomy_scope(scope)
    except EntityGraphError as error:
        raise MemoryAccessError(error.status, error.code) from error
    subject = scope.get("subject")
    if not isinstance(subject, dict) or set(subject) != {"userId", "accountGeneration"}:
        raise MemoryAccessError("forbidden")
    user = subject.get("userId")
    if not isinstance(user, str) or not _ref(user):
        raise MemoryAccessError("forbidden")
    if user.startswith("u_"):
        try:
            identity = users.resolve_user_subject(user, subject["accountGeneration"])["subjectKey"]
        except (ValueError, KeyError) as exc:
            raise MemoryAccessError("forbidden") from exc
        if (scope.get("bindingRef") is not None
                or current_state().get(f"subjects/{identity}/profile", {}).get("enabled") is False):
            raise MemoryAccessError("forbidden")
    else:
        if not re.fullmatch(r"[1-9][0-9]{0,18}", user) or int(user) >= 2**63:
            raise MemoryAccessError("forbidden")
        try:
            identity = subject_key("student", int(user), connection)
        except (ValueError, KeyError) as exc:
            raise MemoryAccessError("forbidden") from exc
        if identity != "student:" + user + ":" + str(subject.get("accountGeneration")):
            raise MemoryAccessError("forbidden")
    sessions = scope.get("authorizedSessionRefs")
    watermarks = scope.get("sourceWatermarks")
    if (not isinstance(sessions, list) or len(sessions) > 64 or not all(_ref(s) for s in sessions)
            or len(sessions) != len(set(sessions)) or not isinstance(watermarks, dict)
            or set(watermarks) != set(sessions) or any(type(v) is not int or v < 0 for v in watermarks.values())):
        raise MemoryAccessError("invalid_request")
    # A unified user may own both the newer completion projection and a raw
    # workflow session. Numeric legacy subjects remain restricted to legacy
    # sources, so a unified reference can never be smuggled through that path.
    if not user.startswith("u_") and any(
        ref.startswith(unified_memory_sources.SESSION_PREFIX) for ref in sessions
    ):
        raise MemoryAccessError("forbidden")
    budget = scope.get("callBudget")
    limits = {"maxCalls": 32, "maxReferences": 64, "maxResultBytes": 196608}
    if (not isinstance(budget, dict) or set(budget) != set(limits)
            or any(type(budget[k]) is not int or not 1 <= budget[k] <= maximum for k, maximum in limits.items())):
        raise MemoryAccessError("invalid_request")
    revisions = scope.get("expectedRevisions", {})
    if (not isinstance(revisions, dict) or len(revisions) > 64
            or any(not _ref(k) or type(v) is not int or v < 1 for k, v in revisions.items())):
        raise MemoryAccessError("invalid_request")
    if current_state().get("deletions/" + identity) is not None:
        raise MemoryAccessError("forbidden")
    job = current_state().get(f"subjects/{identity}/memoryAgent/jobs/" + scope["taskId"])
    if isinstance(job, dict) and job.get("status") == "cancelled":
        raise MemoryAccessError("forbidden")
    binding = scope.get("bindingRef")
    if binding is not None:
        if (not isinstance(binding, dict) or set(binding) != {"bindingId", "bindingGeneration"}
                or not all(_ref(v) for v in binding.values())):
            raise MemoryAccessError("forbidden")
        row = current_state().get("bindings/" + binding["bindingId"])
        if (not isinstance(row, dict) or row.get("status") != "active" or row.get("subjectKey") != identity
                or row.get("generation") != binding["bindingGeneration"]):
            raise MemoryAccessError("forbidden")
    return identity


def _read_records(path: Path, *, max_bytes=MAX_LEDGER_BYTES):
    root = path.parent
    if path.is_symlink() or any(p.is_symlink() for p in [root, root.parent]):
        raise MemoryAccessError("unavailable")
    try:
        with path.open("rb") as stream:
            raw = stream.read(max_bytes + 1)
        if len(raw) > max_bytes:
            raise MemoryAccessError("limit_exceeded")
    except FileNotFoundError as exc:
        raise MemoryAccessError("unavailable") from exc
    boundary = raw.rfind(b"\n") + 1
    try:
        records = [json.loads(line) for line in raw[:boundary].decode("utf-8").split("\n")[:-1]]
        if not records or not all(isinstance(r, dict) for r in records):
            raise ValueError
    except (ValueError, UnicodeDecodeError) as exc:
        raise MemoryAccessError("unavailable") from exc
    return records[0], records[1:], boundary < len(raw)


def chat_root() -> Path:
    configured = os.environ.get("MOYIN_MEMORY_CHAT_ROOT")
    return (Path(configured).expanduser().resolve() if configured else
            state_root().parent.parent.parent / "astrbot" / "data" / "memory-sessions") / "chat"


def _chat_path(session_ref: str) -> Path:
    root = chat_root()
    if not root.is_dir() or root.is_symlink():
        raise MemoryAccessError("unavailable")
    # Host supplied session IDs name files; model input never supplies paths.
    matches = []
    for index, directory in enumerate(root.iterdir()):
        if index >= 4096:
            raise MemoryAccessError("limit_exceeded")
        if directory.is_dir() and not directory.is_symlink() and re.fullmatch(r"[0-9a-f]{64}", directory.name):
            candidate = directory / (session_ref + ".jsonl")
            if candidate.is_file():
                matches.append(candidate)
    if len(matches) != 1:
        raise MemoryAccessError("unavailable")
    return matches[0]


def chat_peer(platform_id, external_user_id):
    return f"{platform_id}:FriendMessage:wecom_ai_bot_wecomai_{external_user_id}"


def chat_directory_key(subject, chat):
    return hashlib.sha256(json.dumps([subject["userId"], subject["accountGeneration"],
        chat["bindingId"], chat["bindingGeneration"], chat["platformId"], chat["messageType"], chat["peerKey"]],
        ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def _chat_authorize(scope, subject, meta, path):
    binding_ref, chat = scope.get("bindingRef"), meta.get("chat")
    if not isinstance(binding_ref, dict) or not isinstance(chat, dict):
        raise MemoryAccessError("forbidden")
    row = current_state().get("bindings/" + binding_ref["bindingId"])
    adapter_id = row.get("platformId") if isinstance(row, dict) else None
    adapter_id = adapter_id or os.environ.get("MOYIN_MEMORY_CHAT_PLATFORM_ID")
    # AstrBot's MessageSession serializes platform:type:session. The WeCom
    # adapter formats a private session as wecom_ai_bot_wecomai_<userid>.
    expected_peer = chat_peer(chat.get("platformId"), row.get("externalUserId") if row else "")
    if (not row or row.get("status") != "active" or row.get("subjectKey") != subject
            or row.get("generation") != binding_ref["bindingGeneration"]
            or chat.get("bindingId") != binding_ref["bindingId"]
            or chat.get("bindingGeneration") != binding_ref["bindingGeneration"]
            or chat.get("messageType") != "FriendMessage"
            or row.get("platform") != "wecom_ai_bot"
            or chat.get("peerKey") != expected_peer
            or adapter_id and chat.get("platformId") != adapter_id):
        raise MemoryAccessError("forbidden")
    identity = chat_directory_key(scope["subject"], chat)
    if path.parent.name != identity:
        raise MemoryAccessError("forbidden")
    return row, chat


def load_session(scope, session_ref, *, connection=None, flow_only=False, retained_web_evidence=False,
                 retained_oa=False) -> dict[str, Any]:
    subject = authorize_scope(scope, connection=connection)
    if not _ref(session_ref) or session_ref not in scope["authorizedSessionRefs"]:
        raise MemoryAccessError("forbidden")
    if session_ref.startswith(unified_memory_sources.SESSION_PREFIX):
        if flow_only or retained_oa:
            raise MemoryAccessError("forbidden")
        if scope["sourceWatermarks"][session_ref] != 1:
            raise MemoryAccessError("stale_reference")
        meta, event = unified_memory_sources.source_records(subject, scope["subject"], session_ref, connection=connection)
        source_hash = digest({"meta": meta, "events": [event]})
        return {"meta": meta, "events": [event], "asOfSessionSeq": 1, "coverage": "complete",
                "sessionHash": source_hash, "sourceVersion": f"{session_ref}:1:{source_hash}", "subjectKey": subject}
    flow_path = state_root() / "sessions" / "flow" / (session_ref + ".jsonl")
    if not flow_only and session_ref.startswith("stubuddy-"):
        from app.repositories.stubuddy import source_records
        meta, events, partial = source_records(subject, session_ref)
        path = None
    else:
        path = flow_path if flow_only or flow_path.is_file() else _chat_path(session_ref)
        meta, events, partial = _read_records(path)
    if (meta.get("recordType") != "session_meta" or meta.get("schemaVersion") != 1
            or meta.get("sessionId") != session_ref or meta.get("subject") != scope["subject"]
            or meta.get("purpose") != "student_assistant" or meta.get("status") != "active"):
        raise MemoryAccessError("forbidden")
    session_type = meta.get("sessionType")
    if (flow_only or retained_oa) and session_type != "moyin_flow_task":
        raise MemoryAccessError("forbidden")
    binding = None
    if session_type == "moyin_flow_task":
        flow = meta.get("flow")
        if not isinstance(flow, dict) or not _ref(flow.get("flowInstanceId")):
            raise MemoryAccessError("forbidden")
        with (closing(get_connection()) if connection is None else nullcontext(connection)) as conn:
            if scope["subject"]["userId"].startswith("u_"):
                resolved = memory_flow_sessions._session_scope(
                    conn, None, flow["flowInstanceId"],
                    user_id=scope["subject"]["userId"],
                    user_generation=scope["subject"]["accountGeneration"],
                )
            else:
                resolved = memory_flow_sessions._session_scope(
                    conn, int(scope["subject"]["userId"]), flow["flowInstanceId"],
                )
            if resolved is None or resolved[0] != scope["subject"]:
                raise MemoryAccessError("forbidden")
            active_flow = resolved[1]
            if retained_oa:
                from app.repositories.memory_source_access import historical_version_ids
                if scope["subject"]["userId"].startswith("u_"):
                    version_ids = historical_version_ids(
                        conn, active_flow,
                        user_id=scope["subject"]["userId"],
                        user_generation=scope["subject"]["accountGeneration"],
                    )
                else:
                    version_ids = historical_version_ids(conn, active_flow, int(scope["subject"]["userId"]))
                if not version_ids:
                    raise MemoryAccessError("forbidden")
            else:
                version_ids = memory_flow_sessions._flow_version_ids(conn, active_flow)
            expected_meta = memory_flow_sessions._meta(session_ref, scope["subject"], active_flow)
            if not memory_flow_sessions._same_scope(meta, expected_meta, version_ids=version_ids):
                raise MemoryAccessError("forbidden")
            if not scope["subject"]["userId"].startswith("u_"):
                try:
                    assert_student_roster_access(conn, flow["flowId"], int(scope["subject"]["userId"]))
                except RosterAccessError as exc:
                    raise MemoryAccessError("forbidden") from exc
        if memory_flow_sessions._session_path(flow, scope["subject"])[0] != session_ref:
            raise MemoryAccessError("forbidden")
        for sequence, event in enumerate(events, 1):
            if not memory_flow_sessions._valid_event(event, meta, sequence, version_ids=version_ids):
                raise MemoryAccessError("unavailable")
    elif session_type == "stubuddy_chat":
        from app.repositories.stubuddy import authorize_source
        chat = meta.get("chat")
        if not isinstance(chat, dict) or not _ref(chat.get("conversationId")):
            raise MemoryAccessError("forbidden")
        authorize_source(subject, chat, retained_web_evidence=retained_web_evidence)
        for sequence, event in enumerate(events, 1):
            source = event.get("sourceRef", {})
            if (event.get("recordType") != "session_event" or event.get("schemaVersion") != 1
                    or event.get("sessionId") != session_ref or event.get("sessionType") != session_type
                    or type(event.get("sessionSeq")) is not int or event["sessionSeq"] != sequence
                    or not _ref(event.get("eventId")) or not isinstance(source, dict)
                    or source.get("system") != "moyin_stubuddy"
                    or source.get("conversationId") != chat["conversationId"]
                    or event.get("actor") not in {"user", "student", "assistant"}
                    or event.get("eventType") != ("chat.user_message" if event["actor"] in {"user", "student"} else "chat.assistant_reply")
                    or not isinstance(event.get("payload"), dict)):
                raise MemoryAccessError("unavailable")
    elif session_type == "astrbot_chat":
        binding, chat = _chat_authorize(scope, subject, meta, path)
        originals = {event.get("eventId"): event for event in events}
        for sequence, event in enumerate(events, 1):
            source = event.get("sourceRef")
            if (event.get("recordType") != "session_event" or event.get("schemaVersion") != 1
                    or event.get("sessionId") != session_ref or event.get("sessionType") != session_type
                    or type(event.get("sessionSeq")) is not int or event["sessionSeq"] != sequence
                    or not _ref(event.get("eventId")) or not isinstance(source, dict)
                    or source.get("system") != "astrbot" or any(source.get(k) != chat.get(k)
                    for k in ["bindingId", "bindingGeneration", "platformId", "messageType", "peerKey"])
                    or not isinstance(event.get("payload"), dict)):
                raise MemoryAccessError("unavailable")
            if event.get("eventType") == "chat.message_edited":
                original = originals.get(event["payload"].get("targetEventId"))
                if original is None or original.get("actor") != event.get("actor"):
                    raise MemoryAccessError("unavailable")
    else:
        raise MemoryAccessError("forbidden")
    watermark = scope["sourceWatermarks"][session_ref]
    if watermark > len(events):
        raise MemoryAccessError("stale_reference")
    cutoff = current_state().get("subjects/" + subject + "/sequence/privateErasureAt")
    removed, latest_edits = set(), {}
    if session_type == "astrbot_chat":
        for event in events:
            target = event.get("payload", {}).get("targetEventId")
            if isinstance(target, str) and event["eventType"] in {"chat.message_retracted", "chat.message_deleted"}:
                removed.add(target)
            if isinstance(target, str) and event["eventType"] == "chat.message_edited":
                # An edit after the pinned watermark revokes the stale text.
                latest_edits[target] = event
    visible = []
    for event in events[:watermark]:
        if session_type == "moyin_flow_task":
            from app.repositories.memory_document_sources import approved_event
            if not approved_event(event, connection=connection, retained_oa=retained_oa):
                continue
        if session_type == "stubuddy_chat" and (event["actor"] not in {"user", "student"} or not event.get("allowedUses")):
            continue
        if scope["purpose"] not in event.get("allowedUses", []):
            partial = True
            continue
        target = event.get("payload", {}).get("replyToEventId", event.get("payload", {}).get("targetEventId"))
        if event["eventId"] in removed or target in removed or event["eventId"] in latest_edits:
            partial = True
            continue
        if event["eventType"] == "chat.message_edited" and latest_edits.get(target) != event:
            partial = True
            continue
        if session_type == "stubuddy_chat" and cutoff and _time(event.get("occurredAt")) <= _time(cutoff):
            partial = True
            continue
        if session_type == "astrbot_chat" and (cutoff or binding.get("boundAt")):
            event_time = event.get("occurredAt")
            if event_time is None:
                partial = True
                if cutoff:
                    continue
                visible.append(event)
                continue
            if cutoff and _time(event_time) <= _time(cutoff):
                partial = True
                continue
            if binding.get("boundAt") and _time(event_time) < _time(binding["boundAt"]):
                raise MemoryAccessError("forbidden")
        if not event.get("quality", {}).get("sourceConfirmed") or event.get("quality", {}).get("time") != "source":
            partial = True
        visible.append(event)
    source_hash = digest({"meta": meta, "events": events[:watermark], "visible": visible, "erasure": cutoff,
                          "removals": sorted(removed), "postWatermarkEdits": [e for e in latest_edits.values() if e["sessionSeq"] > watermark]})
    return {"meta": meta, "events": visible, "asOfSessionSeq": watermark,
            "coverage": "partial" if partial else "complete", "sessionHash": source_hash,
            "sourceVersion": session_ref + ":" + str(watermark) + ":" + source_hash, "subjectKey": subject}


def _eligible(event):
    return (event.get("actor") in {"user", "student", "teacher", "system"}
            and event.get("eventType") not in {"chat.assistant_reply", "chat.message_retracted", "chat.message_deleted"}
            and not event.get("eventType", "").startswith("assistant.")
            and event.get("eventType") not in {"flow.node_context", "flow.node_draft_saved", "flow.node_rejected"}
            and not (event.get("eventType") == "attachment.registered"
                     and event.get("payload", {}).get("attachment", {}).get("resourceType") == "flow_asset")
            and event.get("quality", {}).get("sourceConfirmed") is True
            and event.get("quality", {}).get("time") == "source")


def collect_evidence(scope, refs, source_sessions=None, *, retained_web_evidence=False,
                     read_cache=None, connection=None):
    authorize_scope(scope, connection=connection)
    if not isinstance(refs, (list, tuple)) or len(refs) > 64 or not all(_ref(r) for r in refs):
        raise MemoryAccessError("invalid_request")
    sessions = scope["authorizedSessionRefs"] if source_sessions is None else source_sessions
    if not isinstance(sessions, (list, tuple)) or any(s not in scope["authorizedSessionRefs"] for s in sessions):
        raise MemoryAccessError("forbidden")
    found = {}
    snapshots = {}
    for sid in sessions:
        cache_key = ("session", digest(scope["subject"]), scope["purpose"], sid,
                     scope["sourceWatermarks"][sid], retained_web_evidence)
        snapshot = read_cache.get(cache_key) if read_cache is not None else None
        if snapshot is None:
            snapshot = load_session(scope, sid, retained_web_evidence=retained_web_evidence,
                                    connection=connection)
            if read_cache is not None:
                read_cache[cache_key] = snapshot
        snapshots[sid] = snapshot
        for event in snapshot["events"]:
            if event["eventId"] not in refs:
                continue
            if not _eligible(event):
                raise MemoryAccessError("insufficient_evidence")
            if event["eventId"] in found:
                raise MemoryAccessError("ambiguous")
            found[event["eventId"]] = {"event": event, "sessionRef": sid, "eventId": event["eventId"],
                "eventHash": digest(event), "sessionHash": snapshot["sessionHash"],
                "sourceVersion": snapshot["sourceVersion"], "sourceWatermark": snapshot["asOfSessionSeq"],
                "evidenceEligible": True}
    for ref in set(refs) - found.keys():
        from app.repositories.memory_document_sources import resolve_fragment
        cache_key = ("fragment", ref, tuple((sid, value["sourceVersion"])
                                           for sid, value in sorted(snapshots.items())))
        if read_cache is not None and cache_key in read_cache:
            item = read_cache[cache_key]
        else:
            item = resolve_fragment(scope, ref, snapshots, connection=connection)
            if read_cache is not None:
                read_cache[cache_key] = item
        if item is not None and item["sessionRef"] in sessions:
            found[ref] = item
    if set(found) != set(refs):
        raise MemoryAccessError("insufficient_evidence")
    return found


def memory_record(scope, memory_ref):
    subject = authorize_scope(scope)
    if not _ref(memory_ref):
        raise MemoryAccessError("invalid_request")
    value = current_state().get("subjects/" + subject + "/memories/" + memory_ref)
    if not isinstance(value, dict) or value.get("status") == "deleted":
        return None
    if value.get("subjectKey", subject) != subject:
        raise MemoryAccessError("forbidden")
    if value.get("consentScope", "assistant_context") not in {"assistant_context", "memory_extraction", "student_assistant"}:
        raise MemoryAccessError("forbidden")
    cutoff = current_state().get("subjects/" + subject + "/sequence/privateErasureAt")
    if (cutoff and value.get("sourceType") in {"chat_extraction", "confirmed_chat"}
            and (not value.get("createdAt") or _time(value["createdAt"]) <= _time(cutoff))):
        raise MemoryAccessError("stale_reference")
    evidence_refs, session_refs = value.get("evidenceRefs"), value.get("sourceSessionRefs")
    if evidence_refs and session_refs:
        evidence = collect_evidence(scope, evidence_refs, session_refs, retained_web_evidence=value.get("status") == "active")
        stored = value.get("evidenceDigests", {})
        watermarks = value.get("sourceWatermarks", {})
        for ref, item in evidence.items():
            original_watermark = watermarks.get(item["sessionRef"])
            if (stored.get(ref) != item["eventHash"] or type(original_watermark) is not int
                    or original_watermark < item["event"]["sessionSeq"] or original_watermark > item["sourceWatermark"]):
                raise MemoryAccessError("stale_reference")
        value = {**value, "evidenceVerified": True, "sourceVersions": sorted({item["sourceVersion"] for item in evidence.values()})}
    else:
        value = {**value, "evidenceVerified": False}
    return {**value, "memoryRef": memory_ref, "revision": int(value.get("version", 1))}


def _key():
    tx = current_state()
    key = tx.get("control/memoryAgentCursorKey")
    if key is None:
        key = secrets.token_hex(32)
        tx.put("control/memoryAgentCursorKey", key)
    return bytes.fromhex(key)


def issue_result_evidence(response, scope):
    """Pin only references exposed in a bounded host response, before model use."""
    refs = response.get("evidenceRefs", [])
    graph_enabled = validate_taxonomy_scope(scope)
    data = response.get("data", {})
    rows = data.get("memories", data.get("entities", []))
    if not refs and not (graph_enabled and rows):
        return
    subject = authorize_scope(scope)
    tx = current_state()
    key = "subjects/" + subject + "/memoryAgent/issued/" + digest(scope)
    old = tx.get(key, {})
    issued = old.get("evidence", {})
    evidence = collect_evidence(scope, refs)
    for ref, item in evidence.items():
        expected = {"eventHash": item["eventHash"], "sourceVersion": item["sourceVersion"]}
        if ref in issued and issued[ref] != expected:
            raise MemoryAccessError("stale_reference")
        issued[ref] = expected
    if len(issued) > scope["callBudget"]["maxReferences"]:
        raise MemoryAccessError("limit_exceeded")
    record = {**old, "subjectKey": subject, "createdAt": old.get("createdAt", now()),
              "evidence": issued,
              "expiresAt": (datetime.now(UTC) + timedelta(minutes=15)).isoformat()}
    if graph_enabled:
        memories = dict(old.get("memories", {}))
        for row in rows:
            memories[row["memoryRef"]] = row["revision"]
        record["memories"] = memories
    data = response.get("data", {})
    if graph_enabled and ("events" in data or "fragments" in data):
        from app.repositories.memory_entity_evidence import issue_source_spans
        issue_source_spans(response, scope, evidence, record)
    if len(set(issued) | set(record.get("memories", {})) | set(record.get("sourceEvidence", {}))) > scope["callBudget"]["maxReferences"]:
        raise MemoryAccessError("limit_exceeded")
    tx.put(key, record)


def _cursor(scope, action, filters, content_hash, index):
    payload = {"scope": digest(scope), "action": action, "filters": digest(filters), "content": content_hash,
               "index": index, "expires": (datetime.now(UTC) + timedelta(minutes=15)).isoformat()}
    body = base64.urlsafe_b64encode(canonical(payload)).decode().rstrip("=")
    return body + "." + hmac.new(_key(), body.encode(), hashlib.sha256).hexdigest()


def _offset(scope, action, filters, content_hash, cursor):
    if cursor is None:
        return 0
    try:
        if not isinstance(cursor, str) or len(cursor) > 2048:
            raise ValueError
        body, signature = cursor.split(".")
        if not hmac.compare_digest(signature, hmac.new(_key(), body.encode(), hashlib.sha256).hexdigest()):
            raise ValueError
        payload = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
        if (payload.get("scope") != digest(scope) or payload.get("action") != action
                or payload.get("filters") != digest(filters) or payload.get("content") != content_hash
                or _time(payload["expires"]) <= datetime.now(UTC) or type(payload.get("index")) is not int or payload["index"] < 0):
            raise ValueError
        return payload["index"]
    except (ValueError, KeyError, MemoryAccessError) as exc:
        raise MemoryAccessError("stale_reference") from exc


def _page_metadata(action, page, evidence, versions):
    if action in {"search_memories", "get_memory_details", "search_entities"}:
        evidence = sorted({ref for row in page for ref in row.get("evidenceRefs", [])})
        versions = sorted({version for row in page for version in [
            str(row["memoryRef"]) + ":" + str(row["revision"]), *row.get("sourceVersions", [])]})
    return evidence, versions


def _bounded_page(scope, action, filters, rows, content_hash, key, base=None, status="ok", evidence=None, versions=None, issues=None):
    offset = _offset(scope, action, filters, content_hash, filters.get("cursor"))
    # Cursor itself is excluded from bound filters by callers.
    page, index, partial = [], offset, False
    while index < len(rows) and len(page) < PAGE_SIZE:
        candidate = rows[index]
        if len(canonical(candidate)) > 20000:
            candidate = {k: candidate[k] for k in ("eventId", "sessionSeq", "eventType", "memoryRef", "revision", "sessionRef") if k in candidate}
            candidate.update({"contentHash": digest(rows[index]), "contentOmitted": True})
            partial = True
        trial_page = [*page, candidate]
        trial_evidence, trial_versions = _page_metadata(action, trial_page, evidence, versions)
        trial = result(status, {**(base or {}), key: trial_page}, evidence_refs=trial_evidence, source_versions=trial_versions, issues=issues)
        if len(canonical(trial)) > MAX_RESPONSE_BYTES - 2048:
            break
        page.append(candidate)
        index += 1
    if index < len(rows):
        next_cursor = _cursor(scope, action, filters, content_hash, index)
    else:
        next_cursor = None
    if partial and status == "ok":
        status = "partial"
    evidence, versions = _page_metadata(action, page, evidence, versions)
    response = result(status, {**(base or {}), key: page}, evidence_refs=evidence, source_versions=versions, issues=issues)
    if next_cursor:
        response["nextCursor"] = next_cursor
    return response


def _tokens(value):
    return re.findall(r"[\w]+", unicodedata.normalize("NFKC", str(value)).casefold())


def _matches(query, value):
    haystack = unicodedata.normalize("NFKC", canonical(value).decode()).casefold()
    return all(token in haystack for token in _tokens(query or ""))


def _inputs(action, input):
    keys = {"get_entity_taxonomy": set(),
            "get_session_events": {"sessionRef", "fromSeq", "throughSeq", "cursor"},
            "search_sessions": {"query", "sessionType", "occurredFrom", "occurredTo", "flowRef", "cursor"},
            "search_memories": {"query", "memoryType", "statuses", "validAt", "sourceSessionRef", "cursor"},
            "search_entities": {"entityType", "name", "identifiers", "qualifiers", "cursor"},
            "get_memory_details": {"memoryRefs"}}
    if not isinstance(input, dict) or set(input) - keys.get(action, set()):
        raise MemoryAccessError("invalid_request")
    if "query" in input and (not isinstance(input["query"], str) or len(input["query"]) > 2000):
        raise MemoryAccessError("invalid_request")
    if action == "search_entities":
        from app.domain.memory_entity_graph import entity_definition

        entity_type = input.get("entityType")
        if not isinstance(entity_type, str):
            raise MemoryAccessError("invalid_request")
        try:
            definition = entity_definition(entity_type)
        except ValueError as exc:
            raise MemoryAccessError("invalid_request") from exc
        if definition.get("projectionRole") != "entity":
            raise MemoryAccessError("invalid_request")
        for field, allowed in (("identifiers", set(definition["stableIdentifierKeys"])
                                | set(definition["identifierScopeKeys"])),
                               ("qualifiers", set(definition["requiredIdentityQualifiers"]))):
            values = input.get(field, {})
            if (not isinstance(values, dict) or len(values) > 16
                    or not set(values) <= allowed
                    or any(not isinstance(key, str) or not isinstance(value, str)
                           or not value.strip() or len(value) > 512 for key, value in values.items())):
                raise MemoryAccessError("invalid_request")
        name = input.get("name")
        if name is not None and (not isinstance(name, str) or not name.strip() or len(name) > 512):
            raise MemoryAccessError("invalid_request")
        if not name and not input.get("identifiers"):
            raise MemoryAccessError("invalid_request")
    for key in ["occurredFrom", "occurredTo", "validAt"]:
        if key in input:
            _time(input[key])
    if input.get("occurredFrom") and input.get("occurredTo") and _time(input["occurredFrom"]) > _time(input["occurredTo"]):
        raise MemoryAccessError("invalid_request")
    return {k: v for k, v in input.items() if k != "cursor"}


def simple_form_submission(events):
    """Only a routing hint. The read must still bind the evidence to the published version."""
    if (not events or len(events) > PAGE_SIZE
            or any(event.get("eventType") not in {
                "flow.entered", "flow.node_submitted", "flow.node_approved", "flow.completed", "task.completed",
            } or event.get("contentOmitted") for event in events)):
        return None
    # Review transitions can be appended after the completion marker. They do
    # not change the submitted form, so accept only trailing approvals.
    terminal = next((index for index in range(len(events) - 1, -1, -1)
                     if events[index].get("eventType") in {"flow.completed", "task.completed"}), None)
    if terminal is None or any(event.get("eventType") != "flow.node_approved"
                               for event in events[terminal + 1:]):
        return None
    submitted = [event for event in events if event.get("eventType") == "flow.node_submitted"]
    if len(submitted) != 1:
        return None
    event = submitted[0]
    payload = event.get("payload")
    answers = payload.get("payloadSnapshot") if isinstance(payload, dict) else None
    if (event.get("sessionType") != "moyin_flow_task" or event.get("actor") != "student"
            or not isinstance(payload, dict) or set(payload) != {"payloadSnapshot"}
            or not isinstance(answers, dict) or not 1 <= len(answers) <= 8
            or any(not isinstance(v, str) or not v.strip() or len(v) > 128 or len(v.splitlines()) != 1
                   for v in answers.values())):
        return None
    return event


def _structured_form(event, student_id):
    """Attach only verified labels. Answers and evidence stay in the original Session event."""
    source = event.get("sourceRef")
    payload = event.get("payload")
    if (not isinstance(source, dict) or not isinstance(payload, dict)
            or not all(isinstance(source.get(key), str) and source.get(key).strip() for key in
                       ("flowId", "flowInstanceId", "flowVersionId", "nodeKey", "nodeInstanceId", "submissionId"))
            or type(source.get("attemptNo")) is not int or source["attemptNo"] < 1
            or not isinstance(event.get("eventId"), str)):
        return None
    version = source.get("publishedFlowVersionId", source["flowVersionId"])
    answers = payload.get("payloadSnapshot")
    try:
        with closing(get_connection()) as conn:
            row = conn.execute(
                """SELECT v.config_snapshot, s.payload_snapshot FROM node_submissions s
                   JOIN node_instances n ON n.id=s.node_instance_id
                   JOIN flow_instances i ON i.id=n.flow_instance_id
                   JOIN flow_versions v ON v.id=i.flow_version_id
                   WHERE v.id=? AND v.flow_id=? AND i.id=? AND i.student_account_id=?
                     AND n.id=? AND n.node_key=? AND s.id=? AND s.attempt_no=? AND n.attempt_no=s.attempt_no
                     AND v.status='published' AND i.status='completed' AND i.completed_at IS NOT NULL
                     AND n.status='approved' AND s.status='approved'
                     AND NOT EXISTS (SELECT 1 FROM student_uploaded_files WHERE submission_id=s.id)""",
                (version, source["flowId"], source["flowInstanceId"], student_id,
                 source["nodeInstanceId"], source["nodeKey"], source["submissionId"], source["attemptNo"]),
            ).fetchone()
        if row is None or json.loads(row["payload_snapshot"]) != answers:
            return None
        config = json.loads(row["config_snapshot"])
        nodes = config.get("nodes") if isinstance(config, dict) else None
        if not isinstance(nodes, list):
            return None
        matches = [n for n in nodes if isinstance(n, dict) and n.get("id") == source["nodeKey"]]
        if len(matches) != 1 or matches[0].get("kind") != "form":
            return None
        node = matches[0]
        fields = normalize_form_fields(node.get("infoFields"))
    except (sqlite3.Error, TypeError, json.JSONDecodeError, FormFieldConfigError):
        return None
    title = node.get("title")
    if not isinstance(title, str) or not title.strip() or len(title) > 128 or len(fields) != len(answers):
        return None
    labels, seen = [], set()
    for field in fields:
        key, label = field["answerKey"], field.get("label")
        predicate = normalize_predicate(label)
        if (field.get("type") != "text" or key not in answers or not key.strip() or len(key) > 100
                or predicate not in {"class_name", "grade_name", "major_name", "college_name", "campus_name",
                                     "enrollment_year", "student_no"} or predicate in seen or len(label) > 64):
            return None
        seen.add(predicate)
        labels.append({"key": key, "label": label, "predicate": predicate})
    if {item["key"] for item in labels} != set(answers):
        return None
    return {"eventId": event["eventId"], "title": title, "fields": labels}


def _query(action, input, scope):
    subject = authorize_scope(scope)
    filters = _inputs(action, input)
    if action == "get_entity_taxonomy":
        return result("ok", taxonomy_snapshot())
    if action == "search_entities":
        from app.domain.memory_entity_graph import entity_definition, normalize_name

        definition = entity_definition(input["entityType"])
        wanted_identifiers = input.get("identifiers", {})
        wanted_qualifiers = input.get("qualifiers", {})
        name = normalize_name(input.get("name", "")) if input.get("name") else None
        stable_keys = set(definition["stableIdentifierKeys"])
        identifiers_complete = bool(stable_keys) and stable_keys <= set(wanted_identifiers)
        required_qualifiers = set(definition["requiredIdentityQualifiers"])
        scope_complete = required_qualifiers <= set(wanted_qualifiers)
        refs = [key.rsplit("/", 1)[-1] for key, row in current_state().scan(
            "subjects/" + subject + "/memories/")
            if isinstance(row, dict) and row.get("status") in {"active", "proposed", "superseded"}]
        rows, issues, versions = [], [], []
        for memory_ref in refs:
            try:
                record = memory_record(scope, memory_ref)
            except MemoryAccessError as error:
                if error.status in {"forbidden", "stale_reference"}:
                    issues.append({"code": error.status})
                    continue
                issues.append({"code": error.code})
                continue
            content = record.get("content") if isinstance(record, dict) else None
            if (not isinstance(content, dict) or content.get("category") != "entity"
                    or content.get("entityType") != input["entityType"]
                    or record.get("entityGraph", {}).get("projectionRole") == "source_anchor"):
                continue
            stored_identifiers = content.get("identifiers", {})
            stored_qualifiers = content.get("qualifiers", {})
            if any(stored_identifiers.get(key) != value for key, value in wanted_identifiers.items()):
                continue
            if any(stored_qualifiers.get(key) != value for key, value in wanted_qualifiers.items()):
                continue
            names = [content.get("name"), *content.get("aliases", [])]
            name_match = name is not None and any(
                isinstance(value, str) and normalize_name(value) == name for value in names)
            if not name_match and not (identifiers_complete and scope_complete and wanted_identifiers):
                continue
            row = {key: record.get(key) for key in (
                "memoryRef", "revision", "memoryType", "status", "sourceSessionRefs", "sourceVersions",
                "evidenceRefs", "evidenceVerified")}
            row.update({
                "entityType": content["entityType"], "entityKind": content.get("entityKind"),
                "name": content.get("name"), "identifiers": stored_identifiers,
                "qualifiers": stored_qualifiers,
                "identityStatus": record.get("entityGraph", {}).get("identityStatus", "candidate"),
                "matchKind": "stable_identifier_candidate" if identifiers_complete and scope_complete
                and wanted_identifiers else "exact_name_candidate",
            })
            rows.append(row)
            versions.extend(record.get("sourceVersions", []))
        rows.sort(key=lambda row: (row["name"] or "", row["memoryRef"]))
        filters = {key: value for key, value in input.items() if key != "cursor"}
        content_hash = digest(rows)
        offset = _offset(scope, action, filters, content_hash, input.get("cursor"))
        status = "partial" if issues else "ok"
        response = _bounded_page(scope, action, {**filters, "cursor": None}, rows[offset:],
                                 content_hash, "entities", status=status, issues=issues,
                                 versions=versions)
        if response.get("nextCursor"):
            response["nextCursor"] = _cursor(
                scope, action, filters, content_hash,
                offset + len(response["data"]["entities"]))
        return response
    if action == "get_session_events":
        snapshot = load_session(scope, input.get("sessionRef"))
        lower, upper = input.get("fromSeq", 1), input.get("throughSeq", snapshot["asOfSessionSeq"])
        if type(lower) is not int or type(upper) is not int or lower < 1 or upper < lower or upper > snapshot["asOfSessionSeq"]:
            raise MemoryAccessError("invalid_request")
        rows = [e for e in snapshot["events"] if lower <= e["sessionSeq"] <= upper]
        offset = _offset(scope, action, filters, snapshot["sessionHash"], input.get("cursor"))
        page = rows[offset:offset + PAGE_SIZE]
        evidence = [e["eventId"] for e in page if _eligible(e)]
        response = _bounded_page(scope, action, {**filters, "cursor": None}, rows[offset:], snapshot["sessionHash"], "events",
            base={"sessionRef": input["sessionRef"], "meta": snapshot["meta"], "asOfSessionSeq": snapshot["asOfSessionSeq"]},
            status="ok" if snapshot["coverage"] == "complete" else "partial", evidence=evidence, versions=[snapshot["sourceVersion"]])
        # The generic page helper consumes relative rows; sign an absolute cursor.
        if response.get("nextCursor"):
            response["nextCursor"] = _cursor(scope, action, filters, snapshot["sessionHash"], offset + len(response["data"]["events"]))
        visible_ids = {e.get("eventId") for e in response["data"]["events"] if not e.get("contentOmitted")}
        response["evidenceRefs"] = [ref for ref in evidence if ref in visible_ids]
        if (scope["taskKind"] == "extract" and not scope.get("bindingRef") and response["status"] == "ok"
                and not input.get("cursor") and not response.get("nextCursor")
                and lower == 1 and upper == snapshot["asOfSessionSeq"]):
            event = simple_form_submission(response["data"]["events"])
            if event and event["eventId"] in response["evidenceRefs"]:
                form = _structured_form(event, scope["subject"]["userId"])
                if form:
                    response["data"]["structuredForm"] = form
                    if len(canonical(response)) > MAX_RESPONSE_BYTES:
                        del response["data"]["structuredForm"]
        return response
    if action == "search_sessions":
        if input.get("sessionType") not in {None, "astrbot_chat", "moyin_flow_task", "stubuddy_chat",
                                            unified_memory_sources.SESSION_TYPE}:
            raise MemoryAccessError("invalid_request")
        rows, versions, issues = [], [], [{"code": "semantic_index_unavailable"}]
        snapshots = []
        for sid in scope["authorizedSessionRefs"]:
            try:
                snapshot = load_session(scope, sid)
            except MemoryAccessError as error:
                if error.status in {"forbidden", "stale_reference"}:
                    raise
                issues.append({"code": error.code, "locator": {"sessionRef": sid}})
                continue
            snapshots.append(snapshot["sessionHash"])
            meta = snapshot["meta"]
            if input.get("sessionType") and meta["sessionType"] != input["sessionType"]:
                continue
            if input.get("flowRef") and meta.get("flow", {}).get("flowId") != input["flowRef"]:
                continue
            matches = [e for e in snapshot["events"] if (not input.get("occurredFrom") or e.get("occurredAt") and _time(e["occurredAt"]) >= _time(input["occurredFrom"]))
                       and (not input.get("occurredTo") or e.get("occurredAt") and _time(e["occurredAt"]) <= _time(input["occurredTo"]))
                       and _matches(input.get("query"), e["payload"])]
            if not matches and (input.get("query") or input.get("occurredFrom") or input.get("occurredTo")):
                continue
            rows.append({"sessionRef": sid, "sessionType": meta["sessionType"], "asOfSessionSeq": snapshot["asOfSessionSeq"],
                         "matchedEvidenceRefs": [e["eventId"] for e in matches if _eligible(e)][:20], "reason": "deterministic_token_match" if input.get("query") else "authorized_scope"})
            versions.append(snapshot["sourceVersion"])
        content_hash = digest(snapshots)
        offset = _offset(scope, action, filters, content_hash, input.get("cursor"))
        response = _bounded_page(scope, action, filters, rows[offset:], content_hash, "sessions", status="partial", versions=versions, issues=issues)
        if response.get("nextCursor"):
            response["nextCursor"] = _cursor(scope, action, filters, content_hash, offset + len(response["data"]["sessions"]))
        response["evidenceRefs"] = sorted({r for row in response["data"]["sessions"] for r in row.get("matchedEvidenceRefs", [])})
        return response
    if action in {"get_memory_details", "search_memories"}:
        details = action == "get_memory_details"
        statuses = input.get("statuses", ["active", "proposed"])
        if (not isinstance(statuses, list) or not statuses or not all(isinstance(s, str) for s in statuses)
                or not set(statuses) <= {"active", "proposed", "superseded"}
                or input.get("memoryType") not in _TYPES | {None}):
            raise MemoryAccessError("invalid_request")
        refs = input.get("memoryRefs") if details else [k.rsplit("/", 1)[-1] for k, row in current_state().scan("subjects/" + subject + "/memories/") if row.get("status") in statuses]
        if not isinstance(refs, list) or (details and not 1 <= len(refs) <= 20) or not all(_ref(r) for r in refs):
            raise MemoryAccessError("limit_exceeded" if isinstance(refs, list) and len(refs) > 20 else "invalid_request")
        if input.get("sourceSessionRef") and input["sourceSessionRef"] not in scope["authorizedSessionRefs"]:
            raise MemoryAccessError("forbidden")
        at = _time(input.get("validAt", now()))
        rows, issues = [], []
        for ref in refs:
            try:
                record = memory_record(scope, ref)
            except MemoryAccessError as error:
                if details:
                    raise
                issues.append({"code": error.status})
                continue
            if record is None:
                if details:
                    raise MemoryAccessError("stale_reference")
                continue
            expected = scope.get("expectedRevisions", {}).get(ref)
            if expected is not None and expected != record["revision"]:
                raise MemoryAccessError("stale_reference")
            if (record.get("validUntil") and _time(record["validUntil"]) <= at
                    or record.get("validFrom") and _time(record["validFrom"]) > at):
                if details:
                    raise MemoryAccessError("stale_reference")
                continue
            if not details and (record.get("status") not in statuses or input.get("memoryType") and record.get("memoryType") != input["memoryType"]
                    or input.get("sourceSessionRef") and input["sourceSessionRef"] not in record.get("sourceSessionRefs", [])
                    or not _matches(input.get("query"), record.get("content"))):
                continue
            rows.append({k: record.get(k, [] if k in {"aliases", "conflictSet", "evidenceRefs", "sourceSessionRefs", "sourceVersions"} else None)
                         for k in ["memoryRef", "revision", "memoryType", "content", "status", "validFrom", "validUntil", "aliases", "conflictSet", "evidenceRefs", "sourceSessionRefs", "sourceVersions", "evidenceVerified"]})
        content_hash = digest(rows)
        offset = _offset(scope, action, filters, content_hash, input.get("cursor"))
        ambiguous = len(rows) > 1 and len({digest(r.get("content")) for r in rows}) > 1
        status = "ambiguous" if ambiguous else "partial" if not details or any(not r["evidenceVerified"] for r in rows) or issues else "ok"
        if not details:
            issues.append({"code": "semantic_index_unavailable"})
        if details:
            response = result(status, {"memories": rows}, issues=issues,
                              evidence_refs=sorted({ref for row in rows for ref in row["evidenceRefs"]}),
                              source_versions=sorted({version for row in rows for version in [
                                  str(row["memoryRef"]) + ":" + str(row["revision"]), *row["sourceVersions"]]}))
            return response if len(canonical(response)) <= MAX_RESPONSE_BYTES else result(
                "limit_exceeded", issues=[{"code": "split_memory_details_batch"}])
        response = _bounded_page(scope, action, filters, rows[offset:], content_hash, "memories", status=status, issues=issues,
                                 evidence=sorted({r for row in rows for r in row["evidenceRefs"]}), versions=[str(r["memoryRef"]) + ":" + str(r["revision"]) for r in rows])
        if response.get("nextCursor"):
            response["nextCursor"] = _cursor(scope, action, filters, content_hash, offset + len(response["data"]["memories"]))
        return response
    raise MemoryAccessError("invalid_request")


def dispatch_query(action, input, scope):
    try:
        response = _query(action, input, scope)
        if len(canonical(response)) > MAX_RESPONSE_BYTES:
            return result("limit_exceeded", issues=[{"code": "response_too_large"}])
        return response
    except MemoryAccessError as error:
        return result(error.status, issues=[{"code": error.code}])
    except RosterAccessError:
        return result("forbidden")
    except (OSError, sqlite3.Error, ValueError, TypeError, KeyError):
        return result("unavailable")
