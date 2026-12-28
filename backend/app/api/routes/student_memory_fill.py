"""Student-only memory-fill preview and adoption endpoints."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.core.database import get_connection
from app.core.extension_state import StateConflict, StateUnavailable, subject_key
from app.repositories import memory_agent_fill
from app.repositories.users import resolve_user_subject
from app.repositories.flow_instances import get_instance
from app.repositories.memory_agent_queries import digest
from app.repositories.flow_roster import RosterAccessError
from app.repositories.personal_filling import (
    FillingAccessDenied, FillingHistoryUnavailable, FillingRulesNotFound, FillingTargetUnavailable,
)
from app.services import memory_consistency_runner
from app.services.security import utc_now_iso
from app.api.routes.student_flows import get_workflow_receiver, is_unified_receiver, student_account_for_actor


class NoStoreRoute(APIRoute):
    """Make every private response uncacheable, including dependency errors."""

    def get_route_handler(self):
        original = super().get_route_handler()

        async def handler(request: Request):
            if "x-flow-preview-token" in request.headers:
                return JSONResponse(
                    status_code=403,
                    content={"detail": "教师预览不提供个人填写参考"},
                    headers={"Cache-Control": "no-store"},
                )
            try:
                result = await original(request)
            except HTTPException as exc:
                return JSONResponse(
                    status_code=exc.status_code,
                    content={"detail": exc.detail},
                    headers={**(exc.headers or {}), "Cache-Control": "no-store"},
                )
            except RequestValidationError:
                return JSONResponse(
                    status_code=422,
                    content={"detail": "个人填写参考请求参数无效"},
                    headers={"Cache-Control": "no-store"},
                )
            except sqlite3.DatabaseError:
                return JSONResponse(
                    status_code=503, content={"detail": "个人填写参考暂不可用"},
                    headers={"Cache-Control": "no-store"},
                )
            result.headers["Cache-Control"] = "no-store"
            return result

        return handler


router = APIRouter(route_class=NoStoreRoute)
def get_memory_fill_student(
    student: Annotated[dict[str, object], Depends(get_workflow_receiver)],
) -> dict[str, object]:
    if student.get("accountType") == "teacher" and not is_unified_receiver(student):
        raise HTTPException(status_code=403, detail="教师预览不提供个人填写参考")
    return student


CurrentStudent = Annotated[dict[str, object], Depends(get_memory_fill_student)]


def _account_id(student: dict[str, object], node_instance_id: str) -> int:
    if is_unified_receiver(student):
        # Resolve the historical FK only through the active assignment anchor.
        # Never fall back to the compatibility accountId when that recheck
        # cannot run: a unified session must not guess a legacy主体.
        return student_account_for_actor(node_instance_id, student)
    return int(student["id"])

_OPERATION_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,255}$"


class PreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    operationId: str = Field(min_length=1, max_length=256, strict=True, pattern=_OPERATION_PATTERN)
    targetKind: Literal["form", "workbook"] = "form"
    fieldIds: list[Annotated[str, Field(min_length=1, max_length=100)]] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def validate_fields(self):
        if self.targetKind == "form" and not self.fieldIds:
            raise ValueError("请选择表单字段")
        if len(set(self.fieldIds)) != len(self.fieldIds):
            raise ValueError("填写字段不能重复")
        return self


class ApplicationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    operationId: str = Field(min_length=1, max_length=256, strict=True, pattern=_OPERATION_PATTERN)
    fillPlanRef: str = Field(min_length=1, max_length=256, strict=True, pattern=_OPERATION_PATTERN)
    itemRefs: list[Annotated[str, Field(pattern=_OPERATION_PATTERN)]] = Field(min_length=1, max_length=20)
    expectedDraftRevision: int | None = Field(default=None, ge=0, strict=True)

    @model_validator(mode="after")
    def validate_item_refs(self):
        if len(set(self.itemRefs)) != len(self.itemRefs):
            raise ValueError("填写项目不能重复")
        return self


def _operation(node_instance_id: str, account_id: int, operation_id: str):
    with get_connection() as connection:
        return connection.execute(
            """SELECT o.*, j.status AS application_status,
                      CASE WHEN o.status IN ('queued','running','ready') AND o.expires_at <= ?
                           THEN 'expired' ELSE o.status END AS current_status
               FROM memory_fill_operations o
               LEFT JOIN memory_fill_apply_jobs j ON j.node_instance_id=o.node_instance_id
                   AND j.student_account_id=o.student_account_id AND j.operation_id=o.operation_id
               WHERE o.node_instance_id=? AND o.student_account_id=? AND o.operation_id=?""",
            (utc_now_iso(), node_instance_id, account_id, operation_id),
        ).fetchone()


def _operation_user(node_instance_id: str, user_id: str, user_generation: str, operation_id: str):
    with get_connection() as connection:
        return connection.execute(
            """SELECT o.*, j.status AS application_status,
                      CASE WHEN o.status IN ('queued','running','ready') AND o.expires_at <= ?
                           THEN 'expired' ELSE o.status END AS current_status
               FROM memory_fill_operations o
               LEFT JOIN memory_fill_apply_jobs j ON j.node_instance_id=o.node_instance_id
                   AND j.student_account_id IS NULL AND j.user_id=o.user_id
                   AND j.user_generation=o.user_generation AND j.operation_id=o.operation_id
               WHERE o.node_instance_id=? AND o.student_account_id IS NULL
                 AND o.user_id=? AND o.user_generation=? AND o.operation_id=?""",
            (utc_now_iso(), node_instance_id, user_id, user_generation, operation_id),
        ).fetchone()


def _json_object(value: object) -> dict[str, Any]:
    if not isinstance(value, str):
        return {}
    try:
        parsed = json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _insert_operation(node_instance_id: str, account_id: int, request: PreviewRequest,
                      scope: dict[str, Any]) -> None:
    now = datetime.now(UTC)
    with get_connection() as connection:
        connection.execute(
            """INSERT INTO memory_fill_operations
               (id,operation_id,node_instance_id,student_account_id,operation_kind,status,
                request_json,scope_json,created_at,updated_at,expires_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (
                scope["taskId"], request.operationId, node_instance_id, account_id, request.targetKind, "queued",
                json.dumps(request.model_dump(mode="json"), ensure_ascii=False, separators=(",", ":")),
                json.dumps(scope, ensure_ascii=False, separators=(",", ":")),
                now.isoformat(), now.isoformat(), (now + timedelta(minutes=15)).isoformat(),
            ),
        )


def _insert_operation_user(node_instance_id: str, user_id: str, user_generation: str,
                           request: PreviewRequest, scope: dict[str, Any]) -> None:
    now = datetime.now(UTC)
    with get_connection() as connection:
        connection.execute(
            """INSERT INTO memory_fill_operations
               (id,operation_id,node_instance_id,student_account_id,user_id,user_generation,
                assignment_revision,operation_kind,status,request_json,scope_json,created_at,updated_at,expires_at)
               VALUES (?,?,?,NULL,?,?,?,?,'queued',?,?,?,?,?)""",
            (scope["taskId"], request.operationId, node_instance_id, user_id, user_generation,
             scope.get("assignmentRevision"), request.targetKind,
             json.dumps(request.model_dump(mode="json"), ensure_ascii=False, separators=(",", ":")),
             json.dumps(scope, ensure_ascii=False, separators=(",", ":")),
             now.isoformat(), now.isoformat(), (now + timedelta(minutes=15)).isoformat()),
        )


def _existing_preview(row: sqlite3.Row, body: PreviewRequest) -> dict[str, Any]:
    request = _json_object(row["request_json"])
    if row["operation_kind"] != body.targetKind or sorted(request.get("fieldIds", [])) != sorted(body.fieldIds):
        raise HTTPException(409, "填写操作编号已用于其他请求")
    return {"operationId": body.operationId, "taskId": row["id"], "status": _preview_status(row)}


def _preview_status(row: sqlite3.Row) -> str:
    if row["current_status"] == "ready" and _json_object(row["preview_json"]).get("status") == "empty":
        return "empty"
    return row["current_status"]


def _queue_workbook_application(node_instance_id: str, account_id: int, operation_id: str,
                                fill_plan_ref: str, item_refs: list[str]) -> dict[str, Any]:
    request_json = json.dumps(
        {"fillPlanRef": fill_plan_ref, "itemRefs": sorted(item_refs)},
        ensure_ascii=False, separators=(",", ":"),
    )
    now = utc_now_iso()
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        operation = connection.execute(
            """SELECT *, CASE WHEN status IN ('queued','running','ready') AND expires_at <= ?
                              THEN 'expired' ELSE status END AS current_status
               FROM memory_fill_operations
               WHERE node_instance_id=? AND student_account_id=? AND operation_id=?""",
            (now, node_instance_id, account_id, operation_id),
        ).fetchone()
        if operation is None:
            raise HTTPException(404, "填写操作不存在")
        if operation["operation_kind"] != "workbook":
            raise HTTPException(409, "填写目标不是 Excel 模板")
        existing = connection.execute(
            """SELECT request_json,status FROM memory_fill_apply_jobs
               WHERE node_instance_id=? AND student_account_id=? AND operation_id=?""",
            (node_instance_id, account_id, operation_id),
        ).fetchone()
        if existing is not None and existing["request_json"] != request_json:
            raise HTTPException(409, "填写操作编号已用于其他选择")
        if operation["current_status"] == "applied":
            receipt = _json_object(operation["receipt_json"])
            subject = subject_key("student", account_id, connection)
            expected_hash = digest([subject, node_instance_id, operation_id, "workbook", fill_plan_ref, sorted(item_refs)])
            if receipt.pop("requestHash", None) != expected_hash:
                raise HTTPException(409, "填写操作编号已用于其他选择")
            return receipt
        preview = _json_object(operation["preview_json"])
        if operation["current_status"] != "ready" or preview.get("fillPlanRef") != fill_plan_ref:
            raise HTTPException(409, "填写预览已变化，请重新生成")
        if existing is not None:
            if existing["status"] not in {"queued", "running"}:
                raise HTTPException(409, "Excel 副本生成失败，请重新获取建议")
            return {"operationId": operation_id, "status": "processing"}

        connection.execute(
            """INSERT INTO memory_fill_apply_jobs
               (id,node_instance_id,student_account_id,operation_id,request_json,status,created_at,updated_at)
               VALUES (?,?,?,?,?,'queued',?,?)""",
            (uuid.uuid4().hex, node_instance_id, account_id, operation_id, request_json, now, now),
        )
    return {"operationId": operation_id, "status": "processing"}


def _queue_workbook_application_user(node_instance_id: str, user_id: str, user_generation: str,
                                     operation_id: str, fill_plan_ref: str,
                                     item_refs: list[str]) -> dict[str, Any]:
    request_json = json.dumps(
        {"fillPlanRef": fill_plan_ref, "itemRefs": sorted(item_refs)},
        ensure_ascii=False, separators=(",", ":"),
    )
    now = utc_now_iso()
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        operation = connection.execute(
            """SELECT *, CASE WHEN status IN ('queued','running','ready') AND expires_at <= ?
                              THEN 'expired' ELSE status END AS current_status
               FROM memory_fill_operations
               WHERE node_instance_id=? AND student_account_id IS NULL
                 AND user_id=? AND user_generation=? AND operation_id=?""",
            (now, node_instance_id, user_id, user_generation, operation_id),
        ).fetchone()
        if operation is None:
            raise HTTPException(404, "填写操作不存在")
        if operation["operation_kind"] != "workbook":
            raise HTTPException(409, "填写目标不是 Excel 模板")
        existing = connection.execute(
            """SELECT request_json,status FROM memory_fill_apply_jobs
               WHERE node_instance_id=? AND student_account_id IS NULL
                 AND user_id=? AND user_generation=? AND operation_id=?""",
            (node_instance_id, user_id, user_generation, operation_id),
        ).fetchone()
        if existing is not None and existing["request_json"] != request_json:
            raise HTTPException(409, "填写操作编号已用于其他选择")
        if operation["current_status"] == "applied":
            receipt = _json_object(operation["receipt_json"])
            subject = resolve_user_subject(user_id, user_generation)["subjectKey"]
            expected_hash = digest([
                subject, node_instance_id, operation_id, "workbook", fill_plan_ref, sorted(item_refs),
            ])
            if receipt.pop("requestHash", None) != expected_hash:
                raise HTTPException(409, "填写操作编号已用于其他选择")
            return receipt
        preview = _json_object(operation["preview_json"])
        if operation["current_status"] != "ready" or preview.get("fillPlanRef") != fill_plan_ref:
            raise HTTPException(409, "填写预览已变化，请重新生成")
        if existing is not None:
            if existing["status"] not in {"queued", "running"}:
                raise HTTPException(409, "Excel 副本生成失败，请重新获取建议")
            return {"operationId": operation_id, "status": "processing"}
        connection.execute(
            """INSERT INTO memory_fill_apply_jobs
               (id,node_instance_id,student_account_id,user_id,user_generation,assignment_revision,
                operation_id,request_json,status,created_at,updated_at)
               VALUES (?,?,NULL,?,?,?,?,?,'queued',?,?)""",
            (uuid.uuid4().hex, node_instance_id, user_id, user_generation,
             operation["assignment_revision"], operation_id, request_json, now, now),
        )
    return {"operationId": operation_id, "status": "processing"}


def _raise_repository_error(exc: Exception) -> HTTPException:
    if isinstance(exc, FillingRulesNotFound):
        return HTTPException(404, "当前节点不存在或无权访问")
    if isinstance(exc, (memory_agent_fill.MemoryFillAccessError, FillingAccessDenied, RosterAccessError)):
        return HTTPException(403, str(exc))
    if isinstance(exc, (memory_agent_fill.MemoryFillConflict, FillingTargetUnavailable, StateConflict)):
        return HTTPException(409, str(exc))
    if isinstance(exc, (StateUnavailable, FillingHistoryUnavailable, sqlite3.DatabaseError, TimeoutError)):
        return HTTPException(503, "个人填写参考暂不可用")
    if isinstance(exc, ValueError):
        return HTTPException(422, str(exc))
    return HTTPException(503, "个人填写参考暂不可用")


@router.post("/node-instances/{node_instance_id}/memory-fill/prefill")
async def prefill_form(node_instance_id: str, student: CurrentStudent) -> dict[str, object]:
    try:
        if is_unified_receiver(student):
            instance_id = await memory_consistency_runner.prefill_form_user(
                node_instance_id, str(student["userId"]), str(student["userGeneration"]),
            )
            return await asyncio.to_thread(get_instance, instance_id, receiver=student)
        account_id = _account_id(student, node_instance_id)
        instance_id = await memory_consistency_runner.prefill_form(node_instance_id, account_id)
        return await asyncio.to_thread(get_instance, instance_id, account_id)
    except Exception as exc:
        raise _raise_repository_error(exc) from exc


@router.post("/node-instances/{node_instance_id}/memory-fill/previews", status_code=status.HTTP_202_ACCEPTED)
def create_preview(node_instance_id: str, body: PreviewRequest, student: CurrentStudent) -> dict[str, Any]:
    canonical = is_unified_receiver(student)
    user_id = str(student["userId"]) if canonical else None
    user_generation = str(student["userGeneration"]) if canonical else None
    account_id = None if canonical else _account_id(student, node_instance_id)
    existing = (_operation_user(node_instance_id, user_id, user_generation, body.operationId)
                if canonical else _operation(node_instance_id, account_id, body.operationId))
    if existing is not None:
        return _existing_preview(existing, body)
    try:
        if canonical:
            scope = memory_agent_fill.create_memory_fill_context_user(
                node_instance_id, user_id, user_generation, body.operationId, sorted(body.fieldIds),
                target_kind=body.targetKind,
            )
            _insert_operation_user(node_instance_id, user_id, user_generation, body, scope)
        else:
            scope = memory_agent_fill.create_memory_fill_context(
                node_instance_id, account_id, body.operationId, sorted(body.fieldIds), target_kind=body.targetKind,
            )
            _insert_operation(node_instance_id, account_id, body, scope)
    except sqlite3.IntegrityError:
        existing = (_operation_user(node_instance_id, user_id, user_generation, body.operationId)
                    if canonical else _operation(node_instance_id, account_id, body.operationId))
        if existing is None:
            raise HTTPException(409, "填写操作已存在")
        return _existing_preview(existing, body)
    except Exception as exc:  # repository maps registered owner errors back to Python classes
        raise _raise_repository_error(exc) from exc
    return {"operationId": body.operationId, "taskId": scope["taskId"], "status": "queued"}


@router.get("/node-instances/{node_instance_id}/memory-fill/previews/{operation_id}")
def get_preview(node_instance_id: str, operation_id: str, student: CurrentStudent) -> dict[str, Any]:
    canonical = is_unified_receiver(student)
    user_id = str(student["userId"]) if canonical else None
    user_generation = str(student["userGeneration"]) if canonical else None
    account_id = None if canonical else _account_id(student, node_instance_id)
    row = (_operation_user(node_instance_id, user_id, user_generation, operation_id)
           if canonical else _operation(node_instance_id, account_id, operation_id))
    if row is None:
        raise HTTPException(404, "填写预览不存在")
    operation_status = _preview_status(row)
    if operation_status != "ready":
        return {"operationId": operation_id, "status": operation_status, "items": []}
    try:
        preview = (memory_agent_fill.get_memory_fill_preview_user(node_instance_id, user_id, user_generation, operation_id)
                   if canonical else memory_agent_fill.get_memory_fill_preview(node_instance_id, account_id, operation_id))
    except Exception as exc:
        row = (_operation_user(node_instance_id, user_id, user_generation, operation_id)
               if canonical else _operation(node_instance_id, account_id, operation_id))
        if row is None:
            raise HTTPException(404, "填写预览不存在") from exc
        operation_status = _preview_status(row)
        if operation_status != "ready":
            return {"operationId": operation_id, "status": operation_status, "items": []}
        raise _raise_repository_error(exc) from exc
    row = (_operation_user(node_instance_id, user_id, user_generation, operation_id)
           if canonical else _operation(node_instance_id, account_id, operation_id))
    if row is None:
        raise HTTPException(404, "填写预览不存在")
    operation_status = _preview_status(row)
    if operation_status != "ready":
        return {"operationId": operation_id, "status": operation_status, "items": []}
    if preview.get("status") != "ready" or preview.get("fillPlanRef") != _json_object(row["preview_json"]).get("fillPlanRef"):
        raise HTTPException(409, "填写预览已变化，请重新生成")
    return preview


@router.delete("/node-instances/{node_instance_id}/memory-fill/previews/{operation_id}")
def cancel_preview(node_instance_id: str, operation_id: str, student: CurrentStudent) -> dict[str, Any]:
    canonical = is_unified_receiver(student)
    user_id = str(student["userId"]) if canonical else None
    user_generation = str(student["userGeneration"]) if canonical else None
    account_id = None if canonical else _account_id(student, node_instance_id)
    row = (_operation_user(node_instance_id, user_id, user_generation, operation_id)
           if canonical else _operation(node_instance_id, account_id, operation_id))
    if row is None:
        raise HTTPException(404, "填写预览不存在")
    now = utc_now_iso()
    with get_connection() as connection:
        if canonical:
            connection.execute(
                """UPDATE memory_fill_operations SET status='cancelled',preview_json=NULL,
                   lease_token=NULL,lease_until=NULL,updated_at=?
                   WHERE node_instance_id=? AND student_account_id IS NULL AND user_id=?
                     AND user_generation=? AND operation_id=?
                     AND status IN ('queued','running','ready') AND expires_at > ?""",
                (now, node_instance_id, user_id, user_generation, operation_id, now),
            )
        else:
            connection.execute(
                """UPDATE memory_fill_operations SET status='cancelled',preview_json=NULL,
                   lease_token=NULL,lease_until=NULL,updated_at=?
                   WHERE node_instance_id=? AND student_account_id=? AND operation_id=?
                     AND status IN ('queued','running','ready') AND expires_at > ?""",
                (now, node_instance_id, account_id, operation_id, now),
            )
    row = (_operation_user(node_instance_id, user_id, user_generation, operation_id)
           if canonical else _operation(node_instance_id, account_id, operation_id))
    if row is None:
        raise HTTPException(404, "填写预览不存在")
    if row["current_status"] == "cancelled":
        try:
            if canonical:
                memory_agent_fill.cancel_memory_fill_context_user(node_instance_id, user_id, user_generation, operation_id)
            else:
                memory_agent_fill.cancel_memory_fill_context(node_instance_id, account_id, operation_id)
        except Exception as exc:
            raise _raise_repository_error(exc) from exc
    return {"operationId": operation_id, "status": row["current_status"]}


@router.post("/node-instances/{node_instance_id}/memory-fill/applications")
def apply_preview(node_instance_id: str, body: ApplicationRequest, student: CurrentStudent,
                  response: Response) -> dict[str, Any]:
    canonical = is_unified_receiver(student)
    user_id = str(student["userId"]) if canonical else None
    user_generation = str(student["userGeneration"]) if canonical else None
    account_id = None if canonical else _account_id(student, node_instance_id)
    row = (_operation_user(node_instance_id, user_id, user_generation, body.operationId)
           if canonical else _operation(node_instance_id, account_id, body.operationId))
    if row is None:
        raise HTTPException(404, "填写操作不存在")
    operation_status = _preview_status(row)
    if operation_status not in {"ready", "applied"}:
        raise HTTPException(409, "填写预览已结束，请重新生成")
    if operation_status == "ready":
        preview = _json_object(row["preview_json"])
        if preview.get("fillPlanRef") != body.fillPlanRef:
            raise HTTPException(409, "填写预览已变化，请重新生成")
        if (body.expectedDraftRevision is not None
                and preview.get("draftRevision") != body.expectedDraftRevision):
            raise HTTPException(409, "草稿已变化，请重新生成填写预览")
    if row["operation_kind"] == "workbook":
        result = (_queue_workbook_application_user(
            node_instance_id, user_id, user_generation, body.operationId,
            body.fillPlanRef, body.itemRefs,
        ) if canonical else _queue_workbook_application(
            node_instance_id, account_id, body.operationId, body.fillPlanRef, body.itemRefs,
        ))
        if result["status"] == "processing":
            response.status_code = status.HTTP_202_ACCEPTED
        return result
    try:
        if canonical:
            return memory_agent_fill.apply_memory_fill_patch_user(
                node_instance_id, user_id, user_generation, body.operationId,
                body.fillPlanRef, body.itemRefs,
            )
        return memory_agent_fill.apply_memory_fill_patch(
            node_instance_id, account_id, body.operationId, body.fillPlanRef, body.itemRefs,
        )
    except Exception as exc:
        raise _raise_repository_error(exc) from exc


@router.get("/node-instances/{node_instance_id}/memory-fill/applications/{operation_id}")
def get_application(node_instance_id: str, operation_id: str, student: CurrentStudent) -> dict[str, Any]:
    canonical = is_unified_receiver(student)
    user_id = str(student["userId"]) if canonical else None
    user_generation = str(student["userGeneration"]) if canonical else None
    account_id = None if canonical else _account_id(student, node_instance_id)
    row = (_operation_user(node_instance_id, user_id, user_generation, operation_id)
           if canonical else _operation(node_instance_id, account_id, operation_id))
    if row is None:
        raise HTTPException(404, "填写操作不存在")
    operation_status = _preview_status(row)
    if operation_status == "ready":
        if row["application_status"] in {"queued", "running"}:
            operation_status = "processing"
        elif row["application_status"] == "failed":
            operation_status = "failed"
    receipt = _json_object(row["receipt_json"])
    receipt.pop("requestHash", None)
    return {"operationId": operation_id, "status": operation_status, "receipt": receipt or None}
