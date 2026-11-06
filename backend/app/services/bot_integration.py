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
from app.repositories.bot_outbox import cancel_account_events


class BotIntegrationError(ValueError):
    """Base error for expected integration failures."""


class BotBindingError(BotIntegrationError):
    """Raised when a binding code cannot be consumed."""


class BotSsoError(BotIntegrationError):
    """Raised when an SSO token cannot be consumed."""


class IssuedBindCode(TypedDict):
    codeId: str
    code: str
    expiresAt: str | None


def _now() -> datetime:
    return datetime.now(UTC)


def _iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat()


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _idempotent_response(
    connection: sqlite3.Connection,
    *,
    scope: str,
    request_id: str | None,
    request_hash: str,
) -> dict[str, object] | None:
    """Return a previously committed action response, if any.

    The request id is scoped to the authenticated action and its payload hash is
    checked so a caller cannot reuse an id for a different mutation.
    """
    if not request_id:
        return None
    row = connection.execute(
        "SELECT request_hash, response_json FROM bot_action_idempotency "
        "WHERE scope = ? AND request_id = ?",
        (scope, request_id),
    ).fetchone()
    if row is None:
        return None
    if str(row["request_hash"]) != request_hash:
        raise BotBindingError("请求 ID 已用于其他操作")
    try:
        value = json.loads(str(row["response_json"]))
    except (TypeError, ValueError) as exc:
        raise BotBindingError("幂等请求记录无效，请重新发起操作") from exc
    if not isinstance(value, dict):
        raise BotBindingError("幂等请求记录无效，请重新发起操作")
    return value


def _save_idempotent_response(
    connection: sqlite3.Connection,
    *,
    scope: str,
    request_id: str | None,
    request_hash: str,
    response: dict[str, object],
) -> None:
    if not request_id:
        return
    connection.execute(
        "INSERT INTO bot_action_idempotency "
        "(scope, request_id, request_hash, response_json, created_at) VALUES (?, ?, ?, ?, ?)",
        (scope, request_id, request_hash, json.dumps(response, ensure_ascii=False), _iso(_now())),
    )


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
        if super_admin and path in {
            "/admin/models",
            "/admin/database",
            "/admin/teacher-invitations",
        }:
            valid = True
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


def create_bind_code(
    *,
    account_role: str,
    account_id: int,
    created_by_teacher_id: int,
    ttl_seconds: int | None = None,
) -> tuple[str, str | None]:
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        result = issue_bind_code_in_connection(
            connection,
            account_role=account_role,
            account_id=account_id,
            created_by_teacher_id=created_by_teacher_id,
            ttl_seconds=ttl_seconds,
        )
    return result["code"], result["expiresAt"]


NEVER_EXPIRES = "never"
BIND_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def bind_code_is_active(value: str, now: datetime) -> bool:
    """Interpret legacy ISO timestamps and the explicit long-lived marker."""
    if value == NEVER_EXPIRES:
        return True
    try:
        expiry = datetime.fromisoformat(value)
        return expiry.tzinfo is not None and expiry > now
    except (TypeError, ValueError):
        return False


def expire_unused_bind_codes(
    connection: sqlite3.Connection, *, account_role: str, account_id: int, now: datetime
) -> int:
    rows = connection.execute(
        "SELECT id, expires_at FROM bot_bind_codes "
        "WHERE account_role = ? AND account_id = ? AND used_at IS NULL",
        (account_role, account_id),
    ).fetchall()
    ids = [row["id"] for row in rows if bind_code_is_active(row["expires_at"], now)]
    connection.executemany(
        "UPDATE bot_bind_codes SET expires_at = ? WHERE id = ? AND used_at IS NULL",
        [(_iso(now), code_id) for code_id in ids],
    )
    return len(ids)


def issue_bind_code_in_connection(
    connection: sqlite3.Connection,
    *,
    account_role: str,
    account_id: int,
    created_by_teacher_id: int,
    ttl_seconds: int | None = None,
) -> IssuedBindCode:
    """Caller owns the transaction: rotation, insertion and audit are atomic."""
    if account_role not in {"student", "teacher"}:
        raise BotIntegrationError("账号角色无效")
    if ttl_seconds is not None and ttl_seconds <= 0:
        raise BotIntegrationError("绑定码有效期必须大于零")
    now = _now()
    expires_at = _iso(now + timedelta(seconds=ttl_seconds)) if ttl_seconds is not None else None
    _account(connection, account_role, account_id)
    expired = expire_unused_bind_codes(
        connection, account_role=account_role, account_id=account_id, now=now
    )
    code_id = str(uuid.uuid4())
    for _ in range(8):
        code = "".join(secrets.choice(BIND_CODE_ALPHABET) for _ in range(16))
        code_hash = _hash(code)
        try:
            connection.execute(
                """INSERT INTO bot_bind_codes
                   (id, code_hash, account_role, account_id, created_by_teacher_id,
                    expires_at, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (code_id, code_hash, account_role, account_id, created_by_teacher_id,
                 expires_at or NEVER_EXPIRES, _iso(now)),
            )
            break
        except sqlite3.IntegrityError:
            if connection.execute(
                "SELECT 1 FROM bot_bind_codes WHERE code_hash = ?", (code_hash,)
            ).fetchone() is None:
                raise
    else:
        raise BotIntegrationError("绑定码生成冲突，请重新操作")
    write_bot_audit(
        "bot.bind_code.created",
        actor_id=f"teacher:{created_by_teacher_id}",
        entity_id=f"{account_role}:{account_id}",
        details={"codeId": code_id, "expiredUnusedCount": expired},
        connection=connection,
    )
    return {"codeId": code_id, "code": code, "expiresAt": expires_at}


def consume_bind_code(
    *,
    code: str,
    corp_id: str,
    platform: str,
    wecom_user_id: str,
    request_id: str | None = None,
    expected_binding_id: str | None = None,
    expected_bound_at: str | None = None,
    expected_unbound: bool | None = None,
) -> dict[str, object]:
    code_hash = _hash(code.strip().upper())
    request_hash = _hash(json.dumps({
        "code": code_hash, "expectedBindingId": expected_binding_id,
        "expectedBoundAt": expected_bound_at, "expectedUnbound": expected_unbound,
    }, separators=(",", ":")))
    scope = json.dumps(["bind", corp_id, platform, wecom_user_id], separators=(",", ":"))
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        replay = _idempotent_response(
            connection, scope=scope, request_id=request_id, request_hash=request_hash
        )
        existing = connection.execute(
            "SELECT id, account_role, account_id, status, bound_at FROM wecom_identity_bindings "
            "WHERE corp_id = ? AND platform = ? AND wecom_user_id = ?",
            (corp_id, platform, wecom_user_id),
        ).fetchone()
        if replay is not None:
            if (existing is None or existing["status"] != "active"
                    or str(existing["id"]) != str(replay.get("bindingId"))
                    or str(existing["bound_at"]) != str(replay.get("boundAt"))):
                raise BotBindingError("原绑定已变更，请重新发起绑定")
            return replay
        if expected_unbound is True and existing is not None and existing["status"] == "active":
            raise BotBindingError("聊天绑定已变更，请重新发起绑定")
        if expected_binding_id is not None or expected_bound_at is not None:
            if (existing is None or existing["status"] != "active"
                    or existing["id"] != expected_binding_id or existing["bound_at"] != expected_bound_at):
                raise BotBindingError("聊天绑定已变更，请重新发起绑定")
        # A request may have waited for a rotation/revocation transaction.
        # Check expiry against the time after acquiring the write lock.
        now = _now()
        row = connection.execute(
            """
            SELECT id, account_role, account_id, expires_at, used_at
            FROM bot_bind_codes
            WHERE code_hash = ?
            """,
            (code_hash,),
        ).fetchone()
        if row is None or row["used_at"] is not None:
            raise BotBindingError("绑定码无效或已使用")
        if not bind_code_is_active(row["expires_at"], now):
            raise BotBindingError("绑定码已过期或失效")
        _account(connection, str(row["account_role"]), int(row["account_id"]))

        existing = connection.execute(
            """
            SELECT id, account_role, account_id, status, bound_at
            FROM wecom_identity_bindings
            WHERE corp_id = ? AND platform = ? AND wecom_user_id = ?
            """,
            (corp_id, platform, wecom_user_id),
        ).fetchone()
        if (
            existing is not None
            and existing["status"] == "active"
            and (
                existing["account_role"] != row["account_role"]
                or int(existing["account_id"]) != int(row["account_id"])
            )
        ):
            raise BotBindingError("该聊天账号已绑定其他 Moyin 账号")

        connection.execute(
            "UPDATE bot_bind_codes SET used_at = ? WHERE id = ?",
            (_iso(now), row["id"]),
        )
        if existing is None:
            connection.execute(
                """
                INSERT INTO wecom_identity_bindings
                    (id, corp_id, platform, wecom_user_id, account_role, account_id,
                     bound_at, last_seen_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(uuid.uuid4()),
                    corp_id,
                    platform,
                    wecom_user_id,
                    row["account_role"],
                    row["account_id"],
                    _iso(now),
                    _iso(now),
                ),
            )
        else:
            connection.execute(
                """
                UPDATE wecom_identity_bindings
                SET status = 'active', account_role = ?, account_id = ?, bound_at = ?, last_seen_at = ?
                WHERE corp_id = ? AND platform = ? AND wecom_user_id = ?
                """,
                (
                    row["account_role"],
                    row["account_id"],
                    _iso(now),
                    _iso(now),
                    corp_id,
                    platform,
                    wecom_user_id,
                ),
            )
        write_bot_audit(
            "bot.binding.consumed",
            actor_id=f"wecom:{corp_id}:{platform}:{wecom_user_id}",
            entity_id=f"{row['account_role']}:{row['account_id']}",
            connection=connection,
        )
        bound_row = connection.execute(
            "SELECT id, account_role, account_id, status, bound_at FROM wecom_identity_bindings "
            "WHERE corp_id = ? AND platform = ? AND wecom_user_id = ?",
            (corp_id, platform, wecom_user_id),
        ).fetchone()
        response = _binding_response(connection, bound_row, corp_id, platform, wecom_user_id)
        _save_idempotent_response(
            connection, scope=scope, request_id=request_id,
            request_hash=request_hash, response=response,
        )
    return response


def _binding_response(connection, row, corp_id: str, platform: str, user_id: str) -> dict[str, object]:
    account = _account(connection, str(row["account_role"]), int(row["account_id"]))
    return {
        "role": str(row["account_role"]), "accountId": int(row["account_id"]),
        "bindingId": str(row["id"]), "boundAt": str(row["bound_at"]),
        "mustChangePassword": bool(account["must_change_password"]),
        "phoneBound": bool(account["phone"]) if row["account_role"] == "student" else None,
        "corpId": corp_id, "platform": platform, "wecomUserId": user_id,
    }


def resolve_binding(*, corp_id: str, platform: str, wecom_user_id: str) -> dict[str, object]:
    now = _iso(_now())
    with get_connection() as connection:
        row = connection.execute(
            """
            SELECT id, account_role, account_id, status, bound_at
            FROM wecom_identity_bindings
            WHERE corp_id = ? AND platform = ? AND wecom_user_id = ?
            """,
            (corp_id, platform, wecom_user_id),
        ).fetchone()
        if row is None or row["status"] != "active":
            raise BotBindingError("聊天账号尚未绑定 Moyin 账号，请先发送 /moyin bind <绑定码>")
        account = _account(connection, str(row["account_role"]), int(row["account_id"]))
        connection.execute(
            """
            UPDATE wecom_identity_bindings
            SET last_seen_at = ?
            WHERE corp_id = ? AND platform = ? AND wecom_user_id = ?
            """,
            (now, corp_id, platform, wecom_user_id),
        )
    return {
        "role": str(row["account_role"]),
        "accountId": int(row["account_id"]),
        "bindingId": str(row["id"]),
        "boundAt": str(row["bound_at"]),
        "mustChangePassword": bool(account["must_change_password"]),
        "phoneBound": bool(account["phone"]) if row["account_role"] == "student" else None,
        "corpId": corp_id,
        "platform": platform,
        "wecomUserId": wecom_user_id,
    }


def create_sso_token(
    *,
    account_role: str,
    account_id: int,
    binding_id: str,
    redirect_path: str,
    ttl_seconds: int | None = None,
) -> tuple[str, str]:
    if account_role not in {"student", "teacher"}:
        raise BotSsoError("账号角色无效")
    now = _now()
    expires_at = now + timedelta(seconds=ttl_seconds or settings.bot_sso_ttl_seconds)
    token = secrets.token_urlsafe(32)
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        try:
            account = _account(connection, account_role, account_id)
        except BotBindingError as exc:
            raise BotSsoError(str(exc)) from exc
        binding = connection.execute(
            "SELECT 1 FROM wecom_identity_bindings WHERE id = ? AND status = 'active' AND account_role = ? AND account_id = ?",
            (binding_id, account_role, account_id),
        ).fetchone()
        if binding is None:
            raise BotSsoError("机器人账号绑定已失效")
        redirect_path = _safe_redirect_path(
            redirect_path,
            account_role,
            super_admin=account_role == "teacher" and account["role"] == "super_admin",
        )
        connection.execute(
            """
            INSERT INTO bot_sso_tokens
                (id, token_hash, account_role, account_id, binding_id, redirect_path, expires_at, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(uuid.uuid4()),
                _hash(token),
                account_role,
                account_id,
                binding_id,
                redirect_path,
                _iso(expires_at),
                _iso(now),
            ),
        )
        write_bot_audit(
            "bot.sso.issued",
            actor_id=f"binding:{binding_id}",
            entity_id=f"{account_role}:{account_id}",
            connection=connection,
        )
    return token, _iso(expires_at)


def consume_sso_token(token: str) -> dict[str, object]:
    now = _now()
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            """
            SELECT id, account_role, account_id, binding_id, redirect_path, expires_at, used_at
            FROM bot_sso_tokens
            WHERE token_hash = ?
            """,
            (_hash(token),),
        ).fetchone()
        if row is None or row["used_at"] is not None:
            raise BotSsoError("SSO 链接无效或已使用")
        try:
            expires_at = datetime.fromisoformat(str(row["expires_at"]))
        except ValueError as exc:
            raise BotSsoError("SSO 链接已失效") from exc
        if expires_at <= now:
            raise BotSsoError("SSO 链接已过期")
        binding = connection.execute(
            "SELECT 1 FROM wecom_identity_bindings WHERE id = ? AND status = 'active' AND account_role = ? AND account_id = ?",
            (row["binding_id"], row["account_role"], row["account_id"]),
        ).fetchone()
        if binding is None:
            raise BotSsoError("机器人账号绑定已失效")
        try:
            account = _account(connection, str(row["account_role"]), int(row["account_id"]))
        except BotBindingError as exc:
            raise BotSsoError(str(exc)) from exc
        redirect_path = _safe_redirect_path(
            str(row["redirect_path"]),
            str(row["account_role"]),
            super_admin=row["account_role"] == "teacher" and account["role"] == "super_admin",
        )
        connection.execute(
            "UPDATE bot_sso_tokens SET used_at = ? WHERE id = ?",
            (_iso(now), row["id"]),
        )
        write_bot_audit(
            "bot.sso.consumed",
            actor_id=f"binding:{row['binding_id']}",
            entity_id=f"{row['account_role']}:{row['account_id']}",
            connection=connection,
        )
    return {
        "role": str(row["account_role"]),
        "accountId": int(row["account_id"]),
        "redirectPath": "/student/change-password"
        if row["account_role"] == "student" and account["must_change_password"]
        else redirect_path,
    }


def revoke_bindings(
    *, account_role: str, account_id: int, actor_id: str, binding_id: str | None = None,
    expected_bound_at: str | None = None, request_id: str | None = None,
) -> dict[str, object]:
    """Revoke a binding (or all account bindings) and outstanding credentials."""
    if account_role not in {"student", "teacher"}:
        raise BotBindingError("账号角色无效")
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        scope = f"unbind:{binding_id or account_role + ':' + str(account_id)}"
        request_hash = _hash(json.dumps({"bindingId": binding_id, "boundAt": expected_bound_at, "accountRole": account_role, "accountId": account_id}, separators=(",", ":")))
        replay = _idempotent_response(
            connection, scope=scope, request_id=request_id, request_hash=request_hash
        )
        if replay is not None:
            return replay
        if binding_id is not None:
            current = connection.execute(
                "SELECT status, account_role, account_id, bound_at FROM wecom_identity_bindings WHERE id = ?",
                (binding_id,),
            ).fetchone()
            if (current is None or current["status"] != "active"
                    or current["account_role"] != account_role
                    or int(current["account_id"]) != account_id
                    or (expected_bound_at is not None and str(current["bound_at"]) != expected_bound_at)):
                raise BotBindingError("学生绑定已变更，请重新发起解绑")
        sql = "UPDATE wecom_identity_bindings SET status = 'revoked' WHERE account_role = ? AND account_id = ?"
        params: tuple[object, ...] = (account_role, account_id)
        if binding_id is not None:
            sql += " AND id = ?"
            params += (binding_id,)
        connection.execute(sql, params)
        if account_role == "student":
            from app.repositories.student_reflection import clear_binding_turns
            clear_binding_turns(connection, account_id, binding_id)
        connection.execute(
            "DELETE FROM bot_sso_tokens WHERE account_role = ? AND account_id = ?",
            (account_role, account_id),
        )
        connection.execute(
            "DELETE FROM bot_bind_codes WHERE account_role = ? AND account_id = ? AND used_at IS NULL",
            (account_role, account_id),
        )
        cancel_account_events(
            account_role,
            account_id,
            reason="account_revoked",
            connection=connection,
        )
        write_bot_audit(
            "bot.binding.revoked",
            actor_id=actor_id,
            entity_id=f"{account_role}:{account_id}",
            details={"bindingId": binding_id, "allBindings": binding_id is None},
            connection=connection,
        )
        response = {"revoked": True, "bindingId": binding_id}
        _save_idempotent_response(
            connection, scope=scope, request_id=request_id,
            request_hash=request_hash, response=response,
        )
    return response
