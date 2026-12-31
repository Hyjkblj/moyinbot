import json
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from app.core.database import get_connection
from app.services.security import hash_password, utc_now_iso


@dataclass(frozen=True)
class TablePolicy:
    editable_columns: frozenset[str] = frozenset()
    deletable: bool = False


TABLE_POLICIES: dict[str, TablePolicy] = {
    "audit_logs": TablePolicy(deletable=True),
    "flow_instances": TablePolicy(
        frozenset({"status", "completed_at", "last_active_at"}), deletable=True
    ),
    "flow_roster_entries": TablePolicy(
        frozenset({"student_no", "name", "status"}), deletable=True
    ),
    "flow_assets": TablePolicy(),
    "flow_versions": TablePolicy(deletable=True),
    "flows": TablePolicy(
        frozenset({"name", "description", "status"}),
        deletable=True,
    ),
    "flow_groups": TablePolicy(deletable=True),
    "node_drafts": TablePolicy(deletable=True),
    "node_instances": TablePolicy(
        frozenset({"status", "opened_at", "submitted_at", "approved_at", "attempt_no"}),
        deletable=True,
    ),
    "student_accounts": TablePolicy(
        frozenset({"student_no", "name", "status"})
    ),
    "node_deadline_overrides": TablePolicy(
        frozenset({"deadline_at", "reason"}), deletable=True
    ),
    "student_sessions": TablePolicy(deletable=True),
    "node_submissions": TablePolicy(frozenset({"status"}), deletable=True),
    "teacher_accounts": TablePolicy(
        frozenset({"employee_no", "name", "status"})
    ),
    "teacher_sessions": TablePolicy(deletable=True),
    "schema_migrations": TablePolicy(),
}

# Unified task records use the same tables as legacy workflows. Keep the raw
# editor on its legacy scope so task visibility and operation receipts stay intact.
_LEGACY_INSTANCE_IDS = "SELECT id FROM flow_instances WHERE assignment_id IS NULL"
_LEGACY_NODE_IDS = f"SELECT id FROM node_instances WHERE flow_instance_id IN ({_LEGACY_INSTANCE_IDS})"
_LEGACY_TASK_ROWS = {
    "flows": "authoring_mode = 'legacy'",
    "flow_roster_entries": "binding_state = 'legacy'",
    "flow_versions": "flow_id IN (SELECT id FROM flows WHERE authoring_mode = 'legacy')",
    "flow_assets": "flow_id IN (SELECT id FROM flows WHERE authoring_mode = 'legacy')",
    "flow_instances": "assignment_id IS NULL",
    "node_instances": f"flow_instance_id IN ({_LEGACY_INSTANCE_IDS})",
    "node_deadline_overrides": f"flow_instance_id IN ({_LEGACY_INSTANCE_IDS})",
    "node_drafts": f"node_instance_id IN ({_LEGACY_NODE_IDS})",
    "node_submissions": f"node_instance_id IN ({_LEGACY_NODE_IDS})",
    "audit_logs": "entity_type NOT IN ('unified_task_event', 'user_operation')",
}

SENSITIVE_COLUMNS = frozenset({
    "encrypted_api_key",
    "encrypted_billing_credentials",
    "password_hash",
    "token_hash",
    "token_value",
    "keys_json",
    "draft_config", "source_documents_json", "authoring_meta_json", "config_snapshot",
    "payload", "payload_snapshot", "memory_fill_json", "storage_key",
    "before_data", "after_data", "reason", "idempotency_key",
})
REDACTED_VALUE = "******"


class DatabaseAdminError(ValueError):
    pass


def list_admin_tables() -> list[dict[str, object]]:
    with get_connection() as connection:
        result = []
        for name in _table_names(connection):
            policy = TABLE_POLICIES.get(name, TablePolicy())
            scope = _legacy_task_row_scope(connection, name)
            row_count = connection.execute(
                f"SELECT COUNT(*) AS count FROM {_quoted_identifier(name)} WHERE {scope}"
            ).fetchone()["count"]
            result.append(
                {
                    "name": name,
                    "rowCount": row_count,
                    "editableColumns": sorted(policy.editable_columns),
                    "deletable": policy.deletable,
                }
            )
    return result


def get_admin_table_schema(table: str) -> dict[str, object]:
    with get_connection() as connection:
        policy = _policy(connection, table)
        columns = connection.execute(
            f"PRAGMA table_info({_quoted_identifier(table)})"
        ).fetchall()
    return {
        "name": table,
        "deletable": policy.deletable,
        "columns": [
            {
                "name": row["name"],
                "type": row["type"],
                "nullable": not bool(row["notnull"]),
                "primaryKey": bool(row["pk"]),
                "editable": row["name"] in policy.editable_columns,
                "sensitive": row["name"] in SENSITIVE_COLUMNS,
            }
            for row in columns
        ],
    }


def list_admin_rows(table: str, limit: int, offset: int) -> dict[str, object]:
    with get_connection() as connection:
        _policy(connection, table)
        primary_keys = _primary_keys(connection, table)
        order_clause = (
            ", ".join(_quoted_identifier(column) for column in primary_keys) or "rowid"
        )
        scope = _legacy_task_row_scope(connection, table)
        rows = connection.execute(
            f"SELECT * FROM {_quoted_identifier(table)} "
            f"WHERE {scope} ORDER BY {order_clause} LIMIT ? OFFSET ?",
            (limit, offset),
        ).fetchall()
        total = connection.execute(
            f"SELECT COUNT(*) AS count FROM {_quoted_identifier(table)} WHERE {scope}"
        ).fetchone()["count"]
    return {
        "rows": [_redact_row(dict(row)) for row in rows],
        "total": total,
        "limit": limit,
        "offset": offset,
    }


def update_admin_row(
    table: str,
    key: dict[str, Any],
    changes: dict[str, Any],
    reason: str,
    actor_id: int | str,
    *, management_record: dict | None = None,
) -> dict[str, object]:
    with get_connection() as connection:
        policy = _policy(connection, table)
        requested_columns = set(changes)
        if not requested_columns:
            raise DatabaseAdminError("没有需要保存的字段")
        forbidden = requested_columns - policy.editable_columns
        if forbidden:
            raise DatabaseAdminError(f"字段不可编辑：{', '.join(sorted(forbidden))}")
        primary_keys = _primary_keys(connection, table)
    if not primary_keys or set(key) != set(primary_keys):
        raise DatabaseAdminError("必须提供完整的主键")

    _backup_database()
    where_clause = " AND ".join(
        f"{_quoted_identifier(column)} = ?" for column in primary_keys
    )
    set_clause = ", ".join(
        f"{_quoted_identifier(column)} = ?" for column in changes
    )
    key_values = [key[column] for column in primary_keys]
    with get_connection() as connection:
        _policy(connection, table)
        connection.execute("BEGIN IMMEDIATE")
        if management_record is not None:
            from app.repositories.administrator_roles import management_actor
            actor_id = management_actor(connection, management_record, "database.manage")
        where_clause += " AND " + _legacy_task_row_scope(connection, table)
        before = connection.execute(
            f"SELECT * FROM {_quoted_identifier(table)} WHERE {where_clause}", key_values
        ).fetchone()
        if before is None:
            raise KeyError(table)
        if table in {"student_accounts", "teacher_accounts"}:
            from app.repositories.administrator_roles import is_administrator
            if is_administrator(table.removesuffix("_accounts"), before, connection):
                raise DatabaseAdminError("管理员账号受保护")
        if table == 'flows' and before['kind'] == 'template':
            raise DatabaseAdminError('固定模板不可在数据库编辑器中修改，请使用模板库管理上下架')
        connection.execute(
            f"UPDATE {_quoted_identifier(table)} SET {set_clause} WHERE {where_clause}",
            [*changes.values(), *key_values],
        )
        after = connection.execute(
            f"SELECT * FROM {_quoted_identifier(table)} WHERE {where_clause}", key_values
        ).fetchone()
        redacted_before = _redact_row(dict(before))
        redacted_after = _redact_row(dict(after))
        connection.execute(
            """
            INSERT INTO audit_logs
                (actor_id, action, entity_type, entity_id, before_data, after_data, reason, created_at)
            VALUES (?, 'admin_update', ?, ?, ?, ?, ?, ?)
            """,
            (
                str(actor_id),
                f"database:{table}",
                json.dumps(key, ensure_ascii=False, sort_keys=True),
                json.dumps(redacted_before, ensure_ascii=False, sort_keys=True),
                json.dumps(redacted_after, ensure_ascii=False, sort_keys=True),
                reason.strip(),
                datetime.now(UTC).isoformat(),
            ),
        )
    return {"row": redacted_after, "backupCreated": True}


def delete_admin_row(
    table: str,
    key: dict[str, Any],
    reason: str,
    actor_id: int | str,
    *, management_record: dict | None = None,
) -> dict[str, object]:
    if table in {"student_accounts", "teacher_accounts"}:
        raise DatabaseAdminError("请在用户管理中预览并确认删除账号")
    with get_connection() as connection:
        policy = _policy(connection, table)
        if not policy.deletable:
            raise DatabaseAdminError("该数据表仅供查看，不能删除记录")
        primary_keys = _primary_keys(connection, table)
    if not primary_keys or set(key) != set(primary_keys):
        raise DatabaseAdminError("必须提供完整的主键")
    if not reason.strip():
        raise DatabaseAdminError("请填写删除原因")

    _backup_database()
    # Read before opening the SQL write transaction: the JSON owner may itself
    # need SQLite. A stale cursor only makes this check more conservative.
    audit_cursor = None
    if table == "audit_logs":
        from app.core.extension_state import status
        audit_cursor = status()["auditCursor"]
    where_clause = " AND ".join(
        f"{_quoted_identifier(column)} = ?" for column in primary_keys
    )
    key_values = [key[column] for column in primary_keys]
    try:
        with get_connection() as connection:
            policy = _policy(connection, table)
            if not policy.deletable:
                raise DatabaseAdminError("该数据表仅供查看，不能删除记录")
            connection.execute("BEGIN IMMEDIATE")
            if management_record is not None:
                from app.repositories.administrator_roles import management_actor
                actor_id = management_actor(connection, management_record, "database.manage")
            where_clause += " AND " + _legacy_task_row_scope(connection, table)
            before = connection.execute(
                f"SELECT * FROM {_quoted_identifier(table)} WHERE {where_clause}", key_values
            ).fetchone()
            if before is None:
                raise KeyError(table)
            if (audit_cursor is not None and before["action"] in {"extension.notification", "extension.affect"}
                    and before["id"] > audit_cursor):
                raise DatabaseAdminError("该事件尚未同步完成，请稍后再删除审计记录")
            if table == 'flows' and before['kind'] == 'template':
                raise DatabaseAdminError('请从模板库归档模板，不能直接删除固定模板记录')
            redacted_before = _redact_row(dict(before))
            connection.execute(
                f"DELETE FROM {_quoted_identifier(table)} WHERE {where_clause}", key_values
            )
            connection.execute(
                """
                INSERT INTO audit_logs
                    (actor_id, action, entity_type, entity_id, before_data, after_data, reason, created_at)
                VALUES (?, 'admin_delete', ?, ?, ?, NULL, ?, ?)
                """,
                (
                    str(actor_id),
                    f"database:{table}",
                    json.dumps(key, ensure_ascii=False, sort_keys=True),
                    json.dumps(redacted_before, ensure_ascii=False, sort_keys=True),
                    reason.strip(),
                    datetime.now(UTC).isoformat(),
                ),
            )
    except sqlite3.IntegrityError as exc:
        raise DatabaseAdminError("该记录存在受保护的关联数据，无法删除") from exc
    return {"deleted": True, "backupCreated": True}


def reset_student_password(
    student_id: int,
    reason: str,
    actor_id: int | str,
    *,
    expected_user_id: str | None = None,
    expected_user_generation: str | None = None,
    management_record: dict | None = None,
) -> dict[str, object]:
    if not reason.strip():
        raise DatabaseAdminError("请填写重置原因")

    _backup_database()
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        from app.repositories.administrator_roles import is_administrator, management_actor, target_account
        if management_record is not None:
            actor_id = management_actor(connection, management_record, "database.manage")
        account = connection.execute(
            """
            SELECT * FROM student_accounts
            WHERE id = ?
            """,
            (student_id,),
        ).fetchone()
        if account is None:
            raise KeyError(student_id)
        if account["account_kind"] != "normal":
            raise DatabaseAdminError("预览学生账号不能重置密码")
        if account["status"] != "active" or is_administrator("student", account, connection):
            raise DatabaseAdminError("管理员或停用账号不可初始化密码")
        if expected_user_id is not None or expected_user_generation is not None:
            if (account["user_id"], account["user_generation"]) != (
                expected_user_id, expected_user_generation,
            ):
                raise KeyError(student_id)
            kind, target = target_account(connection, expected_user_id, expected_user_generation)
            if kind != "student" or target["id"] != student_id:
                raise KeyError(student_id)

        session_count = int(
            connection.execute(
                """
                SELECT COUNT(*) AS count
                FROM student_sessions
                WHERE student_account_id = ?
                """,
                (student_id,),
            ).fetchone()["count"]
        )
        now = utc_now_iso()
        connection.execute(
            """
            UPDATE student_accounts
            SET password_hash = ?, must_change_password = 1, updated_at = ?
            WHERE id = ?
            """,
            (hash_password("123"), now, student_id),
        )
        connection.execute(
            "DELETE FROM student_sessions WHERE student_account_id = ?",
            (student_id,),
        )
        before_data = {
            "studentNo": account["student_no"],
            "name": account["name"],
            "mustChangePassword": bool(account["must_change_password"]),
            "activeSessionCount": session_count,
        }
        after_data = {
            "studentNo": account["student_no"],
            "name": account["name"],
            "mustChangePassword": True,
            "sessionsInvalidated": session_count,
        }
        connection.execute(
            """
            INSERT INTO audit_logs
                (actor_id, action, entity_type, entity_id,
                 before_data, after_data, reason, created_at)
            VALUES (?, 'student_password_reset', 'student_account', ?, ?, ?, ?, ?)
            """,
            (
                str(actor_id),
                str(student_id),
                json.dumps(before_data, ensure_ascii=False, sort_keys=True),
                json.dumps(after_data, ensure_ascii=False, sort_keys=True),
                reason.strip(),
                now,
            ),
        )
    return {
        "reset": True,
        "backupCreated": True,
        "accountType": "student",
        "accountId": student_id,
        "userId": account["user_id"] if "user_id" in account.keys() else None,
        "userGeneration": account["user_generation"] if "user_generation" in account.keys() else None,
    }


def _table_names(connection: sqlite3.Connection) -> list[str]:
    rows = connection.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name"
    ).fetchall()
    return [str(row["name"]) for row in rows if row["name"] in TABLE_POLICIES]


def _policy(connection: sqlite3.Connection, table: str) -> TablePolicy:
    if table not in _table_names(connection):
        raise KeyError(table)
    return TABLE_POLICIES.get(table, TablePolicy())


def _legacy_task_row_scope(connection: sqlite3.Connection, table: str) -> str:
    scope = _LEGACY_TASK_ROWS.get(table)
    if scope is not None and any(row["name"] == "authoring_mode" for row in connection.execute("PRAGMA table_info(flows)")):
        return scope
    return "1"


def _quoted_identifier(value: str) -> str:
    escaped = value.replace('"', '""')
    return f'"{escaped}"'


def _primary_keys(connection: sqlite3.Connection, table: str) -> list[str]:
    rows = connection.execute(f"PRAGMA table_info({_quoted_identifier(table)})").fetchall()
    return [row["name"] for row in sorted(rows, key=lambda row: row["pk"]) if row["pk"]]


def _redact_row(row: dict[str, Any]) -> dict[str, Any]:
    return {
        key: REDACTED_VALUE if key in SENSITIVE_COLUMNS and value is not None else value
        for key, value in row.items()
    }


def _backup_database() -> None:
    from app.core.extension_migration import backup_application_state
    backup_application_state()
