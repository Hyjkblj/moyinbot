"""An explicit authorized group request creates one native, unpublished draft."""
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool
from starlette.concurrency import run_in_threadpool

from app.api.routes.bot import BotRoute
from app.repositories import group_flow_tasks as tasks
from app.services.bot_request_auth import verify_bot_request
from app.services.group_flow_tasks import enqueue_group_flow
from app.services.object_storage import ObjectStorageError
from app.services.security import get_current_teacher

router = APIRouter(route_class=BotRoute)
teacher_router = APIRouter(route_class=BotRoute)


class GroupFlowCheck(BaseModel):
    model_config = ConfigDict(extra="forbid")
    adapterId: str = Field(min_length=1, max_length=256)
    groupId: str = Field(min_length=1, max_length=256)
    className: str = Field(min_length=1, max_length=128)


class TeacherGrant(BaseModel):
    model_config = ConfigDict(extra="forbid")
    channelId: str = Field(min_length=1, max_length=256)
    adapterId: str = Field(min_length=1, max_length=256)
    groupId: str = Field(min_length=1, max_length=256)
    senderId: str = Field(min_length=1, max_length=256)
    classNames: list[str] = Field(min_length=1, max_length=100)
    enabled: StrictBool = True


def _scope(service, adapter_id, group_id):
    if service["platform"] != "wecom_ai_bot":
        raise HTTPException(403, "此创建入口仅用于企业微信智能机器人")
    return {"channelId": service["corpId"], "adapterId": adapter_id,
            "groupId": group_id, "senderId": service["userId"]}


@teacher_router.get("/group-flow-grants")
def list_group_flow_grants(teacher: dict = Depends(get_current_teacher)):
    return {"grants": tasks.list_grants(int(teacher.get("accountId", teacher["id"])),
                                         user_id=teacher.get("userId"),
                                         user_generation=teacher.get("userGeneration"))}


@teacher_router.put("/group-flow-grants")
def set_group_flow_grant(payload: TeacherGrant, teacher: dict = Depends(get_current_teacher)):
    values = payload.model_dump()
    try:
        return tasks.set_grant(int(teacher.get("accountId", teacher["id"])),
                               {k: values[k] for k in tasks.SCOPE_FIELDS}, payload.classNames,
                               payload.enabled, user_id=teacher.get("userId"),
                               user_generation=teacher.get("userGeneration"))
    except tasks.GroupFlowError as exc:
        raise HTTPException(403, str(exc)) from exc


@router.post("/group-flow-tasks/check")
def check_group_flow(payload: GroupFlowCheck,
                     service: Annotated[dict[str, str], Depends(verify_bot_request)]):
    try:
        return tasks.check_permission(_scope(service, payload.adapterId, payload.groupId), payload.className)
    except tasks.GroupFlowError as exc:
        raise HTTPException(403, str(exc)) from exc


@router.post("/group-flow-tasks", status_code=202)
async def create_group_flow(
    request: Request,
    service: Annotated[dict[str, str], Depends(verify_bot_request)],
    adapter_id: Annotated[str, Query(min_length=1, max_length=256)],
    group_id: Annotated[str, Query(min_length=1, max_length=256)],
    message_id: Annotated[str, Query(min_length=1, max_length=256)],
    filename: Annotated[str, Query(min_length=1, max_length=255)],
    class_name: Annotated[str, Query(min_length=1, max_length=128)],
    instruction: Annotated[str, Query(min_length=1, max_length=4000)],
):
    scope = _scope(service, adapter_id, group_id)
    if request.headers.get("content-type", "").split(";", 1)[0] != "application/octet-stream":
        raise HTTPException(415, "请发送原始文档二进制内容")
    data = await request.body()  # Already streamed and bounded by signature auth.
    try:
        return await run_in_threadpool(enqueue_group_flow, scope, message_id, filename,
                                       class_name, instruction, data)
    except tasks.GroupFlowError as exc:
        raise HTTPException(403, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except ObjectStorageError as exc:
        raise HTTPException(503, "通知附件存储暂不可用，请稍后重试同一请求") from exc


@router.get("/group-flow-tasks")
def list_group_flows(
    service: Annotated[dict[str, str], Depends(verify_bot_request)],
    adapter_id: Annotated[str, Query(min_length=1, max_length=256)],
    group_id: Annotated[str, Query(min_length=1, max_length=256)],
):
    try:
        return {"tasks": tasks.list_group_flow_tasks(_scope(service, adapter_id, group_id))}
    except tasks.GroupFlowError as exc:
        raise HTTPException(403, str(exc)) from exc


@router.get("/group-flow-tasks/{task_id}")
def get_group_flow(
    task_id: UUID,
    service: Annotated[dict[str, str], Depends(verify_bot_request)],
    adapter_id: Annotated[str, Query(min_length=1, max_length=256)],
    group_id: Annotated[str, Query(min_length=1, max_length=256)],
):
    try:
        return tasks.get_task(str(task_id), _scope(service, adapter_id, group_id))
    except tasks.GroupFlowError as exc:
        raise HTTPException(403, str(exc)) from exc
