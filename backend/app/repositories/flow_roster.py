import json
import sqlite3
import uuid
from typing import Any

from app.core.database import get_connection
from app.core.extension_state import subject_key
from app.services.user_identity import ensure_account_mapping
from app.services.security import utc_now_iso
from app.services.task_sequence_capture import capture_roster_changes


class RosterValidationError(ValueError):
    pass


class RosterAccessError(PermissionError):
    pass


Owner = int | str | dict[str, object]


def _owner_scope(alias: str, owner: Owner) -> tuple[str, tuple[object, ...]]:
    if isinstance(owner, dict) and owner.get("userId") and owner.get("userGeneration"):
        legacy = owner.get("userId") if owner.get("accountType") == "student" else owner.get("accountId", owner.get("id"))
        return (
            f"(({alias}.publisher_user_id=? AND {alias}.publisher_user_generation=?) "
            f"OR ({alias}.publisher_user_id IS NULL AND {alias}.owner_id=?))",
            (owner["userId"], owner["userGeneration"], str(legacy)),
        )
    if isinstance(owner, dict):
        owner = owner.get("accountId", owner.get("id"))
    return f"{alias}.publisher_user_id IS NULL AND {alias}.owner_id=?", (str(owner),)


def _legacy_owner(owner: Owner) -> str:
    value = owner.get("accountId", owner.get("id")) if isinstance(owner, dict) else owner
    return str(value)


def student_roster_match_sql(roster: str = "r", account: str = "a") -> str:
    """Match a roster row to its original student or stable unified identity.

    Aliases are fixed SQL identifiers supplied by repository code.
    """
    return f"""(({roster}.binding_state='legacy'
        AND {roster}.student_no={account}.student_no AND {roster}.name={account}.name)
        OR ({roster}.binding_state='bound'
        AND {roster}.receiver_user_id={account}.user_id
        AND {roster}.receiver_user_generation={account}.user_generation))"""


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
          AND (
              (p.preview_owner_user_id IS NOT NULL
               AND f.publisher_user_id = p.preview_owner_user_id
               AND f.publisher_user_generation = p.preview_owner_user_generation)
              OR
              (p.preview_owner_user_id IS NULL
               AND f.owner_id = CAST(p.teacher_account_id AS TEXT))
          )
          AND p.status = 'active' AND p.expires_at > ?
        LIMIT 1
        """,
        (student_id, flow_id, utc_now_iso()),
    ).fetchone()
    if preview is not None:
        return
    row = connection.execute(
        f"""
        SELECT 1
        FROM student_accounts a
        JOIN flow_roster_entries r ON {student_roster_match_sql()}
        JOIN flows f ON f.id=r.flow_id AND f.authoring_mode='legacy'
        WHERE a.id = ? AND r.flow_id = ? AND r.status = 'active'
        LIMIT 1
        """,
        (student_id, flow_id),
    ).fetchone()
    if row is None:
        raise RosterAccessError("你不在该流程的有效学生名单中")


def bind_legacy_student_roster(connection: sqlite3.Connection, account) -> None:
    """Move verified rows into the stable receiver key and retain roster entry IDs."""
    if (account["account_kind"] != "normal" or account["status"] != "active"
            or not account["user_id"] or not account["user_generation"]):
        return
    assignments = connection.execute(
        """SELECT r.id,r.receiver_user_id,r.receiver_user_generation
           FROM flow_roster_entries r JOIN flows f ON f.id=r.flow_id
           WHERE f.kind='normal' AND f.authoring_mode='legacy' AND r.binding_state='legacy'
             AND r.student_no=? AND r.name=?""",
        (account["student_no"], account["name"]),
    ).fetchall()
    now = utc_now_iso()
    for row in assignments:
        if row["receiver_user_id"] and (
            row["receiver_user_id"], row["receiver_user_generation"]
        ) != (account["user_id"], account["user_generation"]):
            raise RosterValidationError("流程名单的账号归属有冲突，请先核对账号")
        connection.execute(
            """UPDATE flow_roster_entries
               SET student_no=NULL, receiver_user_id=?, receiver_user_generation=?,
                   binding_state='bound', assignment_revision=assignment_revision+1, updated_at=?
               WHERE id=? AND binding_state='legacy'""",
            (account["user_id"], account["user_generation"], now, row["id"]),
        )
    connection.execute(
        """UPDATE flow_instances
           SET assignment_id=(
                 SELECT r.id FROM flow_roster_entries r JOIN flow_versions v ON v.flow_id=r.flow_id
                  WHERE v.id=flow_instances.flow_version_id
                    AND r.binding_state='bound' AND r.receiver_user_id=?
                    AND r.receiver_user_generation=? LIMIT 1),
               receiver_user_id=?, receiver_user_generation=?
           WHERE student_account_id=? AND assignment_id IS NULL AND EXISTS (
                 SELECT 1 FROM flow_roster_entries r JOIN flow_versions v ON v.flow_id=r.flow_id
                  WHERE v.id=flow_instances.flow_version_id
                    AND r.binding_state='bound' AND r.receiver_user_id=?
                    AND r.receiver_user_generation=?)""",
        (account["user_id"], account["user_generation"], account["user_id"], account["user_generation"],
         account["id"], account["user_id"], account["user_generation"]),
    )


def _ensure_owned_flow(
    connection: sqlite3.Connection, flow_id: str, teacher_id: Owner
) -> sqlite3.Row:
    predicate, args = _owner_scope("f", teacher_id)
    row = connection.execute(
        f"SELECT * FROM flows f WHERE f.id = ? AND {predicate} AND f.kind = 'normal'",
        (flow_id, *args),
    ).fetchone()
    if row is None:
        raise KeyError(flow_id)
    return row


def _roster_payload(connection: sqlite3.Connection, flow_id: str) -> dict[str, object]:
    rows = connection.execute(
        f"""
        SELECT r.id, COALESCE(r.student_no, a.student_no) AS student_no,
               r.name, r.status, r.created_at, r.updated_at,
               r.binding_state, t.employee_no
        FROM flow_roster_entries r
        LEFT JOIN student_accounts a ON r.binding_state='bound'
             AND a.account_kind='normal' AND {student_roster_match_sql()}
        LEFT JOIN teacher_accounts t ON t.user_id = r.receiver_user_id
             AND t.user_generation = r.receiver_user_generation
        WHERE r.flow_id = ?
        ORDER BY CASE r.status WHEN 'active' THEN 0 ELSE 1 END, r.student_no, r.id
        """,
        (flow_id,),
    ).fetchall()
    entries = [
        {
            "id": row["id"],
            "studentNo": row["student_no"] or row["employee_no"] or "",
            **({"accountType": "teacher"} if row["binding_state"] == "bound" and row["employee_no"] else {}),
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


def list_roster(flow_id: str, teacher_id: Owner) -> dict[str, object]:
    with get_connection() as connection:
        _ensure_owned_flow(connection, flow_id, teacher_id)
        return _roster_payload(connection, flow_id)


def search_roster_teachers(flow_id: str, owner: Owner, query: str) -> list[dict]:
    with get_connection() as db:
        _ensure_owned_flow(db, flow_id, owner)
        return [
            {"id": row["id"], "name": row["name"], "accountHint": row["employee_no"][-4:]}
            for row in db.execute(
                """SELECT id,name,employee_no FROM teacher_accounts WHERE status='active'
                   AND (name=? OR employee_no=?) ORDER BY id LIMIT 25""",
                (query, query),
            )
        ]


def add_roster_teachers(flow_id: str, owner: Owner, teacher_ids: list[int]) -> dict:
    # Resolve persistent account generations before taking the business write lock.
    with get_connection() as db:
        _ensure_owned_flow(db, flow_id, owner)
        subjects = {}
        for account_id in dict.fromkeys(teacher_ids):
            try:
                subjects[account_id] = subject_key("teacher", account_id, db)
            except ValueError as exc:
                raise RosterValidationError("所选教师账号已失效，请重新选择") from exc
    mappings = {
        account_id: ensure_account_mapping("teacher", account_id, subject)
        for account_id, subject in subjects.items()
    }
    with get_connection() as db:
        db.execute("BEGIN IMMEDIATE")
        flow = _ensure_owned_flow(db, flow_id, owner)
        if flow["status"] == "archived" or flow["authoring_mode"] != "legacy":
            raise RosterValidationError("当前流程无法添加接收人")
        now = utc_now_iso()
        for account_id, mapping in mappings.items():
            row = db.execute(
                """SELECT name FROM teacher_accounts WHERE id=? AND status='active'
                   AND user_id=? AND user_generation=?""",
                (account_id, mapping["userId"], mapping["userGeneration"]),
            ).fetchone()
            if row is None:
                raise RosterValidationError("所选教师账号已失效，请重新选择")
            db.execute(
                """INSERT INTO flow_roster_entries
                       (flow_id, name, created_at, updated_at, updated_by, receiver_user_id,
                        receiver_user_generation, binding_state, received_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, 'bound', ?)
                   ON CONFLICT(flow_id, receiver_user_id, receiver_user_generation)
                     WHERE binding_state='bound' DO UPDATE SET
                       name=excluded.name, status='active', updated_at=excluded.updated_at,
                       updated_by=excluded.updated_by, received_at=excluded.received_at,
                       assignment_revision=flow_roster_entries.assignment_revision+1
                     WHERE flow_roster_entries.status='revoked'""",
                (flow_id, row["name"], now, now, _legacy_owner(owner), mapping["userId"], mapping["userGeneration"], now),
            )
        return _roster_payload(db, flow_id)


def roster_visibility(flow_id: str, owner: Owner, visibility: str | None = None) -> str:
    with get_connection() as db:
        if visibility is not None:
            db.execute("BEGIN IMMEDIATE")
        flow = _ensure_owned_flow(db, flow_id, owner)
        if flow["authoring_mode"] != "legacy" or flow["status"] == "archived":
            raise KeyError(flow_id)
        if visibility is None or visibility == flow["visibility"]:
            return flow["visibility"]
        db.execute(
            """UPDATE flows SET visibility=?, visibility_org_ids_json='[]', include_descendants=0,
                                acl_revision=acl_revision+1 WHERE id=?""",
            (visibility, flow_id),
        )
        return visibility


def list_discoverable_flows(owner: Owner, offset: int, limit: int) -> list[dict]:
    with get_connection() as db:
        if isinstance(owner, dict) and owner.get("userId") and owner.get("userGeneration"):
            predicate, owner_args = _owner_scope("f", owner)
            return [dict(row) for row in db.execute(
                f"""SELECT f.id, f.name, f.description, v.published_at AS publishedAt,
                          CASE WHEN r.id IS NULL THEN 0 ELSE 1 END AS assigned
                   FROM flows f
                   JOIN flow_versions v ON v.id = (
                       SELECT id FROM flow_versions WHERE flow_id=f.id AND status='published'
                       ORDER BY version_no DESC LIMIT 1
                   )
                   LEFT JOIN flow_roster_entries r ON r.flow_id=f.id
                     AND r.binding_state='bound' AND r.status='active'
                     AND r.receiver_user_id=? AND r.receiver_user_generation=?
                   WHERE f.kind='normal' AND f.authoring_mode='legacy' AND f.status='published'
                     AND NOT ({predicate})
                     AND (f.visibility='authenticated' OR r.id IS NOT NULL)
                   ORDER BY v.published_at DESC, f.id LIMIT ? OFFSET ?""",
                (owner["userId"], owner["userGeneration"], *owner_args, limit, offset),
            )]
        legacy_owner = _legacy_owner(owner)
        return [dict(row) for row in db.execute(
            """SELECT f.id, f.name, f.description, v.published_at AS publishedAt,
                      CASE WHEN r.id IS NULL THEN 0 ELSE 1 END AS assigned
               FROM flows f
               JOIN flow_versions v ON v.id = (
                   SELECT id FROM flow_versions WHERE flow_id=f.id AND status='published'
                   ORDER BY version_no DESC LIMIT 1
               )
               LEFT JOIN teacher_accounts t ON CAST(t.id AS TEXT)=? AND t.status='active'
               LEFT JOIN flow_roster_entries r ON r.flow_id=f.id AND r.binding_state='bound'
                 AND r.status='active' AND r.receiver_user_id=t.user_id
                 AND r.receiver_user_generation=t.user_generation
               WHERE f.kind='normal' AND f.authoring_mode='legacy' AND f.status='published'
                 AND f.owner_id<>? AND (f.visibility='authenticated' OR r.id IS NOT NULL)
               ORDER BY v.published_at DESC, f.id LIMIT ? OFFSET ?""",
            (legacy_owner, legacy_owner, limit, offset),
        )]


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


def list_roster_classes(flow_id: str, teacher_id: Owner) -> dict[str, object]:
    with get_connection() as connection:
        _ensure_owned_flow(connection, flow_id, teacher_id)
        return {"classes": _roster_classes(connection)}


def import_class_roster(
    flow_id: str, teacher_id: Owner, class_names: list[str]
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
    teacher_id: Owner,
    entries: list[dict[str, Any]],
    source_file_name: str,
) -> dict[str, object]:
    return _import_roster(flow_id, teacher_id, entries, source_file_name)


def _import_roster(
    flow_id: str,
    teacher_id: Owner,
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
    capture_roster_changes(flow_id, _legacy_owner(teacher_id), operation_id, changes)
    return result


def import_roster_transaction(
    connection: sqlite3.Connection, flow_id: str, teacher_id: Owner,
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
        account = connection.execute(
            """SELECT * FROM student_accounts WHERE student_no=? AND name=? AND account_kind='normal'
               AND status='active' AND user_id IS NOT NULL AND user_generation IS NOT NULL""",
            (entry["studentNo"], entry["name"]),
        ).fetchone()
        existing = connection.execute(
            """
            SELECT * FROM flow_roster_entries
            WHERE flow_id = ? AND (student_no = ? OR
                (binding_state='bound' AND receiver_user_id=? AND receiver_user_generation=?))
            ORDER BY binding_state='bound' DESC
            """,
            (flow_id, entry["studentNo"], account["user_id"] if account else None,
             account["user_generation"] if account else None),
        ).fetchone()
        if existing is None:
            roster_id = connection.execute(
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
                    _legacy_owner(teacher_id),
                ),
            ).lastrowid
            summary["added"] += 1
            if account is not None:
                bind_legacy_student_roster(connection, account)
            after = connection.execute("SELECT * FROM flow_roster_entries WHERE id=?", (roster_id,)).fetchone()
            changes.append({"before": None, "after": dict(after)})
            continue
        if existing["status"] == "revoked":
            summary["restored"] += 1
        elif existing["name"] != entry["name"]:
            summary["updated"] += 1
        connection.execute(
            """
            UPDATE flow_roster_entries
            SET name = ?, status = 'active', updated_at = ?, updated_by = ?,
                assignment_revision=assignment_revision + (status='revoked' AND binding_state='bound')
            WHERE id = ?
            """,
            (entry["name"], now, _legacy_owner(teacher_id), existing["id"]),
        )
        if account is not None and existing["binding_state"] == "legacy":
            bind_legacy_student_roster(connection, account)
        after = connection.execute("SELECT * FROM flow_roster_entries WHERE id=?", (existing["id"],)).fetchone()
        changes.append({"before": dict(existing), "after": dict(after)})
    connection.execute(
        """
        INSERT INTO audit_logs
            (actor_id, action, entity_type, entity_id, after_data, created_at)
        VALUES (?, 'roster_import', 'flow_roster', ?, ?, ?)
        """,
        (
                    _legacy_owner(teacher_id),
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


def revoke_roster_entry(flow_id: str, entry_id: int, teacher_id: Owner) -> dict[str, object]:
    return revoke_roster_entries(flow_id, [entry_id], teacher_id)


def revoke_roster_entries(flow_id: str, entry_ids: list[int], teacher_id: Owner) -> dict[str, object]:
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
                    SET status = 'revoked',
                        assignment_revision = assignment_revision + (binding_state = 'bound'),
                        updated_at = ?, updated_by = ?
                    WHERE id = ?
                    """,
                    (now, _legacy_owner(teacher_id), entry_id),
                )
                after = connection.execute("SELECT * FROM flow_roster_entries WHERE id=?", (entry_id,)).fetchone()
                changes.append({"before": dict(existing), "after": dict(after)})
                if (
                    existing["binding_state"] == "bound"
                    and existing["receiver_user_id"]
                    and existing["receiver_user_generation"]
                ):
                    # Keep legacy roster editing compatible while emitting the
                    # same revocation fence used by unified task assignments.
                    from app.repositories.private_tasks import record_task_event

                    flow = connection.execute(
                        "UPDATE flows SET acl_revision=acl_revision+1,updated_at=? WHERE id=? RETURNING *",
                        (now, flow_id),
                    ).fetchone()
                    version = connection.execute(
                        """SELECT id FROM flow_versions
                           WHERE flow_id=? AND status='published'
                           ORDER BY version_no DESC LIMIT 1""",
                        (flow_id,),
                    ).fetchone()
                    if isinstance(teacher_id, dict) and teacher_id.get("userId") and teacher_id.get("userGeneration"):
                        publisher = {
                            "user_id": teacher_id["userId"],
                            "user_generation": teacher_id["userGeneration"],
                        }
                    else:
                        publisher = connection.execute(
                            "SELECT user_id,user_generation FROM teacher_accounts WHERE id=?",
                            (_legacy_owner(teacher_id),),
                        ).fetchone()
                    if flow is not None and version is not None and publisher is not None and publisher["user_id"]:
                        record_task_event(
                            connection,
                            {"userId": publisher["user_id"], "userGeneration": publisher["user_generation"]},
                            (existing["receiver_user_id"], existing["receiver_user_generation"]),
                            flow,
                            "task.access_revoked",
                            operation=f"roster-revoke:{operation_id}:{entry_id}",
                            version_id=version["id"],
                            now=now,
                            assignment=after,
                        )
                connection.execute(
                    """
                    INSERT INTO audit_logs
                        (actor_id, action, entity_type, entity_id, before_data, after_data, created_at)
                    VALUES (?, 'roster_revoke', 'flow_roster', ?, ?, ?, ?)
                    """,
                    (
                        _legacy_owner(teacher_id),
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
    capture_roster_changes(flow_id, _legacy_owner(teacher_id), operation_id, changes)
    return result
