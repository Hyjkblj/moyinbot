"""An explicit authorized group request creates one native, unpublished draft."""
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile

from app.api.routes.bot import BotRoute
from app.repositories import group_flow_tasks as tasks
from app.services.bot_request_auth import verify_bot_request
from app.services.group_flow_tasks import enqueue_group_flow
from app.services.object_storage import ObjectStorageError
from app.services.security import get_current_administrator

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
def list_group_flow_grants(teacher: dict = Depends(get_current_administrator)):
    return {"grants": tasks.list_grants((teacher["accountId"] if teacher.get("accountType", "teacher") == "teacher" else teacher["userId"]),
                                         user_id=teacher.get("userId"),
                                         user_generation=teacher.get("userGeneration"))}


@teacher_router.put("/group-flow-grants")
def set_group_flow_grant(payload: TeacherGrant, teacher: dict = Depends(get_current_administrator)):
    record = teacher.get("_managementRecord")
    if not isinstance(record, dict) or not record:
        raise HTTPException(403, "管理会话无法复核，请重新登录")
    values = payload.model_dump()
    try:
        return tasks.set_grant((teacher["accountId"] if teacher.get("accountType", "teacher") == "teacher" else teacher["userId"]),
                               {k: values[k] for k in tasks.SCOPE_FIELDS}, payload.classNames,
                               payload.enabled, user_id=teacher.get("userId"),
                               user_generation=teacher.get("userGeneration"),
                               management_record=record)
    except tasks.GroupFlowError as exc:
        raise HTTPException(403, str(exc)) from exc


@router.post("/group-flow-tasks/check")
def check_group_flow(payload: GroupFlowCheck,
                     service: Annotated[dict[str, str], Depends(verify_bot_request)]):
    try:
        return tasks.check_permission(_scope(service, payload.adapterId, payload.groupId), payload.className)
    except tasks.GroupFlowError as exc:
        raise HTTPException(403, str(exc)) from exc


@router.post(
    "/group-flow-tasks",
    status_code=202,
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "multipart/form-data": {
                    "schema": {
                        "type": "object",
                        "required": ["adapter_id", "group_id", "message_id", "class_name", "instruction", "file"],
                        "properties": {
                            "adapter_id": {"type": "string", "maxLength": 256},
                            "group_id": {"type": "string", "maxLength": 256},
                            "message_id": {"type": "string", "maxLength": 256},
                            "class_name": {"type": "string", "maxLength": 128},
                            "instruction": {"type": "string", "maxLength": 4000},
                            "file": {"type": "string", "format": "binary"},
                        },
                    },
                    "encoding": {"file": {"contentType": "application/octet-stream"}},
                }
            },
        }
    },
)
async def create_group_flow(
    request: Request,
    service: Annotated[dict[str, str], Depends(verify_bot_request)],
):
    if request.headers.get("content-type", "").split(";", 1)[0] != "multipart/form-data":
        raise HTTPException(415, "请使用带签名的文件表单提交原始文档")
    form = await request.form()
    try:
        allowed = {"adapter_id", "group_id", "message_id", "class_name", "instruction", "file"}
        items = list(form.multi_items())
        if any(key not in allowed for key, _ in items) or any(
                sum(1 for item_key, _ in items if item_key == key) != 1 for key in allowed):
            raise HTTPException(422, "群任务文件表单字段缺失或重复")
        values = {key: form.get(key) for key in allowed if key != "file"}
        limits = {"adapter_id": 256, "group_id": 256, "message_id": 256,
                  "class_name": 128, "instruction": 4000}
        if any(not isinstance(values[key], str) or not values[key].strip()
               or len(values[key]) > limit for key, limit in limits.items()):
            raise HTTPException(422, "群任务字段无效或超过长度限制")
        upload = form.get("file")
        if not isinstance(upload, UploadFile) or not upload.filename or len(upload.filename) > 255:
            raise HTTPException(422, "请附带唯一的一份 DOCX 或 PDF 原文件")
        data = await upload.read(50 * 1024 * 1024 + 1)
    finally:
        await form.close()
    if not data or len(data) > 50 * 1024 * 1024:
        raise HTTPException(413, "Bot 请求内容过大")
    scope = _scope(service, values["adapter_id"], values["group_id"])
    try:
        return await run_in_threadpool(
            enqueue_group_flow, scope, values["message_id"], upload.filename,
            values["class_name"], values["instruction"], data,
        )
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


@router.post("/group-flow-tasks/{task_id}/publish")
def publish_group_flow(
    task_id: UUID,
    service: Annotated[dict[str, str], Depends(verify_bot_request)],
    adapter_id: Annotated[str, Query(min_length=1, max_length=256)],
    group_id: Annotated[str, Query(min_length=1, max_length=256)],
):
    try:
        return tasks.publish_draft(str(task_id), _scope(service, adapter_id, group_id))
    except tasks.GroupFlowError as exc:
        raise HTTPException(403, str(exc)) from exc
