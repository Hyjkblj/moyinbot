import base64
import hashlib
import hmac
import secrets
import sqlite3
from contextlib import closing, nullcontext
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

from fastapi import Cookie, Depends, Header, HTTPException, Response, status

from app.core.config import settings
from app.core.database import get_connection

SESSION_COOKIE = "oa_session"
TEACHER_SESSION_COOKIE = "teacher_session"
USER_SESSION_COOKIE = "moyin_user_session"
SESSION_DAYS = 14
PASSWORD_ITERATIONS = 240_000
AccountType = Literal["student", "teacher"]
SYSTEM_ADMIN_CAPABILITIES = ("account.manage", "database.manage", "organization.manage")


def _has_column(row, name: str) -> bool:
    """Check a sqlite Row/dict column without relying on value membership."""
    keys = row.keys() if hasattr(row, "keys") else row
    return name in keys


def utc_now() -> datetime:
    return datetime.now(UTC)


def utc_now_iso() -> str:
    return utc_now().isoformat()


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt, PASSWORD_ITERATIONS
    )
    return "pbkdf2_sha256${}${}${}".format(
        PASSWORD_ITERATIONS,
        base64.urlsafe_b64encode(salt).decode("ascii"),
        base64.urlsafe_b64encode(digest).decode("ascii"),
    )


def verify_password(password: str, encoded: str) -> bool:
    try:
        algorithm, iterations, salt_text, digest_text = encoded.split("$", 3)
        if algorithm != "pbkdf2_sha256":
            return False
        salt = base64.urlsafe_b64decode(salt_text)
        expected = base64.urlsafe_b64decode(digest_text)
        actual = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), salt, int(iterations)
        )
        return hmac.compare_digest(actual, expected)
    except (TypeError, ValueError):
        return False


def create_student_session(
    connection: sqlite3.Connection,
    student_account_id: int,
    *, auth_method: str = "legacy_unknown",
) -> str:
    token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    now = utc_now()
    columns = {row["name"] for row in connection.execute("PRAGMA table_info(student_sessions)")}
    if "auth_method" in columns:
        connection.execute(
            "INSERT INTO student_sessions (student_account_id,token_hash,expires_at,created_at,auth_method) VALUES (?,?,?,?,?)",
            (student_account_id, token_hash, (now + timedelta(days=SESSION_DAYS)).isoformat(), now.isoformat(), auth_method),
        )
    else:
        connection.execute(
            "INSERT INTO student_sessions (student_account_id,token_hash,expires_at,created_at) VALUES (?,?,?,?)",
            (student_account_id, token_hash, (now + timedelta(days=SESSION_DAYS)).isoformat(), now.isoformat()),
        )
    return token


def create_session(student_account_id: int, *, auth_method: str = "legacy_unknown") -> str:
    with get_connection() as connection:
        return create_student_session(connection, student_account_id, auth_method=auth_method)


def create_teacher_session(
    teacher_account_id: int,
    *,
    auth_method: str = "legacy_unknown",
    connection: sqlite3.Connection | None = None,
) -> str:
    token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    now = utc_now()
    with nullcontext(connection) if connection is not None else get_connection() as db:
        db.execute(
            """
            INSERT INTO teacher_sessions
                (teacher_account_id, token_hash, expires_at, created_at, auth_method)
            VALUES (?, ?, ?, ?, ?)
            """,
            (teacher_account_id, token_hash, (now + timedelta(days=SESSION_DAYS)).isoformat(),
             now.isoformat(), auth_method),
        )
    return token


def delete_session(token: str | None) -> None:
    if not token:
        return
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    with get_connection() as connection:
        connection.execute("DELETE FROM student_sessions WHERE token_hash = ?", (token_hash,))


def delete_teacher_session(token: str | None) -> None:
    if not token:
        return
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    with get_connection() as connection:
        connection.execute("DELETE FROM teacher_sessions WHERE token_hash = ?", (token_hash,))


def credential_session_row(
    connection: sqlite3.Connection, account_type: AccountType, token_hash: str
) -> sqlite3.Row | None:
    if account_type not in {"student", "teacher"}:
        return None
    student = account_type == "student"
    session_columns = {item["name"] for item in connection.execute(f"PRAGMA table_info({account_type}_sessions)")}
    auth_method = "s.auth_method" if "auth_method" in session_columns else "'legacy_unknown'"
    normal = "AND a.account_kind = 'normal'" if student else ""
    row = connection.execute(
        f"""SELECT a.*, s.expires_at AS session_expires_at, {auth_method} AS auth_method
            FROM {account_type}_sessions s
            JOIN {account_type}_accounts a ON a.id = s.{account_type}_account_id
            WHERE s.token_hash = ? AND s.expires_at > ? AND a.status = 'active' {normal}""",
        (token_hash, utc_now_iso()),
    ).fetchone()
    if row is not None and row["auth_method"] == "bot_sso":
        from app.core.extension_state import StateUnavailable
        from app.services.bot_integration import sso_session_is_current

        try:
            if not sso_session_is_current(token_hash, account_type, int(row["id"])):
                return None
        except StateUnavailable as exc:
            raise HTTPException(503, "机器人登录状态暂不可用，请稍后重试",
                                headers={"Cache-Control": "no-store"}) from exc
    return row


def browser_credential(
    connection: sqlite3.Connection, account_type: AccountType, token: str | None
) -> sqlite3.Row | None:
    return credential_session_row(connection, account_type, hashlib.sha256(token.encode()).hexdigest()) if token else None


def credential_identity(account_type: AccountType, row: sqlite3.Row) -> dict[str, object]:
    identity = {
        "id": row["id"],
        "name": row["name"],
        "mustChangePassword": bool(row["must_change_password"]),
    }
    # Keep the legacy numeric id for storage compatibility while exposing the
    # canonical pair to services that need generation-safe ownership.
    if _has_column(row, "user_id") and _has_column(row, "user_generation"):
        identity.update(userId=row["user_id"], userGeneration=row["user_generation"])
    if account_type == "student":
        return {**identity, "studentNo": row["student_no"], "phoneBound": bool(row["phone"])}
    return {**identity, "employeeNo": row["employee_no"], "role": row["role"]}


def system_role(account_type: AccountType, row: sqlite3.Row, connection=None) -> str:
    from app.repositories.administrator_roles import is_administrator

    return "system_admin" if is_administrator(account_type, row, connection) else "user"


def system_capabilities(account_type: AccountType, row: sqlite3.Row, connection=None) -> list[str]:
    if (
        system_role(account_type, row, connection) == "system_admin"
        and _has_column(row, "auth_method")
        and row["auth_method"] == "password"
        and not row["must_change_password"]
    ):
        return list(SYSTEM_ADMIN_CAPABILITIES)
    return []


def get_authenticated_student(
    oa_session: str | None = Cookie(default=None),
) -> dict[str, object]:
    if not oa_session:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="请先登录")
    with closing(get_connection()) as connection:
        row = browser_credential(connection, "student", oa_session)
    if row is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="登录状态已失效")
    return credential_identity("student", row)


def get_current_student(
    oa_session: str | None = Cookie(default=None),
) -> dict[str, object]:
    student = get_authenticated_student(oa_session)
    if student["mustChangePassword"]:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="请先修改初始密码",
        )
    if not student["phoneBound"]:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="请先绑定手机号")
    return student


def _teacher_from_session(teacher_session: str | None) -> dict[str, object] | None:
    if not teacher_session:
        return None
    with closing(get_connection()) as connection:
        row = browser_credential(connection, "teacher", teacher_session)
    return credential_identity("teacher", row) if row is not None else None


def get_authenticated_teacher(
    teacher_session: str | None = Cookie(default=None),
) -> dict[str, object]:
    teacher = _teacher_from_session(teacher_session)
    if teacher is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="请先以教师身份登录")
    return teacher


def get_current_teacher(
    teacher_session: str | None = Cookie(default=None),
) -> dict[str, object]:
    teacher = get_authenticated_teacher(teacher_session)
    if teacher["mustChangePassword"]:
        raise HTTPException(status_code=403, detail="请先修改初始密码")
    return teacher


def flow_owner_id(actor: dict[str, object]) -> int | str:
    """Return a legacy storage lookup alias, never an authorization identity."""
    if actor.get("accountType") == "student":
        return str(actor["userId"])
    return int(actor["accountId"] if "accountId" in actor else actor["id"])


def _flow_actor(actor: dict[str, object]) -> dict[str, object]:
    """Return one workflow actor shape for every unified account."""
    return {**actor, "flowOwnerId": flow_owner_id(actor)}


def get_current_flow_actor(
    moyin_user_session: str | None = Cookie(default=None),
    teacher_session: str | None = Cookie(default=None),
    oa_session: str | None = Cookie(default=None),
) -> dict[str, object]:
    """Authorize a flow workspace for either legacy teacher or unified user."""
    if moyin_user_session and settings.unified_identity_read:
        from app.services.user_identity import get_current_user_session

        return _flow_actor(get_current_user_session(moyin_user_session))
    if oa_session:
        from app.services.user_identity import exchange_session, get_current_user_session

        with closing(get_connection()) as connection:
            student = browser_credential(connection, "student", oa_session)
        if student is not None:
            if not (settings.unified_identity_read and settings.unified_identity_write):
                raise HTTPException(401, "统一工作台会话不可用，请重新登录")
            token, _ = exchange_session({"student": oa_session, "teacher": teacher_session}, None)
            return _flow_actor(get_current_user_session(token))
    teacher = get_current_teacher(teacher_session)
    from app.core.extension_state import subject_key
    from app.services.user_identity import ensure_account_mapping

    # Old cookies remain supported, but authorization always receives the same
    # canonical user pair. UI rollout flags must not weaken this identity check.
    with closing(get_connection()) as connection:
        account = browser_credential(connection, "teacher", teacher_session)
        if account is None:
            raise HTTPException(401, "请重新登录")
        subject = subject_key("teacher", account["id"], connection)
    mapping = ensure_account_mapping("teacher", int(account["id"]), subject)
    return _flow_actor({
        **teacher, **mapping, "accountType": "teacher", "accountId": int(account["id"]),
        "credentialSessionRef": hashlib.sha256(teacher_session.encode()).hexdigest(),
        "expiresAt": account["session_expires_at"],
    })


def get_current_runtime_student(
    preview_token: str | None = Header(default=None, alias="X-Flow-Preview-Token"),
    oa_session: str | None = Cookie(default=None),
    teacher_session: str | None = Cookie(default=None),
) -> dict[str, object]:
    if not preview_token:
        return get_current_student(oa_session)
    teacher = get_current_teacher(teacher_session)
    if teacher is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="预览会话已失效，请返回教师页面重新预览",
        )
    from app.repositories.flow_previews import PreviewSessionError, resolve_preview_actor

    try:
        # Resolve the preview fence with the canonical teacher pair. Legacy
        # teacher cookies remain accepted through the flow actor adapter.
        flow_teacher = get_current_flow_actor(moyin_user_session=None, teacher_session=teacher_session, oa_session=None)
        return resolve_preview_actor(preview_token, flow_teacher)
    except PreviewSessionError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc)) from exc


def get_teacher_management_access(
    teacher: Annotated[dict[str, object], Depends(get_current_teacher)],
    *,
    teacher_session: Annotated[str | None, Cookie()] = None,
    oa_session: Annotated[str | None, Cookie()] = None,
    moyin_user_session: Annotated[str | None, Cookie()] = None,
) -> dict[str, object]:
    with closing(get_connection()) as connection:
        connection.execute("BEGIN")
        row = browser_credential(connection, "teacher", teacher_session)
        capabilities = (
            system_capabilities("teacher", row, connection)
            if row is not None and row["id"] == teacher["id"]
            and browser_credential(connection, "student", oa_session) is None else []
        )
    if capabilities and moyin_user_session:
        from app.core.config import settings

        if settings.unified_identity_read:
            from app.services.user_identity import get_current_user_session

            try:
                selected = get_current_user_session(moyin_user_session)
            except HTTPException:
                capabilities = []
            else:
                if (
                    selected["accountType"] != "teacher" or not teacher_session
                    or selected["credentialSessionRef"] != hashlib.sha256(teacher_session.encode()).hexdigest()
                ):
                    capabilities = []
    return {**teacher, "managementCapabilities": capabilities}


def get_current_administrator(
    response: Response,
    moyin_user_session: str | None = Cookie(default=None),
    teacher_session: str | None = Cookie(default=None),
    oa_session: str | None = Cookie(default=None),
) -> dict[str, object]:
    """One management authority; credential source never grants the role."""
    from app.services.user_identity import read_user_session, require_management_capability

    response.headers["Cache-Control"] = "no-store"
    if isinstance(moyin_user_session, str) and moyin_user_session:
        record, context = read_user_session(moyin_user_session)
        require_management_capability(context, "account.manage")
        return {**context, "id": context["accountId"], "managementCapabilities": context["capabilities"],
                "_managementRecord": record}
    # Compatibility for old management clients using a single password session.
    if isinstance(teacher_session, str) and teacher_session and not isinstance(oa_session, str):
        from app.core.extension_state import subject_key
        from app.services.user_identity import ensure_account_mapping, recheck_user_session

        with closing(get_connection()) as db:
            row = browser_credential(db, "teacher", teacher_session)
            subject = subject_key("teacher", row["id"], db) if row is not None else None
        if row is not None:
            mapping = ensure_account_mapping("teacher", row["id"], subject)
            record = {**mapping, "accountId": row["id"], "accountType": "teacher",
                      "credentialSessionRef": hashlib.sha256(teacher_session.encode()).hexdigest(),
                      "expiresAt": row["session_expires_at"]}
            with closing(get_connection()) as db:
                db.execute("BEGIN")
                context = recheck_user_session(db, record)
                require_management_capability(context, "account.manage")
            return {**context, "id": context["accountId"],
                    "managementCapabilities": context["capabilities"], "_managementRecord": record}
    raise HTTPException(403, "请使用管理员账号和密码登录后访问管理功能", headers={"Cache-Control": "no-store"})


# Compatibility name only; no second administrator level.
get_current_super_admin = get_current_administrator
