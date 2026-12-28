"""Scope and stage fixed XLSX copies for the pending student attachment slot."""

import hashlib
import json
import logging
import re
import uuid
from datetime import date
from io import BytesIO
from pathlib import PurePosixPath

from openpyxl import load_workbook

from app.core.config import settings
from app.domain.memory_fill_workbook import MAX_WORKBOOK_BYTES, workbook_fill_fields
from app.domain.workflow_runtime import validate_file_metadata, validate_template_filename
from app.repositories.flow_assets import get_node_template
from app.repositories.flow_templates import template_downloaded
from app.repositories import receiver_files
from app.services.memory_fill_workbook import apply_xlsx_cell_values
from app.services.memory_workbook_labels import annotate_workbook, fill_annotations
from app.services.object_storage import get_object_storage, object_key
from app.services.security import utc_now_iso


_XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
_OPERATION_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,255}")
_REQUEST_HASH = re.compile(r"[0-9a-f]{64}")
_PROBE_VALUES = {"text": "inspection", "number": 0, "boolean": False, "date": "2000-01-01"}
logger = logging.getLogger(__name__)


def workbook_target(connection, node, identity, node_instance_id, account_id, *,
                    user_id: str | None = None, user_generation: str | None = None) -> dict:
    """Resolve the current published template and its permitted targets from SQLite."""
    fields = workbook_fill_fields(node)
    if not fields:
        raise ValueError("当前节点未配置 Excel 记忆填写")
    try:
        asset = get_node_template(connection, identity["flow_id"], node)
    except KeyError as exc:
        raise ValueError("当前节点模板不存在") from exc
    expected = node["templateAsset"]
    row = connection.execute(
        "SELECT sha256 FROM flow_assets WHERE asset_kind = 'template' AND id = ?",
        (expected["assetId"],),
    ).fetchone()
    if (
        asset is None
        or row is None
        or (asset["original_name"], asset["content_type"], asset["size_bytes"], row["sha256"])
        != (
            expected["originalName"],
            expected["contentType"],
            expected["sizeBytes"],
            expected["sha256"],
        )
    ):
        raise ValueError("当前节点模板已变化")
    if user_id is not None or user_generation is not None:
        if not user_id or not user_generation:
            raise ValueError("Canonical user identity must include both id and generation")
        downloaded = receiver_files.receiver_template_downloaded(
            connection, node_instance_id, asset["id"], user_id, user_generation
        )
        pending = connection.execute(
            """SELECT 1 FROM receiver_uploaded_files
               WHERE node_instance_id=? AND receiver_user_id=? AND receiver_user_generation=?
                 AND submission_id IS NULL LIMIT 1""",
            (node_instance_id, user_id, user_generation),
        ).fetchone()
    else:
        downloaded = template_downloaded(connection, node_instance_id, asset["id"], account_id)
        pending = connection.execute(
            """SELECT 1 FROM student_uploaded_files
               WHERE node_instance_id = ? AND student_account_id = ? AND submission_id IS NULL
               LIMIT 1""",
            (node_instance_id, account_id),
        ).fetchone()
    if not downloaded:
        raise ValueError("请先下载当前节点模板")
    if pending:
        raise ValueError("当前节点已有待提交文件")

    validate_file_metadata(node, asset["original_name"], asset["size_bytes"])
    return {
        "fields": fields,
        "template": {
            "fileId": asset["id"],
            "assetId": asset["id"],
            "fileName": asset["original_name"],
            "sizeBytes": asset["size_bytes"],
            "sha256": row["sha256"],
        },
        "templateStorageKey": asset["storage_key"],
        "flowId": identity["flow_id"],
        "flowInstanceId": identity["instance_id"],
        "flowVersionId": identity["version_id"],
        "taskVersionId": identity["version_id"],
        "assignmentRevision": identity.get("assignment_revision"),
        "nodeInstanceId": node_instance_id,
        "nodeKey": node["id"],
        "accountId": account_id,
        **({"userId": user_id, "userGeneration": user_generation}
           if user_id is not None and user_generation is not None else {}),
        "fileRules": {key: node.get(key) for key in ("fileExtensions", "fileLimitMb")},
    }


def _verified_template(storage, storage_key: str, template: dict) -> bytes:
    size = template["sizeBytes"]
    if type(size) is not int or not 1 <= size <= MAX_WORKBOOK_BYTES:
        raise ValueError("Excel 模板超过读取限制")
    data = storage.read_object_bounded(storage_key, size)
    if len(data) != size or hashlib.sha256(data).hexdigest() != template["sha256"]:
        raise ValueError("Excel 模板内容已变化")
    return data


def _write_for(field: dict, value) -> dict:
    return {key: field[key] for key in ("sheetName", "cellAddress", "dataType")} | {"value": value}


def _inspect_fields(data: bytes, fields: list[dict]) -> None:
    writes = [_write_for(field, _PROBE_VALUES[field["dataType"]]) for field in fields]
    _verify_values(apply_xlsx_cell_values(data, writes), writes)


def _verify_values(data: bytes, writes: list[dict]) -> None:
    workbook = load_workbook(BytesIO(data), read_only=True, keep_links=False)
    try:
        for write in writes:
            cell = workbook[write["sheetName"]][write["cellAddress"]]
            expected = write["value"]
            if write["dataType"] == "date" and isinstance(expected, str):
                expected = date.fromisoformat(expected)
            expected_type = {"text": "s", "number": "n", "boolean": "b", "date": "d"}[
                write["dataType"]
            ]
            if cell.data_type != expected_type or cell.value != expected:
                raise ValueError("生成的 Excel 副本单元格校验失败")
    finally:
        workbook.close()


def validate_workbook_template(node: dict, storage_key: str) -> None:
    """Check all registered cells against the content addressed by the published asset."""
    fields = workbook_fill_fields(node)
    if fields:
        data = _verified_template(get_object_storage(), storage_key, node["templateAsset"])
        _inspect_fields(data, fields)


def inspect_workbook_target(target: dict) -> list[dict]:
    """Check the current template package before issuing write references."""
    data = _verified_template(
        get_object_storage(), target["templateStorageKey"], target["template"]
    )
    _inspect_fields(data, target["fields"])
    return target["fields"]


def stage_workbook(
    target: dict,
    selected_items: list[dict],
    operation_id: str,
    *,
    request_hash: str,
    lease_token: str,
) -> dict:
    if not isinstance(operation_id, str) or not _OPERATION_ID.fullmatch(operation_id):
        raise ValueError("填写操作编号无效")
    if not isinstance(request_hash, str) or not _REQUEST_HASH.fullmatch(request_hash):
        raise ValueError("填写请求摘要无效")
    if not isinstance(lease_token, str) or not lease_token:
        raise ValueError("Excel 副本暂存授权无效")
    fields = {field["fieldId"]: field for field in target["fields"]}
    if not selected_items or len(selected_items) > len(fields):
        raise ValueError("请选择可写入的 Excel 单元格")
    writes = []
    for item in sorted(selected_items, key=lambda item: item["fieldId"]):
        field = fields.get(item["fieldId"])
        if field is None:
            raise ValueError("单元格不在 Excel 写入许可范围")
        writes.append(_write_for(field, item["value"]))

    storage = get_object_storage()
    template = target["template"]
    data = _verified_template(storage, target["templateStorageKey"], template)
    result = apply_xlsx_cell_values(data, writes)
    label_fields = list(fields.values())
    if any("anchor" not in field and "fixedCoordinate" not in field for field in label_fields):
        from app.services.excel_memory_layout import _layout, locate_registered_header

        layout = _layout(data)
        label_fields = [field if "anchor" in field or "fixedCoordinate" in field
                        else locate_registered_header(layout, field) for field in label_fields]
    annotations = fill_annotations(label_fields, {item["fieldId"] for item in selected_items})
    result = annotate_workbook(result, annotations)
    from openpyxl.utils.cell import get_column_letter

    header_titles = {(field["sheetName"], f"{get_column_letter(field['anchor'][1])}{field['anchor'][0]}"):
                     field["anchorLabel"] for field in label_fields if "anchor" in field and "anchorLabel" in field}
    digest = hashlib.sha256(result).hexdigest()
    if digest == template["sha256"] or len(result) > MAX_WORKBOOK_BYTES:
        raise ValueError("生成的 Excel 副本无效或超过大小限制")
    _verify_values(result, writes)
    path = PurePosixPath(template["fileName"])
    name = validate_template_filename(f"{path.stem}-填写副本.xlsx", template["fileName"])
    validate_file_metadata(target["fileRules"], name, len(result))

    operation_key, storage_key = _artifact_identity(target, operation_id, request_hash, lease_token)
    uploaded = storage.put_object_if_absent(storage_key, BytesIO(result), _XLSX_MIME)
    if uploaded is None and storage.read_object_bounded(storage_key, len(result)) != result:
        raise ValueError("填写操作对应的 Excel 副本已变化")
    return {
        "fileId": str(uuid.UUID(hex=operation_key[:32])),
        "originalName": name,
        "fileName": name,
        "contentType": _XLSX_MIME,
        "mimeType": _XLSX_MIME,
        "sizeBytes": len(result),
        "byteSize": len(result),
        "sha256": digest,
        "storageKey": storage_key,
        "requestHash": request_hash,
        "leaseToken": lease_token,
        # The generated workbook is a task artifact, so retain the immutable
        # published-version and assignment anchor alongside its byte digest.
        "taskVersionId": target.get("flowVersionId") or target.get("versionId"),
        "assignmentRevision": target.get("assignmentRevision"),
        "etag": uploaded.etag if uploaded is not None else "",
        "memoryHeaders": [
            {"sheet": sheet, "headerCell": header, "label": label, "detail": detail,
             "title": header_titles.get((sheet, header), "")}
            for sheet, headers in annotations.items() for header, (label, detail) in headers.items()
        ],
        "createdAt": utc_now_iso(),
    }


def _artifact_identity(
    target: dict, operation_id: str, request_hash: str, lease_token: str
) -> tuple[str, str]:
    owner = [target.get("userId"), target.get("userGeneration")] if target.get("userId") else [target.get("accountId")]
    scope = json.dumps(
        [owner, target["nodeInstanceId"], operation_id, request_hash, lease_token],
        separators=(",", ":"),
    )
    operation_key = hashlib.sha256(scope.encode("utf-8")).hexdigest()
    storage_key = object_key(
        settings.oss_prefix,
        "memory-copies" if target.get("privateMemoryCopy") else "submissions",
        target["flowId"],
        target["flowInstanceId"],
        f"memory-fill-{operation_key}.xlsx",
    )
    return operation_key, storage_key


def _cleanup_unreferenced_stage(
    target: dict, operation_id: str, request_hash: str, lease_token: str
) -> bool:
    from app.repositories import memory_agent_fill

    operation_key, storage_key = _artifact_identity(target, operation_id, request_hash, lease_token)
    node_instance_id = target["nodeInstanceId"]
    if target.get("userId") and target.get("userGeneration"):
        cleanup_token = memory_agent_fill.claim_workbook_stage_cleanup_user(
            node_instance_id, target["userId"], target["userGeneration"], operation_id,
            request_hash, lease_token, storage_key, str(uuid.UUID(hex=operation_key[:32])),
        )
    else:
        cleanup_token = memory_agent_fill.claim_workbook_stage_cleanup(
            node_instance_id, target["accountId"], operation_id, request_hash, lease_token,
            storage_key, str(uuid.UUID(hex=operation_key[:32])),
        )
    if cleanup_token is None:
        return False
    try:
        get_object_storage().delete_object(storage_key)
    finally:
        if target.get("userId") and target.get("userGeneration"):
            memory_agent_fill.release_workbook_stage_cleanup_user(
                node_instance_id, target["userId"], target["userGeneration"], operation_id, cleanup_token
            )
        else:
            memory_agent_fill.release_workbook_stage_cleanup(
                node_instance_id, target["accountId"], operation_id, cleanup_token
            )
    return True


def apply_workbook_fill(
    node_instance_id: str,
    account_id: int,
    operation_id: str,
    fill_plan_ref: str,
    item_refs: list[str],
) -> dict:
    from app.repositories import memory_agent_fill

    request = (node_instance_id, account_id, operation_id, fill_plan_ref, item_refs)
    prepared = memory_agent_fill.prepare_workbook_fill(*request)
    if "receipt" in prepared:
        return prepared["receipt"]
    target = prepared["target"]
    request_hash = prepared["requestHash"]
    lease_token = prepared["leaseToken"]
    try:
        staged = stage_workbook(
            target,
            prepared["selected"],
            operation_id,
            request_hash=request_hash,
            lease_token=lease_token,
        )
        # Finalization may commit even if its response is lost.
        return memory_agent_fill.finalize_workbook_fill(*request, staged)
    except Exception:
        try:
            _cleanup_unreferenced_stage(target, operation_id, request_hash, lease_token)
        except Exception as cleanup_error:
            logger.warning(
                "Excel memory-fill stage cleanup failed (%s)", type(cleanup_error).__name__
            )
        raise


def apply_workbook_fill_user(
    node_instance_id: str, user_id: str, user_generation: str, operation_id: str,
    fill_plan_ref: str, item_refs: list[str],
) -> dict:
    """Apply an Excel fill for a canonical receiver and register receiver-owned files."""
    from app.repositories import memory_agent_fill

    request = (node_instance_id, user_id, user_generation, operation_id, fill_plan_ref, item_refs)
    prepared = memory_agent_fill.prepare_workbook_fill_user(*request)
    if "receipt" in prepared:
        return prepared["receipt"]
    target = prepared["target"]
    request_hash = prepared["requestHash"]
    lease_token = prepared["leaseToken"]
    try:
        staged = stage_workbook(
            target, prepared["selected"], operation_id,
            request_hash=request_hash, lease_token=lease_token,
        )
        return memory_agent_fill.finalize_workbook_fill_user(*request, staged)
    except Exception:
        try:
            _cleanup_unreferenced_stage(target, operation_id, request_hash, lease_token)
        except Exception as cleanup_error:
            logger.warning("Canonical Excel memory-fill stage cleanup failed (%s)", type(cleanup_error).__name__)
        raise
