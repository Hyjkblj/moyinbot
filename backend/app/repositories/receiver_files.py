"""File uploads and scans for unified receivers without a historical student account.

The legacy file tables are keyed by `student_account_id`. A unified teacher can
receive a workflow assignment but has no student account, so their task files are
stored in receiver-owned tables with the same version, assignment and submission
guards. Student receivers continue to use the legacy tables.
"""

from contextlib import closing
from dataclasses import dataclass
import logging
from typing import Any, Literal
import uuid

from app.core.database import get_connection
from app.domain.excel_memory import automatic_excel
from app.domain.node_assets import reference_assets
from app.domain.workflow import confirmation_requires_scans
from app.domain.workflow_runtime import pending_node_status
from app.repositories.branch_state import node_is_ready
from app.repositories.flow_assets import get_node_template
from app.repositories.flow_runtime_state import effective_deadline, is_preview_instance, version_config
from app.services.security import utc_now_iso

MAX_SCAN_FILES = 10
MAX_SCAN_PAGES = 20
MAX_SCAN_TOTAL_BYTES = 30 * 1024 * 1024
logger = logging.getLogger(__name__)


class ReceiverFileError(ValueError):
    pass


def _capture_receiver_operation(operation_name: str, node_instance_id: str,
                                user_id: str, user_generation: str,
                                operation_id: str | None = None) -> None:
    """Archive a committed receiver operation without coupling it to JSON availability."""
    try:
        from app.repositories.memory_flow_sessions import capture_user_operation
        capture_user_operation(
            operation_name, user_id=user_id, user_generation=user_generation,
            node_instance_id=node_instance_id, operation_id=operation_id,
        )
    except Exception:
        logger.exception("Receiver file operation committed; Session capture deferred")


@dataclass(frozen=True)
class ReceiverUploadContext:
    node_instance_id: str
    flow_instance_id: str
    flow_version_id: str
    flow_id: str
    node_key: str
    status: str
    config_node: dict[str, Any]
    template_asset_id: str | None
    template_original_name: str | None
    upload_mode: Literal["single", "scan_set"]
    display_name: str
    student_no: str
    student_name: str
    user_number: str
    user_name: str
    is_teacher_receiver: bool = True


def _assignment_row(connection: Any, node_instance_id: str, user_id: str, user_generation: str):
    return connection.execute(
        """SELECT n.id, n.status, n.flow_instance_id, n.node_key,
                  i.flow_version_id, i.student_account_id,
                  v.flow_id, v.config_snapshot,
                  COALESCE(s.name, t.name, r.name) AS user_name,
                  COALESCE(s.student_no, t.employee_no, '') AS user_number,
                  t.name AS teacher_name, t.employee_no,
                  s.name AS student_name, s.student_no
           FROM node_instances n
           JOIN flow_instances i ON i.id=n.flow_instance_id
           JOIN flow_versions v ON v.id=i.flow_version_id
           JOIN flow_roster_entries r ON r.id=i.assignment_id AND r.flow_id=v.flow_id
           LEFT JOIN teacher_accounts t ON t.user_id=i.receiver_user_id
                AND t.user_generation=i.receiver_user_generation AND t.status='active'
           LEFT JOIN student_accounts s ON s.user_id=i.receiver_user_id
                AND s.user_generation=i.receiver_user_generation
                AND s.status='active' AND s.account_kind='normal'
           WHERE n.id=? AND i.receiver_user_id=? AND i.receiver_user_generation=?
             AND r.status='active' AND r.binding_state='bound'
             AND r.receiver_user_id=? AND r.receiver_user_generation=?
             AND i.student_account_id IS NULL
             AND (t.id IS NOT NULL OR s.id IS NOT NULL)
             AND v.status IN ('published', 'preview')""",
        (node_instance_id, user_id, user_generation, user_id, user_generation),
    ).fetchone()


def _assert_assignment(connection: Any, node_instance_id: str, user_id: str, user_generation: str):
    if _assignment_row(connection, node_instance_id, user_id, user_generation) is None:
        raise ReceiverFileError("当前统一用户无权访问该文件节点")


def assert_receiver_assignment(connection: Any, node_instance_id: str, user_id: str, user_generation: str) -> None:
    """Recheck that a teacher receiver still owns the active assignment."""

    _assert_assignment(connection, node_instance_id, user_id, user_generation)


def has_student_account(node_instance_id: str, user_id: str, user_generation: str) -> bool:
    with closing(get_connection()) as connection:
        row = connection.execute(
            """SELECT 1
               FROM node_instances n
               JOIN flow_instances i ON i.id=n.flow_instance_id
               JOIN flow_versions v ON v.id=i.flow_version_id
               JOIN flow_roster_entries r ON r.id=i.assignment_id AND r.flow_id=v.flow_id
               JOIN student_accounts a ON a.id=i.student_account_id
               WHERE n.id=? AND i.receiver_user_id=? AND i.receiver_user_generation=?
                 AND r.status='active' AND r.binding_state='bound'
                 AND r.receiver_user_id=? AND r.receiver_user_generation=?
                 AND a.status='active' AND a.account_kind='normal'
                 AND a.user_id=? AND a.user_generation=?""",
            (node_instance_id, user_id, user_generation, user_id, user_generation, user_id, user_generation),
        ).fetchone()
    return row is not None


def get_receiver_template(node_instance_id: str, user_id: str, user_generation: str) -> dict[str, object]:
    with closing(get_connection()) as connection:
        connection.execute("BEGIN")
        row = _assignment_row(connection, node_instance_id, user_id, user_generation)
        if row is None:
            raise ReceiverFileError("当前统一用户无权访问该节点")
        config = version_config(connection, row["flow_version_id"])
        node = next((item for item in config["nodes"] if item["id"] == row["node_key"]), None)
        if node is None:
            raise KeyError(node_instance_id)
        state = pending_node_status(
            node_is_ready(connection, row["flow_instance_id"], config, row["node_key"]),
            None if is_preview_instance(connection, row["flow_instance_id"]) else node.get("startAt"),
            effective_deadline(connection, row["flow_instance_id"], row["flow_version_id"], row["node_key"]),
        )
        if state != "available" or row["status"] not in {"available", "draft", "rejected", "scheduled", "locked", "expired"}:
            raise ReceiverFileError("当前节点尚未开放或已截止")
        asset = get_node_template(connection, row["flow_id"], node)
        if asset is None:
            raise KeyError(node_instance_id)
        return {**dict(row), "asset_id": asset["id"], "automatic_excel": automatic_excel(config, node),
                **{key: asset[key] for key in ("storage_key", "original_name", "content_type", "size_bytes")}}


def get_receiver_reference(
    node_instance_id: str, user_id: str, user_generation: str, asset_id: str | None = None,
) -> dict[str, object]:
    """Resolve a reference attachment for a receiver without a student account."""

    with closing(get_connection()) as connection:
        connection.execute("BEGIN")
        row = _assignment_row(connection, node_instance_id, user_id, user_generation)
        if row is None:
            raise ReceiverFileError("当前统一用户无权访问该节点")
        config = version_config(connection, row["flow_version_id"])
        node = next((item for item in config["nodes"] if item["id"] == row["node_key"]), None)
        if node is None:
            raise KeyError(node_instance_id)
        asset = next(
            (item for item in reference_assets(node) if asset_id is None or item["assetId"] == asset_id),
            None,
        )
        if node.get("kind") not in {"file", "confirmation"} or not asset:
            raise KeyError(node_instance_id)
        record = connection.execute(
            """SELECT * FROM flow_assets
               WHERE asset_kind = 'template' AND id = ? AND flow_id = ? AND node_key = ?""",
            (asset["assetId"], row["flow_id"], row["node_key"]),
        ).fetchone()
        if record is None:
            raise KeyError(node_instance_id)
        return dict(record)


def receiver_template_downloaded(connection: Any, node_instance_id: str, template_asset_id: str,
                                 user_id: str, user_generation: str) -> bool:
    return connection.execute(
        """SELECT 1 FROM receiver_template_download_events
           WHERE node_instance_id=? AND template_asset_id=?
             AND receiver_user_id=? AND receiver_user_generation=?""",
        (node_instance_id, template_asset_id, user_id, user_generation),
    ).fetchone() is not None


def record_receiver_template_download(node_instance_id: str, template_asset_id: str,
                                      user_id: str, user_generation: str) -> None:
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        _assert_assignment(connection, node_instance_id, user_id, user_generation)
        connection.execute(
            """INSERT INTO receiver_template_download_events
               (node_instance_id, template_asset_id, receiver_user_id, receiver_user_generation, downloaded_at)
               VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(node_instance_id, template_asset_id, receiver_user_id, receiver_user_generation)
               DO UPDATE SET downloaded_at=excluded.downloaded_at""",
            (node_instance_id, template_asset_id, user_id, user_generation, utc_now_iso()),
        )
    # The SQL receipt is authoritative; Session capture is idempotent and may
    # be deferred while the local JSON owner is unavailable.
    _capture_receiver_operation("download_template", node_instance_id, user_id, user_generation)


def get_upload_context_for_receiver(
    node_instance_id: str, user_id: str, user_generation: str, *, require_template: bool = True,
) -> ReceiverUploadContext:
    with get_connection() as connection:
        connection.execute("BEGIN")
        row = _assignment_row(connection, node_instance_id, user_id, user_generation)
        if row is None:
            raise ReceiverFileError("当前统一用户无权访问该文件节点")
        config = version_config(connection, row["flow_version_id"])
        node = next((item for item in config["nodes"] if item["id"] == row["node_key"]), None)
        if node is None:
            raise KeyError(node_instance_id)
        if node.get("kind") != "file" and not confirmation_requires_scans(node):
            raise ReceiverFileError("当前节点不支持文件上传")
        state = pending_node_status(
            node_is_ready(connection, row["flow_instance_id"], config, row["node_key"]),
            None if is_preview_instance(connection, row["flow_instance_id"]) else node.get("startAt"),
            effective_deadline(connection, row["flow_instance_id"], row["flow_version_id"], row["node_key"]),
        )
        if state != "available" or row["status"] not in {"available", "draft", "rejected", "scheduled", "locked", "expired", "audit_error"}:
            raise ReceiverFileError("当前节点尚未开放或已截止")
        template = get_node_template(connection, row["flow_id"], node)
        if require_template and template and not receiver_template_downloaded(
            connection, row["id"], template["id"], user_id, user_generation
        ):
            raise ReceiverFileError("请先下载当前节点模板")
        return ReceiverUploadContext(
            node_instance_id=row["id"], flow_instance_id=row["flow_instance_id"],
            flow_version_id=row["flow_version_id"], flow_id=row["flow_id"],
            node_key=row["node_key"], status=row["status"], config_node=node,
            template_asset_id=template["id"] if template else None,
            template_original_name=template["original_name"] if template else None,
            upload_mode="single" if node.get("kind") == "file" else "scan_set",
            display_name=str(row["user_name"]),
            student_no=str(row["user_number"]), student_name=str(row["user_name"]),
            user_number=str(row["user_number"]), user_name=str(row["user_name"]),
        )


def replace_receiver_file(node_instance_id: str, user_id: str, user_generation: str,
                          storage_key: str, original_name: str, content_type: str,
                          size_bytes: int, sha256: str, etag: str) -> tuple[dict[str, object], list[str]]:
    file_id = str(uuid.uuid4())
    now = utc_now_iso()
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        _assert_assignment(connection, node_instance_id, user_id, user_generation)
        old_rows = connection.execute(
            """SELECT storage_key FROM receiver_uploaded_files
               WHERE node_instance_id=? AND receiver_user_id=? AND receiver_user_generation=?
                 AND submission_id IS NULL""",
            (node_instance_id, user_id, user_generation),
        ).fetchall()
        connection.execute(
            """DELETE FROM receiver_uploaded_files
               WHERE node_instance_id=? AND receiver_user_id=? AND receiver_user_generation=?
                 AND submission_id IS NULL""",
            (node_instance_id, user_id, user_generation),
        )
        connection.execute(
            """INSERT INTO receiver_uploaded_files
               (id, node_instance_id, receiver_user_id, receiver_user_generation, storage_key,
                original_name, content_type, size_bytes, sha256, etag, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (file_id, node_instance_id, user_id, user_generation, storage_key,
             original_name, content_type, size_bytes, sha256, etag, now),
        )
    _capture_receiver_operation(
        "replace_uploaded_file", node_instance_id, user_id, user_generation, file_id,
    )
    return ({"fileId": file_id, "originalName": original_name, "contentType": content_type,
             "sizeBytes": size_bytes, "sha256": sha256, "storageKey": storage_key},
            [row["storage_key"] for row in old_rows])


def _scan_view(row: Any) -> dict[str, object]:
    return {"fileId": row["id"], "originalName": row["original_name"], "contentType": row["content_type"],
            "sizeBytes": row["size_bytes"], "pageCount": row["page_count"], "order": row["display_order"]}


def add_receiver_scan(node_instance_id: str, user_id: str, user_generation: str,
                      storage_key: str, original_name: str, content_type: str,
                      size_bytes: int, sha256: str, etag: str, page_count: int) -> dict[str, object]:
    file_id = str(uuid.uuid4())
    now = utc_now_iso()
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        _assert_assignment(connection, node_instance_id, user_id, user_generation)
        totals = connection.execute(
            """SELECT COUNT(*) AS file_count, COALESCE(SUM(page_count), 0) AS pages,
                      COALESCE(SUM(size_bytes), 0) AS bytes
               FROM receiver_uploaded_files
               WHERE node_instance_id=? AND receiver_user_id=? AND receiver_user_generation=?
                 AND submission_id IS NULL""",
            (node_instance_id, user_id, user_generation),
        ).fetchone()
        if totals["file_count"] >= MAX_SCAN_FILES:
            raise ReceiverFileError("扫描件最多上传 10 个文件")
        if totals["pages"] + page_count > MAX_SCAN_PAGES:
            raise ReceiverFileError("扫描件总页数不能超过 20 页")
        if totals["bytes"] + size_bytes > MAX_SCAN_TOTAL_BYTES:
            raise ReceiverFileError("扫描件总大小不能超过 30 MB")
        connection.execute(
            """INSERT INTO receiver_uploaded_files
               (id, node_instance_id, receiver_user_id, receiver_user_generation, storage_key,
                original_name, content_type, size_bytes, sha256, etag, page_count, display_order, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (file_id, node_instance_id, user_id, user_generation, storage_key,
             original_name, content_type, size_bytes, sha256, etag, page_count,
             totals["file_count"], now),
        )
    _capture_receiver_operation(
        "add_pending_scan", node_instance_id, user_id, user_generation, file_id,
    )
    return {"fileId": file_id, "originalName": original_name, "contentType": content_type,
            "sizeBytes": size_bytes, "pageCount": page_count, "order": totals["file_count"]}


def list_receiver_scans(node_instance_id: str, user_id: str, user_generation: str) -> list[dict[str, object]]:
    with get_connection() as connection:
        connection.execute("BEGIN")
        _assert_assignment(connection, node_instance_id, user_id, user_generation)
        rows = connection.execute(
            """SELECT * FROM receiver_uploaded_files
               WHERE node_instance_id=? AND receiver_user_id=? AND receiver_user_generation=?
                 AND submission_id IS NULL ORDER BY display_order, created_at, id""",
            (node_instance_id, user_id, user_generation),
        ).fetchall()
    return [_scan_view(row) for row in rows]


def delete_receiver_scan(node_instance_id: str, user_id: str, user_generation: str, file_id: str) -> str:
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        _assert_assignment(connection, node_instance_id, user_id, user_generation)
        row = connection.execute(
            """SELECT storage_key FROM receiver_uploaded_files
               WHERE id=? AND node_instance_id=? AND receiver_user_id=? AND receiver_user_generation=?
                 AND submission_id IS NULL""",
            (file_id, node_instance_id, user_id, user_generation),
        ).fetchone()
        if row is None:
            raise KeyError(file_id)
        connection.execute("DELETE FROM receiver_uploaded_files WHERE id=?", (file_id,))
        remaining = connection.execute(
            """SELECT id FROM receiver_uploaded_files
               WHERE node_instance_id=? AND receiver_user_id=? AND receiver_user_generation=?
                 AND submission_id IS NULL ORDER BY display_order, created_at, id""",
            (node_instance_id, user_id, user_generation),
        ).fetchall()
        for order, item in enumerate(remaining):
            connection.execute("UPDATE receiver_uploaded_files SET display_order=? WHERE id=?", (order, item["id"]))
    _capture_receiver_operation(
        "delete_pending_scan", node_instance_id, user_id, user_generation, file_id,
    )
    return str(row["storage_key"])


def reorder_receiver_scans(node_instance_id: str, user_id: str, user_generation: str, file_ids: list[str]) -> list[dict[str, object]]:
    operation_id = uuid.uuid4().hex
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        _assert_assignment(connection, node_instance_id, user_id, user_generation)
        rows = connection.execute(
            """SELECT * FROM receiver_uploaded_files
               WHERE node_instance_id=? AND receiver_user_id=? AND receiver_user_generation=?
                 AND submission_id IS NULL ORDER BY display_order, created_at, id""",
            (node_instance_id, user_id, user_generation),
        ).fetchall()
        if len(file_ids) != len(rows) or len(set(file_ids)) != len(file_ids) or set(file_ids) != {row["id"] for row in rows}:
            raise ReceiverFileError("扫描件排序列表无效")
        by_id = {row["id"]: row for row in rows}
        for order, file_id in enumerate(file_ids):
            connection.execute("UPDATE receiver_uploaded_files SET display_order=? WHERE id=?", (order, file_id))
    _capture_receiver_operation(
        "reorder_pending_scans", node_instance_id, user_id, user_generation, operation_id,
    )
    return [{**_scan_view(by_id[file_id]), "order": order} for order, file_id in enumerate(file_ids)]


def get_receiver_pending_scans_for_submit(connection: Any, node_instance_id: str, user_id: str, user_generation: str) -> list[dict[str, object]]:
    rows = connection.execute(
        """SELECT * FROM receiver_uploaded_files
           WHERE node_instance_id=? AND receiver_user_id=? AND receiver_user_generation=?
             AND submission_id IS NULL ORDER BY display_order, created_at, id""",
        (node_instance_id, user_id, user_generation),
    ).fetchall()
    return [dict(row) for row in rows]


def attach_receiver_files(connection: Any, file_ids: list[str], submission_id: str) -> None:
    if not file_ids:
        raise ReceiverFileError("请先上传文件")
    # Resolve the submission's canonical receiver pair inside the same
    # transaction as the attachment update.  File IDs are globally unique, so
    # an ID-only update could otherwise attach a pending file belonging to a
    # different node or user when a caller supplied a mixed list.
    submission = connection.execute(
        """SELECT n.id AS node_instance_id, i.receiver_user_id, i.receiver_user_generation
           FROM node_submissions s
           JOIN node_instances n ON n.id=s.node_instance_id
           JOIN flow_instances i ON i.id=n.flow_instance_id
           WHERE s.id=? AND i.student_account_id IS NULL""",
        (submission_id,),
    ).fetchone()
    if submission is None or not submission["receiver_user_id"] or not submission["receiver_user_generation"]:
        raise ReceiverFileError("提交不属于统一接收者")
    placeholders = ",".join("?" for _ in file_ids)
    updated = connection.execute(
        f"""UPDATE receiver_uploaded_files SET submission_id=?
            WHERE id IN ({placeholders}) AND submission_id IS NULL
              AND node_instance_id=?
              AND receiver_user_id=? AND receiver_user_generation=?""",
        (submission_id, *file_ids, submission["node_instance_id"],
         submission["receiver_user_id"], submission["receiver_user_generation"]),
    ).rowcount
    if updated != len(file_ids):
        raise ReceiverFileError("文件已提交或不存在")


def get_receiver_uploaded_file_for_node(connection: Any, file_id: str, node_instance_id: str,
                                        user_id: str, user_generation: str) -> dict[str, object] | None:
    row = connection.execute(
        """SELECT id, node_instance_id, receiver_user_id, receiver_user_generation, submission_id,
                  storage_key, original_name, content_type, size_bytes, sha256, etag
           FROM receiver_uploaded_files
           WHERE id=? AND node_instance_id=? AND receiver_user_id=? AND receiver_user_generation=?
             AND submission_id IS NULL""",
        (file_id, node_instance_id, user_id, user_generation),
    ).fetchone()
    return dict(row) if row else None


def get_receiver_uploaded_file_for_user(file_id: str, user_id: str, user_generation: str) -> dict[str, object]:
    with get_connection() as connection:
        row = connection.execute(
            """SELECT u.*, v.flow_id
               FROM receiver_uploaded_files u
               JOIN node_instances n ON n.id=u.node_instance_id
               JOIN flow_instances i ON i.id=n.flow_instance_id
               JOIN flow_versions v ON v.id=i.flow_version_id
               JOIN flow_roster_entries r ON r.id=i.assignment_id AND r.flow_id=v.flow_id
               WHERE u.id=? AND i.receiver_user_id=? AND i.receiver_user_generation=?
                 AND u.receiver_user_id=? AND u.receiver_user_generation=?
                 AND r.status='active' AND r.binding_state='bound'
                 AND r.receiver_user_id=? AND r.receiver_user_generation=?
                 AND (u.submission_id IS NULL OR EXISTS (
                     SELECT 1 FROM node_submissions s JOIN node_instances sn ON sn.id=s.node_instance_id
                     WHERE s.id=u.submission_id AND s.status='approved' AND sn.status='approved'))""",
            (file_id, user_id, user_generation, user_id, user_generation, user_id, user_generation),
        ).fetchone()
        if row is None:
            raise KeyError(file_id)
        return dict(row)
