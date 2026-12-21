"""Compatibility endpoints for the teacher material library."""

from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, Cookie, Depends, File, Header, HTTPException, UploadFile

from app.api.routes.private_tasks import PrivateTaskRoute
from app.core.config import settings
from app.repositories import personal_drive
from app.services import drive_operations
from app.services.object_storage import ObjectStorageError, get_object_storage
from app.services.security import get_current_teacher

router = APIRouter(route_class=PrivateTaskRoute)


def _actor(
    teacher: Annotated[dict, Depends(get_current_teacher)],
    teacher_session: str | None = Cookie(default=None),
):
    return personal_drive.legacy_actor(teacher_session, int(teacher["id"]))


DriveActor = Annotated[dict, Depends(_actor)]


@router.post("/personal-files", status_code=201)
def upload_personal_file(
    file: Annotated[UploadFile, File()], actor: DriveActor,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key", max_length=128),
) -> dict:
    info = personal_drive.inspect_upload(file.file, file.filename, file.content_type, settings.drive_max_file_bytes)
    result = drive_operations.begin(actor, idempotency_key or str(uuid4()), "upload", {"upload": info}, stream=file.file)
    if result["status"] != "ready":
        raise HTTPException(503, detail="文件仍在处理，请稍后刷新云盘")
    return result["file"]


@router.get("/personal-files/{file_id}/download")
def download_personal_file(file_id: str, actor: DriveActor) -> dict:
    with personal_drive.transaction(actor) as db:
        row = personal_drive.get_owned_file(db, actor, file_id)
    try:
        url = get_object_storage().signed_download_url(row["storage_key"], row["original_name"])
    except ObjectStorageError as exc:
        raise HTTPException(503, detail="文件下载链接生成失败") from exc
    return {**personal_drive.serialize_file(row), "url": url}


@router.delete("/personal-files/{file_id}")
def delete_personal_file(file_id: str, actor: DriveActor) -> dict:
    result = drive_operations.begin(actor, str(uuid4()), "delete_drive", {"fileId": file_id})
    if result["status"] != "ready":
        raise HTTPException(503, detail="文件正在删除，请稍后刷新云盘")
    return {"deleted": True}
