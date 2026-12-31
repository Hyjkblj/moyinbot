"""Unified identity mapping persisted by the existing JSON owner."""

from contextlib import closing
from uuid import uuid4

from app.core.database import get_connection
from app.core.extension_state import StateConflict, command, current_state, subject_key

ACCOUNT_TYPES = ("student", "teacher")
ACTIVE_USER_DIRECTORY = """
    SELECT user_id,user_generation,name,student_no AS number,'student' AS account_type
    FROM student_accounts WHERE status='active' AND account_kind='normal'
        AND user_id IS NOT NULL AND user_generation IS NOT NULL
    UNION ALL
    SELECT user_id,user_generation,name,employee_no AS number,'teacher' AS account_type
    FROM teacher_accounts WHERE status='active' AND user_id IS NOT NULL AND user_generation IS NOT NULL
"""


def account_row(connection, account_type: str, account_id: int):
    if account_type not in ACCOUNT_TYPES:
        raise ValueError("未知账号来源")
    return connection.execute(
        f"SELECT * FROM {account_type}_accounts WHERE id = ?", (account_id,)
    ).fetchone()


def resolve_account_id_for_user(user_id: str, user_generation: str, *, account_type: str = "student",
                                connection=None) -> int:
    """Resolve a canonical user pair to its current legacy account row.

    The numeric account id remains a storage compatibility key. Callers that
    have a unified identity must validate both anchors before using it.
    """
    if account_type not in ACCOUNT_TYPES or not isinstance(user_id, str) or not isinstance(user_generation, str):
        raise ValueError("用户主体无效")
    own = connection is None
    db = connection or get_connection()
    try:
        row = db.execute(
            f"SELECT id,status,account_kind FROM {account_type}_accounts "
            "WHERE user_id=? AND user_generation=?",
            (user_id, user_generation),
        ).fetchone()
        if row is None or row["status"] != "active" or (
                account_type == "student" and row["account_kind"] != "normal"):
            raise ValueError("用户主体已失效")
        return int(row["id"])
    finally:
        if own:
            db.close()


@command
def ensure_mapping(account_type: str, account_id: int, expected_subject: str) -> dict:
    with closing(get_connection()) as connection:
        subject = subject_key(account_type, account_id, connection, allow_inactive=True)
        row = account_row(connection, account_type, account_id)
    if subject != expected_subject or (account_type == "student" and row["account_kind"] != "normal"):
        raise StateConflict("账号代次已变更或账号为预览身份")
    tx = current_state()
    alias_key = "userAliases/" + subject.replace(":", "/")
    existing = tx.get(alias_key)
    if existing:
        mapping = tx.get("users/" + existing["userId"])
        if not mapping or mapping != existing:
            raise StateConflict("用户映射记录不一致")
        return mapping
    if row["user_id"] is not None or row["user_generation"] is not None:
        # An accepted invitation reserves a canonical pair before the account
        # exists. Materialize only that consumed, account-specific reservation;
        # never repair arbitrary pre-existing anchors by inventing an alias.
        with closing(get_connection()) as connection:
            invitation = connection.execute(
                """SELECT 1 FROM teacher_invitations WHERE status='used'
                   AND used_by_teacher_id=? AND user_id=? AND user_generation=?
                   AND employee_no=? AND name=?""",
                (account_id, row["user_id"], row["user_generation"],
                 row["employee_no"], row["name"]),
            ).fetchone() if account_type == "teacher" else None
        if not invitation or not row["user_id"] or not row["user_generation"]:
            raise StateConflict("既有用户锚点缺少对应映射")
        mapping = {"userId": row["user_id"], "userGeneration": row["user_generation"], "subjectKey": subject}
        if tx.get("users/" + mapping["userId"]) is not None:
            raise StateConflict("邀请用户映射已存在，拒绝覆盖")
    else:
        mapping = {
            "userId": "u_" + uuid4().hex,
            "userGeneration": "g_" + uuid4().hex,
            "subjectKey": subject,
        }
    tx.put(alias_key, mapping)
    tx.put("users/" + mapping["userId"], mapping)
    return mapping


@command(read_only=True)
def resolve_mapping(user_id: str, generation: str, subject: str) -> dict:
    tx = current_state()
    record = tx.get("users/" + user_id)
    if (
        not record
        or record["userGeneration"] != generation
        or record["subjectKey"] != subject
        or tx.get("deletions/" + subject) is not None
        or tx.get("userAliases/" + subject.replace(":", "/")) != record
    ):
        raise StateConflict("用户映射失效")
    return record


@command(read_only=True)
def resolve_user_subject(user_id: str, generation: str) -> dict:
    """Resolve a user already authorized by the caller into its existing memory namespace."""
    record = current_state().get("users/" + user_id)
    if not record or record["userGeneration"] != generation:
        raise StateConflict("用户记忆主体失效")
    subject = record["subjectKey"]
    kind, number, _ = subject.split(":", 2)
    with closing(get_connection()) as connection:
        if subject_key(kind, int(number), connection) != subject:
            raise StateConflict("用户记忆主体代次已变更")
        row = account_row(connection, kind, int(number))
        if (row["user_id"], row["user_generation"]) != (user_id, generation):
            raise StateConflict("用户记忆主体锚点不一致")
    return resolve_mapping(user_id, generation, subject)


@command
def save_session(token_hash: str, record: dict) -> None:
    resolve_mapping(record["userId"], record["userGeneration"], record["subjectKey"])
    current_state().put("userSessions/" + token_hash, record)


@command(read_only=True)
def read_session(token_hash: str) -> dict | None:
    return current_state().get("userSessions/" + token_hash)


@command
def remove_session(token_hash: str) -> None:
    current_state().delete("userSessions/" + token_hash)
