"""Host-only authorization of retained, completed OA sources."""
from app.repositories.flow_roster import RosterAccessError, assert_student_roster_access


def historical_version_ids(connection, flow, student_id):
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
