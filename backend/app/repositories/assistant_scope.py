"""Canonical actors and bounded SQL relations shared by assistant projections."""
from app.repositories import users
from app.repositories.flow_roster import _owner_scope


def actor(connection, account_id, user_id=None, user_generation=None):
    if isinstance(account_id, dict):
        user_id, user_generation = account_id["userId"], account_id["userGeneration"]
        account_id = account_id.get("accountId")
    if user_id is None and user_generation is None:
        return account_id
    if not user_id or not user_generation:
        raise ValueError("用户主体不完整")
    mapping = users.resolve_user_subject(user_id, user_generation)
    kind, number, _ = mapping["subjectKey"].split(":", 2)
    if account_id is not None and int(number) != int(account_id):
        raise ValueError("账号映射已变化")
    row = users.account_row(connection, kind, int(number))
    if (row is None or row["status"] != "active"
            or (row["user_id"], row["user_generation"]) != (user_id, user_generation)
            or kind == "student" and row["account_kind"] != "normal"):
        raise ValueError("用户主体已失效")
    return {**mapping, "accountType": kind, "accountId": int(number)}


def publisher_scope(owner, alias="f"):
    return _owner_scope(alias, owner)


# A roster entry is a resource responsibility. Physical credentials only
# establish that a bound user generation is currently active.
MEMBERS = """WITH active_users AS (""" + users.ACTIVE_USER_DIRECTORY + """), members AS (
    SELECT r.id AS member_id,r.flow_id,r.receiver_user_id,r.receiver_user_generation,
           a.id AS student_account_id,
           CASE WHEN r.binding_state='bound' THEN 'user:'||r.receiver_user_id||':'||r.receiver_user_generation
                WHEN a.user_id IS NOT NULL THEN 'user:'||a.user_id||':'||a.user_generation
                ELSE 'student:'||a.id END AS member_key
    FROM flow_roster_entries r
    LEFT JOIN student_accounts a ON r.binding_state='legacy' AND a.student_no=r.student_no
      AND a.name=r.name AND a.status='active' AND a.account_kind='normal'
    WHERE r.status='active' AND (
      (r.binding_state='legacy' AND a.id IS NOT NULL)
      OR (r.binding_state='bound' AND EXISTS (SELECT 1 FROM active_users u
          WHERE u.user_id=r.receiver_user_id AND u.user_generation=r.receiver_user_generation))
    )
)"""

MEMBER_INSTANCE = """(
    (i.assignment_id=m.member_id AND i.receiver_user_id=m.receiver_user_id
      AND i.receiver_user_generation=m.receiver_user_generation
      AND (i.student_account_id IS NULL OR EXISTS (SELECT 1 FROM student_accounts anchor
        WHERE anchor.id=i.student_account_id AND anchor.user_id=i.receiver_user_id
          AND anchor.user_generation=i.receiver_user_generation AND anchor.status='active'
          AND anchor.account_kind='normal')))
    OR (i.assignment_id IS NULL AND i.student_account_id=m.student_account_id)
    OR (i.assignment_id IS NULL AND m.receiver_user_id IS NOT NULL AND EXISTS (
      SELECT 1 FROM student_accounts a WHERE a.id=i.student_account_id
        AND a.user_id=m.receiver_user_id AND a.user_generation=m.receiver_user_generation
        AND a.status='active' AND a.account_kind='normal'))
)"""
