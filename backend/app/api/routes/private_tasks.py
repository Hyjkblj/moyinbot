from datetime import UTC
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Cookie, Depends, Header, HTTPException, Path, Query
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, model_validator

from app.core.config import settings
from app.domain.task_access import TaskError
from app.repositories import private_task_runtime, private_tasks
from app.services.user_identity import get_current_user_session, identity_error


class PrivateTaskRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def respond(request):
            try:
                response = await handler(request)
            except TaskError as exc:
                response = JSONResponse(
                    status_code=exc.status,
                    content={"detail": {"code": exc.code, "message": str(exc), "retryable": exc.status == 503}},
                )
            except RequestValidationError:
                response = JSONResponse(
                    status_code=422, content={"detail": {
                        "code": "INVALID_REQUEST", "message": "任务请求字段无效", "retryable": False,
                    }},
                )
            except HTTPException as exc:
                response = JSONResponse(
                    status_code=exc.status_code, content={"detail": exc.detail}, headers=exc.headers,
                )
            response.headers["Cache-Control"] = "no-store"
            return response

        return respond


router = APIRouter(route_class=PrivateTaskRoute)


def _enabled() -> bool:
    return settings.unified_identity_read and settings.unified_task_private


def _task_user(
    moyin_user_session: str | None = Cookie(default=None),
    expected_generation: str | None = Header(default=None, alias="X-Moyin-User-Generation", max_length=80),
) -> dict:
    if not _enabled():
        raise identity_error(503, "PRIVATE_TASKS_UNAVAILABLE", "统一任务暂未开放")
    account = get_current_user_session(moyin_user_session)
    if expected_generation is not None and expected_generation != account["userGeneration"]:
        raise TaskError(409, "ACCOUNT_SELECTION_CHANGED", "当前账号已切换，请重新打开任务工作台")
    return account


def _write_key(key: str | None = Header(default=None, alias="Idempotency-Key", max_length=128)) -> str:
    if not key or not key.strip():
        raise TaskError(428, "IDEMPOTENCY_KEY_REQUIRED", "请求缺少操作标识")
    return key


User = Annotated[dict, Depends(_task_user)]
Operation = Annotated[str, Depends(_write_key)]
Revision = Annotated[int, Field(ge=0, le=2**63 - 1, strict=True)]
UserId = Annotated[str, StringConstraints(pattern=r"^u_[a-f0-9]{32}$")]
UserGeneration = Annotated[str, StringConstraints(pattern=r"^g_[a-f0-9]{32}$")]
Digest = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]
AssignmentId = Annotated[int, Path(gt=0, le=2**63 - 1)]


class TaskInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Draft(TaskInput):
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(min_length=1, max_length=8000)
    authoringMode: Literal["simple"] = "simple"
    stepKind: Literal["form", "confirmation"] = "form"
    resultVisibility: Literal["publisher_and_receiver", "receiver_only"] = "publisher_and_receiver"
    deadlineAt: AwareDatetime | None = None

    def command(self) -> dict:
        return {
            **self.model_dump(mode="json"),
            "deadlineAt": self.deadlineAt.astimezone(UTC).isoformat() if self.deadlineAt else None,
        }


class DraftUpdate(Draft):
    expectedDraftRevision: Revision | None = None


class Assignments(TaskInput):
    userIds: list[UserId] = Field(min_length=1, max_length=100)
    expectedRecipientRevision: Revision | None = None
    expectedAclRevision: Revision | None = None


class SnapshotAssignments(TaskInput):
    previewRef: UUID
    digest: Digest
    expectedRecipientRevision: Revision | None = None
    expectedAclRevision: Revision | None = None


class RecipientPreview(TaskInput):
    orgIds: list[UUID] = Field(default_factory=list, max_length=100)
    userIds: list[UserId] = Field(default_factory=list, max_length=100)
    includeDescendants: bool = False

    @model_validator(mode="after")
    def validate_selection(self):
        if (not self.orgIds and self.includeDescendants) or not (self.orgIds or self.userIds):
            raise ValueError("请选择组织或接收人")
        return self


class Access(TaskInput):
    visibility: Literal["private", "organization", "authenticated"]
    organizationIds: list[UUID] = Field(default_factory=list, max_length=100)
    includeDescendants: bool = False
    expectedAclRevision: Revision | None = None


class Revocation(TaskInput):
    expectedRecipientRevision: Revision | None = None
    expectedAssignmentRevision: Revision | None = None


class Publish(TaskInput):
    expectedDraftRevision: Revision | None = None
    expectedRecipientRevision: Revision | None = None
    expectedAclRevision: Revision | None = None
    expectedDraftConfigHash: Digest
    expectedCurrentVersionId: None = None


class Withdraw(TaskInput):
    expectedAclRevision: Revision | None = None


class NodePayload(TaskInput):
    response: str | None = Field(default=None, max_length=4000, strict=True)
    confirmed: bool | None = Field(default=None, strict=True)


class NodeEdit(TaskInput):
    payload: NodePayload
    expectedDraftRevision: Revision | None = None
    expectedAssignmentRevision: Revision | None = None

    def command(self) -> dict:
        return {**self.model_dump(), "payload": self.payload.model_dump(exclude_none=True)}


@router.get("/tasks/availability")
def availability():
    enabled = _enabled()
    return {
        "enabled": enabled,
        "driveEnabled": settings.unified_identity_read and settings.unified_drive,
        "visibilityEnabled": enabled and settings.unified_task_visibility,
        "memoryEnabled": enabled and settings.unified_memory_events,
        "workspaceEnabled": enabled and settings.unified_identity_write and settings.unified_workspace,
    }


@router.get("/users/search")
def search_users(user: User, query: str = Query(min_length=1, max_length=64)):
    return private_tasks.search_directory(user, query.strip()) if query.strip() else {"items": [], "truncated": False}


@router.get("/tasks")
def list_tasks(
    user: User, box: Literal["received", "published", "visible"] = "received",
    query: str = Query(default="", max_length=200), cursor: str | None = Query(default=None, max_length=1536),
    limit: int = Query(default=20, ge=1, le=100),
):
    return private_tasks.list_tasks(user, box, query.strip(), cursor, limit)


@router.post("/tasks", status_code=201)
def create_task(payload: Draft, user: User, key: Operation):
    return private_tasks.create_task(user, key, payload.command())


@router.get("/tasks/{task_id}")
def get_task(task_id: UUID, user: User):
    return private_tasks.get_task(user, str(task_id))


@router.put("/tasks/{task_id}/draft")
def update_draft(task_id: UUID, payload: DraftUpdate, user: User, key: Operation):
    return private_tasks.update_draft(user, str(task_id), key, payload.command())


@router.get("/tasks/{task_id}/recipients")
def list_recipients(
    task_id: UUID, user: User, after_id: int = Query(default=0, alias="afterId", ge=0, le=2**63 - 1),
    limit: int = Query(default=20, ge=1, le=100),
):
    return private_tasks.list_recipients(user, str(task_id), after_id, limit)


@router.put("/tasks/{task_id}/recipients")
def assign_recipients(task_id: UUID, payload: Assignments | SnapshotAssignments, user: User, key: Operation):
    return private_tasks.assign_recipients(user, str(task_id), key, payload.model_dump(mode="json"))


@router.post("/tasks/{task_id}/recipient-preview")
def preview_recipients(task_id: UUID, payload: RecipientPreview, user: User, key: Operation):
    return private_tasks.preview_recipients(user, str(task_id), key, payload.model_dump(mode="json"))


@router.put("/tasks/{task_id}/access")
def update_access(task_id: UUID, payload: Access, user: User, key: Operation):
    return private_tasks.update_access(user, str(task_id), key, payload.model_dump(mode="json"))


@router.delete("/tasks/{task_id}/recipients/{assignment_id}")
def revoke_recipient(task_id: UUID, assignment_id: AssignmentId, payload: Revocation, user: User, key: Operation):
    return private_tasks.revoke_recipient(user, str(task_id), assignment_id, key, payload.model_dump())


@router.post("/tasks/{task_id}/publish", status_code=201)
def publish_task(task_id: UUID, payload: Publish, user: User, key: Operation):
    return private_tasks.publish_task(user, str(task_id), key, payload.model_dump())


@router.post("/tasks/{task_id}/withdraw")
def withdraw_task(task_id: UUID, payload: Withdraw, user: User, key: Operation):
    return private_tasks.withdraw_task(user, str(task_id), key, payload.model_dump())


@router.post("/tasks/{task_id}/enter")
def enter_task(task_id: UUID, user: User, key: Operation):
    return private_task_runtime.enter_task(user, str(task_id), key)


@router.get("/task-instances/{instance_id}")
def get_instance(instance_id: UUID, user: User):
    return private_task_runtime.get_instance(user, str(instance_id))


@router.put("/task-nodes/{node_id}/draft")
def save_draft(node_id: UUID, payload: NodeEdit, user: User, key: Operation):
    return private_task_runtime.save_or_submit(
        user, str(node_id), key, payload.command(), final=False,
    )


@router.post("/task-nodes/{node_id}/submit", status_code=201)
def submit(node_id: UUID, payload: NodeEdit, user: User, key: Operation):
    return private_task_runtime.save_or_submit(
        user, str(node_id), key, payload.command(), final=True,
    )
