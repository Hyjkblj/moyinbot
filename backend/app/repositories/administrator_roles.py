"""One administrator role, granted explicitly to a canonical user generation."""
import json
from contextlib import closing

from fastapi import HTTPException

from app.core.database import get_connection


def initialize(connection):
    connection.execute("""CREATE TABLE IF NOT EXISTS user_administrator_roles (
        user_id TEXT NOT NULL,user_generation TEXT NOT NULL,
        granted_by TEXT NOT NULL,created_at TEXT NOT NULL,
        PRIMARY KEY(user_id,user_generation))""")


def preserve_bootstrap_grant(connection, kind, row):
    """Materialize only an already designated bootstrap administrator."""
    if kind != "teacher" or row["role"] != "super_admin":
        return
    if not row["user_id"] or not row["user_generation"]:
        return
    from app.services.security import utc_now_iso

    initialize(connection)
    now = utc_now_iso()
    result = connection.execute(
        "INSERT OR IGNORE INTO user_administrator_roles VALUES (?,?,?,?)",
        (row["user_id"], row["user_generation"], "system:bootstrap", now),
    )
    if result.rowcount:
        connection.execute(
            "INSERT INTO audit_logs(actor_id,action,entity_type,entity_id,after_data,created_at) "
            "VALUES ('system:bootstrap','administrator_bootstrap_mapped','user',?,?,?)",
            (row["user_id"], json.dumps({"userId": row["user_id"], "userGeneration": row["user_generation"],
                                       "role": "administrator"}), now),
        )


def is_administrator(kind, row, connection=None):
    # Bootstrap representation remains an internal compatibility detail.
    if kind == "teacher" and row["role"] == "super_admin":
        return True
    columns = set(row.keys())
    if "user_id" not in columns or not row["user_id"] or not row["user_generation"]:
        return False
    own = connection is None
    db = connection or get_connection()
    try:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='user_administrator_roles'").fetchone():
            return False
        return db.execute("SELECT 1 FROM user_administrator_roles WHERE user_id=? AND user_generation=?",
                          (row["user_id"], row["user_generation"])).fetchone() is not None
    finally:
        if own:
            db.close()


def administrator_grant_revision(connection, kind, row):
    """Identify the current role grant, so revoke/regrant cannot revive Bot grants."""
    if kind == "teacher" and row["role"] == "super_admin":
        from app.core.extension_state import subject_key

        return "bootstrap:" + subject_key(kind, row["id"], connection=connection)
    if not is_administrator(kind, row, connection):
        return None
    grant = connection.execute(
        "SELECT created_at FROM user_administrator_roles WHERE user_id=? AND user_generation=?",
        (row["user_id"], row["user_generation"]),
    ).fetchone()
    return str(grant["created_at"]) if grant else None


def management_actor(connection, record, capability="account.manage"):
    """Recheck the selected password credential inside the write snapshot."""
    from app.services.user_identity import recheck_user_session, require_management_capability

    context = require_management_capability(recheck_user_session(connection, record), capability)
    return f"user:{context['userId']}:{context['userGeneration']}"


def set_role(actor_record, user_id, generation, role):
    from app.services.security import utc_now_iso

    if role not in {"administrator", "user"}:
        raise HTTPException(422, "管理身份无效")
    with closing(get_connection()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        actor = management_actor(db, actor_record)
        kind, row = target_account(db, user_id, generation)
        if role == "administrator" and row["status"] != "active":
            raise HTTPException(409, "只能向有效用户授予管理员身份")
        if role == "user" and kind == "teacher" and row["role"] == "super_admin":
            raise HTTPException(409, "初始化管理员受到保护")
        before = "administrator" if is_administrator(kind, row, db) else "user"
        if role == "administrator":
            db.execute("INSERT OR IGNORE INTO user_administrator_roles VALUES (?,?,?,?)",
                       (user_id, generation, actor, utc_now_iso()))
        else:
            db.execute("DELETE FROM user_administrator_roles WHERE user_id=? AND user_generation=?", (user_id, generation))
        db.execute("INSERT INTO audit_logs(actor_id,action,entity_type,entity_id,before_data,after_data,created_at) "
                   "VALUES (?,'administrator_role_changed','user',?,?,?,?)", (actor, user_id,
                   json.dumps({"userId": user_id, "userGeneration": generation, "role": before}),
                   json.dumps({"userId": user_id, "userGeneration": generation, "role": role}), utc_now_iso()))
    return {"userId": user_id, "userGeneration": generation, "role": role}


def target_account(connection, user_id, generation):
    """Resolve a management target without assuming one physical account table."""
    from app.core.extension_state import StateConflict, subject_key
    from app.repositories import users

    matches = []
    for kind in users.ACCOUNT_TYPES:
        rows = connection.execute(f"SELECT * FROM {kind}_accounts WHERE user_id=? AND user_generation=?",
                                  (user_id, generation)).fetchall()
        matches.extend((kind, row) for row in rows if kind != "student" or row["account_kind"] == "normal")
    if len(matches) != 1:
        raise HTTPException(409, "目标用户或代次已变化，请刷新后重试")
    kind, row = matches[0]
    try:
        users.resolve_mapping(user_id, generation, subject_key(kind, row["id"], connection, allow_inactive=True))
    except (StateConflict, ValueError) as exc:
        raise HTTPException(409, "目标用户映射已失效") from exc
    return kind, row
