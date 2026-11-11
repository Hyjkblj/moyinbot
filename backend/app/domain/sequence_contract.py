"""Lossless JSON event envelope. Secrets are excluded, unknown fields survive."""
from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime
from typing import Any

VERSION = "cognitive-sequence-p0-v1"
SECRET_KEY = re.compile(r"^(authorization|cookie|set.cookie|password|password_hash|access.?token|refresh.?token|api.?key|secret|client.?secret|bind.?code|binding.?code|sso.?token|token|signature|reasoning(?:_content|Content|_delta)?|chain_of_thought|thoughts?|thinking)$", re.I)
URL_SECRET = re.compile(r"https?://[^\s<>\"']*[?&](?:token|code|signature|access_token|key)=[^\s<>\"']*", re.I)
INLINE_SECRET = re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/-]+|(/moyin\s+bind\s+)\S+|((?:api[_-]?key|access[_-]?token|password|secret)\s*[:=]\s*)[^\s,;]+")


def encode(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def digest(value: Any) -> str:
    return hashlib.sha256(encode(value)).hexdigest()


def now() -> str:
    return datetime.now(UTC).isoformat()


def timestamp(value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError("事件时间须为带时区的 ISO 时间")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("事件时间缺少时区")
    return parsed.astimezone(UTC).isoformat()


def sanitize(value: Any, excluded: list[dict], path: str = "") -> Any:
    if isinstance(value, dict):
        if value.get("thought") is True or value.get("type") in ("thinking", "redacted_thinking", "reasoning", "reasoning_text", "reasoning_delta"):
            excluded.append({"path": path, "reason": "private_reasoning_block"})
            return {"excluded": "private_reasoning"}
        result = {}
        for key, item in value.items():
            name = str(key)
            location = path + "/" + name
            if SECRET_KEY.fullmatch(name):
                excluded.append({"path": location, "reason": "credential_or_private_reasoning"})
                result[name] = "[excluded]"
            else:
                result[name] = sanitize(item, excluded, location)
        return result
    if isinstance(value, list):
        return [sanitize(item, excluded, path + "/" + str(i)) for i, item in enumerate(value)]
    if isinstance(value, str):
        # SQL snapshots frequently contain JSON-encoded objects, including
        # provider configuration. Inspect their structure before writing raw text.
        if value.lstrip().startswith(("{", "[")):
            try:
                parsed = json.loads(value)
            except ValueError:
                pass
            else:
                cleaned_object = sanitize(parsed, excluded, path + "/$json")
                if cleaned_object != parsed:
                    return encode(cleaned_object).decode("utf-8")
        cleaned = URL_SECRET.sub("[excluded_authorized_url]", value)
        cleaned = INLINE_SECRET.sub(lambda m: next((s for s in m.groups() if s), "") + "[excluded]", cleaned)
        if cleaned != value:
            excluded.append({"path": path, "reason": "inline_credential_or_authorized_url"})
        return cleaned
    return value


def normalize(event: dict, subject: str, ingest_seq: int) -> dict:
    if not isinstance(event, dict):
        raise ValueError("事件格式无效")
    if not isinstance(event.get("eventId"), str) or not 1 <= len(event["eventId"]) <= 200:
        raise ValueError("事件编号无效")
    if not re.fullmatch(r"[a-z][a-z0-9_.-]{1,100}", str(event.get("eventType", ""))):
        raise ValueError("事件类型无效")
    excluded: list[dict] = []
    result = sanitize(event, excluded)
    result["occurredAt"] = timestamp(event.get("occurredAt"))
    result.update(schemaVersion=1, subjectKey=subject, ingestedAt=now(), ingestSeq=ingest_seq)
    for field in ("source", "actor", "context", "payload", "metadata", "sourceMetadata", "quality"):
        if not isinstance(result.get(field, {}), dict):
            raise ValueError("事件字段格式无效：" + field)
        result.setdefault(field, {})
    result["source"].setdefault("collectorVersion", VERSION)
    if not isinstance(result["quality"].get("excludedFields", []), list):
        raise ValueError("排除字段清单格式无效")
    result["quality"]["excludedFields"] = result["quality"].get("excludedFields", []) + excluded
    result.setdefault("timeBasis", "source")
    return result
