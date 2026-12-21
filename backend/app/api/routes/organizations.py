from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Path, Query
from pydantic import Field

from app.api.routes.private_tasks import (
    Digest,
    Operation,
    PrivateTaskRoute,
    Revision,
    TaskInput,
    User,
    UserGeneration,
    UserId,
)
from app.core.config import settings
from app.core.organization_authorization import organization_authorization
from app.domain.task_access import TaskError
from app.repositories import organizations

router = APIRouter(prefix="/organizations", route_class=PrivateTaskRoute)


class OrganizationEdit(TaskInput):
    name: str = Field(min_length=1, max_length=128)
    type: Literal["organization", "campus", "college", "program", "class", "department"]
    parentId: UUID | None = None
    status: Literal["active", "archived"] = "active"
    expectedRevision: Revision | None = None


class MemberEdit(TaskInput):
    userGeneration: UserGeneration
    active: bool
    expectedOrganizationRevision: Revision | None = None


class ClassImport(TaskInput):
    digest: Digest
    expectedOrganizationRevision: Revision | None = None


def _require_writes(expected):
    if not settings.unified_task_visibility:
        raise TaskError(422, "POLICY_CONFLICT", "组织管理暂未开放")
    if expected is None:
        raise TaskError(428, "REVISION_REQUIRED", "请先读取当前组织修订")


@router.get("")
def list_organizations(user: User):
    with organizations.owner_errors():
        return organizations.list_organizations(user)


@router.get("/import-preview")
def class_import_preview(user: User):
    with organizations.owner_errors():
        return organizations.class_import_preview(user)


@router.post("/import")
def import_classes(user: User, payload: ClassImport, key: Operation):
    _require_writes(payload.expectedOrganizationRevision)
    with organization_authorization(), organizations.owner_errors():
        return organizations.import_classes(user, key, payload.digest, payload.expectedOrganizationRevision)


@router.put("/{org_id}")
def put_organization(org_id: UUID, payload: OrganizationEdit, user: User, key: Operation):
    _require_writes(payload.expectedRevision)
    record = payload.model_dump(mode="json", exclude={"expectedRevision"})
    record["name"] = record["name"].strip()
    with organization_authorization(), organizations.owner_errors():
        return organizations.put_organization(user, str(org_id), key, record, payload.expectedRevision)


@router.get("/{org_id}/members")
def list_members(
    org_id: UUID, user: User,
    after: Annotated[UserId | None, Query(alias="afterUserId")] = None,
    expected: int | None = Query(default=None, alias="organizationRevision", ge=0),
    limit: int = Query(default=20, ge=1, le=100),
):
    if after is not None and expected is None:
        raise TaskError(428, "REVISION_REQUIRED", "请先读取当前组织修订")
    with organizations.owner_errors():
        return organizations.list_members(user, str(org_id), after, expected, limit)


@router.put("/{org_id}/members/{user_id}")
def set_member(org_id: UUID, user_id: Annotated[UserId, Path()], payload: MemberEdit, user: User, key: Operation):
    _require_writes(payload.expectedOrganizationRevision)
    with organization_authorization(), organizations.owner_errors():
        return organizations.set_member(user, str(org_id), user_id, payload.userGeneration,
                                        payload.active, payload.expectedOrganizationRevision, key)
