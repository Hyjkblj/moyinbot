from typing import Literal

from fastapi import APIRouter, Cookie, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel

from app.api.routes.auth import COOKIES, current_account, set_unified_user_cookie, session_cookie_secure
from app.api.routes.student_memory_graph import _read
from app.core.config import settings
from app.core.extension_state import StateConflict, StateUnavailable
from app.repositories import organizations
from app.repositories.workflow_blueprints import list_blueprints
from app.services.security import get_teacher_management_access
from app.services.user_identity import (
    USER_SESSION_COOKIE,
    exchange_session,
    get_authenticated_user,
    get_current_user_session,
    identity_error,
    revoke_session,
)

router = APIRouter()


class SessionSelection(BaseModel):
    credentialChoice: Literal["student", "teacher"] | None = None


@router.get("/workspace/templates")
def workspace_templates(request: Request, response: Response) -> list[dict]:
    """List active templates for either authenticated account type."""
    account = current_account(request)
    response.headers["Cache-Control"] = "no-store"
    if account["mustChangePassword"] or (account["accountType"] == "student" and not account["phoneBound"]):
        raise identity_error(403, "ACCOUNT_RESTRICTED", "请先完成账号安全设置")
    if account["accountType"] == "student":
        return list_blueprints(False)
    management = get_teacher_management_access(
        account, teacher_session=request.cookies.get(COOKIES["teacher"]),
        oa_session=request.cookies.get(COOKIES["student"]),
        moyin_user_session=request.cookies.get(USER_SESSION_COOKIE),
    )
    return list_blueprints(bool(management["managementCapabilities"]))


@router.post("/auth/user-session")
def select_user(
    response: Response,
    payload: SessionSelection | None = None,
    oa_session: str | None = Cookie(default=None),
    teacher_session: str | None = Cookie(default=None),
    moyin_user_session: str | None = Cookie(default=None),
) -> dict:
    token, max_age = exchange_session(
        {"student": oa_session, "teacher": teacher_session},
        payload.credentialChoice if payload else None,
    )
    user = get_authenticated_user(token)
    if moyin_user_session:
        revoke_session(moyin_user_session, revoke_credential=False)
    set_unified_user_cookie(response, token, max_age)
    response.headers["Cache-Control"] = "no-store"
    return user


@router.delete("/auth/user-session", status_code=204)
def sign_out(moyin_user_session: str | None = Cookie(default=None)) -> Response:
    if moyin_user_session:
        revoke_session(moyin_user_session, revoke_credential=True)
    response = Response(status_code=204, headers={"Cache-Control": "no-store"})
    response.delete_cookie(USER_SESSION_COOKIE, httponly=True, secure=session_cookie_secure())
    return response


@router.get("/me")
def current_user(response: Response, user: dict = Depends(get_authenticated_user)) -> dict:
    response.headers["Cache-Control"] = "no-store"
    if settings.unified_task_visibility and user.get("organizationRevision") is None:
        try:
            user["organizationRevision"] = organizations.revision()
        except StateUnavailable as exc:
            raise identity_error(503, "SOURCE_UNAVAILABLE", "组织服务暂不可用") from exc
    return user


@router.get("/me/memory/graph")
def current_user_graph(
    response: Response,
    moyin_user_session: str | None = Cookie(default=None),
    snapshot_id: str | None = Query(default=None, alias="snapshotId"),
    cursor: str | None = Query(default=None, max_length=4096),
    limit: int = Query(default=100, ge=1, le=200),
):
    try:
        user = get_current_user_session(moyin_user_session)
        return _read(
            user, "overview", response,
            snapshot_id=snapshot_id, cursor=cursor, limit=limit,
        )
    except HTTPException as exc:
        exc.headers = {**(exc.headers or {}), "Cache-Control": "no-store"}
        raise
    except (StateConflict, ValueError) as exc:
        raise identity_error(409, "AUTHORIZATION_CHANGED", "账号授权已变化，请刷新") from exc
    except StateUnavailable as exc:
        raise identity_error(503, "SOURCE_UNAVAILABLE", "记忆来源暂不可用") from exc
