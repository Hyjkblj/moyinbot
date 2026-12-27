"""Resolve workflow authorization identities without comparing legacy ID spaces."""

from fastapi import HTTPException


def current_flow_reviewer(connection, reviewer: dict | None, *, legacy_owner_key=None) -> dict | None:
    """Recheck a canonical user, or resolve an explicitly typed legacy adapter.

    The scalar adapter is only for old internal repository callers. HTTP callers
    must pass their server-issued actor; a partial canonical identity never falls
    back to a numeric credential.
    """
    if reviewer is None:
        if not str(legacy_owner_key).isdigit():
            return None
        reviewer = {"accountType": "teacher", "accountId": legacy_owner_key}
    if not isinstance(reviewer, dict):
        return None
    user_id, generation = reviewer.get("userId"), reviewer.get("userGeneration")
    if "userId" in reviewer or "userGeneration" in reviewer:
        if not isinstance(user_id, str) or not user_id or not isinstance(generation, str) or not generation:
            return None
        if reviewer.get("credentialSessionRef"):
            from app.services.user_identity import recheck_user_session

            try:
                return {**reviewer, **recheck_user_session(connection, reviewer)}
            except HTTPException:
                return None
        row = connection.execute(
            """SELECT user_id,user_generation FROM teacher_accounts
               WHERE user_id=? AND user_generation=? AND status='active'
               UNION ALL
               SELECT user_id,user_generation FROM student_accounts
               WHERE user_id=? AND user_generation=? AND status='active' AND account_kind='normal'""",
            (user_id, generation, user_id, generation),
        ).fetchone()
    else:
        if reviewer.get("accountType") != "teacher":
            return None
        account_id = reviewer.get("accountId", reviewer.get("id"))
        if account_id is None:
            return None
        row = connection.execute(
            """SELECT user_id,user_generation FROM teacher_accounts
               WHERE id=? AND status='active' AND user_id IS NOT NULL AND user_generation IS NOT NULL""",
            (account_id,),
        ).fetchone()
    if row is None:
        return None
    return {**reviewer, "userId": row["user_id"], "userGeneration": row["user_generation"]}
