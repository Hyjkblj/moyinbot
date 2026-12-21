from typing import Literal

from fastapi import APIRouter, Cookie, Depends, Response
from pydantic import BaseModel

from app.api.routes.auth import session_cookie_secure
from app.services.user_identity import (
    USER_SESSION_COOKIE,
    exchange_session,
    get_authenticated_user,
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
    response.set_cookie(
        USER_SESSION_COOKIE, token, max_age=max_age, httponly=True,
        secure=session_cookie_secure(), samesite="lax",
    )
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
    return user
