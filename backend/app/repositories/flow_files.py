from __future__ import annotations

from contextlib import closing

from app.services.task_sequence_capture import capture_task_operation
import json
import uuid
from dataclasses import dataclass
from typing import Any, Literal

from app.repositories.branch_state import node_is_ready
from app.core.database import get_connection
from app.repositories.flow_assets import get_node_template
from app.domain.workflow import confirmation_requires_scans
from app.domain.excel_memory import automatic_excel
from app.domain.workflow_runtime import pending_node_status
from app.repositories.flow_roster import assert_student_roster_access
from app.repositories.flow_runtime_state import effective_deadline, is_preview_instance, version_config
from app.repositories.flow_templates import template_downloaded
from app.services.security import utc_now_iso


class FileContextError(ValueError):
    pass


def resolve_student_account_for_user(node_instance_id: str, user_id: str, user_generation: str) -> int:
    """Resolve the storage FK behind an active unified assignment anchor."""
    with closing(get_connection()) as connection:
        row = connection.execute(
            """SELECT i.student_account_id
               FROM node_instances n
               JOIN flow_instances i ON i.id=n.flow_instance_id
               JOIN student_accounts a ON a.id=i.student_account_id
               JOIN flow_versions v ON v.id=i.flow_version_id
               JOIN flow_roster_entries r ON r.id=i.assignment_id AND r.flow_id=v.flow_id
               WHERE n.id=? AND r.status='active' AND r.binding_state='bound'
                 AND r.receiver_user_id=? AND r.receiver_user_generation=?
                 AND a.status='active' AND a.account_kind='normal'
                 AND a.user_id=? AND a.user_generation=?""",
            (node_instance_id, user_id, user_generation, user_id, user_generation),
        ).fetchone()
    if row is None:
        raise FileContextError("当前统一用户无权访问该文件节点")
    return int(row["student_account_id"])


def resolve_student_account_for_unified_user(user_id: str, user_generation: str) -> int:
    """Resolve the active student storage account for routes without a node id."""
    with closing(get_connection()) as connection:
        row = connection.execute(
            """SELECT id FROM student_accounts
               WHERE user_id=? AND user_generation=? AND status='active' AND account_kind='normal'""",
            (user_id, user_generation),
        ).fetchone()
    if row is None:
        raise FileContextError("当前统一用户没有可用的学生主体")
    return int(row["id"])


def _assert_user_file_assignment(
    connection: Any, node_instance_id: str, student_id: int,
    user_id: str | None, user_generation: str | None,
) -> None:
    """Recheck a unified receiver anchor in the transaction that accesses files."""
    if user_id is None and user_generation is None:
        return
    if not user_id or not user_generation:
        raise FileContextError("统一用户身份不完整")
    row = connection.execute(
        """SELECT 1
           FROM node_instances n
           JOIN flow_instances i ON i.id=n.flow_instance_id
           JOIN student_accounts a ON a.id=i.student_account_id
           JOIN flow_versions v ON v.id=i.flow_version_id
           JOIN flow_roster_entries r ON r.id=i.assignment_id AND r.flow_id=v.flow_id
           WHERE n.id=? AND i.student_account_id=?
             AND r.status='active' AND r.binding_state='bound'
             AND r.receiver_user_id=? AND r.receiver_user_generation=?
             AND a.status='active' AND a.account_kind='normal'
             AND a.user_id=? AND a.user_generation=?""",
        (node_instance_id, student_id, user_id, user_generation, user_id, user_generation),
    ).fetchone()
    if row is None:
        raise FileContextError("流程分配已撤销或当前统一用户无权访问")


def get_upload_context_for_user(node_instance_id: str, user_id: str, user_generation: str) -> FileUploadContext:
    """Resolve an upload context from the unified user anchor."""
    return get_upload_context(node_instance_id, resolve_student_account_for_user(
        node_instance_id, user_id, user_generation
    ), user_id=user_id, user_generation=user_generation)


@dataclass(frozen=True)
class FileUploadContext:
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
    student_no: str
    student_name: str


MAX_SCAN_FILES = 10
MAX_SCAN_PAGES = 20
MAX_SCAN_TOTAL_BYTES = 30 * 1024 * 1024


def get_upload_context(
    node_instance_id: str, student_id: int,
    user_id: str | None = None, user_generation: str | None = None,
) -> FileUploadContext:
    with get_connection() as connection:
        connection.execute("BEGIN")
        _assert_user_file_assignment(connection, node_instance_id, student_id, user_id, user_generation)
        row = connection.execute(
            """
            SELECT n.id, n.status, n.flow_instance_id, n.node_key,
                   i.flow_version_id, i.student_account_id,
                   a.student_no, a.name AS student_name,
                   v.flow_id, v.config_snapshot
            FROM node_instances n
            JOIN flow_instances i ON i.id = n.flow_instance_id
            JOIN student_accounts a ON a.id = i.student_account_id
            JOIN flow_versions v ON v.id = i.flow_version_id
            WHERE n.id = ? AND i.student_account_id = ?
              AND v.status IN ('published', 'preview')
            """,
            (node_instance_id, student_id),
        ).fetchone()
        if row is None:
            raise KeyError(node_instance_id)
        if user_id is None:
            assert_student_roster_access(connection, row["flow_id"], student_id)
        config = version_config(connection, row["flow_version_id"])
        config_node = next(node for node in config["nodes"] if node["id"] == row["node_key"])
        is_file = config_node.get("kind") == "file"
        is_scan = confirmation_requires_scans(config_node)
        if not (is_file or is_scan):
            raise FileContextError("当前节点不支持文件上传")
        state = pending_node_status(
            node_is_ready(connection, row["flow_instance_id"], config, row["node_key"]),
            None if is_preview_instance(connection, row["flow_instance_id"]) else config_node.get("startAt"),
            effective_deadline(connection, row["flow_instance_id"], row["flow_version_id"], row["node_key"]),
        )
        if state != "available" or row["status"] not in {
            "available", "draft", "rejected", "scheduled", "locked", "expired", "audit_error"
        }:
            raise FileContextError("当前节点尚未开放或已截止")
        try:
            template = get_node_template(connection, row['flow_id'], config_node)
        except KeyError as exc:
            raise FileContextError("当前节点模板配置异常，请联系教师") from exc
        strict_version = automatic_excel(config, config_node)
        if template and not strict_version and not template_downloaded(connection, row["id"], template["id"], student_id):
            raise FileContextError("请先下载当前节点模板")
    if strict_version:
        from app.core.extension_state import StateConflict, StateUnavailable
        from app.repositories.excel_memory_jobs import original_downloaded
        try:
            downloaded = original_downloaded(node_instance_id, student_id, row["flow_version_id"], row["node_key"])
        except (StateConflict, StateUnavailable, ValueError) as exc:
            raise FileContextError("模板下载状态暂不可用，请刷新后重试") from exc
        if not downloaded:
            raise FileContextError("请先下载当前节点模板")
    return FileUploadContext(
        node_instance_id=row["id"],
        flow_instance_id=row["flow_instance_id"],
        flow_version_id=row["flow_version_id"],
        flow_id=row["flow_id"],
        node_key=row["node_key"],
        status=row["status"],
        config_node=config_node,
        template_asset_id=template["id"] if template else None,
        template_original_name=template["original_name"] if template else None,
        upload_mode="single" if config_node.get("kind") == "file" else "scan_set",
        student_no=str(row["student_no"]),
        student_name=str(row["student_name"]),
    )


@capture_task_operation
def replace_uploaded_file(
    node_instance_id: str,
    student_id: int,
    storage_key: str,
    original_name: str,
    content_type: str,
    size_bytes: int,
    sha256: str,
    etag: str,
    user_id: str | None = None,
    user_generation: str | None = None,
) -> tuple[dict[str, object], list[str]]:
    file_id = str(uuid.uuid4())
    now = utc_now_iso()
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        _assert_user_file_assignment(connection, node_instance_id, student_id, user_id, user_generation)
        old_rows = connection.execute(
            """
            SELECT storage_key FROM student_uploaded_files
            WHERE node_instance_id = ? AND student_account_id = ? AND submission_id IS NULL
            """,
            (node_instance_id, student_id),
        ).fetchall()
        connection.execute(
            """
            DELETE FROM student_uploaded_files
            WHERE node_instance_id = ? AND student_account_id = ? AND submission_id IS NULL
            """,
            (node_instance_id, student_id),
        )
        connection.execute(
            """
            INSERT INTO student_uploaded_files
                (id, node_instance_id, student_account_id, storage_key,
                 original_name, content_type, size_bytes, sha256, etag, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                file_id,
                node_instance_id,
                student_id,
                storage_key,
                original_name,
                content_type,
                size_bytes,
                sha256,
                etag,
                now,
            ),
        )
    return (
        {
            "fileId": file_id,
            "originalName": original_name,
            "contentType": content_type,
            "sizeBytes": size_bytes,
            "sha256": sha256,
            "storageKey": storage_key,
        },
        [row["storage_key"] for row in old_rows],
    )


def get_uploaded_file_for_node(
    connection, file_id: str, node_instance_id: str, student_id: int
) -> dict[str, object] | None:
    row = connection.execute(
        """
        SELECT id, node_instance_id, student_account_id, submission_id,
               storage_key, original_name, content_type, size_bytes, sha256, etag
        FROM student_uploaded_files
        WHERE id = ? AND node_instance_id = ? AND student_account_id = ?
          AND submission_id IS NULL
        """,
        (file_id, node_instance_id, student_id),
    ).fetchone()
    if row is None:
        return None
    return dict(row)


def attach_uploaded_file(connection, file_id: str, submission_id: str) -> None:
    updated = connection.execute(
        """
        UPDATE student_uploaded_files SET submission_id = ?
        WHERE id = ? AND submission_id IS NULL
        """,
        (submission_id, file_id),
    ).rowcount
    if updated != 1:
        raise FileContextError("文件已提交或不存在")


def _scan_file(row: Any) -> dict[str, object]:
    return {
        "fileId": row["id"],
        "originalName": row["original_name"],
        "contentType": row["content_type"],
        "sizeBytes": row["size_bytes"],
        "pageCount": row["page_count"],
        "order": row["display_order"],
    }


def list_pending_scans(
    node_instance_id: str, student_id: int,
    user_id: str | None = None, user_generation: str | None = None,
) -> list[dict[str, object]]:
    with get_connection() as connection:
        connection.execute("BEGIN")
        _assert_user_file_assignment(connection, node_instance_id, student_id, user_id, user_generation)
        rows = connection.execute(
            """
            SELECT * FROM student_uploaded_files
            WHERE node_instance_id = ? AND student_account_id = ? AND submission_id IS NULL
            ORDER BY display_order, created_at, id
            """,
            (node_instance_id, student_id),
        ).fetchall()
    return [_scan_file(row) for row in rows]


@capture_task_operation
def add_pending_scan(
    node_instance_id: str,
    student_id: int,
    storage_key: str,
    original_name: str,
    content_type: str,
    size_bytes: int,
    sha256: str,
    etag: str,
    page_count: int,
    user_id: str | None = None,
    user_generation: str | None = None,
) -> dict[str, object]:
    file_id = str(uuid.uuid4())
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        _assert_user_file_assignment(connection, node_instance_id, student_id, user_id, user_generation)
        totals = connection.execute(
            """
            SELECT COUNT(*) AS file_count, COALESCE(SUM(page_count), 0) AS pages,
                   COALESCE(SUM(size_bytes), 0) AS bytes
            FROM student_uploaded_files
            WHERE node_instance_id = ? AND student_account_id = ? AND submission_id IS NULL
            """,
            (node_instance_id, student_id),
        ).fetchone()
        if totals["file_count"] >= MAX_SCAN_FILES:
            raise FileContextError("扫描件最多上传 10 个文件")
        if totals["pages"] + page_count > MAX_SCAN_PAGES:
            raise FileContextError("扫描件总页数不能超过 20 页")
        if totals["bytes"] + size_bytes > MAX_SCAN_TOTAL_BYTES:
            raise FileContextError("扫描件总大小不能超过 30 MB")
        order = totals["file_count"]
        now = utc_now_iso()
        connection.execute(
            """
            INSERT INTO student_uploaded_files
                (id, node_instance_id, student_account_id, storage_key, original_name,
                 content_type, size_bytes, sha256, etag, page_count, display_order, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (file_id, node_instance_id, student_id, storage_key, original_name,
             content_type, size_bytes, sha256, etag, page_count, order, now),
        )
    return {
        "fileId": file_id, "originalName": original_name, "contentType": content_type,
        "sizeBytes": size_bytes, "pageCount": page_count, "order": order,
    }


@capture_task_operation
def delete_pending_scan(
    node_instance_id: str, student_id: int, file_id: str,
    user_id: str | None = None, user_generation: str | None = None,
) -> str:
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        _assert_user_file_assignment(connection, node_instance_id, student_id, user_id, user_generation)
        row = connection.execute(
            """SELECT storage_key FROM student_uploaded_files
               WHERE id = ? AND node_instance_id = ? AND student_account_id = ?
                 AND submission_id IS NULL""",
            (file_id, node_instance_id, student_id),
        ).fetchone()
        if row is None:
            raise KeyError(file_id)
        connection.execute("DELETE FROM student_uploaded_files WHERE id = ?", (file_id,))
        remaining = connection.execute(
            """SELECT id FROM student_uploaded_files
               WHERE node_instance_id = ? AND student_account_id = ? AND submission_id IS NULL
               ORDER BY display_order, created_at, id""",
            (node_instance_id, student_id),
        ).fetchall()
        for order, item in enumerate(remaining):
            connection.execute(
                "UPDATE student_uploaded_files SET display_order = ? WHERE id = ?", (order, item["id"])
            )
    return str(row["storage_key"])


@capture_task_operation
def reorder_pending_scans(
    node_instance_id: str, student_id: int, file_ids: list[str],
    user_id: str | None = None, user_generation: str | None = None,
) -> list[dict[str, object]]:
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        _assert_user_file_assignment(connection, node_instance_id, student_id, user_id, user_generation)
        rows = connection.execute(
            """SELECT * FROM student_uploaded_files
               WHERE node_instance_id = ? AND student_account_id = ? AND submission_id IS NULL
               ORDER BY display_order, created_at, id""",
            (node_instance_id, student_id),
        ).fetchall()
        if len(file_ids) != len(rows) or len(set(file_ids)) != len(file_ids) or set(file_ids) != {row["id"] for row in rows}:
            raise FileContextError("扫描件排序列表无效")
        by_id = {row["id"]: row for row in rows}
        for order, file_id in enumerate(file_ids):
            connection.execute(
                "UPDATE student_uploaded_files SET display_order = ? WHERE id = ?", (order, file_id)
            )
    return [{**_scan_file(by_id[file_id]), "order": order} for order, file_id in enumerate(file_ids)]


def get_pending_scans_for_submit(
    connection: Any, node_instance_id: str, student_id: int
) -> list[dict[str, object]]:
    rows = connection.execute(
        """SELECT * FROM student_uploaded_files
           WHERE node_instance_id = ? AND student_account_id = ? AND submission_id IS NULL
           ORDER BY display_order, created_at, id""",
        (node_instance_id, student_id),
    ).fetchall()
    return [dict(row) for row in rows]


def attach_uploaded_files(connection: Any, file_ids: list[str], submission_id: str) -> None:
    if not file_ids:
        raise FileContextError("请先上传扫描件")
    placeholders = ",".join("?" for _ in file_ids)
    updated = connection.execute(
        f"UPDATE student_uploaded_files SET submission_id = ? WHERE id IN ({placeholders}) AND submission_id IS NULL",
        (submission_id, *file_ids),
    ).rowcount
    if updated != len(file_ids):
        raise FileContextError("扫描件已提交或不存在")


def get_uploaded_file_for_download(file_id: str, student_id: int) -> dict[str, object]:
    with get_connection() as connection:
        row = connection.execute(
            """
            SELECT u.*, v.flow_id
            FROM student_uploaded_files u
            JOIN node_instances n ON n.id = u.node_instance_id
            JOIN flow_instances i ON i.id = n.flow_instance_id
            JOIN flow_versions v ON v.id = i.flow_version_id
            WHERE u.id = ? AND u.student_account_id = ?
            """,
            (file_id, student_id),
        ).fetchone()
        if row is None:
            raise KeyError(file_id)
        assert_student_roster_access(connection, row["flow_id"], student_id)
        from app.repositories.effective_files import effective_files
        return effective_files(connection, [row])[0]


def get_uploaded_file_for_user(file_id: str, user_id: str, user_generation: str) -> dict[str, object]:
    """Read a file only when its owning instance is assigned to the user."""
    with get_connection() as connection:
        row = connection.execute(
            """SELECT u.*, v.flow_id
               FROM student_uploaded_files u
               JOIN node_instances n ON n.id=u.node_instance_id
               JOIN flow_instances i ON i.id=n.flow_instance_id
               JOIN flow_versions v ON v.id=i.flow_version_id
               JOIN student_accounts a ON a.id=i.student_account_id
               JOIN flow_roster_entries r ON r.id=i.assignment_id AND r.flow_id=v.flow_id
               WHERE u.id=? AND a.user_id=? AND a.user_generation=?
                 AND a.status='active' AND r.status='active'
                 AND r.receiver_user_id=? AND r.receiver_user_generation=?
                 AND (u.submission_id IS NULL OR EXISTS (
                     SELECT 1 FROM node_submissions s JOIN node_instances sn ON sn.id=s.node_instance_id
                     WHERE s.id=u.submission_id AND s.status='approved' AND sn.status='approved'))""",
            (file_id, user_id, user_generation, user_id, user_generation),
        ).fetchone()
        if row is None:
            raise KeyError(file_id)
        from app.repositories.effective_files import effective_files
        return effective_files(connection, [row])[0]
