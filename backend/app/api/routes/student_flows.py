import hashlib
import asyncio
import sqlite3
from io import BytesIO
from pathlib import PurePosixPath
from typing import Annotated, Any

from fastapi import APIRouter, Cookie, Depends, File, Header, HTTPException, Query, Request, Response, UploadFile
from pydantic import BaseModel, Field

from app.core.config import settings
from app.core.extension_state import StateConflict, StateUnavailable
from app.services.image_compression import compress_image_to_jpeg
from app.services import memory_consistency_runner
from app.domain.form_fields import FormAnswerValidationError
from app.domain.task_access import TaskError
from app.domain.answer_sheet import AnswerSheetSubmissionError
from app.domain.workflow_runtime import (
    validate_confirmation_scan_filenames,
    validate_file_metadata,
    validate_template_filename,
)
from app.domain.file_identity import normalize_file_identity_rule, validate_user_filename
from app.repositories.flow_files import (
    FileContextError,
    add_pending_scan,
    delete_pending_scan,
    get_upload_context,
    get_upload_context_for_user,
    get_uploaded_file_for_user,
    resolve_student_account_for_unified_user,
    resolve_student_account_for_user,
    get_uploaded_file_for_download,
    list_pending_scans,
    reorder_pending_scans,
    replace_uploaded_file,
)
from app.repositories.audit_jobs import AuditJobConflictError, retry_audit_job, retry_audit_job_for_user
from app.repositories import bound_flow_runtime, excel_memory_jobs, receiver_files
from app.repositories.flow_instances import (
    RuntimeConflictError,
    RuntimeDeadlineError,
    enter_flow,
    get_instance,
    list_student_flows,
    list_student_instances,
    save_node_draft,
    submit_node,
)
from app.repositories.flow_roster import RosterAccessError
from app.repositories.student_progress import list_student_progress
from app.repositories.flow_content_assets import (
    get_receiver_content_asset,
    get_student_content_asset,
    get_student_content_asset_for_user,
)
from app.repositories.flow_announcement_files import (
    get_receiver_announcement_file,
    get_student_announcement_file,
    get_student_announcement_file_for_user,
)
from app.repositories.flow_templates import (
    TemplateDownloadError,
    get_student_template,
    get_student_template_for_user,
    get_student_reference,
    record_template_download,
    record_template_download_for_user,
)
from app.services.object_storage import (
    ObjectStorageError,
    ObjectStorageNotConfigured,
    get_object_storage,
    object_key,
    timestamped_object_name,
)
from app.services.security import get_authenticated_student, get_current_runtime_student, get_current_student
from app.services.user_identity import get_current_user_session, legacy_mapping_state
from app.services.scan_materials import inspect_scan_material

from app.services.student_presence import record_heartbeat
from app.repositories.personal_filling import (
    FillingAccessDenied,
    FillingFieldSelectionError,
    FillingHistoryUnavailable,
    FillingRulesNotFound,
    FillingTargetUnavailable,
)
from app.services.personal_filling import student_filling_preview

router = APIRouter()


def get_workflow_receiver(
    moyin_user_session: str | None = Cookie(default=None),
    oa_session: str | None = Cookie(default=None),
    teacher_session: str | None = Cookie(default=None),
    preview_token: str | None = Header(default=None, alias="X-Flow-Preview-Token"),
):
    if moyin_user_session and not preview_token and settings.unified_identity_read:
        user = get_current_user_session(moyin_user_session)
        if oa_session and hashlib.sha256(oa_session.encode()).hexdigest() != user["credentialSessionRef"]:
            raise HTTPException(401, "请重新登录")
        return user
    return get_current_runtime_student(preview_token, oa_session, teacher_session)


def get_private_workflow_receiver(
    request: Request,
    moyin_user_session: str | None = Cookie(default=None),
    oa_session: str | None = Cookie(default=None),
    teacher_session: str | None = Cookie(default=None),
):
    if "x-flow-preview-token" in request.headers:
        raise HTTPException(403, "预览不提供个人历史参考", headers={"Cache-Control": "no-store"})
    return get_workflow_receiver(moyin_user_session, oa_session, teacher_session, None)


def legacy_student_account_id(actor: dict[str, object]) -> int:
    """Resolve the historical student FK for unified student sessions."""
    if actor.get("accountType") == "student" and actor.get("accountId") is not None:
        return int(actor["accountId"])
    # A unified teacher or another identity can also carry an ``accountId``.
    # That ID belongs to a different legacy table and must never be passed to
    # student file or memory repositories as a guessed foreign key.
    if actor.get("userId"):
        raise HTTPException(
            status_code=422,
            detail={
                "code": "UNSUPPORTED_CAPABILITY",
                "message": "当前统一会话尚未接入依赖历史学生账号的流程处理器",
                "diagnostics": [{
                    "nodeType": "legacy_student_account_route",
                    "processor": "unified_legacy_account_adapter",
                    "reason": "missing_processor",
                    "mappingState": legacy_mapping_state(actor),
                }],
            },
        )
    if actor.get("id") is not None:
        return int(actor["id"])
    # These compatibility handlers still require the historical student FK.
    # Surface that boundary as an actionable capability gap for a unified
    # teacher or another identity without silently selecting an account.
    raise HTTPException(status_code=403, detail="当前接收账号不支持该附件操作")


def is_unified_receiver(actor: dict[str, object]) -> bool:
    """Use the same runtime for every server-issued unified identity."""
    return bool(actor.get("userId") and actor.get("userGeneration"))


def unified_content_asset(
    instance_id: str, asset_id: str, actor: dict[str, object],
) -> dict[str, object]:
    """Resolve content through the student anchor, then the teacher receiver anchor."""
    user_id = str(actor["userId"])
    user_generation = str(actor["userGeneration"])
    try:
        return get_student_content_asset_for_user(instance_id, asset_id, user_id, user_generation)
    except KeyError:
        return get_receiver_content_asset(instance_id, asset_id, user_id, user_generation)


def unified_announcement_file(
    instance_id: str, node_key: str, asset_id: str, actor: dict[str, object],
) -> dict[str, object]:
    """Resolve an announcement attachment through the student, then teacher anchor."""
    user_id = str(actor["userId"])
    user_generation = str(actor["userGeneration"])
    try:
        return get_student_announcement_file_for_user(
            instance_id, node_key, asset_id, user_id, user_generation,
        )
    except KeyError:
        return get_receiver_announcement_file(
            instance_id, node_key, asset_id, user_id, user_generation,
        )


def upload_context_for_actor(node_instance_id: str, actor: dict[str, object]):
    if is_unified_receiver(actor):
        return get_upload_context_for_user(
            node_instance_id, str(actor["userId"]), str(actor["userGeneration"]),
        )
    return get_upload_context(node_instance_id, legacy_student_account_id(actor))


def student_account_for_actor(node_instance_id: str, actor: dict[str, object]) -> int:
    if is_unified_receiver(actor):
        try:
            return resolve_student_account_for_user(
                node_instance_id, str(actor["userId"]), str(actor["userGeneration"]),
            )
        except FileContextError:
            raise_legacy_capability_gap(
                actor, "legacy_flow_assignment", "file_reference", mapping_state="unmapped",
            )
    return legacy_student_account_id(actor)


def file_user_scope(actor: dict[str, object]) -> dict[str, str]:
    """Pass unified identity facts to file mutations for an in-transaction recheck."""
    if is_unified_receiver(actor):
        return {
            "user_id": str(actor["userId"]),
            "user_generation": str(actor["userGeneration"]),
        }
    return {}


def raise_legacy_capability_gap(
    actor: dict[str, object], node_type: str, capability: str,
    mapping_state: str | None = None,
) -> None:
    raise HTTPException(
        status_code=422,
        detail={
            "code": "UNSUPPORTED_CAPABILITY",
            "message": "该统一入口尚未接入历史账号处理器",
            "diagnostics": [{
                "nodeType": node_type,
                "capability": capability,
                "mappingState": mapping_state or legacy_mapping_state(actor),
                "reason": "missing_processor",
            }],
        },
    )


def workspace_flows(
    response: Response,
    moyin_user_session: str | None = Cookie(default=None),
    oa_session: str | None = Cookie(default=None),
):
    response.headers["Cache-Control"] = "no-store"
    if moyin_user_session and settings.unified_identity_read:
        user = get_current_user_session(moyin_user_session)
        if oa_session and hashlib.sha256(oa_session.encode()).hexdigest() != user["credentialSessionRef"]:
            raise HTTPException(401, "请重新登录")
        return bound_flow_runtime.assignments(user)
    student = get_current_student(oa_session)
    return list_student_flows(legacy_student_account_id(student))


def verify_runtime_credentials(request: Request) -> None:
    """Keep legacy attachment and memory handlers on the selected user's credential."""
    token = request.cookies.get("moyin_user_session")
    student_cookie = request.cookies.get("oa_session")
    if not (settings.unified_identity_read and token and student_cookie):
        return
    selected = get_current_user_session(token)
    if selected["accountType"] != "student" or (
        hashlib.sha256(student_cookie.encode()).hexdigest() != selected["credentialSessionRef"]
    ):
        raise HTTPException(401, "当前账号已切换，请重新登录")


@router.get("/node-instances/{node_id}/memory-audit-workbook/{file_id}")
def download_memory_audit_workbook(node_id: str, file_id: str, student=Depends(get_current_student)):
    from contextlib import closing
    from urllib.parse import quote

    from app.core.database import get_connection
    from app.domain.memory_consistency import SCRIPT_ID
    from app.repositories.memory_consistency import _context, _is_current, audit_view
    from app.services.memory_fill_artifacts import _verified_template
    from app.services.memory_workbook_labels import annotate_workbook, audit_annotations

    if is_unified_receiver(student):
        raise_legacy_capability_gap(student, "memory_audit", "memory_audit_workbook")
    account_id = legacy_student_account_id(student)
    with closing(get_connection()) as connection:
        connection.execute("BEGIN")
        row = connection.execute(
            """SELECT u.*, j.id AS job_id FROM student_uploaded_files u
               JOIN audit_jobs j ON j.submission_id=u.submission_id AND j.script_id=?
               WHERE u.id=? AND u.node_instance_id=? AND u.student_account_id=?""",
            (SCRIPT_ID, file_id, node_id, account_id),
        ).fetchone()
        if row is None or not row["original_name"].lower().endswith(".xlsx"):
            raise HTTPException(404, "找不到本次审核的 Excel")
        context = _context(connection, row["job_id"])
        if not _is_current(connection, context):
            raise HTTPException(404, "找不到本次审核的 Excel")
        view = audit_view(connection, row["submission_id"], context["node_status"]) or {}
        results = [item for item in view.get("fieldResults", []) if item["locator"].get("fileId") == file_id]
    if not results:
        raise HTTPException(404, "本次审核暂无可下载的表头标注")
    try:
        original = _verified_template(get_object_storage(), row["storage_key"],
                                      {"sizeBytes": row["size_bytes"], "sha256": row["sha256"]})
        if any("headerCell" not in item["locator"] and item["label"] for item in results):
            from openpyxl.utils.cell import get_column_letter

            from app.services.excel_memory_layout import _layout, locate_registered_header

            layout = _layout(original)
            for item in results:
                locator = item["locator"]
                if "headerCell" not in locator and item["label"]:
                    field = locate_registered_header(layout, {
                        "sheetName": locator["sheet"], "cellAddress": locator["cell"], "fieldLabel": item["label"],
                    })
                    if "anchor" in field:
                        line, column = field["anchor"]
                        locator["headerCell"] = f"{get_column_letter(column)}{line}"
        labels = audit_annotations(results)
        if not labels:
            raise HTTPException(404, "本次审核暂无可定位的表头标注")
        data = annotate_workbook(original, labels)
    except (ObjectStorageError, ValueError, OSError) as error:
        raise HTTPException(422, "暂时无法生成 Excel 审核标注副本") from error
    filename = PurePosixPath(row["original_name"]).stem + "-审核标注.xlsx"
    return Response(
        data, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Cache-Control": "no-store",
                 "Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename, safe='')}"},
    )


@router.get("/node-instances/{node_instance_id}/filling-preview")
def get_student_filling_preview(
    node_instance_id: str,
    request: Request,
    response: Response,
    field_ids: Annotated[list[str] | None, Query(alias="fieldIds", max_length=20)] = None,
    student: dict[str, object] = Depends(get_private_workflow_receiver),
) -> dict[str, object]:
    response.headers["Cache-Control"] = "no-store"
    if "x-flow-preview-token" in request.headers:
        raise HTTPException(403, "教师预览不提供个人历史参考", headers={"Cache-Control": "no-store"})
    canonical = is_unified_receiver(student)
    account_id = int(student.get("accountId", student.get("id"))) if canonical else legacy_student_account_id(student)
    identity = {"user_id": student["userId"], "user_generation": student["userGeneration"]} if canonical else {}
    try:
        return student_filling_preview(node_instance_id, account_id, field_ids, **identity)
    except FillingAccessDenied as exc:
        raise HTTPException(403, "学生身份已失效，请重新登录", headers={"Cache-Control": "no-store"}) from exc
    except FillingRulesNotFound as exc:
        raise HTTPException(404, "当前节点不存在或无权访问", headers={"Cache-Control": "no-store"}) from exc
    except FillingFieldSelectionError as exc:
        raise HTTPException(422, str(exc), headers={"Cache-Control": "no-store"}) from exc
    except (FillingTargetUnavailable, StateConflict) as exc:
        raise HTTPException(409, "当前填写状态或参考已变化，请刷新后重试",
                            headers={"Cache-Control": "no-store"}) from exc
    except (FillingHistoryUnavailable, StateUnavailable, TimeoutError, sqlite3.DatabaseError) as exc:
        raise HTTPException(503, "个人参考暂不可用，仍可继续填写",
                            headers={"Cache-Control": "no-store"}) from exc


@router.post("/presence/heartbeat")
def presence_heartbeat(student: dict = Depends(get_workflow_receiver)) -> dict[str, str]:
    if is_unified_receiver(student):
        try:
            account_id = resolve_student_account_for_unified_user(
                str(student["userId"]), str(student["userGeneration"]),
            )
        except FileContextError:
            return {"status": "ok"}
    else:
        account_id = legacy_student_account_id(student)
    record_heartbeat(account_id)
    return {"status": "ok"}



class DraftRequest(BaseModel):
    payload: dict[str, Any]
    expectedDraftRevision: int | None = Field(default=None, ge=0, strict=True)


class SubmitRequest(BaseModel):
    payload: dict[str, Any]
    idempotencyKey: str = Field(min_length=1, max_length=100)
    expectedDraftRevision: int | None = Field(default=None, ge=0, strict=True)


class ScanOrderRequest(BaseModel):
    fileIds: list[str] = Field(min_length=1, max_length=10)


class ExcelDownloadReceipt(BaseModel):
    token: str = Field(min_length=1, max_length=150)


class ExcelCopyConfirmation(BaseModel):
    fileId: str = Field(min_length=1, max_length=64)


def runtime_error(exc: Exception) -> HTTPException:
    if isinstance(exc, AnswerSheetSubmissionError):
        return HTTPException(
            status_code=422,
            detail={
                "message": "答题内容未通过校验",
                "fieldErrors": exc.field_errors,
            },
        )
    if isinstance(exc, FormAnswerValidationError):
        return HTTPException(
            status_code=422,
            detail={
                "message": "表单内容未通过校验",
                "fieldErrors": exc.field_errors,
            },
        )
    if isinstance(exc, RosterAccessError):
        return HTTPException(status_code=403, detail=str(exc))
    if isinstance(exc, KeyError):
        return HTTPException(status_code=404, detail="流程实例或节点不存在")
    if isinstance(exc, RuntimeDeadlineError):
        return HTTPException(status_code=422, detail=str(exc))
    return HTTPException(status_code=409, detail=str(exc))


def workflow_task_error(exc: TaskError) -> HTTPException:
    detail: dict[str, object] = {"code": exc.code, "message": str(exc)}
    if exc.diagnostics:
        detail["diagnostics"] = exc.diagnostics
    return HTTPException(status_code=exc.status, detail=detail)


@router.get("/node-instances/{node_instance_id}/reference/download")
def download_node_reference(node_instance_id: str, asset_id: str | None = None, student=Depends(get_workflow_receiver)):
    try:
        if is_unified_receiver(student):
            try:
                record = receiver_files.get_receiver_reference(
                    node_instance_id, str(student["userId"]), str(student["userGeneration"]), asset_id,
                )
            except receiver_files.ReceiverFileError:
                record = get_student_reference(
                    node_instance_id, student_account_for_actor(node_instance_id, student), asset_id,
                )
        else:
            record = get_student_reference(node_instance_id, student_account_for_actor(node_instance_id, student), asset_id)
        url = get_object_storage().signed_download_url(str(record['storage_key']), str(record['original_name']))
        return {'url': url, 'originalName': record['original_name']}
    except KeyError as exc:
        raise HTTPException(404, '当前节点未配置填写参考') from exc
    except RosterAccessError as exc:
        raise runtime_error(exc) from exc
    except (ObjectStorageError, ObjectStorageNotConfigured) as exc:
        raise HTTPException(503, '参考文件下载暂时不可用') from exc


@router.post("/node-instances/{node_instance_id}/template/download")
def download_node_template(
    node_instance_id: str,
    student: dict[str, object] = Depends(get_workflow_receiver),
) -> dict[str, object]:
    try:
        unified = is_unified_receiver(student)
        receiver_mode = unified and not receiver_files.has_student_account(
            node_instance_id, str(student['userId']), str(student['userGeneration']),
        )
        student_id = None if unified else student_account_for_actor(node_instance_id, student)
        if receiver_mode:
            record = receiver_files.get_receiver_template(
                node_instance_id, str(student['userId']), str(student['userGeneration']),
            )
        elif unified:
            record = get_student_template_for_user(
                node_instance_id, str(student['userId']), str(student['userGeneration']),
            )
        else:
            record = get_student_template(node_instance_id, student_id)
        if record["automatic_excel"] and not receiver_mode:
            raise HTTPException(409, "请从当前节点下载模板并完成下载回执")
        url = get_object_storage().signed_download_url(
            str(record["storage_key"]), str(record["original_name"])
        )
        if receiver_mode:
            receiver_files.record_receiver_template_download(
                node_instance_id, str(record["asset_id"]), str(student['userId']), str(student['userGeneration']),
            )
        elif unified:
            record_template_download_for_user(node_instance_id, str(record["asset_id"]), str(student['userId']), str(student['userGeneration']))
        else:
            record_template_download(node_instance_id, str(record["asset_id"]), student_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="当前节点未配置模板") from exc
    except (RosterAccessError, TemplateDownloadError, receiver_files.ReceiverFileError) as exc:
        raise runtime_error(exc) from exc
    except HTTPException:
        raise
    except ObjectStorageNotConfigured as exc:
        raise HTTPException(status_code=503, detail="模板存储服务未配置，请联系管理员") from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail="模板下载链接生成失败") from exc
    return {
        "url": url,
        "originalName": record["original_name"],
        "sizeBytes": record["size_bytes"],
    }


@router.get("/flow-instances/{instance_id}/content-assets/{asset_id}")
def get_answer_sheet_asset(
    instance_id: str,
    asset_id: str,
    student: dict[str, object] = Depends(get_workflow_receiver),
) -> dict[str, object]:
    try:
        if is_unified_receiver(student):
            asset = unified_content_asset(instance_id, asset_id, student)
        else:
            asset = get_student_content_asset(
                instance_id, asset_id, student_account_for_actor(instance_id, student)
            )
        url = get_object_storage().signed_inline_url(str(asset["storage_key"]))
    except (KeyError, RosterAccessError) as exc:
        raise HTTPException(status_code=404, detail="图片不存在") from exc
    except ObjectStorageNotConfigured as exc:
        raise HTTPException(status_code=503, detail="图片存储服务未配置，请联系管理员") from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail="图片预览链接生成失败") from exc
    return {
        "assetId": asset["id"],
        "contentType": asset["content_type"],
        "originalName": asset["original_name"],
        "sizeBytes": asset["size_bytes"],
        "url": url,
    }


@router.get("/flow-instances/{instance_id}/nodes/{node_key}/announcement-files/{asset_id}")
def get_announcement_file_metadata(
    instance_id: str,
    node_key: str,
    asset_id: str,
    student: dict[str, object] = Depends(get_workflow_receiver),
) -> dict[str, object]:
    try:
        if is_unified_receiver(student):
            asset = unified_announcement_file(instance_id, node_key, asset_id, student)
        else:
            asset = get_student_announcement_file(
                instance_id, node_key, asset_id, student_account_for_actor(instance_id, student)
            )
    except (KeyError, RosterAccessError) as exc:
        raise HTTPException(status_code=404, detail="附件不存在") from exc
    return {
        "assetId": asset["id"], "originalName": asset["original_name"],
        "contentType": asset["content_type"], "sizeBytes": asset["size_bytes"],
    }


@router.get("/flow-instances/{instance_id}/nodes/{node_key}/announcement-files/{asset_id}/download")
def download_announcement_file(
    instance_id: str,
    node_key: str,
    asset_id: str,
    student: dict[str, object] = Depends(get_workflow_receiver),
) -> dict[str, object]:
    try:
        if is_unified_receiver(student):
            asset = unified_announcement_file(instance_id, node_key, asset_id, student)
        else:
            asset = get_student_announcement_file(
                instance_id, node_key, asset_id, student_account_for_actor(instance_id, student)
            )
        url = get_object_storage().signed_download_url(
            str(asset["storage_key"]), str(asset["original_name"])
        )
    except (KeyError, RosterAccessError) as exc:
        raise HTTPException(status_code=404, detail="附件不存在") from exc
    except ObjectStorageNotConfigured as exc:
        raise HTTPException(status_code=503, detail="附件存储服务未配置，请联系管理员") from exc
    except ObjectStorageError as exc:
        raise HTTPException(status_code=502, detail="附件下载链接生成失败") from exc
    return {"url": url, "originalName": asset["original_name"]}


@router.post("/node-instances/{node_instance_id}/file")
def upload_node_file(
    node_instance_id: str,
    file: UploadFile = File(...),
    student: dict[str, object] = Depends(get_workflow_receiver),
) -> dict[str, object]:
    receiver_mode = is_unified_receiver(student) and not receiver_files.has_student_account(
        node_instance_id, str(student['userId']), str(student['userGeneration']),
    )
    try:
        if receiver_mode:
            context = receiver_files.get_upload_context_for_receiver(
                node_instance_id, str(student['userId']), str(student['userGeneration']),
            )
            student_id = None
        else:
            student_id = student_account_for_actor(node_instance_id, student)
            context = upload_context_for_actor(node_instance_id, student)
    except (KeyError, RosterAccessError, FileContextError, receiver_files.ReceiverFileError) as exc:
        raise runtime_error(exc) from exc

    filename = PurePosixPath(str(file.filename or "").replace("\\", "/")).name
    if not filename:
        raise HTTPException(status_code=422, detail="请选择文件后再上传")
    authoritative_filename = filename
    filename_warnings: list[str] = []
    identity_rule = context.config_node.get("fileIdentityRule")
    if identity_rule is not None:
        try:
            rule = normalize_file_identity_rule(identity_rule)
            required_suffix = (
                PurePosixPath(context.template_original_name).suffix
                if context.template_original_name else PurePosixPath(filename).suffix
            )
            if receiver_mode:
                filename_warnings = validate_user_filename(
                    filename, rule, context.user_number, context.user_name, required_suffix,
                )
            else:
                filename_warnings = validate_user_filename(
                    filename, rule, context.student_no, context.student_name, required_suffix,
                )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    elif context.template_original_name:
        try:
            authoritative_filename = validate_template_filename(
                filename, context.template_original_name
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    digest = hashlib.sha256()
    size_bytes = 0
    file.file.seek(0)
    while chunk := file.file.read(1024 * 1024):
        size_bytes += len(chunk)
        digest.update(chunk)
    file.file.seek(0)
    try:
        validate_file_metadata(context.config_node, authoritative_filename, size_bytes)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    content_type = file.content_type or "application/octet-stream"
    sha256 = digest.hexdigest()
    storage_key = object_key(
        settings.oss_prefix,
        "submissions",
        context.flow_id,
        context.flow_instance_id,
        timestamped_object_name(authoritative_filename, sha256),
    )
    try:
        uploaded = get_object_storage().put_object(storage_key, file.file, content_type)
    except ObjectStorageNotConfigured as exc:
        raise HTTPException(status_code=503, detail="OSS 未配置，请联系管理员") from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail="OSS 上传失败，请稍后重试") from exc

    try:
        if receiver_mode:
            record, old_keys = receiver_files.replace_receiver_file(
                node_instance_id, str(student['userId']), str(student['userGeneration']),
                storage_key, authoritative_filename, content_type, size_bytes, sha256, uploaded.etag,
            )
        else:
            record, old_keys = replace_uploaded_file(
                node_instance_id=node_instance_id,
                student_id=student_id,
                storage_key=storage_key,
                original_name=authoritative_filename,
                content_type=content_type,
                size_bytes=size_bytes,
                sha256=sha256,
                etag=uploaded.etag,
                **file_user_scope(student),
            )
    except (FileContextError, receiver_files.ReceiverFileError) as exc:
        try:
            get_object_storage().delete_object(storage_key)
        except Exception:
            pass
        raise runtime_error(exc) from exc
    except Exception as exc:
        try:
            get_object_storage().delete_object(storage_key)
        except Exception:
            pass
        raise HTTPException(status_code=500, detail="文件元数据保存失败") from exc

    if filename_warnings:
        record["filenameWarnings"] = filename_warnings

    for old_key in old_keys:
        try:
            get_object_storage().delete_object(old_key)
        except Exception:
            pass
    return record


@router.post("/node-instances/{node_instance_id}/scans")
def upload_node_scan(
    node_instance_id: str,
    file: UploadFile = File(...),
    student: dict[str, object] = Depends(get_workflow_receiver),
) -> dict[str, object]:
    receiver_mode = is_unified_receiver(student) and not receiver_files.has_student_account(
        node_instance_id, str(student['userId']), str(student['userGeneration']),
    )
    try:
        if receiver_mode:
            context = receiver_files.get_upload_context_for_receiver(
                node_instance_id, str(student['userId']), str(student['userGeneration']),
            )
            student_id = None
        else:
            student_id = student_account_for_actor(node_instance_id, student)
            context = upload_context_for_actor(node_instance_id, student)
        if context.upload_mode != "scan_set":
            raise FileContextError("当前节点不支持扫描件")
    except (KeyError, RosterAccessError, FileContextError, receiver_files.ReceiverFileError) as exc:
        raise runtime_error(exc) from exc
    filename = PurePosixPath(str(file.filename or "").replace("\\", "/")).name
    if not filename:
        raise HTTPException(status_code=422, detail="请选择扫描件")
    try:
        validate_confirmation_scan_filenames(
            [filename], context.template_original_name
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    digest = hashlib.sha256()
    size_bytes = 0
    file.file.seek(0)
    while chunk := file.file.read(1024 * 1024):
        size_bytes += len(chunk)
        digest.update(chunk)
    file.file.seek(0)
    try:
        inspection = inspect_scan_material(file.file, filename, size_bytes)
        upload_stream = file.file
        content_type = inspection.content_type
        if content_type.startswith("image/"):
            compressed = compress_image_to_jpeg(file.file)
            upload_stream = BytesIO(compressed)
            filename = str(PurePosixPath(filename).with_suffix(".jpg"))
            content_type = "image/jpeg"
            size_bytes = len(compressed)
            digest = hashlib.sha256(compressed)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    sha256 = digest.hexdigest()
    storage_key = object_key(
        settings.oss_prefix, "submissions", context.flow_id, context.flow_instance_id,
        timestamped_object_name(filename, sha256),
    )
    try:
        storage = get_object_storage()
        uploaded = storage.put_object(storage_key, upload_stream, content_type)
        if receiver_mode:
            return receiver_files.add_receiver_scan(
                node_instance_id, str(student['userId']), str(student['userGeneration']),
                storage_key, filename, content_type, size_bytes, sha256, uploaded.etag,
                inspection.page_count,
            )
        return add_pending_scan(
            node_instance_id, student_id, storage_key, filename, content_type,
            size_bytes, sha256, uploaded.etag, inspection.page_count,
            **file_user_scope(student),
        )
    except (FileContextError, receiver_files.ReceiverFileError) as exc:
        try:
            get_object_storage().delete_object(storage_key)
        except Exception:
            pass
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ObjectStorageNotConfigured as exc:
        raise HTTPException(status_code=503, detail="OSS 未配置，请联系管理员") from exc
    except Exception as exc:
        try:
            get_object_storage().delete_object(storage_key)
        except Exception:
            pass
        raise HTTPException(status_code=502, detail="扫描件上传失败，请稍后重试") from exc


@router.get("/node-instances/{node_instance_id}/scans")
def get_node_scans(
    node_instance_id: str,
    student: dict[str, object] = Depends(get_workflow_receiver),
) -> list[dict[str, object]]:
    receiver_mode = is_unified_receiver(student) and not receiver_files.has_student_account(
        node_instance_id, str(student['userId']), str(student['userGeneration']),
    )
    try:
        if receiver_mode:
            receiver_files.get_upload_context_for_receiver(
                node_instance_id, str(student['userId']), str(student['userGeneration']),
            )
            return receiver_files.list_receiver_scans(
                node_instance_id, str(student['userId']), str(student['userGeneration']),
            )
        student_id = student_account_for_actor(node_instance_id, student)
        upload_context_for_actor(node_instance_id, student)
        return list_pending_scans(node_instance_id, student_id, **file_user_scope(student))
    except (KeyError, RosterAccessError, FileContextError, receiver_files.ReceiverFileError) as exc:
        raise runtime_error(exc) from exc


@router.delete("/node-instances/{node_instance_id}/scans/{file_id}")
def remove_node_scan(
    node_instance_id: str,
    file_id: str,
    student: dict[str, object] = Depends(get_workflow_receiver),
) -> dict[str, bool]:
    receiver_mode = is_unified_receiver(student) and not receiver_files.has_student_account(
        node_instance_id, str(student['userId']), str(student['userGeneration']),
    )
    try:
        if receiver_mode:
            receiver_files.get_upload_context_for_receiver(
                node_instance_id, str(student['userId']), str(student['userGeneration']),
            )
            storage_key = receiver_files.delete_receiver_scan(
                node_instance_id, str(student['userId']), str(student['userGeneration']), file_id,
            )
        else:
            student_id = student_account_for_actor(node_instance_id, student)
            upload_context_for_actor(node_instance_id, student)
            storage_key = delete_pending_scan(
                node_instance_id, student_id, file_id, **file_user_scope(student),
            )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="扫描件不存在") from exc
    except (RosterAccessError, FileContextError, receiver_files.ReceiverFileError) as exc:
        raise runtime_error(exc) from exc
    try:
        get_object_storage().delete_object(storage_key)
    except Exception:
        pass
    return {"deleted": True}


@router.put("/node-instances/{node_instance_id}/scans/order")
def put_node_scan_order(
    node_instance_id: str,
    payload: ScanOrderRequest,
    student: dict[str, object] = Depends(get_workflow_receiver),
) -> list[dict[str, object]]:
    receiver_mode = is_unified_receiver(student) and not receiver_files.has_student_account(
        node_instance_id, str(student['userId']), str(student['userGeneration']),
    )
    try:
        if receiver_mode:
            receiver_files.get_upload_context_for_receiver(
                node_instance_id, str(student['userId']), str(student['userGeneration']),
            )
            return receiver_files.reorder_receiver_scans(
                node_instance_id, str(student['userId']), str(student['userGeneration']), payload.fileIds,
            )
        student_id = student_account_for_actor(node_instance_id, student)
        upload_context_for_actor(node_instance_id, student)
        return reorder_pending_scans(
            node_instance_id, student_id, payload.fileIds, **file_user_scope(student),
        )
    except (KeyError, RosterAccessError, FileContextError, receiver_files.ReceiverFileError) as exc:
        raise runtime_error(exc) from exc


@router.get("/files/{file_id}/download")
def download_node_file(
    file_id: str,
    student: dict[str, object] = Depends(get_workflow_receiver),
) -> dict[str, object]:
    try:
        if is_unified_receiver(student):
            try:
                record = get_uploaded_file_for_user(
                    file_id, str(student["userId"]), str(student["userGeneration"]),
                )
            except KeyError:
                record = receiver_files.get_receiver_uploaded_file_for_user(
                    file_id, str(student["userId"]), str(student["userGeneration"]),
                )
        else:
            record = get_uploaded_file_for_download(file_id, legacy_student_account_id(student))
        url = get_object_storage().signed_download_url(
            str(record["storage_key"]), str(record["original_name"])
        )
    except (KeyError, RosterAccessError) as exc:
        raise runtime_error(exc) from exc
    except ObjectStorageNotConfigured as exc:
        raise HTTPException(status_code=503, detail="OSS 未配置，请联系管理员") from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail="OSS 下载链接生成失败") from exc
    return {
        "fileId": record["id"],
        "originalName": record["original_name"],
        "contentType": record["content_type"],
        "sizeBytes": record["size_bytes"],
        "url": url,
    }


@router.get("/flows")
def student_flows(
    student: dict[str, object] = Depends(get_workflow_receiver),
) -> list[dict[str, object]]:
    if is_unified_receiver(student):
        return [
            {
                "flowId": item["flowId"],
                "instanceId": item["instanceId"],
                "publishedAt": item["publishedAt"],
                "name": item["name"],
                "status": item["status"],
                "lastActiveAt": item["lastActiveAt"],
            }
            for item in bound_flow_runtime.assignments(student)
        ]
    return list_student_flows(legacy_student_account_id(student))


@router.get("/progress-summary")
def student_progress_summary(
    student: Annotated[dict[str, object], Depends(get_workflow_receiver)],
) -> dict[str, object]:
    if is_unified_receiver(student):
        try:
            account_id = resolve_student_account_for_unified_user(
                str(student["userId"]), str(student["userGeneration"]),
            )
        except FileContextError:
            return {"accountId": None, "asOf": utc_now_iso(), "snapshots": []}
        return list_student_progress(account_id)
    return list_student_progress(legacy_student_account_id(student))


@router.post("/flows/{flow_id}/enter")
async def enter_student_flow(
    flow_id: str,
    request: Request,
    student: dict[str, object] = Depends(get_workflow_receiver),
) -> dict[str, object]:
    try:
        if "x-flow-preview-token" in request.headers:
            student = get_current_student(request.cookies.get("oa_session"))
        if is_unified_receiver(student):
            return get_instance(bound_flow_runtime.enter(student, flow_id), receiver=student)
        account_id = legacy_student_account_id(student)
        instance = await asyncio.to_thread(enter_flow, flow_id, account_id)
        if "x-flow-preview-token" in request.headers:
            return instance
        return await memory_consistency_runner.prefill_available_forms(instance["id"], account_id, instance)
    except TaskError as exc:
        raise workflow_task_error(exc) from exc
    except RosterAccessError as exc:
        raise runtime_error(exc) from exc
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="流程不存在或尚未发布") from exc


@router.get("/flow-instances")
def flow_instances(
    student: dict[str, object] = Depends(get_workflow_receiver),
) -> list[dict[str, object]]:
    if is_unified_receiver(student):
        return [
            {
                "id": item["instanceId"],
                "flowId": item["flowId"],
                "name": item["name"],
                "status": item["status"],
                "lastActiveAt": item["lastActiveAt"],
            }
            for item in bound_flow_runtime.assignments(student)
            if item.get("instanceId")
        ]
    return list_student_instances(legacy_student_account_id(student))


@router.get("/flow-instances/{instance_id}")
def flow_instance(
    instance_id: str, student: dict[str, object] = Depends(get_workflow_receiver)
) -> dict[str, object]:
    try:
        if is_unified_receiver(student):
            return get_instance(instance_id, receiver=student)
        return get_instance(instance_id, legacy_student_account_id(student))
    except TaskError as exc:
        raise workflow_task_error(exc) from exc
    except (KeyError, RosterAccessError) as exc:
        raise runtime_error(exc) from exc


@router.post("/flow-instances/{instance_id}/memory-fill/prepare")
async def prepare_flow_memory(
    instance_id: str,
    student: dict[str, object] = Depends(get_workflow_receiver),
) -> dict[str, object]:
    try:
        if is_unified_receiver(student):
            return get_instance(instance_id, receiver=student)
        return await memory_consistency_runner.prefill_available_forms(instance_id, legacy_student_account_id(student))
    except TaskError as exc:
        raise workflow_task_error(exc) from exc
    except (KeyError, RosterAccessError) as exc:
        raise runtime_error(exc) from exc


@router.put("/node-instances/{node_instance_id}/draft")
def put_draft(
    node_instance_id: str,
    payload: DraftRequest,
    student: dict[str, object] = Depends(get_workflow_receiver),
) -> dict[str, object]:
    try:
        if is_unified_receiver(student):
            instance_id = bound_flow_runtime.write_node(student, node_instance_id, payload.payload, payload.expectedDraftRevision)
            return get_instance(instance_id, receiver=student)
        return save_node_draft(
            node_instance_id, legacy_student_account_id(student), payload.payload,
            expected_draft_revision=payload.expectedDraftRevision,
        )
    except TaskError as exc:
        raise workflow_task_error(exc) from exc
    except (
        AnswerSheetSubmissionError,
        FormAnswerValidationError,
        KeyError,
        RosterAccessError,
        RuntimeConflictError,
    ) as exc:
        raise runtime_error(exc) from exc


@router.post("/node-instances/{node_instance_id}/submit")
async def post_submit(
    node_instance_id: str,
    payload: SubmitRequest,
    request: Request,
    student: dict[str, object] = Depends(get_workflow_receiver),
) -> dict[str, object]:
    try:
        if is_unified_receiver(student):
            instance_id = bound_flow_runtime.write_node(
                student, node_instance_id, payload.payload, payload.expectedDraftRevision, operation=payload.idempotencyKey,
            )
            return get_instance(instance_id, receiver=student)
        account_id = legacy_student_account_id(student)
        instance = await asyncio.to_thread(
            submit_node, node_instance_id, account_id, payload.payload, payload.idempotencyKey,
            expected_draft_revision=payload.expectedDraftRevision,
        )
        if "x-flow-preview-token" in request.headers:
            return instance
        return await memory_consistency_runner.prefill_available_forms(instance["id"], account_id, instance)
    except TaskError as exc:
        raise workflow_task_error(exc) from exc
    except (
        AnswerSheetSubmissionError,
        KeyError,
        RosterAccessError,
        FormAnswerValidationError,
        RuntimeConflictError,
        RuntimeDeadlineError,
    ) as exc:
        raise runtime_error(exc) from exc


@router.post("/node-instances/{node_instance_id}/audit/retry")
def post_audit_retry(
    node_instance_id: str,
    student: dict[str, object] = Depends(get_workflow_receiver),
) -> dict[str, object]:
    try:
        if is_unified_receiver(student):
            instance_id = retry_audit_job_for_user(node_instance_id, str(student["userId"]), str(student["userGeneration"]))
            return get_instance(instance_id, receiver=student)
        student_id = legacy_student_account_id(student)
        instance_id = retry_audit_job(node_instance_id, student_id)
        return get_instance(instance_id, student_id)
    except (KeyError, RosterAccessError, AuditJobConflictError) as exc:
        raise runtime_error(exc) from exc


@router.post("/node-instances/{node_instance_id}/withdraw")
def withdraw_submission(node_instance_id: str, idempotency_key: str = Header(..., alias="Idempotency-Key", min_length=1, max_length=100), student: dict[str, object] = Depends(get_workflow_receiver)) -> dict[str, object]:
    if not is_unified_receiver(student):
        raise_legacy_capability_gap(student, "file", "submission_withdraw")
    try:
        instance_id = bound_flow_runtime.withdraw_node(student, node_instance_id, idempotency_key)
        return get_instance(instance_id, receiver=student)
    except TaskError as exc:
        raise workflow_task_error(exc) from exc
    except KeyError as exc:
        raise runtime_error(exc) from exc


def _excel_error(exc):
    if isinstance(exc, (StateUnavailable, ObjectStorageError)):
        return HTTPException(503, "Excel 文件暂不可用，请稍后重试")
    return runtime_error(exc)


def receiver_excel_target(node_id: str, student: dict[str, object]) -> tuple[str, str] | None:
    """Return the unified user pair when a receiver has no legacy student account."""
    if not is_unified_receiver(student):
        return None
    if receiver_files.has_student_account(node_id, str(student["userId"]), str(student["userGeneration"])):
        return None
    return str(student["userId"]), str(student["userGeneration"])


@router.get("/node-instances/{node_id}/excel-memory")
def excel_memory_state(node_id: str, response: Response, student=Depends(get_workflow_receiver)):
    response.headers["Cache-Control"] = "no-store"
    try:
        receiver = receiver_excel_target(node_id, student)
        if receiver is not None:
            return excel_memory_jobs.read_receiver_state(node_id, *receiver)
        return excel_memory_jobs.read_state(node_id, student_account_for_actor(node_id, student))
    except (KeyError, RosterAccessError, StateUnavailable, ValueError, receiver_files.ReceiverFileError) as exc:
        raise _excel_error(exc) from exc


@router.post("/node-instances/{node_id}/excel-memory/retry")
def retry_excel_memory(
    node_id: str, response: Response, student: Annotated[dict, Depends(get_workflow_receiver)]
):
    response.headers["Cache-Control"] = "no-store"
    try:
        receiver = receiver_excel_target(node_id, student)
        if receiver is not None:
            return excel_memory_jobs.retry_receiver_failed(node_id, *receiver)
        return excel_memory_jobs.retry_failed(node_id, student_account_for_actor(node_id, student))
    except (KeyError, RosterAccessError, StateUnavailable, ValueError, receiver_files.ReceiverFileError) as exc:
        raise _excel_error(exc) from exc


@router.get("/node-instances/{node_id}/excel-memory/{kind}/file")
def download_excel_memory_file(node_id: str, kind: str, student=Depends(get_workflow_receiver)):
    from urllib.parse import quote
    from app.services.memory_fill_artifacts import _verified_template

    try:
        receiver = receiver_excel_target(node_id, student)
        file = (excel_memory_jobs.prepare_receiver_download(node_id, *receiver, kind)
                if receiver is not None
                else excel_memory_jobs.prepare_download(node_id, student_account_for_actor(node_id, student), kind))
        data = _verified_template(get_object_storage(), file["storageKey"], file)
    except (KeyError, RosterAccessError, StateUnavailable, ValueError, ObjectStorageError) as exc:
        raise _excel_error(exc) from exc
    return Response(data, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Cache-Control": "no-store", "X-Excel-Download-Receipt": file["token"],
                             "Content-Disposition": "attachment; filename*=UTF-8''" + quote(file["fileName"])})


@router.post("/node-instances/{node_id}/excel-memory/{kind}/receipt")
def acknowledge_excel_download(node_id: str, kind: str, payload: ExcelDownloadReceipt,
                               student=Depends(get_workflow_receiver)):
    try:
        receiver = receiver_excel_target(node_id, student)
        if receiver is not None:
            return excel_memory_jobs.acknowledge_receiver(node_id, *receiver, kind, token=payload.token)
        return excel_memory_jobs.acknowledge(node_id, student_account_for_actor(node_id, student), kind, token=payload.token)
    except (KeyError, RosterAccessError, StateUnavailable, ValueError) as exc:
        raise _excel_error(exc) from exc


@router.post("/node-instances/{node_id}/excel-memory/confirm")
def confirm_excel_memory_copy(node_id: str, payload: ExcelCopyConfirmation, student=Depends(get_workflow_receiver)):
    try:
        receiver = receiver_excel_target(node_id, student)
        if receiver is not None:
            return excel_memory_jobs.acknowledge_receiver(
                node_id, *receiver, "copy", file_id=payload.fileId,
            )
        return excel_memory_jobs.acknowledge(
            node_id, student_account_for_actor(node_id, student), "copy", file_id=payload.fileId,
        )
    except (KeyError, RosterAccessError, StateUnavailable, ValueError) as exc:
        raise _excel_error(exc) from exc


@router.get('/downloads/{kind}/{resource_id}')
def save_student_file(kind: str, resource_id: str, asset_id: str | None = None, student=Depends(get_workflow_receiver)):
    """Authenticated same-origin transfer for the browser's Save As picker."""
    import tempfile
    from pathlib import Path
    from fastapi.responses import FileResponse
    from starlette.background import BackgroundTask
    from app.repositories.manual_feedback import feedback_download

    if is_unified_receiver(student) and kind not in {"file", "template", "reference", "feedback"}:
        raise_legacy_capability_gap(student, kind, "browser_download")
    student_id = None if is_unified_receiver(student) else legacy_student_account_id(student)
    try:
        if kind == 'file':
            if is_unified_receiver(student):
                try:
                    record = get_uploaded_file_for_user(
                        resource_id, str(student["userId"]), str(student["userGeneration"]),
                    )
                except KeyError:
                    record = receiver_files.get_receiver_uploaded_file_for_user(
                        resource_id, str(student["userId"]), str(student["userGeneration"]),
                    )
            else:
                record = get_uploaded_file_for_download(resource_id, student_id)
        elif kind == 'template':
            if is_unified_receiver(student):
                if receiver_files.has_student_account(
                    resource_id, str(student["userId"]), str(student["userGeneration"]),
                ):
                    record = get_student_template(
                        resource_id, student_account_for_actor(resource_id, student),
                    )
                else:
                    record = receiver_files.get_receiver_template(
                        resource_id, str(student["userId"]), str(student["userGeneration"]),
                    )
            else:
                record = get_student_template(resource_id, student_id)
        elif kind == 'reference':
            if is_unified_receiver(student):
                try:
                    record = receiver_files.get_receiver_reference(
                        resource_id, str(student["userId"]), str(student["userGeneration"]), asset_id,
                    )
                except receiver_files.ReceiverFileError:
                    record = get_student_reference(
                        resource_id, student_account_for_actor(resource_id, student), asset_id,
                    )
            else:
                record = get_student_reference(resource_id, student_id, asset_id)
        elif kind == 'feedback':
            if is_unified_receiver(student):
                record = feedback_download(
                    resource_id,
                    user_id=str(student["userId"]), user_generation=str(student["userGeneration"]),
                )
            else:
                record = feedback_download(resource_id, student_id=student_id)
        else:
            raise HTTPException(404, '文件类型不存在')
    except (KeyError, RosterAccessError, TemplateDownloadError, receiver_files.ReceiverFileError) as exc:
        raise runtime_error(exc) from exc
    with tempfile.NamedTemporaryFile(prefix='moyin-download-', delete=False) as temporary:
        path = Path(temporary.name)
    try:
        get_object_storage().download_to_file(str(record['storage_key']), path)
    except Exception as exc:
        path.unlink(missing_ok=True)
        raise HTTPException(502, '文件下载失败，请稍后重试') from exc
    return FileResponse(path, filename=str(record['original_name']), media_type='application/octet-stream',
                        headers={'Cache-Control': 'no-store'}, background=BackgroundTask(path.unlink, missing_ok=True))



