"""Authentication primitives for external bot integrations.

The AstrBot plugin never receives a Moyin password or browser cookie. One-use
codes bind a chat identity to an existing account; SSO tokens remain short-lived.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import sqlite3
import uuid
from datetime import UTC, datetime, timedelta
from typing import TypedDict

from app.core.config import settings
from app.core.database import get_connection
from app.core.extension_state import command, current_state, subject_key, validate_subject


class BotIntegrationError(ValueError):
    """Base error for expected integration failures."""


class BotBindingError(BotIntegrationError):
    """Raised when a binding code cannot be consumed."""


class BotOperatorBindingError(BotIntegrationError):
    """Raised when the operator cannot identify one current student binding."""

    def __init__(self, message: str, *, status_code: int = 409):
        super().__init__(message)
        self.status_code = status_code


class BotSsoError(BotIntegrationError):
    """Raised when an SSO token cannot be consumed."""


class BotSsoPasswordRequired(BotSsoError):
    """System administrators authenticate directly on the website."""


class IssuedBindCode(TypedDict):
    codeId: str
    code: str
    expiresAt: str | None


def _now() -> datetime:
    now = datetime.now(UTC)
    try:
        tx = current_state()
    except RuntimeError:
        return now
    previous = int(tx.get("control/lastClock", 0))
    if int(now.timestamp()) < previous - 30:
        raise BotIntegrationError("服务器时间回退，请校准后重试")
    if hasattr(tx, "put"):
        tx.put("control/lastClock", max(previous, int(now.timestamp())))
    return now


def _iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat()


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _safe_redirect_path(path: str, account_role: str, *, super_admin: bool = False) -> str:
    # Accept known frontend routes only. Encoded delimiters and dot segments are
    # deliberately excluded rather than relying on proxy/browser normalization.
    if account_role == "student":
        valid = (
            path in {"/student", "/student/change-password"}
            or re.fullmatch(r"/student/flows/[A-Za-z0-9_-]+", path) is not None
        )
    else:
        valid = (
            path in {"/academic-flow", "/profile", "/workflow-templates"}
            or re.fullmatch(r"/academic-flow/[A-Za-z0-9_-]+", path) is not None
        )
    if not valid:
        raise BotSsoError("SSO 跳转路径无效")
    return path


def _account(connection: sqlite3.Connection, role: str, account_id: int) -> sqlite3.Row:
    if role == "student":
        row = connection.execute(
            "SELECT * FROM student_accounts WHERE id = ? AND status = 'active' AND account_kind = 'normal'",
            (account_id,),
        ).fetchone()
    elif role == "teacher":
        row = connection.execute(
            "SELECT * FROM teacher_accounts WHERE id = ? AND status = 'active'", (account_id,)
        ).fetchone()
    else:
        row = None
    if row is None:
        raise BotBindingError("Moyin 账号已停用或不存在")
    return row


def write_bot_audit(
    action: str,
    *,
    actor_id: str,
    entity_id: str,
    details: dict[str, object] | None = None,
    connection: sqlite3.Connection | None = None,
) -> None:
    # Never put binding codes, SSO tokens, signatures or keys in audit payloads.
    values = (
        actor_id,
        action,
        entity_id,
        json.dumps(details or {}, ensure_ascii=False),
        _iso(_now()),
    )
    sql = """INSERT INTO audit_logs
             (actor_id, action, entity_type, entity_id, after_data, reason, created_at)
             VALUES (?, ?, 'bot_integration', ?, ?, '企业微信集成', ?)"""
    if connection is not None:
        connection.execute(sql, values)
    else:
        with get_connection() as audit_connection:
            audit_connection.execute(sql, values)


NEVER_EXPIRES = "never"
BIND_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def bind_code_is_active(value: str, now: datetime) -> bool:
    if value == NEVER_EXPIRES:
        return True
    try:
        expiry = datetime.fromisoformat(value)
        return expiry.tzinfo is not None and expiry > now
    except (TypeError, ValueError):
        return False


def _binding_response(binding_id, binding):
    try:
        role, account_id = validate_subject(binding["subjectKey"])
    except ValueError as exc:
        raise BotBindingError(str(exc)) from exc
    with get_connection() as conn:
        account = _account(conn, role, account_id)
    # Keep the legacy account id for storage adapters while exposing the
    # canonical user pair to bot clients and plugin archives.  A deployment
    # running before unified-user migration may not have these columns yet, so
    # the subject key remains the last-resort source of the generation fence.
    canonical_user_id = account["user_id"] if "user_id" in account.keys() else None
    canonical_generation = account["user_generation"] if "user_generation" in account.keys() else None
    if not canonical_user_id:
        canonical_user_id = f"{role}:{account_id}"
    if not canonical_generation:
        canonical_generation = binding["subjectKey"].rsplit(":", 1)[1]
    return {"role": role, "accountId": account_id, "bindingId": binding_id,
        "boundAt": binding["boundAt"], "bindingGeneration": binding["generation"],
        "accountGeneration": binding["subjectKey"].rsplit(":", 1)[1],
        "moyinUserId": str(canonical_user_id),
        "moyinUserGeneration": str(canonical_generation),
        "subjectKey": binding["subjectKey"],
        "mustChangePassword": bool(account["must_change_password"]),
        "phoneBound": bool(account["phone"]),
        "corpId": binding["channelId"], "platform": binding["platform"],
        "wecomUserId": binding["externalUserId"]}


def _find_binding(corp_id, platform, user_id):
    return next(((key[9:], value) for key, value in current_state().scan("bindings/")
        if (value["channelId"], value["platform"], value["externalUserId"]) == (corp_id, platform, user_id)), (None, None))


@command
def issue_code_hash(*, account_role, account_id, created_by_teacher_id, code_hash, ttl_seconds=None):
    if ttl_seconds is not None and ttl_seconds <= 0:
        raise BotIntegrationError("绑定码有效期必须大于零")
    tx = current_state()
    subject = subject_key(account_role, account_id)
    issuer = subject_key("teacher", created_by_teacher_id)
    now = _now()
    for key, row in tx.scan("bindCodes/"):
        if row["subjectKey"] == subject and not row.get("usedAt"):
            tx.delete(key)
    code_id = str(uuid.uuid4())
    if tx.get("bindCodes/" + code_hash) is not None:
        raise BotIntegrationError("绑定码生成冲突，请重试")
    expires_at = _iso(now + timedelta(seconds=ttl_seconds)) if ttl_seconds is not None else None
    tx.put("bindCodes/" + code_hash, {"codeId": code_id, "subjectKey": subject,
        "issuedBy": issuer, "expiresAt": expires_at or NEVER_EXPIRES, "createdAt": _iso(now)})
    write_bot_audit("bot.bind_code.created", actor_id=f"teacher:{created_by_teacher_id}",
        entity_id=f"{account_role}:{account_id}", details={"codeId": code_id})
    return {"codeId": code_id, "expiresAt": expires_at}


def create_bind_code(*, account_role, account_id, created_by_teacher_id, ttl_seconds=None):
    code = "".join(secrets.choice(BIND_CODE_ALPHABET) for _ in range(16))
    result = issue_code_hash(account_role=account_role, account_id=account_id,
        created_by_teacher_id=created_by_teacher_id, code_hash=_hash(code), ttl_seconds=ttl_seconds)
    return code, result["expiresAt"]


def consume_bind_code(*, code, corp_id, platform, wecom_user_id, request_id=None,
                      expected_binding_id=None, expected_bound_at=None, expected_unbound=None):
    return consume_code_hash(code_hash=_hash(code.strip().upper()), corp_id=corp_id, platform=platform,
        wecom_user_id=wecom_user_id, request_id=request_id, expected_binding_id=expected_binding_id,
        expected_bound_at=expected_bound_at, expected_unbound=expected_unbound)


@command
def consume_code_hash(*, code_hash, corp_id, platform, wecom_user_id, request_id=None,
                      expected_binding_id=None, expected_bound_at=None, expected_unbound=None):
    tx = current_state()
    binding_id, existing = _find_binding(corp_id, platform, wecom_user_id)
    request_hash = _hash(json.dumps([code_hash, expected_binding_id, expected_bound_at, expected_unbound]))
    request_key = "requests/bind/" + _hash(json.dumps([corp_id, platform, wecom_user_id, request_id]))
    prior = tx.get(request_key) if request_id else None
    if prior:
        if prior["requestHash"] != request_hash:
            raise BotBindingError("请求 ID 已用于其他操作")
        if not existing or existing["status"] != "active" or existing["generation"] != prior["generation"]:
            raise BotBindingError("原绑定已变更，请重新发起绑定")
        return _binding_response(binding_id, existing)
    if expected_unbound is True and existing and existing["status"] == "active":
        raise BotBindingError("聊天绑定已变更，请重新发起绑定")
    if expected_binding_id is not None or expected_bound_at is not None:
        if not existing or existing["status"] != "active" or binding_id != expected_binding_id or existing["boundAt"] != expected_bound_at:
            raise BotBindingError("聊天绑定已变更，请重新发起绑定")
    row = tx.get("bindCodes/" + code_hash)
    if not row or row.get("usedAt") or not bind_code_is_active(row["expiresAt"], _now()):
        raise BotBindingError("绑定码无效、已使用或已过期")
    issuer = row.get("issuedBy")
    target = row.get("subjectKey")
    if (not isinstance(issuer, str) or not isinstance(target, str)
            or tx.get("deletions/" + issuer) is not None
            or tx.get("deletions/" + target) is not None):
        # A restored JSON/SQLite snapshot may contain a code issued before a
        # completed account deletion. Consume-time fencing is required even
        # when restore-time projection cleanup has not run yet.
        tx.delete("bindCodes/" + code_hash)
        raise BotBindingError("绑定码签发人或目标账号已删除")
    try:
        validate_subject(row["subjectKey"])
    except ValueError as exc:
        raise BotBindingError("目标账号已停用或代次已变化") from exc
    if existing and existing["status"] == "active" and existing["subjectKey"] != row["subjectKey"]:
        raise BotBindingError("该聊天账号已绑定其他墨印账号")
    now = _iso(_now())
    if existing and now <= existing["boundAt"]:
        now = _iso(datetime.fromisoformat(existing["boundAt"]) + timedelta(microseconds=1))
    binding_id = binding_id or str(uuid.uuid4())
    binding = {"platform": platform, "channelId": corp_id, "externalUserId": wecom_user_id,
        "subjectKey": row["subjectKey"], "generation": uuid.uuid4().hex, "status": "active",
        "boundAt": now, "lastSeenAt": now}
    row["usedAt"] = now
    tx.put("bindCodes/" + code_hash, row)
    tx.put("bindings/" + binding_id, binding)
    if request_id:
        tx.put(request_key, {"subjectKey": row["subjectKey"], "requestHash": request_hash,
            "generation": binding["generation"], "expiresAt": _iso(_now() + timedelta(days=1))})
    write_bot_audit("bot.binding.consumed", actor_id="binding:" + binding_id, entity_id=row["subjectKey"])
    return _binding_response(binding_id, binding)


@command
def get_operator_student_binding(*, account_id: int, channel_id: str) -> dict[str, object]:
    """Read one student binding without refreshing activity or exposing private data."""
    if not isinstance(channel_id, str) or not channel_id.strip() or len(channel_id) > 256:
        raise BotOperatorBindingError("通知渠道无效", status_code=422)
    channel_id = channel_id.strip()
    with get_connection() as connection:
        account = connection.execute(
            """SELECT id, student_no, name FROM student_accounts
               WHERE id = ? AND status = 'active' AND account_kind = 'normal'""",
            (account_id,),
        ).fetchone()
        if account is None:
            raise BotOperatorBindingError("学生账号不存在或已停用", status_code=404)
        try:
            subject = subject_key("student", account_id, connection=connection)
        except ValueError as exc:
            raise BotOperatorBindingError("学生账号不存在或已停用", status_code=404) from exc

    matches = [
        (key.removeprefix("bindings/"), binding)
        for key, binding in current_state().scan("bindings/")
        if binding.get("subjectKey") == subject
        and binding.get("status") == "active"
        and binding.get("platform") == "wecom_ai_bot"
        and binding.get("channelId") == channel_id
    ]
    if not matches:
        raise BotOperatorBindingError("学生尚未绑定当前企业微信机器人")
    if len(matches) != 1:
        raise BotOperatorBindingError("学生在当前企业微信机器人存在多个有效绑定，请先处理重复绑定")
    binding_id, binding = matches[0]
    if not binding_id or any(
        not isinstance(binding.get(field), str) or not binding[field].strip()
        for field in ("externalUserId", "boundAt")
    ):
        raise BotOperatorBindingError("当前绑定数据无效，请重新绑定")
    result: dict[str, object] = {
        "accountId": int(account["id"]),
        "studentNo": str(account["student_no"]),
        "name": str(account["name"]),
        "platform": "wecom_ai_bot",
        "channelId": channel_id,
        "userId": binding["externalUserId"],
        "bindingId": binding_id,
        "boundAt": binding["boundAt"],
    }
    if "user_id" in account.keys() and account["user_id"]:
        result["moyinUserId"] = str(account["user_id"])
    if "user_generation" in account.keys() and account["user_generation"]:
        result["moyinUserGeneration"] = str(account["user_generation"])
    if "generation" in binding:
        generation = binding["generation"]
        if not isinstance(generation, str) or not generation.strip():
            raise BotOperatorBindingError("当前绑定代次无效，请重新绑定")
        result["bindingGeneration"] = generation
    return result


@command
def resolve_binding(*, corp_id, platform, wecom_user_id):
    binding_id, binding = _find_binding(corp_id, platform, wecom_user_id)
    if not binding or binding["status"] != "active":
        raise BotBindingError("聊天账号尚未绑定墨印账号，请先发送 /moyin bind <绑定码>")
    result = _binding_response(binding_id, binding)
    # Avoid a durable write per read-only workflow query.
    now = _now()
    if (now - datetime.fromisoformat(binding["lastSeenAt"])).total_seconds() >= 300:
        binding["lastSeenAt"] = _iso(now)
        current_state().put("bindings/" + binding_id, binding)
    return result


@command
def check_binding(binding_id, account_role, account_id, expected_bound_at=None):
    tx = current_state()
    binding = tx.get("bindings/" + binding_id)
    subject = subject_key(account_role, account_id)
    if not binding or binding["status"] != "active" or binding["subjectKey"] != subject or (
            expected_bound_at is not None and binding["boundAt"] != expected_bound_at):
        raise BotBindingError("账号绑定已变更，请重新读取上下文")
    return _binding_response(binding_id, binding)


def create_sso_token(*, account_role, account_id, binding_id, redirect_path, ttl_seconds=None, _authorization=None):
    token = secrets.token_urlsafe(32)
    expires = issue_sso_hash(token_hash=_hash(token), account_role=account_role,
        account_id=account_id, binding_id=binding_id, redirect_path=redirect_path, ttl_seconds=ttl_seconds,
        _authorization=_authorization)
    return token, expires


@command
def issue_sso_hash(*, token_hash, account_role, account_id, binding_id, redirect_path, ttl_seconds=None):
    tx = current_state()
    check_binding(binding_id, account_role, account_id)
    binding = tx.get("bindings/" + binding_id)
    with get_connection() as conn:
        _require_bot_sso_account(conn, account_role, account_id)
    redirect_path = _safe_redirect_path(redirect_path, account_role)
    ttl = settings.bot_sso_ttl_seconds if ttl_seconds is None else int(ttl_seconds)
    if ttl <= 0 or ttl > 3600:
        raise BotSsoError("SSO 有效期无效")
    expires = _iso(_now() + timedelta(seconds=ttl))
    tx.put("sso/" + token_hash, {"bindingId": binding_id, "bindingGeneration": binding["generation"],
        "redirectPath": redirect_path, "expiresAt": expires})
    write_bot_audit(
        "bot.sso.issued",
        actor_id=f"binding:{binding_id}",
        entity_id=f"{account_role}:{account_id}",
        details={"redirectPath": redirect_path, "expiresAt": expires},
    )
    return expires


@command
def consume_sso_hash(token_hash, session_hash=None):
    tx = current_state()
    key = "sso/" + token_hash
    value = tx.get(key)
    if not value or value.get("usedAt") or value["expiresAt"] <= _iso(_now()):
        raise BotSsoError("SSO 链接无效、已使用或已过期")
    binding = tx.get("bindings/" + value["bindingId"])
    if not binding or binding["status"] != "active" or binding["generation"] != value["bindingGeneration"]:
        raise BotSsoError("机器人账号绑定已失效")
    try:
        response = _binding_response(value["bindingId"], binding)
    except BotBindingError as exc:
        raise BotSsoError("机器人账号绑定已失效") from exc
    with get_connection() as conn:
        _require_bot_sso_account(conn, response["role"], response["accountId"])
    redirect = _safe_redirect_path(value["redirectPath"], response["role"])
    value["usedAt"] = _iso(_now())
    tx.put(key, value)
    write_bot_audit(
        "bot.sso.consumed",
        actor_id=f"binding:{value['bindingId']}",
        entity_id=f"{response['role']}:{response['accountId']}",
        details={"redirectPath": redirect},
    )
    if session_hash:
        tx.put("sessionIntents/" + session_hash, {"subjectKey": binding["subjectKey"],
            "bindingId": value["bindingId"], "bindingGeneration": binding["generation"],
            "status": "pending", "leaseUntil": _iso(_now() + timedelta(seconds=60)),
            "expiresAt": _iso(_now() + timedelta(days=30))})
    return {"role": response["role"], "accountId": response["accountId"],
        "subjectKey": binding["subjectKey"], "redirectPath": "/student/change-password"
        if response["role"] == "student" and response["mustChangePassword"] else redirect}


def _require_bot_sso_account(connection, role, account_id):
    try:
        account = _account(connection, role, account_id)
    except BotBindingError as exc:
        raise BotSsoError("机器人账号绑定已失效") from exc
    if role == "teacher" and account["role"] == "super_admin":
        raise BotSsoPasswordRequired("请在墨印网页使用账号和密码登录")


@command
def confirm_session_intent(session_hash):
    tx = current_state()
    key = "sessionIntents/" + session_hash
    value = tx.get(key)
    if not value or value["status"] != "pending" or value["leaseUntil"] <= _iso(_now()):
        raise BotSsoError("登录签发已中止，请重新获取链接")
    try:
        role, account_id = validate_subject(value["subjectKey"])
    except ValueError as exc:
        raise BotSsoError("登录期间账号代次已变更") from exc
    with get_connection() as conn:
        _require_bot_sso_account(conn, role, account_id)
    binding = tx.get("bindings/" + value["bindingId"])
    if not binding or binding["status"] != "active" or binding["generation"] != value["bindingGeneration"]:
        raise BotSsoError("登录期间绑定已变更，请重新获取链接")
    value["status"] = "confirmed"
    tx.put(key, value)
    return True


def consume_sso_token(token):
    """Consume once; the existing browser route uses the prepared OA session."""
    from app.services.security import SESSION_DAYS
    session = secrets.token_urlsafe(32)
    session_hash = _hash(session)
    identity = consume_sso_hash(_hash(token), session_hash)
    role, account_id = identity["role"], identity["accountId"]
    try:
        with get_connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            _require_bot_sso_account(conn, role, account_id)
            try:
                if subject_key(role, account_id, conn) != identity["subjectKey"]:
                    raise BotSsoError("账号代次已变更")
            except ValueError as exc:
                raise BotSsoError("账号代次已变更") from exc
            now = _now()
            values = (account_id, session_hash, _iso(now + timedelta(days=SESSION_DAYS)), _iso(now))
            if role == "teacher":
                conn.execute("""
                    INSERT INTO teacher_sessions
                        (teacher_account_id, token_hash, expires_at, created_at, auth_method)
                    VALUES (?, ?, ?, ?, 'bot_sso')
                """, values)
            else:
                conn.execute("""
                    INSERT INTO student_sessions (student_account_id, token_hash, expires_at, created_at)
                    VALUES (?, ?, ?, ?)
                """, values)
        confirm_session_intent(session_hash)
    except Exception:
        with get_connection() as conn:
            conn.execute(f"DELETE FROM {role}_sessions WHERE token_hash = ?", (session_hash,))
        raise
    return {**identity, "sessionToken": session}


@command
def revoke_bindings(*, account_role, account_id, actor_id, binding_id=None,
                    expected_bound_at=None, request_id=None):
    tx = current_state()
    subject = subject_key(account_role, account_id)
    request_key = "requests/unbind/" + _hash(json.dumps([subject, actor_id, binding_id, expected_bound_at, request_id]))
    prior = tx.get(request_key) if request_id else None
    if prior:
        for key, generation in prior["generations"].items():
            current = tx.get(key)
            if not current or current["generation"] != generation or current["status"] != "revoked":
                raise BotBindingError("原绑定已变更，请重新发起解绑")
        return {"revoked": True, "bindingId": binding_id}
    selected = [(key, row) for key, row in tx.scan("bindings/") if row["subjectKey"] == subject
        and (binding_id is None or key == "bindings/" + binding_id)]
    for key, row in selected:
        if expected_bound_at is not None and row["boundAt"] != expected_bound_at:
            raise BotBindingError("学生绑定已变更，请重新发起解绑")
        row["status"] = "revoked"
        row["generation"] = uuid.uuid4().hex
        tx.put(key, row)
    if binding_id and not selected:
        raise BotBindingError("账号绑定不存在")
    for key, row in tx.scan("bindCodes/"):
        if row["subjectKey"] == subject:
            tx.delete(key)
    for key, row in tx.scan("turns/"):
        if row["subjectKey"] == subject and (binding_id is None or row["bindingId"] == binding_id):
            tx.delete(key)
    from app.repositories.bot_outbox import cancel_subject_events
    cancel_subject_events(subject, "account_revoked")
    write_bot_audit("bot.binding.revoked", actor_id=actor_id, entity_id=subject,
        details={"bindingId": binding_id})
    if request_id:
        tx.put(request_key, {"subjectKey": subject,
            "generations": {key: tx.get(key)["generation"] for key, row in selected},
            "expiresAt": _iso(_now() + timedelta(days=1))})
    return {"revoked": True, "bindingId": binding_id}
