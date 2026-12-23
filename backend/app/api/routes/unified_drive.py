from hashlib import sha256
from typing import Annotated, Literal
from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, Cookie, Depends, File, Form, Header, Path, Query, UploadFile
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import Field
from starlette.background import BackgroundTask

from app.api.routes.private_tasks import Operation, PrivateTaskRoute, Revision, TaskInput, _enabled
from app.core.config import settings
from app.core.extension_state import StateConflict, StateUnavailable
from app.domain.task_access import TaskError
from app.repositories import personal_drive, task_files
from app.services import drive_operations
from app.services.object_storage import ObjectStorageError, get_object_storage
from app.services.user_identity import get_current_user_session, identity_error

router = APIRouter(route_class=PrivateTaskRoute)


def _drive_user(
    moyin_user_session: str | None = Cookie(default=None),
    expected_generation: str | None = Header(default=None, alias="X-Moyin-User-Generation", max_length=80),
    generation: str | None = Query(default=None, max_length=80),
) -> dict:
    if not settings.unified_identity_read or not (settings.unified_drive or _enabled()):
        raise identity_error(503, "DRIVE_UNAVAILABLE", "统一云盘暂未开放")
    actor = get_current_user_session(moyin_user_session)
    if any(value is not None and value != actor["userGeneration"] for value in (expected_generation, generation)):
        raise TaskError(409, "ACCOUNT_SELECTION_CHANGED", "当前账号已切换，请重新打开工作台")
    return {**actor, "sessionHash": sha256(moyin_user_session.encode()).hexdigest()}


def _require_writes():
    if not settings.unified_drive:
        raise identity_error(503, "DRIVE_UNAVAILABLE", "统一云盘写入暂未开放")


def _task_drive_user(user: Annotated[dict, Depends(_drive_user)]) -> dict:
    if not _enabled():
        raise identity_error(503, "PRIVATE_TASKS_UNAVAILABLE", "统一任务暂未开放")
    return user


DriveUser = Annotated[dict, Depends(_drive_user)]
TaskDriveUser = Annotated[dict, Depends(_task_drive_user)]
FileId = Annotated[str, Path(min_length=1, max_length=128)]
UploadedFile = Annotated[UploadFile, File()]
FormRevision = Annotated[int | None, Form(ge=0)]


class FileRevision(TaskInput):
    expectedRevision: Revision | None = None


class Rename(FileRevision):
    name: str = Field(min_length=1, max_length=255)


class SourceFile(TaskInput):
    fileId: str = Field(min_length=1, max_length=128)
    expectedFileRevision: Revision | None = None
    expectedDraftRevision: Revision | None = None


class AssetSource(SourceFile):
    nodeKey: Literal["response"] = "response"
    assetKind: Literal["attachment"] = "attachment"


class NodeSource(SourceFile):
    expectedAssignmentRevision: Revision | None = None


class ImportFile(TaskInput):
    taskFileId: UUID
    expectedSourceRevision: Revision | None = None


class DraftFileRemoval(TaskInput):
    expectedDraftRevision: Revision | None = None
    expectedAssignmentRevision: Revision | None = None


@router.get("/me/drive")
def list_drive(
    user: DriveUser, query: str = Query(default="", max_length=255),
    cursor: str | None = Query(default=None, max_length=128), limit: int = Query(default=30, ge=1, le=100),
):
    return personal_drive.list_drive(user, query.strip(), cursor, limit)


@router.post("/me/drive/files", status_code=201)
def upload_drive_file(user: DriveUser, key: Operation, file: UploadedFile):
    _require_writes()
    info = personal_drive.inspect_upload(file.file, file.filename, file.content_type, settings.drive_max_file_bytes)
    result = drive_operations.begin(user, key, "upload", {"upload": info}, stream=file.file)
    return JSONResponse(result, status_code=201 if result["status"] == "ready" else 202)


@router.patch("/me/drive/files/{file_id}")
def rename_drive_file(user: DriveUser, file_id: FileId, payload: Rename):
    _require_writes()
    return personal_drive.rename_file(user, file_id, payload.name, payload.expectedRevision)


@router.delete("/me/drive/files/{file_id}", status_code=202)
def delete_drive_file(user: DriveUser, key: Operation, file_id: FileId, payload: FileRevision):
    _require_writes()
    return drive_operations.begin(user, key, "delete_drive", {
        "fileId": file_id, "expectedFileRevision": payload.expectedRevision,
    })


@router.post("/me/drive/import-task-file", status_code=202)
def import_task_file(user: TaskDriveUser, key: Operation, payload: ImportFile):
    _require_writes()
    return drive_operations.begin(user, key, "import", {
        "fileId": str(payload.taskFileId), "expectedFileRevision": payload.expectedSourceRevision,
    })


@router.post("/tasks/{task_id}/assets/from-drive", status_code=202)
def add_asset(user: TaskDriveUser, key: Operation, task_id: UUID, payload: AssetSource):
    _require_writes()
    return drive_operations.begin(user, key, "asset", {**payload.model_dump(), "targetId": str(task_id)})


@router.post("/task-nodes/{node_id}/copy-from-drive", status_code=202)
def add_submission_file(user: TaskDriveUser, key: Operation, node_id: UUID, payload: NodeSource):
    _require_writes()
    return drive_operations.begin(user, key, "submission", {**payload.model_dump(), "targetId": str(node_id)})


@router.post("/task-nodes/{node_id}/files", status_code=202)
def upload_submission_file(
    user: TaskDriveUser, key: Operation, node_id: UUID, file: UploadedFile,
    expectedDraftRevision: FormRevision = None,
    expectedAssignmentRevision: FormRevision = None,
):
    _require_writes()
    info = personal_drive.inspect_upload(file.file, file.filename, file.content_type, task_files.MAX_TASK_BYTES)
    return drive_operations.begin(user, key, "submission", {
        "targetId": str(node_id), "upload": info,
        "expectedDraftRevision": expectedDraftRevision, "expectedAssignmentRevision": expectedAssignmentRevision,
    }, stream=file.file)


@router.delete("/tasks/{task_id}/assets/{file_id}", status_code=202)
def remove_asset(user: TaskDriveUser, key: Operation, task_id: UUID, file_id: UUID, payload: DraftFileRemoval):
    _require_writes()
    return drive_operations.begin(user, key, "delete_task", {
        **payload.model_dump(), "targetId": str(task_id), "targetKind": "asset", "fileId": str(file_id),
    })


@router.delete("/task-nodes/{node_id}/files/{file_id}", status_code=202)
def remove_submission_file(user: TaskDriveUser, key: Operation, node_id: UUID, file_id: UUID, payload: DraftFileRemoval):
    _require_writes()
    return drive_operations.begin(user, key, "delete_task", {
        **payload.model_dump(), "targetId": str(node_id), "targetKind": "submission", "fileId": str(file_id),
    })


@router.get("/file-operations/{op_id}")
def get_operation(user: DriveUser, op_id: UUID):
    return drive_operations.operation_view(user, str(op_id))


def _download(user, read, *, is_task_file=False):
    for attempt in range(2):
        with personal_drive.transaction(user) as db:
            file, fence = read(db)
        try:
            stream = get_object_storage().open_download(file["storage_key"])
        except ObjectStorageError as exc:
            raise identity_error(503, "STORAGE_UNAVAILABLE", "文件存储暂不可用") from exc
        try:
            drive_operations.authorize_session(user["sessionHash"], (user["userId"], user["userGeneration"]))
            with personal_drive.transaction(user) as db:
                current, current_fence = read(db)
            same_source = (current["storage_key"], current_fence) == (file["storage_key"], fence)
            if same_source and (not is_task_file or task_files.organization_fence_is_current(current_fence)):
                break
            if attempt or not is_task_file or task_files.organization_fence(fence) is None:
                raise TaskError(409, "AUTHORIZATION_CHANGED", "文件或权限已更新，请刷新")
            stream.close()
        except StateConflict as exc:
            stream.close()
            raise identity_error(409, "AUTHORIZATION_CHANGED", "当前账号授权已变化") from exc
        except StateUnavailable as exc:
            stream.close()
            raise identity_error(503, "IDENTITY_UNAVAILABLE", "统一身份暂不可用") from exc
        except BaseException:
            stream.close()
            raise

    def chunks():
        with stream:
            while chunk := stream.read(128 * 1024):
                yield chunk

    return StreamingResponse(chunks(), media_type="application/octet-stream", background=BackgroundTask(stream.close), headers={
        "Content-Disposition": "attachment; filename*=UTF-8''" + quote(file["original_name"], safe=""),
        "Content-Length": str(file["size_bytes"]),
        "X-Content-Type-Options": "nosniff",
    })


@router.get("/me/drive/files/{file_id}/content")
def drive_file_content(user: DriveUser, file_id: FileId):
    def read(db):
        row = personal_drive.get_owned_file(db, user, file_id)
        return row, row["revision"]

    return _download(user, read)


@router.get("/task-files/{file_id}/content")
def task_file_content(user: TaskDriveUser, file_id: UUID):
    return _download(user, lambda db: task_files.read_file(db, user, str(file_id), lookup_organization=True),
                     is_task_file=True)
