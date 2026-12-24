from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse

from app.repositories.export_jobs import (
    create_export_job, list_export_jobs, mark_export_seen, owned_export_job,
    queue_safe_export_rebuild, record_export_access, version_has_private_submissions,
)
from app.services.export_job_worker import SAFE_PRIVATE_EXPORT_MARKER, export_job_directory
from app.services.security import flow_owner_id, get_current_flow_actor
from app.services.user_identity import legacy_mapping_state

router = APIRouter()


def require_export_capability(actor: dict[str, object], *, allow_empty_receiver_read: bool = False) -> None:
    # Export repositories still need the historical publisher key to authorize
    # legacy flow versions. Unified teachers carry that mapped key in the
    # server-issued context; receivers must never enter this management API.
    if actor.get("userId") and actor.get("accountType") != "teacher" and not allow_empty_receiver_read:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "UNSUPPORTED_CAPABILITY",
                "message": "当前统一接收会话未接入流程导出处理器",
                "diagnostics": [{
                    "nodeType": "workflow_export",
                    "capability": "workflow_export",
                    "mappingState": legacy_mapping_state(actor),
                    "reason": "publisher_required",
                }],
            },
        )


def export_owner_key(actor: dict[str, object]) -> int | str:
    # flow_owner_id is the mapped teacher account for both legacy and unified
    # teacher sessions. This keeps legacy flow ownership checks intact while
    # the session itself remains server-authoritative.
    return flow_owner_id(actor)


@router.post("/versions/{version_id}/export-jobs")
def create_job(version_id: str, teacher=Depends(get_current_flow_actor)):
    require_export_capability(teacher)
    try:
        return create_export_job(version_id, export_owner_key(teacher), reviewer=teacher)
    except KeyError as exc:
        raise HTTPException(404, "流程版本不存在或无权访问") from exc


@router.get("/export-jobs")
def list_jobs(teacher=Depends(get_current_flow_actor)):
    require_export_capability(teacher, allow_empty_receiver_read=True)
    if teacher.get("userId") and teacher.get("accountType") != "teacher":
        return []
    return list_export_jobs(export_owner_key(teacher), reviewer=teacher)


@router.post("/export-jobs/{job_id}/seen")
def mark_seen(job_id: str, teacher=Depends(get_current_flow_actor)):
    require_export_capability(teacher)
    try:
        mark_export_seen(job_id, export_owner_key(teacher), reviewer=teacher)
        return {"ok": True}
    except KeyError as exc:
        raise HTTPException(404, "导出任务不存在") from exc


@router.get("/export-jobs/{job_id}/download")
def download_job(job_id: str, teacher=Depends(get_current_flow_actor)):
    require_export_capability(teacher)
    teacher_id = export_owner_key(teacher)
    try:
        job = owned_export_job(job_id, teacher_id, reviewer=teacher)
        if (job["status"] == "completed"
                and version_has_private_submissions(job["version_id"], teacher_id, reviewer=teacher)
                and not (export_job_directory(job["id"]) / SAFE_PRIVATE_EXPORT_MARKER).is_file()):
            queue_safe_export_rebuild(job_id, teacher_id, str(job["finished_at"]), reviewer=teacher)
            job = owned_export_job(job_id, teacher_id, reviewer=teacher)
            if (job["status"] == "completed"
                    and not (export_job_directory(job["id"]) / SAFE_PRIVATE_EXPORT_MARKER).is_file()):
                raise HTTPException(409, "资料包正在重新生成，请稍后下载")
    except KeyError as exc:
        raise HTTPException(404, "导出任务不存在") from exc
    if job["status"] == "expired" or (job["expires_at"] and datetime.fromisoformat(job["expires_at"]) <= datetime.now(UTC)):
        raise HTTPException(410, "资料包已过期，请重新打包")
    if job["status"] != "completed":
        raise HTTPException(409, "资料包尚未生成")
    path = export_job_directory(job["id"]) / "version-package.zip"
    if not path.is_file():
        raise HTTPException(410, "资料包已不可用，请重新打包")
    record_export_access(job, teacher)
    return FileResponse(path, filename=job["filename"], media_type="application/zip")
