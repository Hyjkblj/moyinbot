"""JSON authoring before save; persistent OA review/publication after save."""
import json
import asyncio
import threading
import uuid
from pathlib import PurePosixPath
from typing import Annotated, Literal

from cryptography.fernet import InvalidToken
from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, Response, UploadFile
from pydantic import BaseModel, Field

from app.core.database import get_connection
from app.domain.flow_import import (
    ANALYSIS_SCHEMA,
    GENERATION_SCHEMA,
    PROMPT_VERSION,
    canonical,
    form_schemas,
    runtime_config,
    validate_candidate,
)
from app.domain.flow_import_requirements import (
    REQUIREMENT_PLAN_SCHEMA,
    compile_requirement_plan,
    validate_requirement_coverage,
)
from app.repositories import flow_imports as repo
from app.repositories.workflows import DuplicateFlowNameError
from app.services.audit_llm_client import AuditLLMError
from app.services.audit_model_connections import PublisherModelNotConfigured, owned_model_config
from app.services.flow_import_core_agent import WorkflowAuthoringCancelled
from app.services.flow_document_parser import MAX_BYTES, inspect_document
from app.services.flow_import_workspace import (
    CORE_PIPELINE_VERSION,
    LEGACY_PIPELINE_VERSION,
    PLAN_REANALYZE_CODE,
    WorkspaceError,
    WorkspaceExpired,
    WorkspacePlanNeedsAnalysis,
    WorkspaceUnavailable,
    discard_workspace,
    document_workspace,
    process_workspace_stage,
    upload_workspace,
    validate_workspace_analysis,
    workspace_guard,
)
from app.services.object_storage import ObjectStorageError, get_object_storage
from app.services.security import flow_owner_id, get_current_flow_actor, utc_now_iso

router = APIRouter(dependencies=[Depends(get_current_flow_actor)])
FlowActor = Annotated[dict, Depends(get_current_flow_actor)]


class VersionRequest(BaseModel):
    expectedVersion: int = Field(ge=0)


class CandidateRequest(VersionRequest):
    candidate: dict


class ReviewRequest(VersionRequest):
    decision: str = Field(pattern="^(approve|reject)$")
    comment: str = Field(default="", max_length=4000)
    expectedDraftHash: str = Field(pattern="^[a-f0-9]{64}$")
    confirmed: bool


class WorkspaceRequest(BaseModel):
    draft: dict


def bounded_draft(payload: WorkspaceRequest):
    if len(canonical(payload.draft).encode("utf-8")) > 4 * 1024 * 1024:
        raise HTTPException(413, "文档分析 JSON 超过 4 MB，请拆分文档")
    return payload.draft


def invoke(function, *args, **kwargs):
    try:
        return function(*args, **kwargs)
    except WorkflowAuthoringCancelled:
        raise
    except WorkspaceExpired as exc:
        raise HTTPException(410, str(exc)) from None
    except WorkspacePlanNeedsAnalysis as exc:
        raise HTTPException(422, {"message": str(exc), "fieldErrors": {"requirementPlan": PLAN_REANALYZE_CODE}}) from None
    except WorkspaceUnavailable as exc:
        raise HTTPException(503, str(exc)) from None
    except AuditLLMError:
        raise HTTPException(502, "模型处理失败，请检查模型配置后重试当前阶段") from None
    except (PublisherModelNotConfigured, InvalidToken, RuntimeError, UnicodeError) as exc:
        if isinstance(exc, ObjectStorageError):
            raise HTTPException(502, str(exc)) from None
        raise HTTPException(422, "模型或临时工作区配置不可用，请检查服务配置") from None
    except KeyError:
        raise HTTPException(404, "导入任务不存在或无权访问") from None
    except (repo.ImportConflict, DuplicateFlowNameError) as exc:
        raise HTTPException(409, str(exc)) from None
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None


def schedule_cleanup(keys):
    if not keys:
        return
    with get_connection() as connection:
        connection.execute("""INSERT INTO user_deletion_jobs (id, status, keys_json, created_at)
            VALUES (?, 'pending', ?, ?)""", (str(uuid.uuid4()), canonical(keys), utc_now_iso()))


@router.get("/schema")
def contracts():
    return {"schemaVersion": "1.0", "analysisSchema": ANALYSIS_SCHEMA,
            "candidateSchema": GENERATION_SCHEMA, "requirementPlanSchema": REQUIREMENT_PLAN_SCHEMA,
            "pipelineVersions": [LEGACY_PIPELINE_VERSION, CORE_PIPELINE_VERSION]}


@router.get("")
def list_tasks(teacher: FlowActor):
    return repo.list_imports(flow_owner_id(teacher))


@router.post("", status_code=201)
@router.post("/workspace", status_code=201)
def upload(files: Annotated[list[UploadFile], File()], modelCardId: Annotated[str, Form(max_length=64)],
           teacher: FlowActor, draftId: Annotated[uuid.UUID | None, Form()] = None):
    owner = flow_owner_id(teacher)
    try:
        owned_model_config(modelCardId, owner)
    except (PublisherModelNotConfigured, InvalidToken, RuntimeError, UnicodeError, ValueError):
        raise HTTPException(422, "所选模型卡不可用，请先在模型管理中完善配置") from None
    if not 1 <= len(files) <= 3:
        raise HTTPException(422, "每次上传 1 至 3 份文档，总大小不超过 50 MB")
    data_items, total = [], 0
    for file in files:
        data = file.file.read(MAX_BYTES + 1)
        total += len(data)
        if total > MAX_BYTES:
            raise HTTPException(413, "文档总大小不能超过 50 MB")
        name = PurePosixPath((file.filename or "").replace("\\", "/")).name[:255]
        invoke(inspect_document, data, name)
        data_items.append((name, data))
    return invoke(upload_workspace, data_items, owner, modelCardId, str(draftId or uuid.uuid4()))


@router.post("/workspace/stage/{stage}")
async def workspace_stage(stage: Literal["parse", "analyze", "generate", "validate"],
                          payload: WorkspaceRequest, teacher: FlowActor, request: Request):
    cancellation_event = threading.Event()
    operation = asyncio.create_task(asyncio.to_thread(
        invoke, process_workspace_stage, bounded_draft(payload), flow_owner_id(teacher), stage, cancellation_event,
    ))
    try:
        while not operation.done():
            if await request.is_disconnected():
                cancellation_event.set()
            await asyncio.wait({operation}, timeout=0.1)
        return await operation
    except WorkflowAuthoringCancelled:
        return Response(status_code=499)
    except asyncio.CancelledError:
        cancellation_event.set()
        raise


@router.post("/workspace/documents/{document_id}")
def workspace_document(document_id: str, payload: WorkspaceRequest, teacher: FlowActor):
    return invoke(document_workspace, bounded_draft(payload), flow_owner_id(teacher), document_id)


@router.delete("/workspace", status_code=204)
def workspace_discard(payload: WorkspaceRequest, teacher: FlowActor):
    invoke(discard_workspace, bounded_draft(payload), flow_owner_id(teacher))


@router.post("/workspace/save-draft")
def workspace_save(payload: WorkspaceRequest, teacher: FlowActor):
    draft, owner = bounded_draft(payload), flow_owner_id(teacher)

    def save():
        # A response lost after commit can be recovered even after the lease expires.
        if not isinstance(draft.get("id"), str):
            raise WorkspaceError("本机草稿标识无效")
        previous = repo.saved_workspace(draft, owner)
        if previous:
            return previous
        analysis = validate_workspace_analysis(draft, owner)
        with workspace_guard(draft, owner) as documents:
            blocks = draft["extraction"]["blocks"]
            candidate = draft.get("candidate")
            validation = validate_candidate(candidate, blocks)
            if not validation["valid"]:
                raise WorkspaceError("候选流程未通过校验，请修正 JSON 后重新校验")
            if draft.get("pipelineVersion") == CORE_PIPELINE_VERSION:
                plan = draft.get("requirementPlan")
                _, coverage = compile_requirement_plan(plan)
                coverage["issues"] = validate_requirement_coverage(plan, coverage, runtime_config(candidate))
                draft["requirementCoverage"] = coverage
            validation["warnings"] = list(dict.fromkeys([
                *validation["warnings"], *analysis.get("questions", []),
            ]))
            if any(block["type"] == "image" for block in blocks):
                validation["warnings"].append("文档包含未识别图片，请人工核对图片中的业务要求")
            validation["formSchemas"] = form_schemas(candidate["config"])
            validation["promptVersion"] = PROMPT_VERSION
            return repo.save_workspace(draft, owner, documents, validation)

    return invoke(save)


@router.get("/by-flow/{flow_id}")
def by_flow(flow_id: str, teacher: FlowActor):
    return invoke(repo.flow_review_state, flow_id, flow_owner_id(teacher))


@router.get("/{import_id}")
def detail(import_id: str, teacher: FlowActor):
    return invoke(repo.get_import, import_id, flow_owner_id(teacher))


@router.get("/{import_id}/student-tasks")
def student_tasks(import_id: str, teacher: FlowActor):
    return invoke(repo.student_task_plan, import_id, flow_owner_id(teacher))


@router.get("/{import_id}/documents/{document_id}")
def document_download(import_id: str, document_id: str, teacher: FlowActor):
    with get_connection() as connection:
        row = invoke(repo.owned, connection, import_id, flow_owner_id(teacher))
        document = next((d for d in json.loads(row["source_documents_json"] or "[]")
                         if d["documentId"] == document_id), None)
    if document is None:
        raise HTTPException(404, "文档不存在")
    storage = invoke(get_object_storage)
    return {"url": invoke(storage.signed_download_url, document["storageKey"], document["fileName"])}


@router.delete("/{import_id}", status_code=204)
def delete(import_id: str, teacher: FlowActor):
    keys = invoke(repo.delete_import, import_id, flow_owner_id(teacher))
    schedule_cleanup(keys)


@router.post("/{import_id}/retry", status_code=202)
def retry(import_id: str, payload: VersionRequest, teacher: FlowActor):
    return invoke(repo.retry, import_id, flow_owner_id(teacher), payload.expectedVersion)


@router.put("/{import_id}/candidate", status_code=202)
def edit(import_id: str, payload: CandidateRequest, teacher: FlowActor):
    if len(canonical(payload.candidate)) > 1_000_000:
        raise HTTPException(413, "候选 JSON 超过大小限制")
    return invoke(repo.edit_candidate, import_id, flow_owner_id(teacher), payload.expectedVersion, payload.candidate)


@router.post("/{import_id}/save-draft")
def attach(import_id: str, payload: VersionRequest, teacher: FlowActor):
    return invoke(repo.attach_draft, import_id, flow_owner_id(teacher), payload.expectedVersion)


@router.post("/{import_id}/review")
def review(import_id: str, payload: ReviewRequest, teacher: FlowActor):
    if not payload.confirmed:
        raise HTTPException(422, "请先确认已核对原文、业务要求和流程配置")
    return invoke(repo.review, import_id, flow_owner_id(teacher), payload.expectedVersion,
                  payload.decision, payload.comment, payload.expectedDraftHash)
