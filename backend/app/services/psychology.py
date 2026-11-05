"""Deterministic self-report scoring and explicitly requested human support.

This module never calls a model and never writes companion memories, risk scores,
shared knowledge documents, notifications, or diagnostic labels.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import math
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

from cryptography.fernet import Fernet, InvalidToken
from fastapi import HTTPException

from app.core.config import settings
from app.repositories import psychology as repository

CONSENT_VERSION = "psychology-v1"
INTERPRETATION = "这是你在本次自述中的量表得分，仅用于自我了解，不构成心理或医学诊断。"


def _now() -> datetime:
    return datetime.now(UTC)


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _cipher() -> Fernet:
    try:
        if not settings.psychology_encryption_key:
            raise ValueError
        return Fernet(settings.psychology_encryption_key.encode("ascii"))
    except (ValueError, TypeError, UnicodeError) as exc:
        raise HTTPException(503, "心理支持的加密存储尚未就绪") from exc


def _encrypt(value) -> str:
    return _cipher().encrypt(_json(value).encode("utf-8")).decode("ascii")


def _decrypt(value: str | None) -> dict:
    if not value:
        raise HTTPException(410, "记录已撤回、删除或到期")
    try:
        result = json.loads(_cipher().decrypt(value.encode("ascii")))
        if not isinstance(result, dict):
            raise TypeError
        return result
    except (InvalidToken, ValueError, TypeError, UnicodeError) as exc:
        raise HTTPException(503, "心理支持记录暂时无法读取") from exc


def _request_key(value: str) -> str:
    _cipher()  # Validate before decoding and never persist the caller's request text.
    key = base64.urlsafe_b64decode(settings.psychology_encryption_key)
    return hmac.new(key, value.encode("utf-8"), hashlib.sha256).hexdigest()


def _consent() -> dict:
    return {
        "version": CONSENT_VERSION,
        "retentionDays": settings.psychology_retention_days,
        "text": (
            "当前自述量表仅面向年满18岁的学生。你可以自愿填写经过审核的量表，得分不构成诊断。回答和结果加密保存，"
            f"默认保存{settings.psychology_retention_days}天，可自行删除。人工支持只会在你明确申请后建立，"
            "申请说明仅向学校配置的支持人员开放；量表结果需要另外同意才会共享。"
            "这些记录不会加入聊天长期记忆、学业风险评价或公共知识库。"
            "你可以撤回申请；申请不会自动发出微信、邮件或电话通知。"
        ),
    }


def _require_consent(version: str, consent: bool) -> None:
    if consent is not True or version != CONSENT_VERSION:
        raise HTTPException(422, "请阅读当前隐私说明并明确同意")


def _public_url(value) -> bool:
    if not isinstance(value, str):
        return False
    try:
        parsed = urlsplit(value)
        return bool(parsed.scheme in {"http", "https"} and parsed.hostname
                    and not parsed.username and not parsed.password)
    except ValueError:
        return False


def _contacts() -> list[dict]:
    contacts = []
    for raw in settings.psychology_support_contacts:
        title = raw.get("title")
        if not isinstance(title, str) or not title.strip() or len(title) > 120:
            continue
        contact = {"title": title.strip()}
        if _public_url(raw.get("url")):
            contact["url"] = raw["url"]
        phone = raw.get("phone")
        if isinstance(phone, str) and re.fullmatch(r"\+?[0-9][0-9 ()-]{1,30}[0-9]", phone):
            contact["phone"] = phone
        if "url" in contact or "phone" in contact:
            contacts.append(contact)
    return contacts


def _load_scales() -> list[dict]:
    source = Path(settings.psychology_catalog_path) if settings.psychology_catalog_path else (
        Path(__file__).resolve().parents[1] / "resources" / "psychology_scales.json"
    )
    try:
        data = json.loads(source.read_text(encoding="utf-8"))
        scales = data["scales"]
        if not isinstance(scales, list) or len(scales) > 100:
            raise ValueError
        ids = [scale["id"] for scale in scales]
        if not all(isinstance(scale, dict) and isinstance(scale["id"], str)
                   and re.fullmatch(r"[A-Za-z0-9_-]{1,80}", scale["id"]) for scale in scales):
            raise ValueError
        if len(ids) != len(set(ids)):
            raise ValueError
        return scales
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise HTTPException(503, "量表目录暂时不可用") from exc


def _time(value) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ValueError
    return parsed.astimezone(UTC)


def _unavailable(scale: dict, now: datetime) -> str | None:
    if scale.get("status") != "approved":
        return "尚未完成专业审核和许可核对"
    try:
        for field in ("version", "title", "license", "reviewer"):
            if not isinstance(scale[field], str) or not scale[field].strip():
                raise ValueError
        if not _public_url(scale["sourceUrl"]):
            raise ValueError
        reviewed = _time(scale["reviewedAt"])
        expires = _time(scale["reviewExpiresAt"])
        if reviewed > now or expires <= reviewed or expires <= now:
            return "专业审核尚未生效或已经到期"
        if not (type(scale["minAge"]) is int and type(scale["maxAge"]) is int
                and 18 <= scale["minAge"] <= scale["maxAge"] <= 120):
            raise ValueError
        items, choices = scale["items"], scale["choices"]
        if not isinstance(items, list) or not 1 <= len(items) <= 100:
            raise ValueError
        item_ids = []
        for item in items:
            if (not isinstance(item, dict) or not isinstance(item["id"], str)
                    or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", item["id"])
                    or not isinstance(item["text"], str) or not item["text"].strip()):
                raise ValueError
            item_ids.append(item["id"])
        if len(item_ids) != len(set(item_ids)):
            raise ValueError
        if not isinstance(choices, list) or not 2 <= len(choices) <= 20:
            raise ValueError
        values = []
        for choice in choices:
            if (not isinstance(choice, dict) or type(choice["value"]) is not int
                    or not -1000 <= choice["value"] <= 1000
                    or not isinstance(choice["label"], str) or not choice["label"].strip()):
                raise ValueError
            values.append(choice["value"])
        if len(values) != len(set(values)):
            raise ValueError
        scoring = scale["scoring"]
        multiplier = scoring["multiplier"]
        if (scoring["type"] != "sum" or type(multiplier) not in {int, float}
                or not math.isfinite(multiplier) or not 0 < multiplier <= 1000):
            raise ValueError
    except (KeyError, ValueError, TypeError, AttributeError):
        return "量表的来源、许可、审核或计分配置不完整"
    return None


def _scale(scale_id: str) -> dict:
    for scale in _load_scales():
        if scale["id"] == scale_id:
            reason = _unavailable(scale, _now())
            if reason:
                raise HTTPException(409, reason)
            return scale
    raise HTTPException(404, "量表不存在")


def _fingerprint(scale: dict) -> str:
    return hashlib.sha256(_json(scale).encode("utf-8")).hexdigest()


def _active_staff(connection) -> list[int]:
    ids = [value for value in settings.psychology_support_staff_ids if type(value) is int and value > 0]
    if not ids:
        return []
    slots = ",".join("?" for _ in ids)
    return [row["id"] for row in connection.execute(
        f"SELECT id FROM teacher_accounts WHERE status='active' AND must_change_password=0 AND id IN ({slots})",
        ids,
    ).fetchall()]


def _require_staff(connection, staff_id: int) -> None:
    if staff_id not in _active_staff(connection):
        raise HTTPException(403, "仅配置的心理支持人员可以访问")


def _scale_view(scale: dict) -> dict:
    return {key: scale[key] for key in (
        "id", "version", "title", "sourceUrl", "license", "reviewer", "reviewedAt",
        "reviewExpiresAt", "minAge", "maxAge", "items", "choices",
    )}


def catalog(account_id: int) -> dict:
    now = _now()
    try:
        _cipher()
        encrypted_storage_ready = True
    except HTTPException:
        encrypted_storage_ready = False
    with repository.transaction(now.isoformat()) as connection:
        staff_available = bool(_active_staff(connection)) and encrypted_storage_ready
    scales = []
    for scale in _load_scales():
        reason = _unavailable(scale, now)
        if not reason and not encrypted_storage_ready:
            reason = "加密存储尚未配置"
        summary = {key: scale.get(key) for key in (
            "id", "version", "title", "status", "sourceUrl", "minAge", "maxAge",
        )}
        scales.append({**summary, "available": reason is None, "unavailableReason": reason})
    return {"scales": scales, "contacts": _contacts(), "consent": _consent(), "audience": "adult_student",
            "supportAvailable": staff_available}


def scale_detail(account_id: int, scale_id: str) -> dict:
    scale = _scale(scale_id)
    _cipher()
    return {**_scale_view(scale), "consent": _consent()}


def start_session(account_id: int, *, scaleId: str, version: str, age: int,
                  consentVersion: str, consent: bool) -> dict:
    _require_consent(consentVersion, consent)
    _cipher()
    scale = _scale(scaleId)
    if scale["version"] != version:
        raise HTTPException(409, "量表版本已更新，请重新选择")
    if type(age) is not int or not scale["minAge"] <= age <= scale["maxAge"]:
        raise HTTPException(422, "不在该量表经审核的适用年龄范围")
    now = _now()
    record_id = uuid4().hex
    expires = (now + timedelta(days=settings.psychology_retention_days)).isoformat()
    payload = _encrypt({"scale": scale, "age": age, "consentVersion": consentVersion,
                        "consentedAt": now.isoformat()})
    with repository.transaction(now.isoformat()) as connection:
        connection.execute(
            """INSERT INTO psychology_sessions
            (id,account_id,scale_id,scale_version,scale_fingerprint,status,payload_encrypted,created_at,expires_at)
            VALUES (?,?,?,?,?,'in_progress',?,?,?)""",
            (record_id, account_id, scaleId, version, _fingerprint(scale), payload, now.isoformat(), expires),
        )
        repository.audit(connection, {"id": record_id, "account_id": account_id},
                         "session", "in_progress", now.isoformat(), "student", account_id)
    return {**_scale_view(scale), "id": record_id, "scaleId": scaleId,
            "status": "in_progress", "createdAt": now.isoformat(), "expiresAt": expires,
            "consent": _consent()}


def _owned_session(connection, account_id: int, record_id: str):
    row = repository.session(connection, account_id, record_id)
    if row is None:
        raise HTTPException(404, "记录不存在")
    return row


def submit_session(account_id: int, record_id: str, *, answers: dict[str, int], requestId: str) -> dict:
    request_key = _request_key(requestId)
    now = _now().isoformat()
    with repository.transaction(now) as connection:
        row = _owned_session(connection, account_id, record_id)
        if row["status"] not in {"in_progress", "completed"}:
            raise HTTPException(410, "记录已删除或到期")
        payload = _decrypt(row["payload_encrypted"])
        # Re-read governance on every submission, including idempotent replays.
        scale = _scale(row["scale_id"])
        if scale["version"] != row["scale_version"] or _fingerprint(scale) != row["scale_fingerprint"]:
            raise HTTPException(409, "量表配置已更新或撤回，请重新开始")
        if set(answers) != {item["id"] for item in scale["items"]}:
            raise HTTPException(422, "请完整填写量表，且不要添加额外题目")
        allowed = {choice["value"] for choice in scale["choices"]}
        if any(type(value) is not int or value not in allowed for value in answers.values()):
            raise HTTPException(422, "量表选项无效")
        if row["status"] == "completed":
            if row["submit_request_key"] == request_key and payload["answers"] == answers:
                return {**payload["result"], "duplicate": True}
            raise HTTPException(409, "本次量表已经提交，请勿覆盖答案")
        raw_score = sum(answers.values())
        score = raw_score * scale["scoring"]["multiplier"]
        result = {"id": record_id, "scaleId": row["scale_id"], "version": row["scale_version"],
                  "title": scale["title"], "status": "completed", "rawScore": raw_score, "score": score,
                  "interpretation": INTERPRETATION, "completedAt": now, "expiresAt": row["expires_at"]}
        payload.update({"answers": answers, "result": result})
        connection.execute(
            """UPDATE psychology_sessions SET status='completed',payload_encrypted=?,
            submit_request_key=?,completed_at=? WHERE id=?""",
            (_encrypt(payload), request_key, now, record_id),
        )
        repository.audit(connection, row, "session", "completed", now, "student", account_id)
        return result


def list_results(account_id: int) -> dict:
    now = _now().isoformat()
    with repository.transaction(now) as connection:
        rows = connection.execute(
            "SELECT * FROM psychology_sessions WHERE account_id=? AND status='completed' ORDER BY created_at DESC LIMIT 100",
            (account_id,),
        ).fetchall()
        return {"items": [_decrypt(row["payload_encrypted"])["result"] for row in rows]}


def delete_result(account_id: int, record_id: str) -> dict:
    now = _now().isoformat()
    with repository.transaction(now) as connection:
        row = _owned_session(connection, account_id, record_id)
        if row["status"] == "deleted":
            return {"id": record_id, "status": "deleted"}
        # Remove copies that were explicitly shared in human-support requests too.
        requests = connection.execute(
            "SELECT * FROM psychology_support_requests WHERE account_id=? AND payload_encrypted IS NOT NULL",
            (account_id,),
        ).fetchall()
        for request in requests:
            payload = _decrypt(request["payload_encrypted"])
            if payload.get("sharedResultId") == record_id:
                payload.pop("sharedResult", None)
                payload.pop("sharedResultId", None)
                connection.execute(
                    "UPDATE psychology_support_requests SET payload_encrypted=?,version=version+1,updated_at=? WHERE id=?",
                    (_encrypt(payload), now, request["id"]),
                )
                repository.audit(connection, request, "request", "result_unshared", now, "student", account_id)
        connection.execute(
            "UPDATE psychology_sessions SET payload_encrypted=NULL,submit_request_key=NULL,status='deleted' WHERE id=?",
            (record_id,),
        )
        repository.audit(connection, row, "session", "deleted", now, "student", account_id)
    return {"id": record_id, "status": "deleted"}


def _request_view(row, payload: dict | None = None, *, staff: bool = False) -> dict:
    result = {"id": row["id"], "status": row["status"], "version": row["version"],
              "createdAt": row["created_at"], "updatedAt": row["updated_at"], "expiresAt": row["expires_at"]}
    if payload:
        result["reason"] = payload["reason"]
        if payload.get("sharedResult"):
            result["sharedResult"] = payload["sharedResult"]
            result["sharedResultId"] = payload["sharedResultId"]
        if staff:
            result["staffNote"] = payload.get("staffNote", "")
    return result


def create_request(account_id: int, *, reason: str, consentVersion: str, consent: bool,
                   sharedResultId: str | None, shareResultConsent: bool, requestId: str) -> dict:
    _require_consent(consentVersion, consent)
    if not reason.strip():
        raise HTTPException(422, "请填写申请说明")
    if sharedResultId and shareResultConsent is not True:
        raise HTTPException(422, "共享量表结果需要另行明确同意")
    request_key = _request_key(requestId)
    now = _now()
    with repository.transaction(now.isoformat()) as connection:
        if not _active_staff(connection):
            raise HTTPException(503, "尚未配置可处理申请的支持人员，请使用已公布的联系方式")
        existing = connection.execute(
            "SELECT * FROM psychology_support_requests WHERE account_id=? AND request_key=?",
            (account_id, request_key),
        ).fetchone()
        if existing:
            old = _decrypt(existing["payload_encrypted"])
            if old["reason"] != reason or old.get("sharedResultId") != sharedResultId:
                raise HTTPException(409, "重复请求内容不同，请勿覆盖申请")
            return {**_request_view(existing, old), "duplicate": True}
        payload = {"reason": reason, "staffNote": "", "consentVersion": consentVersion,
                   "consentedAt": now.isoformat()}
        expires = now + timedelta(days=settings.psychology_retention_days)
        if sharedResultId:
            result_row = _owned_session(connection, account_id, sharedResultId)
            if result_row["status"] != "completed":
                raise HTTPException(409, "仅可共享本人未删除且未到期的结果")
            result = _decrypt(result_row["payload_encrypted"])["result"]
            payload.update({"sharedResultId": sharedResultId, "sharedResult": result,
                            "shareResultConsentedAt": now.isoformat()})
            # A copied result never outlives its original retention period.
            expires = min(expires, _time(result_row["expires_at"]))
        record_id = uuid4().hex
        connection.execute(
            """INSERT INTO psychology_support_requests
            (id,account_id,status,payload_encrypted,request_key,created_at,updated_at,expires_at)
            VALUES (?,?,'pending',?,?,?,?,?)""",
            (record_id, account_id, _encrypt(payload), request_key, now.isoformat(), now.isoformat(), expires.isoformat()),
        )
        row = repository.support_request(connection, account_id, record_id)
        repository.audit(connection, row, "request", "pending", now.isoformat(), "student", account_id)
        return _request_view(row, payload)


def list_requests(account_id: int) -> dict:
    with repository.transaction(_now().isoformat()) as connection:
        rows = connection.execute(
            "SELECT * FROM psychology_support_requests WHERE account_id=? ORDER BY created_at DESC LIMIT 100",
            (account_id,),
        ).fetchall()
        return {"items": [_request_view(row, _decrypt(row["payload_encrypted"]) if row["payload_encrypted"] else None)
                          for row in rows]}


def withdraw_request(account_id: int, record_id: str) -> dict:
    now = _now().isoformat()
    with repository.transaction(now) as connection:
        row = repository.support_request(connection, account_id, record_id)
        if row is None:
            raise HTTPException(404, "申请不存在")
        if row["status"] != "withdrawn":
            connection.execute(
                """UPDATE psychology_support_requests SET payload_encrypted=NULL,status='withdrawn',
                version=version+1,updated_at=? WHERE id=?""", (now, record_id),
            )
            repository.audit(connection, row, "request", "withdrawn", now, "student", account_id)
        return _request_view(repository.support_request(connection, account_id, record_id))


def staff_requests(staff_id: int, *, limit: int = 100, offset: int = 0) -> dict:
    now = _now().isoformat()
    with repository.transaction(now) as connection:
        _require_staff(connection, staff_id)
        query = "FROM psychology_support_requests r JOIN student_accounts a ON a.id=r.account_id WHERE r.payload_encrypted IS NOT NULL AND r.status NOT IN ('withdrawn','expired')"
        total = connection.execute("SELECT COUNT(*) " + query).fetchone()[0]
        rows = connection.execute(
            "SELECT r.*,a.name AS student_name,a.student_no " + query + " ORDER BY r.created_at LIMIT ? OFFSET ?",
            (limit, offset),
        ).fetchall()
        items = []
        for row in rows:
            item = _request_view(row, _decrypt(row["payload_encrypted"]), staff=True)
            item.update({"accountId": row["account_id"], "studentName": row["student_name"], "studentNo": row["student_no"]})
            items.append(item)
            repository.audit(connection, row, "request", "viewed", now, "staff", staff_id)
        return {"items": items, "total": total}


def update_request(staff_id: int, record_id: str, *, status: str, note: str, expectedVersion: int) -> dict:
    now = _now().isoformat()
    with repository.transaction(now) as connection:
        _require_staff(connection, staff_id)
        row = connection.execute("SELECT * FROM psychology_support_requests WHERE id=?", (record_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "申请不存在")
        if row["status"] in {"withdrawn", "expired"} or not row["payload_encrypted"]:
            raise HTTPException(410, "申请已撤回或到期")
        if row["version"] != expectedVersion:
            raise HTTPException(409, "申请已被更新，请刷新后重试")
        transitions = {"pending": {"accepted"}, "accepted": {"contacted", "closed"}, "contacted": {"closed"}}
        if status not in transitions.get(row["status"], set()):
            raise HTTPException(409, "申请状态变更无效")
        payload = _decrypt(row["payload_encrypted"])
        payload["staffNote"] = note
        connection.execute(
            """UPDATE psychology_support_requests SET payload_encrypted=?,status=?,version=version+1,
            updated_at=? WHERE id=? AND version=?""",
            (_encrypt(payload), status, now, record_id, expectedVersion),
        )
        repository.audit(connection, row, "request", status, now, "staff", staff_id)
        updated = connection.execute("SELECT * FROM psychology_support_requests WHERE id=?", (record_id,)).fetchone()
        return _request_view(updated, payload, staff=True)
