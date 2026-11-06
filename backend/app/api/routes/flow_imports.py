"""Teacher-only document authoring API. All model calls execute inside the FastAPI worker."""
import hashlib
import json
import sqlite3
import uuid
from io import BytesIO
from pathlib import PurePosixPath
from typing import Annotated

from cryptography.fernet import InvalidToken
from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, UploadFile
from pydantic import BaseModel, Field

from app.core.config import settings
from app.core.database import get_connection
from app.domain.flow_import import ANALYSIS_SCHEMA, GENERATION_SCHEMA, canonical, digest
from app.repositories import flow_imports as repo
from app.repositories.workflows import DuplicateFlowNameError
from app.services.audit_model_connections import PublisherModelNotConfigured, owned_model_config
from app.services.flow_document_parser import MAX_BYTES, inspect_document
from app.services.object_storage import ObjectStorageError, get_object_storage, object_key
from app.services.security import get_current_teacher, utc_now_iso

router = APIRouter(dependencies=[Depends(get_current_teacher)])
Teacher = Annotated[dict, Depends(get_current_teacher)]


class VersionRequest(BaseModel):
    expectedVersion: int = Field(ge=0)


class CandidateRequest(VersionRequest):
    candidate: dict


class ReviewRequest(VersionRequest):
    decision: str = Field(pattern="^(approve|reject)$")
    comment: str = Field(default="", max_length=4000)
    expectedDraftHash: str = Field(pattern="^[a-f0-9]{64}$")
    confirmed: bool


def invoke(function, *args):
    try:
        return function(*args)
    except KeyError:
        raise HTTPException(404, "导入任务不存在或无权访问") from None
    except (repo.ImportConflict, DuplicateFlowNameError) as exc:
        raise HTTPException(409, str(exc)) from None
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    except ObjectStorageError as exc:
        raise HTTPException(502, str(exc)) from None


def schedule_cleanup(keys):
    if not keys:
        return
    with get_connection() as connection:
        connection.execute("""INSERT INTO user_deletion_jobs (id, status, keys_json, created_at)
            VALUES (?, 'pending', ?, ?)""", (str(uuid.uuid4()), canonical(keys), utc_now_iso()))


@router.get("/schema")
def contracts():
    return {"schemaVersion": "1.0", "analysisSchema": ANALYSIS_SCHEMA, "candidateSchema": GENERATION_SCHEMA}


@router.get("")
def list_tasks(teacher: Teacher):
    return repo.list_imports(int(teacher["id"]))


@router.post("", status_code=202)
def upload(files: Annotated[list[UploadFile], File()], modelCardId: Annotated[str, Form(max_length=64)],
           request_key: Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=128)],
           teacher: Teacher):
    owner = int(teacher["id"])
    try:
        owned_model_config(modelCardId, owner)
    except (PublisherModelNotConfigured, InvalidToken, RuntimeError, UnicodeError, ValueError):
        raise HTTPException(422, "所选模型卡不可用，请先在模型管理中完善配置") from None
    if not 1 <= len(files) <= 3:
        raise HTTPException(422, "每次上传 1 至 3 份文档，总大小不超过 50 MB")
    data_items, documents, total = [], [], 0
    for file in files:
        data = file.file.read(MAX_BYTES + 1)
        total += len(data)
        if total > MAX_BYTES:
            raise HTTPException(413, "文档总大小不能超过 50 MB")
        name = PurePosixPath((file.filename or "").replace("\\", "/")).name[:255]
        mime = invoke(inspect_document, data, name)
        document = {"documentId": str(uuid.uuid4()), "fileName": name, "mediaType": mime,
                    "sizeBytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
        documents.append(document)
        data_items.append(data)
    request_hash = digest({"documents": [{"name": d["fileName"], "sha256": d["sha256"]} for d in documents],
                           "modelCardId": modelCardId})
    existing = invoke(repo.find_request, owner, request_key, request_hash)
    if existing:
        return existing
    storage = invoke(get_object_storage)
    import_id, uploaded = str(uuid.uuid4()), []
    try:
        for data, document in zip(data_items, documents):
            key = object_key(settings.oss_prefix, "flow-imports", str(owner), import_id, document["documentId"])
            # Queue this key on any exception, including an ambiguous OSS upload timeout.
            uploaded.append(key)
            storage.put_object(key, BytesIO(data), document["mediaType"])
            document["storageKey"] = key
        return repo.create_import(import_id, owner, request_key, request_hash, modelCardId, documents)
    except sqlite3.IntegrityError:
        schedule_cleanup(uploaded)
        existing = invoke(repo.find_request, owner, request_key, request_hash)
        if existing:
            return existing
        raise HTTPException(409, "上传状态已变化，请重试") from None
    except Exception as exc:
        schedule_cleanup(uploaded)
        if isinstance(exc, ObjectStorageError):
            raise HTTPException(502, str(exc)) from None
        raise


@router.get("/by-flow/{flow_id}")
def by_flow(flow_id: str, teacher: Teacher):
    return invoke(repo.flow_review_state, flow_id, int(teacher["id"]))


@router.get("/{import_id}")
def detail(import_id: str, teacher: Teacher):
    return invoke(repo.get_import, import_id, int(teacher["id"]))


@router.get("/{import_id}/student-tasks")
def student_tasks(import_id: str, teacher: Teacher):
    return invoke(repo.student_task_plan, import_id, int(teacher["id"]))


@router.get("/{import_id}/documents/{document_id}")
def document_download(import_id: str, document_id: str, teacher: Teacher):
    with get_connection() as connection:
        row = invoke(repo.owned, connection, import_id, int(teacher["id"]))
        document = next((d for d in json.loads(row["documents_json"]) if d["documentId"] == document_id), None)
    if document is None:
        raise HTTPException(404, "文档不存在")
    storage = invoke(get_object_storage)
    return {"url": invoke(storage.signed_download_url, document["storageKey"], document["fileName"])}


@router.delete("/{import_id}", status_code=204)
def delete(import_id: str, teacher: Teacher):
    keys = invoke(repo.delete_import, import_id, int(teacher["id"]))
    schedule_cleanup(keys)


@router.post("/{import_id}/retry", status_code=202)
def retry(import_id: str, payload: VersionRequest, teacher: Teacher):
    return invoke(repo.retry, import_id, int(teacher["id"]), payload.expectedVersion)


@router.put("/{import_id}/candidate", status_code=202)
def edit(import_id: str, payload: CandidateRequest, teacher: Teacher):
    if len(canonical(payload.candidate)) > 1_000_000:
        raise HTTPException(413, "候选 JSON 超过大小限制")
    return invoke(repo.edit_candidate, import_id, int(teacher["id"]), payload.expectedVersion, payload.candidate)


@router.post("/{import_id}/save-draft")
def attach(import_id: str, payload: VersionRequest, teacher: Teacher):
    return invoke(repo.attach_draft, import_id, int(teacher["id"]), payload.expectedVersion)


@router.post("/{import_id}/review")
def review(import_id: str, payload: ReviewRequest, teacher: Teacher):
    if not payload.confirmed:
        raise HTTPException(422, "请先确认已核对原文、业务要求和流程配置")
    return invoke(repo.review, import_id, int(teacher["id"]), payload.expectedVersion,
                  payload.decision, payload.comment, payload.expectedDraftHash)
