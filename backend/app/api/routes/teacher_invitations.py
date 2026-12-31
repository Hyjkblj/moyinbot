from datetime import datetime

from fastapi import APIRouter, Cookie, Depends, HTTPException, Response, status
from pydantic import BaseModel, Field

from app.repositories.teacher_invitations import (
    TeacherInvitationError,
    create_teacher_invitation,
    list_teacher_invitations,
    revoke_teacher_invitation,
)
from app.services.user_identity import read_user_session, require_management_capability


def management_user(
    response: Response,
    moyin_user_session: str | None = Cookie(default=None),
) -> dict:
    record, user = read_user_session(moyin_user_session)
    response.headers["Cache-Control"] = "no-store"
    return {**require_management_capability(user, "account.manage"), "_managementRecord": record}


router = APIRouter(dependencies=[Depends(management_user)])


class CreateTeacherInvitationRequest(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    employeeNo: str = Field(pattern=r"^\d{5}$")
    expiresAt: datetime


@router.get("")
def invitations() -> list[dict[str, object]]:
    return list_teacher_invitations()


@router.post("", status_code=status.HTTP_201_CREATED)
def create_invitation(
    payload: CreateTeacherInvitationRequest,
    admin: dict[str, object] = Depends(management_user),
) -> dict[str, object]:
    try:
        return create_teacher_invitation(
            name=payload.name,
            employee_no=payload.employeeNo,
            expires_at=payload.expiresAt.isoformat(),
            actor_id=str(admin["userId"]),
            management_record=admin["_managementRecord"],
        )
    except TeacherInvitationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/{invitation_id}/revoke")
def revoke_invitation(
    invitation_id: str,
    admin: dict[str, object] = Depends(management_user),
) -> dict[str, object]:
    try:
        return revoke_teacher_invitation(
            invitation_id=invitation_id,
            actor_id=str(admin["userId"]),
            management_record=admin["_managementRecord"],
        )
    except TeacherInvitationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
