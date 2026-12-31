import hashlib
import re
import sqlite3
from contextlib import closing
from threading import Lock
from time import monotonic

from fastapi import APIRouter, Cookie, Depends, HTTPException, Request, Response, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, Field

from app.core.config import settings
from app.core.database import get_connection
from app.repositories.teacher_invitations import (
    INVALID_INVITATION_MESSAGE,
    TeacherInvitationError,
    accept_teacher_invitation,
    get_teacher_invitation,
)
from app.services.security import (
    AccountType,
    SESSION_COOKIE,
    SESSION_DAYS,
    TEACHER_SESSION_COOKIE,
    USER_SESSION_COOKIE,
    browser_credential,
    create_session,
    create_student_session,
    create_teacher_session,
    credential_identity,
    delete_session,
    delete_teacher_session,
    get_authenticated_student,
    get_authenticated_teacher,
    get_current_teacher,
    hash_password,
    system_capabilities,
    system_role,
    utc_now_iso,
    verify_password,
)

router = APIRouter()
NO_STORE = {"Cache-Control": "no-store"}
COOKIES = {"student": SESSION_COOKIE, "teacher": TEACHER_SESSION_COOKIE}


class AccountSessionRoute(APIRoute):
    def get_route_handler(self):
        handle = super().get_route_handler()

        async def private_handler(request: Request):
            try:
                response = await handle(request)
            except RequestValidationError:
                # FastAPI's default validation response includes the rejected input.
                return JSONResponse({"detail": "登录请求格式无效"}, status_code=422, headers=NO_STORE)
            response.headers.update(NO_STORE)
            return response

        return private_handler


account_router = APIRouter(route_class=AccountSessionRoute)
_login_window = -1
_login_attempts: dict[tuple[str, str, str], int] = {}
_login_lock = Lock()


class StudentRegistrationCredentials(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    studentNo: str = Field(min_length=1, max_length=32)
    password: str = Field(min_length=8, max_length=128)


class StudentLoginCredentials(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    studentNo: str = Field(min_length=1, max_length=32)
    password: str = Field(min_length=3, max_length=128)


class StudentPasswordChangeRequest(BaseModel):
    newPassword: str = Field(min_length=8, max_length=128)


class TeacherLoginCredentials(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    employeeNo: str = Field(pattern=r"^\d{5}$")
    password: str = Field(min_length=8, max_length=128)


class AccountLoginCredentials(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    identifier: str = Field(min_length=1, max_length=32)
    password: str = Field(min_length=3, max_length=128, repr=False)
    credentialChoice: AccountType | None = None


class TeacherInvitationAcceptance(BaseModel):
    password: str = Field(min_length=8, max_length=128)


def session_cookie_secure() -> bool:
    if settings.session_cookie_secure is not None:
        return settings.session_cookie_secure
    return settings.app_env == "production"


def set_unified_user_cookie(response: Response, token: str, max_age: int) -> None:
    response.set_cookie(
        USER_SESSION_COOKIE, token, max_age=max_age, httponly=True,
        secure=session_cookie_secure(), samesite="lax",
    )


def _bridge_login(response: Response, account_type: str, legacy_token: str) -> str | None:
    if not (settings.unified_identity_read and settings.unified_identity_write):
        return
    from app.services.user_identity import exchange_session

    try:
        token, max_age = exchange_session({account_type: legacy_token}, account_type)
    except HTTPException as exc:
        if exc.status_code not in {401, 503}:
            raise
        response.delete_cookie(USER_SESSION_COOKIE, httponly=True, secure=session_cookie_secure())
        return
    set_unified_user_cookie(response, token, max_age)
    return token


def set_session_cookie(response: Response, token: str) -> str | None:
    response.set_cookie(
        SESSION_COOKIE,
        token,
        httponly=True,
        max_age=SESSION_DAYS * 24 * 60 * 60,
        samesite="lax",
        secure=session_cookie_secure(),
    )
    return _bridge_login(response, "student", token)


def set_teacher_session_cookie(response: Response, token: str) -> str | None:
    response.set_cookie(
        TEACHER_SESSION_COOKIE,
        token,
        httponly=True,
        max_age=SESSION_DAYS * 24 * 60 * 60,
        samesite="lax",
        secure=session_cookie_secure(),
    )
    return _bridge_login(response, "teacher", token)


def _auth_error(status_code: int, code: str, message: str, **fields) -> HTTPException:
    return HTTPException(status_code, {"code": code, "message": message, **fields}, headers=NO_STORE)


def _invalid_credentials() -> HTTPException:
    return _auth_error(401, "INVALID_CREDENTIALS", "姓名、账号或密码不正确")


def _check_browser_origin(request: Request) -> None:
    if request.headers.get("sec-fetch-site") == "same-origin":
        return
    origin = request.headers.get("origin")
    if (
        request.headers.get("sec-fetch-site") in {"cross-site", "same-site"}
        or origin and origin != f"{request.url.scheme}://{request.url.netloc}"
    ):
        raise _auth_error(403, "ORIGIN_DENIED", "请在墨印网页操作")


def _limit_login_attempts(request: Request, identifier: str) -> None:
    global _login_window
    # A bounded window for the existing single-process backend. Use the peer
    # address interpreted by the server, never an arbitrary forwarded header.
    window = int(monotonic() // 60)
    host = request.client.host if request.client else ""
    keys = ((settings.database_path, host, ""), (settings.database_path, host, identifier))
    with _login_lock:
        if window != _login_window:
            _login_window = window
            _login_attempts.clear()
        if (len(_login_attempts) >= 20_000 or _login_attempts.get(keys[0], 0) >= 60
                or _login_attempts.get(keys[1], 0) >= 10):
            raise HTTPException(
                429, {"code": "LOGIN_RATE_LIMITED", "message": "尝试次数过多，请稍后重试"},
                headers={**NO_STORE, "Retry-After": "60"},
            )
        for key in set(keys):
            _login_attempts[key] = _login_attempts.get(key, 0) + 1


def _lookup_login_account(
    connection: sqlite3.Connection, kind: AccountType, identifier: str
) -> sqlite3.Row | None:
    if kind == "teacher":
        return connection.execute(
            "SELECT * FROM teacher_accounts WHERE employee_no = ? AND status = 'active'", (identifier,)
        ).fetchone()
    return connection.execute(
        "SELECT * FROM student_accounts WHERE student_no = ? AND status = 'active' AND account_kind = 'normal'",
        (identifier,),
    ).fetchone()


def _matches_password(row: sqlite3.Row | None, name: str, password: str) -> bool:
    return row is not None and row["name"] == name and verify_password(password, row["password_hash"])


def _delete_browser_credentials(connection: sqlite3.Connection, request: Request) -> None:
    for kind, cookie in COOKIES.items():
        if token := request.cookies.get(cookie):
            connection.execute(
                f"DELETE FROM {kind}_sessions WHERE token_hash = ?", (hashlib.sha256(token.encode()).hexdigest(),)
            )


def _clear_browser_cookies(response: Response, request: Request) -> None:
    for cookie in (*COOKIES.values(), USER_SESSION_COOKIE):
        response.delete_cookie(cookie, httponly=True, secure=session_cookie_secure(), samesite="lax")
    if settings.unified_identity_read and (token := request.cookies.get(USER_SESSION_COOKIE)):
        from app.services.user_identity import revoke_session

        try:
            revoke_session(token, revoke_credential=False)
        except HTTPException as exc:
            # The linked SQLite sessions have already been invalidated.
            if exc.status_code != 503:
                raise


def replace_browser_session(response: Response, request: Request, kind: AccountType, token: str) -> None:
    """Switch browsers entering through registration, an invitation, or Bot SSO."""
    with closing(get_connection()) as connection, connection:
        _delete_browser_credentials(connection, request)
    _clear_browser_cookies(response, request)
    (set_teacher_session_cookie if kind == "teacher" else set_session_cookie)(response, token)


def _issue_password_session(
    kind: AccountType, identifier: str, verified: sqlite3.Row, request: Request | None = None,
) -> tuple[str, sqlite3.Row] | None:
    with closing(get_connection()) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        current = _lookup_login_account(connection, kind, identifier)
        if current is None or any(
            current[field] != verified[field] for field in ("id", "created_at", "name", "password_hash")
        ):
            return None
        if request is not None:
            _delete_browser_credentials(connection, request)
        if kind == "teacher":
            token = create_teacher_session(int(current["id"]), auth_method="password", connection=connection)
        else:
            token = create_student_session(connection, int(current["id"]), auth_method="password")
        row = browser_credential(connection, kind, token)
        if row is None:
            raise RuntimeError("新会话未能建立")
        return token, row


def _account_session(kind: AccountType, row: sqlite3.Row, unified_token: str | None = None) -> dict[str, object]:
    role = system_role(kind, row)
    restricted = []
    if row["must_change_password"]:
        restricted.append("change_password_required")
    if kind == "student" and not row["phone"]:
        restricted.append("phone_binding_required")
    if role == "system_admin" and row["auth_method"] != "password":
        restricted.append("admin_password_required")
    account = {
        **credential_identity(kind, row), "accountType": kind, "systemRole": role,
        "capabilities": system_capabilities(kind, row), "restrictedActions": restricted,
    }
    if unified_token:
        from app.services.user_identity import read_user_session

        _, context = read_user_session(unified_token)
        account.update(userId=context["userId"], userGeneration=context["userGeneration"])
    return account


def _account_selection(candidates: dict[AccountType, sqlite3.Row]) -> HTTPException:
    return _auth_error(
        409, "ACCOUNT_SELECTION_REQUIRED", "请选择当前账号",
        candidates=[{
            "choice": kind, "displayName": row["name"], "systemRole": system_role(kind, row),
        } for kind, row in candidates.items()],
    )


@account_router.post("/account-login")
def login_account(payload: AccountLoginCredentials, request: Request, response: Response) -> dict:
    _check_browser_origin(request)
    identifier = payload.identifier.strip()
    name = payload.name.strip()
    _limit_login_attempts(request, identifier)
    candidates: dict[AccountType, sqlite3.Row] = {}
    kinds: tuple[AccountType, ...] = ("student", "teacher")
    with closing(get_connection()) as connection:
        connection.execute("BEGIN")
        accounts = {
            kind: _lookup_login_account(connection, kind, identifier)
            for kind in kinds
            if (payload.credentialChoice is None or kind == payload.credentialChoice)
            and (kind == "student" or len(payload.password) >= 8 and re.fullmatch(r"[0-9]{5}", identifier))
        }
    for kind, row in accounts.items():
        if row is not None and _matches_password(row, name, payload.password):
            candidates[kind] = row
    if not candidates:
        raise _invalid_credentials()
    if len(candidates) > 1:
        raise _account_selection(candidates)
    kind, verified = next(iter(candidates.items()))
    session = _issue_password_session(kind, identifier, verified, request)
    if session is None:
        raise _invalid_credentials()
    token, row = session
    _clear_browser_cookies(response, request)
    unified_token = (set_teacher_session_cookie if kind == "teacher" else set_session_cookie)(response, token)
    return _account_session(kind, row, unified_token)


@account_router.get("/account-session")
def current_account(request: Request, response: Response = None) -> dict:
    from app.services.user_identity import read_user_session

    with closing(get_connection()) as connection:
        connection.execute("BEGIN")
        candidates = {
            kind: row for kind, cookie in COOKIES.items()
            if (row := browser_credential(connection, kind, request.cookies.get(cookie))) is not None
        }
    selected = None
    if settings.unified_identity_read and (token := request.cookies.get(USER_SESSION_COOKIE)):
        try:
            record, _ = read_user_session(token)
        except HTTPException as exc:
            if exc.status_code not in {401, 503}:
                raise
        else:
            kind = record["accountType"]
            credential = request.cookies.get(COOKIES[kind])
            if kind in candidates and credential and (
                hashlib.sha256(credential.encode()).hexdigest() == record["credentialSessionRef"]
            ):
                selected = record
    if selected:
        kind = selected["accountType"]
        account = _account_session(kind, candidates[kind])
        return {**account, "userId": selected["userId"], "userGeneration": selected["userGeneration"]}
    if not candidates:
        raise _auth_error(401, "SESSION_REQUIRED", "请先登录")
    if len(candidates) > 1:
        raise _account_selection(candidates)
    kind, row = next(iter(candidates.items()))
    token = _bridge_login(response, kind, request.cookies[COOKIES[kind]]) if response is not None else None
    return _account_session(kind, row, token)


@account_router.delete("/account-session", status_code=204)
def logout_account(request: Request) -> Response:
    _check_browser_origin(request)
    with closing(get_connection()) as connection, connection:
        _delete_browser_credentials(connection, request)
    response = Response(status_code=204)
    _clear_browser_cookies(response, request)
    return response


@router.post("/student/register", status_code=status.HTTP_201_CREATED)
@router.post("/register", status_code=status.HTTP_201_CREATED, include_in_schema=False)
def register(
    payload: StudentRegistrationCredentials,
    response: Response,
    request: Request,
) -> dict[str, object]:
    now = utc_now_iso()
    student_no = payload.studentNo.strip()
    if student_no.startswith("preview-student-"):
        raise HTTPException(status_code=422, detail="该学号为系统保留学号")
    try:
        with get_connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            if not connection.execute(
                "SELECT 1 FROM registration_allowlist WHERE student_no <> '' AND name <> '' AND student_no = ? AND name = ?",
                (student_no, payload.name.strip()),
            ).fetchone():
                raise HTTPException(status_code=403, detail="学号或姓名不在允许注册名单中")
            cursor = connection.execute(
                """
                INSERT INTO student_accounts
                    (student_no, name, password_hash, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    student_no,
                    payload.name.strip(),
                    hash_password(payload.password),
                    now,
                    now,
                ),
            )
            student_id = int(cursor.lastrowid)
    except sqlite3.IntegrityError as exc:
        raise HTTPException(status_code=409, detail="该学号已注册") from exc

    token = create_session(student_id, auth_method="password")
    replace_browser_session(response, request, "student", token)
    return {
        "id": student_id,
        "studentNo": student_no,
        "name": payload.name.strip(),
        "mustChangePassword": False,
        "phoneBound": False,
    }


@account_router.post("/student/login")
@account_router.post("/login", include_in_schema=False)
def login(payload: StudentLoginCredentials, request: Request, response: Response) -> dict[str, object]:
    identifier = payload.studentNo.strip()
    _limit_login_attempts(request, identifier)
    with closing(get_connection()) as connection:
        row = _lookup_login_account(connection, "student", identifier)
    session = (
        _issue_password_session("student", identifier, row)
        if row is not None and _matches_password(row, payload.name.strip(), payload.password) else None
    )
    if session is None:
        raise HTTPException(status_code=401, detail="姓名、学号或密码不正确", headers=NO_STORE)
    token, row = session
    set_session_cookie(response, token)
    return credential_identity("student", row)


@router.get("/student/me")
@router.get("/me", include_in_schema=False)
def me(student: dict[str, object] = Depends(get_authenticated_student)) -> dict[str, object]:
    return student


@router.post("/student/change-password")
def change_student_password(
    payload: StudentPasswordChangeRequest,
    response: Response,
    student: dict[str, object] = Depends(get_authenticated_student),
) -> dict[str, object]:
    if payload.newPassword == "123":
        raise HTTPException(status_code=422, detail="新密码不能与初始密码相同")

    now = utc_now_iso()
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            """
            SELECT id, student_no, name, status, account_kind, must_change_password, phone, password_hash
            FROM student_accounts
            WHERE id = ?
            """,
            (int(student["id"]),),
        ).fetchone()
        if row is None or row["status"] != "active" or row["account_kind"] != "normal":
            raise HTTPException(status_code=401, detail="登录状态已失效")
        if not bool(row["must_change_password"]):
            raise HTTPException(status_code=409, detail="当前账号不需要重置密码")
        if verify_password(payload.newPassword, row["password_hash"]):
            raise HTTPException(status_code=422, detail="新密码不能与初始密码相同")
        connection.execute(
            """
            UPDATE student_accounts
            SET password_hash = ?, must_change_password = 0, updated_at = ?
            WHERE id = ?
            """,
            (hash_password(payload.newPassword), now, int(row["id"])),
        )
        connection.execute(
            "DELETE FROM student_sessions WHERE student_account_id = ?",
            (int(row["id"]),),
        )
        token = create_student_session(connection, int(row["id"]), auth_method="password")

    set_session_cookie(response, token)
    return {
        "id": row["id"],
        "studentNo": row["student_no"],
        "name": row["name"],
        "mustChangePassword": False,
        "phoneBound": bool(row["phone"]),
    }


@router.post("/student/logout", status_code=status.HTTP_204_NO_CONTENT)
@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT, include_in_schema=False)
def logout(oa_session: str | None = Cookie(default=None)) -> Response:
    delete_session(oa_session)
    response = Response(status_code=status.HTTP_204_NO_CONTENT)
    response.delete_cookie(SESSION_COOKIE)
    return response


@router.get("/teacher-invitations/{token}")
def teacher_invitation(token: str) -> dict[str, object]:
    try:
        invitation = get_teacher_invitation(token)
    except TeacherInvitationError as exc:
        raise HTTPException(status_code=404, detail=INVALID_INVITATION_MESSAGE) from exc
    return {
        "employeeNo": invitation["employeeNo"],
        "name": invitation["name"],
        "expiresAt": invitation["expiresAt"],
    }


@router.post(
    "/teacher-invitations/{token}/accept",
    status_code=status.HTTP_201_CREATED,
)
def accept_invitation(
    token: str,
    payload: TeacherInvitationAcceptance,
    response: Response,
    request: Request,
) -> dict[str, object]:
    try:
        identity = accept_teacher_invitation(token=token, password=payload.password)
    except TeacherInvitationError as exc:
        if str(exc) == INVALID_INVITATION_MESSAGE:
            raise HTTPException(status_code=404, detail=INVALID_INVITATION_MESSAGE) from exc
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    session_token = create_teacher_session(int(identity["id"]), auth_method="password")
    replace_browser_session(response, request, "teacher", session_token)
    return identity


@account_router.post("/teacher/login")
def login_teacher(payload: TeacherLoginCredentials, request: Request, response: Response) -> dict[str, object]:
    identifier = payload.employeeNo.strip()
    _limit_login_attempts(request, identifier)
    with closing(get_connection()) as connection:
        row = _lookup_login_account(connection, "teacher", identifier)
    session = (
        _issue_password_session("teacher", identifier, row)
        if row is not None and _matches_password(row, payload.name.strip(), payload.password) else None
    )
    if session is None:
        raise HTTPException(status_code=401, detail="姓名、工号或密码不正确", headers=NO_STORE)
    token, row = session
    set_teacher_session_cookie(response, token)
    return credential_identity("teacher", row)


@router.get("/teacher/me")
def teacher_me(teacher: dict[str, object] = Depends(get_authenticated_teacher)) -> dict[str, object]:
    return teacher


@router.post("/teacher/change-password")
def change_teacher_password(
    payload: StudentPasswordChangeRequest,
    response: Response,
    teacher: dict[str, object] = Depends(get_authenticated_teacher),
    teacher_session: str | None = Cookie(default=None),
) -> dict[str, object]:
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = browser_credential(connection, "teacher", teacher_session)
        if row is None or row["id"] != teacher["id"]:
            raise HTTPException(status_code=401, detail="登录状态已失效")
        if not row["must_change_password"]:
            raise HTTPException(status_code=409, detail="当前账号不需要重置密码")
        if verify_password(payload.newPassword, row["password_hash"]):
            raise HTTPException(status_code=422, detail="新密码不能与初始密码相同")
        connection.execute("UPDATE teacher_accounts SET password_hash = ?, must_change_password = 0, updated_at = ? WHERE id = ?", (hash_password(payload.newPassword), utc_now_iso(), teacher["id"]))
        connection.execute("DELETE FROM teacher_sessions WHERE teacher_account_id = ?", (teacher["id"],))
        token = create_teacher_session(int(teacher["id"]), auth_method=row["auth_method"], connection=connection)
    set_teacher_session_cookie(response, token)
    return {**teacher, "mustChangePassword": False}


@router.post("/teacher/logout", status_code=status.HTTP_204_NO_CONTENT)
def teacher_logout(teacher_session: str | None = Cookie(default=None)) -> Response:
    delete_teacher_session(teacher_session)
    response = Response(status_code=status.HTTP_204_NO_CONTENT)
    response.delete_cookie(TEACHER_SESSION_COOKIE)
    return response


router.include_router(account_router)
