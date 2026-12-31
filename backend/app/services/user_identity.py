"""Authenticate unified users through their selected, revocable legacy session."""

import hashlib
import secrets
from contextlib import closing
from datetime import datetime, timedelta
from typing import TypedDict

from fastapi import Cookie, HTTPException

from app.core.config import settings
from app.core.database import get_connection
from app.core.extension_state import StateConflict, StateUnavailable, subject_key
from app.repositories import users
from app.services.security import (
    SESSION_DAYS,
    USER_SESSION_COOKIE as USER_SESSION_COOKIE,
    credential_session_row as _credential,
    system_capabilities,
    system_role,
    utc_now,
    utc_now_iso,
)


class UserContext(TypedDict):
    """Server-authoritative identity and authorization facts for one session."""

    userId: str
    userGeneration: str
    accountType: str
    accountId: int
    accountGeneration: str
    displayName: str
    accountStatus: str
    systemRole: str
    capabilities: list[str]
    organizationMemberships: list[str]
    organizationRevision: int | None
    restrictedActions: list[str]


def legacy_mapping_state(context: UserContext) -> str:
    """Report whether a unified context has an active legacy account anchor."""
    if context.get("accountStatus") != "active":
        return "revoked"
    if context.get("accountType") not in {"student", "teacher"} or not context.get("accountId"):
        return "unmapped"
    return "resolved"


def identity_error(status: int, code: str, message: str, **extra) -> HTTPException:
    return HTTPException(
        status, detail={"code": code, "message": message, "retryable": status == 503, **extra},
        headers={"Cache-Control": "no-store"},
    )


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _unavailable() -> HTTPException:
    return identity_error(503, "IDENTITY_UNAVAILABLE", "统一身份暂不可用")


def _session_required() -> HTTPException:
    return identity_error(401, "SESSION_REQUIRED", "请重新登录")


def ensure_account_mapping(account_type: str, account_id: int, subject: str) -> dict:
    mapping = users.ensure_mapping(account_type, account_id, subject)
    with closing(get_connection()) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        if subject_key(account_type, account_id, connection, allow_inactive=True) != subject:
            raise StateConflict("账号代次已变更")
        row = users.account_row(connection, account_type, account_id)
        target = (mapping["userId"], mapping["userGeneration"])
        anchors = (row["user_id"], row["user_generation"])
        if anchors == (None, None):
            connection.execute(
                f"UPDATE {account_type}_accounts SET user_id=?, user_generation=? WHERE id=?",
                (*target, account_id),
            )
        elif anchors != target:
            raise StateConflict("用户锚点不一致")
        from app.repositories.administrator_roles import preserve_bootstrap_grant
        preserve_bootstrap_grant(connection, account_type, users.account_row(connection, account_type, account_id))
        if account_type == "student":
            from app.repositories.flow_roster import bind_legacy_student_roster

            bind_legacy_student_roster(connection, users.account_row(connection, account_type, account_id))
    return mapping


def _context(record: dict, account_type: str, row, connection=None) -> UserContext:
    role = system_role(account_type, row, connection)
    restricted = []
    if row["must_change_password"]:
        restricted.append("change_password_required")
    # Apply the same account setup contract to both credential namespaces.
    # The bootstrap/password administrator path must remain reachable.
    if role != "system_admin" and not row["phone"]:
        restricted.append("phone_binding_required")
    return {
        "userId": record["userId"],
        "userGeneration": record["userGeneration"],
        # These fields identify the credential mapping for compatibility and
        # audit purposes. Business authorization is keyed by userId and
        # userGeneration.
        "accountType": account_type,
        "accountId": int(row["id"]),
        "accountGeneration": record["subjectKey"].rsplit(":", 1)[-1],
        "displayName": row["name"],
        "accountStatus": row["status"],
        "systemRole": role,
        "capabilities": system_capabilities(account_type, row, connection),
        "organizationMemberships": [],
        "organizationRevision": None,
        "restrictedActions": restricted,
    }


def exchange_session(credentials: dict[str, str | None], choice: str | None) -> tuple[str, int]:
    if not (settings.unified_identity_read and settings.unified_identity_write):
        raise _unavailable()
    with closing(get_connection()) as connection:
        candidates = {}
        for account_type, raw_token in credentials.items():
            if raw_token:
                token_hash = _digest(raw_token)
                row = _credential(connection, account_type, token_hash)
                if row:
                    candidates[account_type] = (row, token_hash)
        if not candidates or (choice and choice not in candidates):
            raise _session_required()
        if choice is None and len(candidates) > 1:
            raise identity_error(
                409, "ACCOUNT_SELECTION_REQUIRED", "请选择当前账号",
                candidates=[{"choice": kind, "displayName": row["name"]} for kind, (row, _) in candidates.items()],
            )
        account_type = choice or next(iter(candidates))
        row, token_hash = candidates[account_type]
        try:
            subject = subject_key(account_type, row["id"], connection)
        except ValueError as exc:
            raise _session_required() from exc
    token = secrets.token_urlsafe(32)
    expires = min(datetime.fromisoformat(row["session_expires_at"]), utc_now() + timedelta(days=SESSION_DAYS))
    try:
        mapping = ensure_account_mapping(account_type, row["id"], subject)
        users.save_session(_digest(token), {
            **mapping, "accountType": account_type, "accountId": row["id"],
            "credentialSessionRef": token_hash, "expiresAt": expires.isoformat(),
        })
    except (StateConflict, StateUnavailable, ValueError) as exc:
        raise _unavailable() from exc
    return token, max(0, int((expires - utc_now()).total_seconds()))


def _bound_credential(connection, record: dict):
    account_type = record["accountType"]
    row = _credential(connection, account_type, record["credentialSessionRef"])
    if (
        row is None or row["id"] != record["accountId"]
        or row["user_id"] != record["userId"] or row["user_generation"] != record["userGeneration"]
        or record["expiresAt"] <= utc_now_iso()
        or subject_key(account_type, row["id"], connection) != record["subjectKey"]
    ):
        raise _session_required()
    return row


def _require_unrestricted(context: dict) -> None:
    if context["restrictedActions"]:
        raise identity_error(403, "ACCOUNT_RESTRICTED", "请先完成账号设置")


def require_management_capability(context: dict, capability: str) -> dict:
    """Authorize an administrative operation from the server-issued capability set."""
    capabilities = context.get("capabilities")
    if not isinstance(capabilities, list) or capability not in capabilities:
        raise identity_error(403, "CAPABILITY_REQUIRED", "当前用户无权执行此管理操作",
                             capability=capability)
    if not context.get("userId") or not context.get("userGeneration"):
        raise identity_error(401, "SESSION_REQUIRED", "请重新登录")
    return context


def recheck_user_session(connection, record: dict) -> UserContext:
    """Verify the selected credential in the same SQL snapshot as a business action."""
    if record.get("authenticationMethod") == "bot_binding":
        from app.services.bot_task_identity import recheck_receiver

        return recheck_receiver(connection, record)
    try:
        row = _bound_credential(connection, record)
    except ValueError as exc:
        raise _session_required() from exc
    context = _context(record, record["accountType"], row, connection)
    _require_unrestricted(context)
    return context


def read_user_session(token: str | None) -> tuple[dict, dict]:
    if not settings.unified_identity_read:
        raise _unavailable()
    if not token:
        raise _session_required()
    try:
        record = users.read_session(_digest(token))
        if not record:
            raise _session_required()
        with closing(get_connection()) as connection:
            row = _bound_credential(connection, record)
            context = _context(record, record["accountType"], row, connection)
        users.resolve_mapping(record["userId"], record["userGeneration"], record["subjectKey"])
        if settings.unified_task_visibility:
            # Membership is an authorization input for task visibility. Keep
            # it in the server-issued context so routes do not reconstruct it
            # from legacy account types.
            from app.repositories import organizations

            membership = organizations.scope(record["userId"], record["userGeneration"])
            context["organizationMemberships"] = membership["directIds"]
            context["organizationRevision"] = membership["organizationRevision"]
        else:
            context["organizationRevision"] = None
        return record, context
    except StateUnavailable as exc:
        raise _unavailable() from exc
    except (StateConflict, ValueError) as exc:
        raise _session_required() from exc


def get_authenticated_user_context(moyin_user_session: str | None = Cookie(default=None)) -> UserContext:
    return read_user_session(moyin_user_session)[1]


def get_authenticated_user(moyin_user_session: str | None = Cookie(default=None)) -> UserContext:
    """Compatibility dependency name for the public UserContext projection."""
    return get_authenticated_user_context(moyin_user_session)


def get_current_user_context(moyin_user_session: str | None = Cookie(default=None)) -> UserContext:
    """Resolve the server-authoritative context for a unified session."""
    context = read_user_session(moyin_user_session)[1]
    _require_unrestricted(context)
    return context


def get_current_user(moyin_user_session: str | None = Cookie(default=None)) -> dict:
    return get_current_user_context(moyin_user_session)


def get_current_user_session(token: str | None) -> dict:
    record, context = read_user_session(token)
    _require_unrestricted(context)
    # Keep the private session binding fields for server-side authorization
    # rechecks while making the common UserContext available to every caller.
    return {**record, **context}


def revoke_session(token: str, *, revoke_credential: bool) -> None:
    token_hash = _digest(token)
    try:
        record = users.read_session(token_hash)
        if record and revoke_credential:
            account_type = record["accountType"]
            if account_type not in users.ACCOUNT_TYPES:
                raise StateConflict("账号来源无效")
            with closing(get_connection()) as connection, connection:
                connection.execute(
                    f"DELETE FROM {account_type}_sessions WHERE token_hash=? AND {account_type}_account_id=?",
                    (record["credentialSessionRef"], record["accountId"]),
                )
        users.remove_session(token_hash)
    except (StateConflict, StateUnavailable) as exc:
        raise _unavailable() from exc
