"""Single-node execution for private tasks, using the workflow runtime tables."""

import json
from uuid import uuid4

from app.domain.form_fields import FormAnswerValidationError, normalize_form_answers
from app.domain.task_access import TaskError, may_show_publisher_result, require_revision, task_not_found
from app.domain.workflow_runtime import deadline_has_passed
from app.repositories import task_files
from app.repositories.flow_runtime_state import complete_flow_if_ready, effective_deadline, initialize_node_instances
from app.repositories.private_tasks import get_task, load_task, mutation, published_version, record_task_event, task_transaction
from app.repositories.workflows import canonical_json
from app.services.security import utc_now_iso

INSTANCE_VIEW = """
    SELECT f.id AS flow_id,f.name,f.description,f.acl_revision,f.draft_revision,
           f.publisher_user_id,f.publisher_user_generation,
           v.id AS version_id,v.config_snapshot,i.id AS instance_id,i.status AS instance_status,
           r.id AS assignment_id,r.assignment_revision,
           n.id AS node_id,n.node_key,n.status AS node_status,n.attempt_no,
           d.revision AS node_draft_revision,d.payload AS draft_payload,
           s.id AS submission_id,s.payload_snapshot AS submission_payload,s.submitted_at
    FROM flow_instances i
    JOIN flow_versions v ON v.id=i.flow_version_id AND v.status='published'
    JOIN flows f ON f.id=v.flow_id AND f.status='published' AND f.authoring_mode='simple'
    JOIN flow_roster_entries r ON r.id=i.assignment_id AND r.flow_id=f.id
        AND r.binding_state='bound' AND r.status='active' AND r.received_at IS NOT NULL
        AND r.receiver_user_id=i.receiver_user_id AND r.receiver_user_generation=i.receiver_user_generation
    JOIN node_instances n ON n.flow_instance_id=i.id AND n.node_key='response'
    LEFT JOIN node_drafts d ON d.node_instance_id=n.id
    LEFT JOIN node_submissions s ON s.node_instance_id=n.id AND s.attempt_no=n.attempt_no
    WHERE i.receiver_user_id=? AND i.receiver_user_generation=?
"""


def _subject(user):
    return user["userId"], user["userGeneration"]


def enter_task(user, task_id, key):
    try:
        return _enter_task(user, task_id, key)
    except TaskError as exc:
        if exc.status != 404:
            raise
        if get_task(user, task_id)["relation"] == "viewer":
            raise TaskError(403, "ACTION_FORBIDDEN", "只有已分配的接收人可以办理") from exc
        raise


def _enter_task(user, task_id, key):
    with task_transaction(user, write=True) as connection:
        task, _, assignment, _ = load_task(connection, user, task_id)
        if assignment is None:
            raise TaskError(403, "ACTION_FORBIDDEN", "只有已分配的接收人可以办理")
        version = published_version(connection, task_id)

        def enter(operation):
            existing = connection.execute(
                "SELECT id FROM flow_instances WHERE flow_version_id=? AND assignment_id=?",
                (version["id"], assignment["id"]),
            ).fetchone()
            if existing:
                return {"taskId": task_id, "instanceId": existing["id"]}
            instance_id, now = str(uuid4()), utc_now_iso()
            connection.execute(
                """INSERT INTO flow_instances
                   (id,flow_version_id,started_at,last_active_at,receiver_user_id,receiver_user_generation,assignment_id)
                   VALUES (?,?,?,?,?,?,?)""", (instance_id, version["id"], now, now, *_subject(user), assignment["id"]),
            )
            initialize_node_instances(connection, instance_id, version["id"], json.loads(version["config_snapshot"]), now)
            record_task_event(
                connection, user, _subject(user), task, "task.entered", operation=operation,
                version_id=version["id"], now=now, assignment=assignment, instanceId=instance_id,
            )
            return {"taskId": task_id, "instanceId": instance_id}

        return mutation(connection, user, key, f"task.enter:{task_id}", {}, enter)


def _instance_view(connection, user, *, instance_id=None, node_id=None):
    condition, resource_id = ("i.id=?", instance_id) if instance_id is not None else ("n.id=?", node_id)
    row = connection.execute(f"{INSTANCE_VIEW} AND {condition}", (*_subject(user), resource_id)).fetchone()
    if row is None:
        raise task_not_found()
    return row


def _node(row) -> dict:
    return json.loads(row["config_snapshot"])["nodes"][0]


def _deadline(connection, row):
    return effective_deadline(connection, row["instance_id"], row["version_id"], row["node_key"])


def get_instance(user, instance_id):
    with task_transaction(user) as connection:
        row = _instance_view(connection, user, instance_id=instance_id)
        node = _node(row)
        status = row["node_status"]
        deadline = _deadline(connection, row)
        if status in {"available", "draft"} and deadline_has_passed(deadline):
            status = "expired"
        return {
            "taskId": row["flow_id"], "name": row["name"], "description": row["description"],
            "instanceId": row["instance_id"], "instanceStatus": row["instance_status"],
            "assignmentRevision": row["assignment_revision"], "nodeInstanceId": row["node_id"],
            "node": node, "nodeStatus": status, "deadlineAt": deadline,
            "draftRevision": row["node_draft_revision"] or 0,
            "draft": json.loads(row["draft_payload"]) if row["draft_payload"] else None,
            "submission": json.loads(row["submission_payload"]) if row["submission_id"] else None,
            "submittedAt": row["submitted_at"],
            "files": task_files.submissions(connection, row["node_id"], row["submission_id"]),
            "allowedActions": ["submission.write"] if status in {"available", "draft"} else [],
        }


def _input_for_node(node, payload, *, final):
    if node["kind"] == "form" and set(payload) <= {"response"}:
        try:
            return normalize_form_answers(node, payload, strict=final)
        except FormAnswerValidationError as exc:
            raise TaskError(422, "INVALID_SUBMISSION", next(iter(exc.field_errors.values()))) from exc
    if node["kind"] == "confirmation" and set(payload) <= {"confirmed"}:
        confirmed = payload.get("confirmed", False)
        if not final or confirmed:
            return {"confirmed": confirmed}
    raise TaskError(422, "INVALID_SUBMISSION", "请按要求填写或确认后提交")


def save_or_submit(user, node_id, key, command, *, final):
    with task_transaction(user, write=True) as connection:
        row = _instance_view(connection, user, node_id=node_id)

        def save(operation):
            require_revision(command["expectedAssignmentRevision"], row["assignment_revision"])
            current_revision = row["node_draft_revision"] or 0
            require_revision(command["expectedDraftRevision"], current_revision)
            if row["node_status"] == "expired" or deadline_has_passed(_deadline(connection, row)):
                raise TaskError(409, "TASK_EXPIRED", "该任务已超过截止时间")
            if row["node_status"] not in {"available", "draft"}:
                raise TaskError(409, "TASK_NOT_EDITABLE", "当前任务已经办理或无法提交")
            node = _node(row)
            if node.get("completionPolicy") != "on_submit":
                raise TaskError(409, "POLICY_CONFLICT", "当前任务需要完整流程入口")
            payload = _input_for_node(node, command["payload"], final=final)
            now = utc_now_iso()
            if final:
                return _submit(connection, user, row, node, payload, operation, now)
            revision = current_revision + 1
            connection.execute(
                """INSERT INTO node_drafts(node_instance_id,payload,revision,updated_at)
                   VALUES (?,?,?,?) ON CONFLICT(node_instance_id) DO UPDATE SET
                   payload=excluded.payload, revision=excluded.revision, updated_at=excluded.updated_at""",
                (node_id, canonical_json(payload), revision, now),
            )
            connection.execute("UPDATE node_instances SET status='draft' WHERE id=?", (node_id,))
            return {"taskId": row["flow_id"], "instanceId": row["instance_id"], "draftRevision": revision}

        action = "submit" if final else "draft"
        return mutation(connection, user, key, f"task.node.{action}:{node_id}", command, save)


def _submit(connection, user, row, node, payload, operation, now):
    submission_id = str(uuid4())
    attempt = row["attempt_no"] + 1
    connection.execute(
        """INSERT INTO node_submissions
           (id,node_instance_id,attempt_no,idempotency_key,payload_snapshot,status,submitted_at,
            acceptance_kind,result_disclosure_json)
           VALUES (?,?,?,?,?,'approved',?,'self_submitted',?)""",
        (submission_id, row["node_id"], attempt, operation, canonical_json(payload), now, canonical_json({
            "resultVisibility": node["resultVisibility"], "taskVersionId": row["version_id"],
        })),
    )
    task_files.freeze_submission(connection, row["node_id"], submission_id)
    connection.execute("DELETE FROM node_drafts WHERE node_instance_id=?", (row["node_id"],))
    connection.execute(
        "UPDATE node_instances SET status='approved',attempt_no=?,submitted_at=?,approved_at=? WHERE id=?",
        (attempt, now, now, row["node_id"]),
    )
    complete_flow_if_ready(connection, row["instance_id"], now)
    connection.execute("UPDATE flow_instances SET last_active_at=? WHERE id=?", (now, row["instance_id"]))
    references = {
        "operation": operation, "version_id": row["version_id"], "now": now,
        "assignment": {"id": row["assignment_id"], "assignment_revision": row["assignment_revision"]},
        "instanceId": row["instance_id"], "nodeInstanceId": row["node_id"],
        "submissionId": submission_id, "attemptNo": attempt, "sourceRevision": attempt,
        "acceptanceKind": "self_submitted",
    }
    task = {"id": row["flow_id"], "draft_revision": row["draft_revision"], "acl_revision": row["acl_revision"]}
    record_task_event(connection, user, _subject(user), task, "task.submitted", **references)
    record_task_event(connection, user, _subject(user), task, "task.completed", **references)
    publisher = (row["publisher_user_id"], row["publisher_user_generation"])
    publisher_refs = references if may_show_publisher_result(node) else {
        key: references[key] for key in ("operation", "version_id", "now", "assignment")
    }
    record_task_event(connection, user, publisher, task, "task.submission_received", **publisher_refs)
    return {
        "taskId": row["flow_id"], "instanceId": row["instance_id"],
        "submissionId": submission_id, "status": "completed", "acceptanceKind": "self_submitted",
    }
