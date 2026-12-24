"""Emit unified task.completed events when a review path finishes a flow.

The unified executor writes task.completed directly for auto-approved nodes.
Review paths (audit jobs and manual review) complete flows outside that
transaction, so they share this idempotent helper instead of duplicating event
payload construction.
"""

from app.repositories.private_tasks import record_task_event


def record_task_completed(connection, instance_id: str, now: str) -> None:
    """Record one receiver task.completed event for a completed unified task.

    Legacy tasks do not carry a unified receiver or publisher anchor and are
    deliberately ignored. The completion timestamp is part of the event
    operation so a reopened and re-completed flow receives a new event while
    repeated calls for the same completion stay idempotent.
    """

    row = connection.execute(
        """SELECT i.id AS instance_id, i.assignment_id, i.receiver_user_id,
                  i.receiver_user_generation, i.flow_version_id, i.status AS instance_status,
                  i.completed_at, f.id AS task_id, f.draft_revision, f.acl_revision,
                  f.publisher_user_id, f.publisher_user_generation
           FROM flow_instances i
           JOIN flow_versions v ON v.id=i.flow_version_id
           JOIN flows f ON f.id=v.flow_id
           WHERE i.id=?""",
        (instance_id,),
    ).fetchone()
    if row is None or row["instance_status"] != "completed":
        return
    if not row["receiver_user_id"] or not row["receiver_user_generation"]:
        return
    if not row["publisher_user_id"] or not row["publisher_user_generation"]:
        return
    assignment = connection.execute(
        "SELECT * FROM flow_roster_entries WHERE id=?", (row["assignment_id"],)
    ).fetchone()
    if assignment is None:
        return

    subject = (row["receiver_user_id"], row["receiver_user_generation"])
    task = {
        "id": row["task_id"],
        "draft_revision": row["draft_revision"],
        "acl_revision": row["acl_revision"],
    }
    record_task_event(
        connection,
        {"userId": subject[0]},
        subject,
        task,
        "task.completed",
        operation="completion:" + str(row["completed_at"] or now),
        version_id=row["flow_version_id"],
        now=now,
        assignment=assignment,
        instanceId=instance_id,
        acceptanceKind="self_submitted",
    )
