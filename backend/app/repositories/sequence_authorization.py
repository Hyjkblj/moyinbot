"""Resolve capture ownership without comparing numeric IDs across namespaces."""
from app.core.extension_state import subject_key
from app.repositories import users


def capture_subject(account_id=None, *, user_id=None, user_generation=None):
    if user_id is not None or user_generation is not None:
        if not user_id or not user_generation:
            raise ValueError("用户主体无效")
        return users.resolve_user_subject(user_id, user_generation)["subjectKey"]
    if account_id is None:
        raise ValueError("缺少用户主体")
    return subject_key("student", int(account_id))


def formal_instance(connection, subject, *, instance_id=None, node_id=None,
                    user_id=None, user_generation=None):
    if node_id is not None:
        node = connection.execute("SELECT flow_instance_id FROM node_instances WHERE id=?", (node_id,)).fetchone()
        if node is None:
            raise ValueError("节点不属于当前正式流程")
        instance_id = node["flow_instance_id"]
    row = connection.execute(
        """SELECT i.*,v.flow_id,f.authoring_mode,f.status AS flow_status,v.status AS version_status,
                  r.status AS assignment_status,r.binding_state,r.received_at,
                  r.receiver_user_id AS assigned_user,r.receiver_user_generation AS assigned_generation
           FROM flow_instances i JOIN flow_versions v ON v.id=i.flow_version_id
           JOIN flows f ON f.id=v.flow_id
           LEFT JOIN flow_roster_entries r ON r.id=i.assignment_id AND r.flow_id=f.id
           WHERE i.id=?
           AND NOT EXISTS(SELECT 1 FROM flow_preview_sessions p WHERE p.flow_instance_id=i.id)""",
        (instance_id,),
    ).fetchone()
    if (row is None or row["status"] == "cancelled" or row["flow_status"] != "published"
            or row["version_status"] != "published"):
        raise ValueError("无权采集该正式流程")
    if row["assignment_id"] is not None:
        if (not user_id or not user_generation or row["binding_state"] != "bound"
                or row["assignment_status"] != "active"
                or (row["receiver_user_id"], row["receiver_user_generation"]) != (user_id, user_generation)
                or (row["assigned_user"], row["assigned_generation"]) != (user_id, user_generation)
                or row["authoring_mode"] == "simple" and row["received_at"] is None):
            raise ValueError("当前用户分配已失效")
    else:
        kind, number, _ = subject.split(":", 2)
        if kind != "student" or row["student_account_id"] != int(number):
            raise ValueError("流程不属于当前用户")
        from app.repositories.flow_roster import assert_student_roster_access
        assert_student_roster_access(connection, row["flow_id"], int(number))
    return row
