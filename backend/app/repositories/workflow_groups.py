import json
import sqlite3
import uuid

from app.core.database import get_connection
from app.services.security import utc_now_iso


class WorkflowGroupConflictError(ValueError):
    pass


Owner = int | str | dict[str, object]


def _owner_scope(alias: str, owner: Owner) -> tuple[str, tuple[object, ...]]:
    if isinstance(owner, dict) and owner.get("userId") and owner.get("userGeneration"):
        legacy = owner.get("userId") if owner.get("accountType") == "student" else owner.get("accountId", owner.get("id"))
        return (
            f"(({alias}.owner_user_id=? AND {alias}.owner_user_generation=?) "
            f"OR ({alias}.owner_user_id IS NULL AND {alias}.owner_teacher_id=?))",
            (owner["userId"], owner["userGeneration"], legacy),
        )
    if isinstance(owner, dict):
        owner = owner.get("accountId", owner.get("id"))
    if isinstance(owner, str):
        return "{0}.owner_user_id=? AND {0}.owner_user_generation IS NULL".format(alias), (owner,)
    return f"{alias}.owner_user_id IS NULL AND {alias}.owner_teacher_id=?", (owner,)


def _legacy_owner(owner: Owner) -> str:
    value = owner.get("accountId", owner.get("id")) if isinstance(owner, dict) else owner
    return str(value)


def _flow_scope(owner: Owner) -> tuple[str, tuple[object, ...]]:
    if isinstance(owner, dict) and owner.get("userId") and owner.get("userGeneration"):
        legacy = owner.get("userId") if owner.get("accountType") == "student" else owner.get("accountId", owner.get("id"))
        return (
            "((f.publisher_user_id=? AND f.publisher_user_generation=?) "
            "OR (f.publisher_user_id IS NULL AND f.owner_id=?))",
            (owner["userId"], owner["userGeneration"], str(legacy)),
        )
    if isinstance(owner, dict):
        owner = owner.get("accountId", owner.get("id"))
    return "f.publisher_user_id IS NULL AND f.owner_id=?", (str(owner),)


def _snapshot(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def _group_view(row: sqlite3.Row) -> dict[str, object]:
    return {
        "id": row["id"],
        "name": row["name"],
        "flowCount": int(row["flow_count"]),
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
    }


def _select_group(
    connection: sqlite3.Connection, group_id: str, teacher_id: Owner
) -> sqlite3.Row | None:
    predicate, args = _owner_scope("g", teacher_id)
    return connection.execute(
        f"""
        SELECT g.*, COUNT(f.id) AS flow_count
        FROM flow_groups g
        LEFT JOIN flows f ON f.group_id = g.id AND f.kind = 'normal' AND f.status != 'archived'
        WHERE g.id = ? AND {predicate}
        GROUP BY g.id
        """,
        (group_id, *args),
    ).fetchone()


def require_owned_workflow_group(
    connection: sqlite3.Connection, group_id: str, teacher_id: Owner
) -> sqlite3.Row:
    predicate, args = _owner_scope("flow_groups", teacher_id)
    row = connection.execute(
        f"""SELECT * FROM flow_groups WHERE id = ? AND {predicate}""",
        (group_id, *args),
    ).fetchone()
    if row is None:
        raise KeyError(group_id)
    return row


def list_workflow_groups(teacher_id: Owner) -> list[dict[str, object]]:
    predicate, args = _owner_scope("g", teacher_id)
    with get_connection() as connection:
        rows = connection.execute(
            f"""
            SELECT g.*, COUNT(f.id) AS flow_count
            FROM flow_groups g
            LEFT JOIN flows f ON f.group_id = g.id AND f.kind = 'normal' AND f.status != 'archived'
            WHERE {predicate}
            GROUP BY g.id
            ORDER BY g.created_at, g.id
            """,
            args,
        ).fetchall()
    return [_group_view(row) for row in rows]


def create_workflow_group(name: str, teacher_id: Owner) -> dict[str, object]:
    group_name = name.strip()
    if not group_name or len(group_name) > 60:
        raise ValueError("分组名称不能为空且不能超过 60 个字符")
    group_id = str(uuid.uuid4())
    now = utc_now_iso()
    try:
        with get_connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                """
                INSERT INTO flow_groups
                    (id, owner_teacher_id, owner_user_id, name, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (group_id, teacher_id if isinstance(teacher_id, int) else None,
                 teacher_id.get("userId") if isinstance(teacher_id, dict)
                 else teacher_id if isinstance(teacher_id, str) else None,
                 group_name, now, now),
            )
            if isinstance(teacher_id, dict) and teacher_id.get("userId") and teacher_id.get("userGeneration"):
                connection.execute(
                    """UPDATE flow_groups
                       SET owner_user_id=?, owner_user_generation=?, owner_teacher_id=NULL
                       WHERE id=?""",
                    (teacher_id["userId"], teacher_id["userGeneration"], group_id),
                )
            connection.execute(
                """
                INSERT INTO audit_logs
                    (actor_id, action, entity_type, entity_id, after_data, created_at)
                VALUES (?, 'workflow_group_created', 'workflow_group', ?, ?, ?)
                """,
                (_legacy_owner(teacher_id), group_id, _snapshot({"id": group_id, "name": group_name}), now),
            )
            row = _select_group(connection, group_id, teacher_id)
    except sqlite3.IntegrityError as exc:
        raise WorkflowGroupConflictError("已存在同名分组") from exc
    if row is None:
        raise KeyError(group_id)
    return _group_view(row)


def rename_workflow_group(
    group_id: str, name: str, teacher_id: Owner
) -> dict[str, object]:
    group_name = name.strip()
    if not group_name or len(group_name) > 60:
        raise ValueError("分组名称不能为空且不能超过 60 个字符")
    now = utc_now_iso()
    try:
        with get_connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            current = require_owned_workflow_group(connection, group_id, teacher_id)
            if current["name"] != group_name:
                connection.execute(
                    "UPDATE flow_groups SET name = ?, updated_at = ? WHERE id = ?",
                    (group_name, now, group_id),
                )
                connection.execute(
                    """
                    INSERT INTO audit_logs
                        (actor_id, action, entity_type, entity_id,
                         before_data, after_data, created_at)
                    VALUES (?, 'workflow_group_renamed', 'workflow_group', ?, ?, ?, ?)
                    """,
                    (
                        _legacy_owner(teacher_id),
                        group_id,
                        _snapshot({"name": current["name"]}),
                        _snapshot({"name": group_name}),
                        now,
                    ),
                )
            row = _select_group(connection, group_id, teacher_id)
    except sqlite3.IntegrityError as exc:
        raise WorkflowGroupConflictError("已存在同名分组") from exc
    if row is None:
        raise KeyError(group_id)
    return _group_view(row)


def delete_workflow_group(group_id: str, teacher_id: Owner) -> None:
    now = utc_now_iso()
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        group = require_owned_workflow_group(connection, group_id, teacher_id)
        flow_count = connection.execute(
            "SELECT COUNT(*) AS count FROM flows WHERE group_id = ?",
            (group_id,),
        ).fetchone()["count"]
        if flow_count:
            raise WorkflowGroupConflictError("组内有流程，不能删除")
        connection.execute("DELETE FROM flow_groups WHERE id = ?", (group_id,))
        connection.execute(
            """
            INSERT INTO audit_logs
                (actor_id, action, entity_type, entity_id, before_data, created_at)
            VALUES (?, 'workflow_group_deleted', 'workflow_group', ?, ?, ?)
            """,
            (_legacy_owner(teacher_id), group_id, _snapshot({"id": group_id, "name": group["name"]}), now),
        )


def move_flow_to_group(
    flow_id: str, group_id: str | None, teacher_id: Owner
) -> dict[str, object]:
    now = utc_now_iso()
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        flow_predicate, flow_args = _flow_scope(teacher_id)
        flow = connection.execute(
            f"""
            SELECT id, group_id FROM flows
            WHERE id = ? AND {flow_predicate} AND kind = 'normal' AND status != 'archived'
            """,
            (flow_id, *flow_args),
        ).fetchone()
        if flow is None:
            raise KeyError(flow_id)
        if group_id is not None:
            require_owned_workflow_group(connection, group_id, teacher_id)
        if flow["group_id"] != group_id:
            connection.execute(
                "UPDATE flows SET group_id = ?, updated_at = ? WHERE id = ?",
                (group_id, now, flow_id),
            )
            connection.execute(
                """
                INSERT INTO audit_logs
                    (actor_id, action, entity_type, entity_id,
                     before_data, after_data, created_at)
                VALUES (?, 'workflow_group_moved', 'flow_group', ?, ?, ?, ?)
                """,
                (
                    _legacy_owner(teacher_id),
                    flow_id,
                    _snapshot({"previousGroupId": flow["group_id"]}),
                    _snapshot({"groupId": group_id}),
                    now,
                ),
            )
    from app.repositories.workflows import get_flow

    return get_flow(flow_id, _legacy_owner(teacher_id))
