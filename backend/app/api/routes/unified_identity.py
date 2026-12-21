from typing import Literal

from fastapi import APIRouter, Cookie, Depends, HTTPException, Query, Response
from pydantic import BaseModel

from app.api.routes.auth import set_unified_user_cookie, session_cookie_secure
from app.core.config import settings
from app.core.extension_state import StateConflict, StateUnavailable
from app.repositories import organizations
from app.repositories.users import resolve_user_subject
from app.services.user_identity import (
    USER_SESSION_COOKIE,
    exchange_session,
    get_authenticated_user,
    get_current_user,
    identity_error,
    revoke_session,
)

router = APIRouter()


class SessionSelection(BaseModel):
    credentialChoice: Literal["student", "teacher"] | None = None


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
    if settings.unified_task_visibility:
        try:
            user["organizationRevision"] = organizations.revision()
        except StateUnavailable as exc:
            raise identity_error(503, "SOURCE_UNAVAILABLE", "组织服务暂不可用") from exc
    return user


@router.get("/me/memory/graph")
def current_user_graph(
    response: Response,
    user: dict = Depends(get_current_user),
    snapshot_id: str | None = Query(default=None, alias="snapshotId"),
    cursor: str | None = Query(default=None, max_length=4096),
    limit: int = Query(default=100, ge=1, le=200),
):
    try:
        subject = resolve_user_subject(user["userId"], user["userGeneration"])
        kind, account_id, _ = subject["subjectKey"].split(":", 2)
        if kind != "student":
            raise identity_error(501, "MEMORY_GRAPH_NOT_AVAILABLE", "当前账号的任务记忆图谱尚未接入")
        try:
            from app.api.routes.student_memory_graph import _read
        except ModuleNotFoundError as exc:
            if exc.name != "app.api.routes.student_memory_graph":
                raise
            raise identity_error(501, "MEMORY_GRAPH_NOT_AVAILABLE", "此版本可在我的记忆查看历史流程记录") from exc
        result = _read(
            {"id": int(account_id)}, "overview", response,
            snapshot_id=snapshot_id, cursor=cursor, limit=limit,
        )
        resolve_user_subject(user["userId"], user["userGeneration"])
        return result
    except HTTPException as exc:
        exc.headers = {**(exc.headers or {}), "Cache-Control": "no-store"}
        raise
    except (StateConflict, ValueError) as exc:
        raise identity_error(409, "AUTHORIZATION_CHANGED", "账号授权已变化，请刷新") from exc
    except StateUnavailable as exc:
        raise identity_error(503, "SOURCE_UNAVAILABLE", "记忆来源暂不可用") from exc
