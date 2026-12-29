"""Host-only authorization of retained, completed OA sources."""
from app.repositories.flow_roster import RosterAccessError, assert_student_roster_access


def historical_version_ids(
    connection,
    flow,
    student_id=None,
    *,
    user_id=None,
    user_generation=None,
):
    canonical = user_id is not None or user_generation is not None
    if canonical:
        if (not isinstance(user_id, str) or not user_id
                or not isinstance(user_generation, str) or not user_generation):
            return set()
        rows = connection.execute(
            """SELECT previous.id FROM flow_versions current
               JOIN flow_instances i ON i.flow_version_id=current.id
               JOIN flows f ON f.id=current.flow_id
               JOIN flow_versions previous ON previous.flow_id=f.id AND previous.version_no<=current.version_no
               LEFT JOIN student_accounts a ON a.id=i.student_account_id
               LEFT JOIN flow_roster_entries r ON r.id=i.assignment_id AND r.flow_id=f.id
               WHERE current.id=? AND f.id=? AND i.id=?
                 AND (
                     (a.user_id=? AND a.user_generation=?
                      AND a.status='active' AND a.account_kind='normal')
                     OR (
                         i.student_account_id IS NULL
                         AND i.receiver_user_id=? AND i.receiver_user_generation=?
                         AND r.status='active' AND r.binding_state='bound'
                         AND r.receiver_user_id=i.receiver_user_id
                         AND r.receiver_user_generation=i.receiver_user_generation
                     )
                 )
                 AND i.status='completed' AND i.completed_at IS NOT NULL AND f.kind='normal'
                 AND current.status IN ('published','disabled') AND previous.status IN ('published','disabled')""",
            (flow["flowVersionId"], flow["flowId"], flow["flowInstanceId"],
             user_id, user_generation, user_id, user_generation),
        ).fetchall()
        return {row["id"] for row in rows}
    if student_id is None:
        return set()
    try:
        assert_student_roster_access(connection, flow["flowId"], student_id)
    except RosterAccessError:
        return set()
    return {row["id"] for row in connection.execute(
        """SELECT previous.id FROM flow_versions current
           JOIN flow_instances i ON i.flow_version_id=current.id
           JOIN flows f ON f.id=current.flow_id
           JOIN flow_versions previous ON previous.flow_id=f.id AND previous.version_no<=current.version_no
           WHERE current.id=? AND f.id=? AND i.id=? AND i.student_account_id=?
             AND i.status='completed' AND i.completed_at IS NOT NULL AND f.kind='normal'
             AND current.status IN ('published','disabled') AND previous.status IN ('published','disabled')""",
        (flow["flowVersionId"], flow["flowId"], flow["flowInstanceId"], student_id),
    )}


def approved_source(connection, target, source, *, purpose):
    """Authorize a retained submission while leaving live teacher visibility unchanged."""
    from app.repositories.memory_consistency_sources import _approved_source

    return _approved_source(connection, target, source, historical=True, cross_teacher=purpose == "oa_consistency")
