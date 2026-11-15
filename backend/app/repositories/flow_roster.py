import json
import sqlite3
import uuid
from typing import Any

from app.core.database import get_connection
from app.services.security import utc_now_iso
from app.services.task_sequence_capture import capture_roster_changes


class RosterValidationError(ValueError):
    pass


class RosterAccessError(PermissionError):
    pass


def assert_student_roster_access(
    connection: sqlite3.Connection, flow_id: str, student_id: int
) -> None:
    preview = connection.execute(
        """
        SELECT 1
        FROM student_accounts a
        JOIN flow_preview_sessions p ON p.preview_student_account_id = a.id
        JOIN flows f ON f.id = p.flow_id
        WHERE a.id = ? AND p.flow_id = ? AND a.account_kind = 'preview'
          AND a.preview_owner_teacher_id = p.teacher_account_id
          AND f.owner_id = CAST(p.teacher_account_id AS TEXT)
          AND p.status = 'active' AND p.expires_at > ?
        LIMIT 1
        """,
        (student_id, flow_id, utc_now_iso()),
    ).fetchone()
    if preview is not None:
        return
    row = connection.execute(
        """
        SELECT 1
        FROM student_accounts a
        JOIN flow_roster_entries r
          ON r.student_no = a.student_no AND r.name = a.name
        WHERE a.id = ? AND r.flow_id = ? AND r.status = 'active'
        LIMIT 1
        """,
        (student_id, flow_id),
    ).fetchone()
    if row is None:
        raise RosterAccessError("你不在该流程的有效学生名单中")


def _ensure_owned_flow(
    connection: sqlite3.Connection, flow_id: str, teacher_id: int
) -> None:
    row = connection.execute(
        "SELECT 1 FROM flows WHERE id = ? AND owner_id = ? AND kind = 'normal'",
        (flow_id, str(teacher_id)),
    ).fetchone()
    if row is None:
        raise KeyError(flow_id)


def _roster_payload(connection: sqlite3.Connection, flow_id: str) -> dict[str, object]:
    rows = connection.execute(
        """
        SELECT id, student_no, name, status, created_at, updated_at
        FROM flow_roster_entries
        WHERE flow_id = ?
        ORDER BY CASE status WHEN 'active' THEN 0 ELSE 1 END, student_no
        """,
        (flow_id,),
    ).fetchall()
    entries = [
        {
            "id": row["id"],
            "studentNo": row["student_no"],
            "name": row["name"],
            "status": row["status"],
            "createdAt": row["created_at"],
            "updatedAt": row["updated_at"],
        }
        for row in rows
    ]
    return {
        "entries": entries,
        "activeCount": sum(entry["status"] == "active" for entry in entries),
        "revokedCount": sum(entry["status"] == "revoked" for entry in entries),
    }


def list_roster(flow_id: str, teacher_id: int) -> dict[str, object]:
    with get_connection() as connection:
        _ensure_owned_flow(connection, flow_id, teacher_id)
        return _roster_payload(connection, flow_id)


_CLASS_STUDENTS = """
    FROM registration_allowlist a
    JOIN student_accounts s ON s.student_no = a.student_no AND s.name = a.name
    WHERE s.status = 'active' AND s.account_kind = 'normal'
      AND trim(a.class_name) <> ''
"""


def _roster_classes(connection: sqlite3.Connection) -> list[dict[str, object]]:
    return [dict(row) for row in connection.execute(
        "SELECT trim(a.class_name) AS className, count(DISTINCT s.id) AS studentCount "
        + _CLASS_STUDENTS + " GROUP BY trim(a.class_name) ORDER BY className"
    ).fetchall()]


def list_roster_classes(flow_id: str, teacher_id: int) -> dict[str, object]:
    with get_connection() as connection:
        _ensure_owned_flow(connection, flow_id, teacher_id)
        return {"classes": _roster_classes(connection)}


def import_class_roster(
    flow_id: str, teacher_id: int, class_names: list[str]
) -> dict[str, object]:
    if not 1 <= len(class_names) <= 100:
        raise RosterValidationError("每次请选择 1–100 个班级")
    classes = sorted({name.strip() for name in class_names})
    if any(not name or len(name) > 128 for name in classes):
        raise RosterValidationError("班级名称不能为空且不能超过 128 个字符")
    return _import_roster(flow_id, teacher_id, [], "系统班级选择", class_names=classes)


def _normalize_entries(entries: list[dict[str, Any]]) -> list[dict[str, str]]:
    by_student_no: dict[str, str] = {}
    for entry in entries:
        student_no = str(entry.get("studentNo", "")).strip()
        name = str(entry.get("name", "")).strip()
        if not student_no or not name:
            raise RosterValidationError("姓名和学号不能为空")
        existing_name = by_student_no.get(student_no)
        if existing_name is not None and existing_name != name:
            raise RosterValidationError(f"学号 {student_no} 在导入名单中对应多个姓名")
        by_student_no[student_no] = name
    return [
        {"studentNo": student_no, "name": name}
        for student_no, name in by_student_no.items()
    ]


def import_roster(
    flow_id: str,
    teacher_id: int,
    entries: list[dict[str, Any]],
    source_file_name: str,
) -> dict[str, object]:
    return _import_roster(flow_id, teacher_id, entries, source_file_name)


def _import_roster(
    flow_id: str,
    teacher_id: int,
    entries: list[dict[str, Any]],
    source_file_name: str,
    *,
    class_names: list[str] | None = None,
) -> dict[str, object]:
    operation_id = uuid.uuid4().hex
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        result, changes = import_roster_transaction(
            connection, flow_id, teacher_id, entries, source_file_name, class_names=class_names,
        )
    capture_roster_changes(flow_id, teacher_id, operation_id, changes)
    return result


def import_roster_transaction(
    connection: sqlite3.Connection, flow_id: str, teacher_id: int,
    entries: list[dict[str, Any]], source_file_name: str,
    *, class_names: list[str] | None = None,
) -> tuple[dict[str, object], list[dict[str, Any]]]:
    """Use existing roster rules inside a caller-owned SQL transaction.

    Callers capture the returned changes only after their transaction commits.
    """
    now = utc_now_iso()
    summary = {"added": 0, "restored": 0, "updated": 0}
    changes = []
    _ensure_owned_flow(connection, flow_id, teacher_id)
    if class_names is not None:
        available = {item["className"] for item in _roster_classes(connection)}
        if not set(class_names).issubset(available):
            raise RosterValidationError("所选班级已无有效学生，请刷新班级列表后重新选择")
        placeholders = ",".join("?" for _ in class_names)
        rows = connection.execute(
            "SELECT DISTINCT s.student_no AS studentNo, s.name " + _CLASS_STUDENTS
            + f" AND trim(a.class_name) IN ({placeholders}) ORDER BY studentNo LIMIT 5001",
            class_names,
        ).fetchall()
        if len(rows) > 5000:
            raise RosterValidationError("每次最多添加 5000 名学生，请减少所选班级")
        entries = [dict(row) for row in rows]
    normalized = _normalize_entries(entries)
    for entry in normalized:
        existing = connection.execute(
            """
            SELECT * FROM flow_roster_entries
            WHERE flow_id = ? AND student_no = ?
            """,
            (flow_id, entry["studentNo"]),
        ).fetchone()
        if existing is None:
            connection.execute(
                """
                INSERT INTO flow_roster_entries
                    (flow_id, student_no, name, status, created_at, updated_at, updated_by)
                VALUES (?, ?, ?, 'active', ?, ?, ?)
                """,
                (
                    flow_id,
                    entry["studentNo"],
                    entry["name"],
                    now,
                    now,
                    str(teacher_id),
                ),
            )
            summary["added"] += 1
            after = connection.execute("SELECT * FROM flow_roster_entries WHERE flow_id=? AND student_no=?", (flow_id, entry["studentNo"])).fetchone()
            changes.append({"before": None, "after": dict(after)})
            continue
        if existing["status"] == "revoked":
            summary["restored"] += 1
        elif existing["name"] != entry["name"]:
            summary["updated"] += 1
        connection.execute(
            """
            UPDATE flow_roster_entries
            SET name = ?, status = 'active', updated_at = ?, updated_by = ?
            WHERE id = ?
            """,
            (entry["name"], now, str(teacher_id), existing["id"]),
        )
        after = connection.execute("SELECT * FROM flow_roster_entries WHERE id=?", (existing["id"],)).fetchone()
        changes.append({"before": dict(existing), "after": dict(after)})
    connection.execute(
        """
        INSERT INTO audit_logs
            (actor_id, action, entity_type, entity_id, after_data, created_at)
        VALUES (?, 'roster_import', 'flow_roster', ?, ?, ?)
        """,
        (
            str(teacher_id),
            flow_id,
            json.dumps(
                {**summary, "sourceFileName": source_file_name.strip(),
                 **({"sourceClasses": class_names} if class_names is not None else {})},
                ensure_ascii=False,
                sort_keys=True,
            ),
            now,
        ),
    )
    result = _roster_payload(connection, flow_id)
    return {**result, "summary": summary}, changes


def revoke_roster_entry(flow_id: str, entry_id: int, teacher_id: int) -> dict[str, object]:
    return revoke_roster_entries(flow_id, [entry_id], teacher_id)


def revoke_roster_entries(flow_id: str, entry_ids: list[int], teacher_id: int) -> dict[str, object]:
    if not entry_ids or len(entry_ids) > 5000:
        raise RosterValidationError("每次请选择 1–5000 名学生")
    now = utc_now_iso()
    changes = []
    operation_id = uuid.uuid4().hex
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        _ensure_owned_flow(connection, flow_id, teacher_id)
        for entry_id in dict.fromkeys(entry_ids):
            existing = connection.execute(
                """
                SELECT * FROM flow_roster_entries
                WHERE id = ? AND flow_id = ?
                """,
                (entry_id, flow_id),
            ).fetchone()
            if existing is None:
                raise KeyError(entry_id)
            if existing["status"] != "revoked":
                connection.execute(
                    """
                    UPDATE flow_roster_entries
                    SET status = 'revoked', updated_at = ?, updated_by = ?
                    WHERE id = ?
                    """,
                    (now, str(teacher_id), entry_id),
                )
                after = connection.execute("SELECT * FROM flow_roster_entries WHERE id=?", (entry_id,)).fetchone()
                changes.append({"before": dict(existing), "after": dict(after)})
                connection.execute(
                    """
                    INSERT INTO audit_logs
                        (actor_id, action, entity_type, entity_id, before_data, after_data, created_at)
                    VALUES (?, 'roster_revoke', 'flow_roster', ?, ?, ?, ?)
                    """,
                    (
                        str(teacher_id),
                        f"{flow_id}:{entry_id}",
                        json.dumps({key: existing[key] for key in ("student_no", "name", "status")}, ensure_ascii=False, sort_keys=True),
                        json.dumps(
                            {
                                "name": existing["name"],
                                "status": "revoked",
                                "student_no": existing["student_no"],
                            },
                            ensure_ascii=False,
                            sort_keys=True,
                        ),
                        now,
                    ),
                )
        result = _roster_payload(connection, flow_id)
    capture_roster_changes(flow_id, teacher_id, operation_id, changes)
    return result
