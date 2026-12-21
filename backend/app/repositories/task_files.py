"""Snapshots for unified tasks. Legacy asset and upload readers have their own scope."""

import json

from app.domain.task_access import (
    TaskError,
    may_show_publisher_result,
    require_revision,
    task_not_found,
)
from app.domain.workflow_runtime import deadline_has_passed
from app.repositories import organizations
from app.services.security import utc_now_iso

MAX_TASK_FILES = 10
MAX_TASK_BYTES = 100 * 1024**2


def file_view(row):
    return {
        "fileId": row["id"], "originalName": row["original_name"], "contentType": row["content_type"],
        "sizeBytes": row["size_bytes"], "createdAt": row["created_at"], "revision": 1,
    }


def assets(db, flow_id, version_id):
    return _files(db, "flow_id=? AND flow_version_id IS ? AND node_instance_id IS NULL", (flow_id, version_id))


def submissions(db, node_id, submission_id):
    return _files(db, "node_instance_id=? AND submission_id IS ?", (node_id, submission_id))


def _files(db, condition, args):
    return [file_view(row) for row in db.execute(
        f"SELECT * FROM task_file_snapshots WHERE {condition} ORDER BY created_at,id", args,
    )]


def read_file(db, user, file_id, *, org_scope=None, lookup_organization=False):
    from app.repositories.private_tasks import load_task, published_version

    file = db.execute("SELECT * FROM task_file_snapshots WHERE id=?", (file_id,)).fetchone()
    if file is None:
        raise task_not_found()
    task, publisher, assignment, org_revision = load_task(
        db, user, file["flow_id"], org_scope=org_scope, lookup_organization=lookup_organization,
    )
    version = None if task["status"] == "draft" else published_version(db, task["id"])
    version_id = version["id"] if version else None
    if file["flow_version_id"] != version_id:
        raise task_not_found()
    fence = [task["acl_revision"], version_id]
    if file["node_instance_id"] is None:
        assignment_fence = [assignment["id"], assignment["assignment_revision"]] if not publisher and assignment else None
        if org_revision is not None:
            return file, [*fence, assignment_fence, {"organizationRevision": org_revision}]
        return file, [*fence, assignment_fence]
    if not publisher and assignment is None:
        raise task_not_found()

    result = db.execute(
        """SELECT i.receiver_user_id, i.receiver_user_generation, i.assignment_id,
                  n.attempt_no, s.id AS submission_id, s.result_disclosure_json
           FROM node_instances n JOIN flow_instances i ON i.id=n.flow_instance_id
           LEFT JOIN node_submissions s ON s.id=? AND s.node_instance_id=n.id AND s.attempt_no=n.attempt_no
             AND s.status='approved' AND s.acceptance_kind='self_submitted'
           WHERE n.id=? AND i.flow_version_id=?""",
        (file["submission_id"], file["node_instance_id"], version_id),
    ).fetchone()
    if result is None or result["submission_id"] != file["submission_id"]:
        raise task_not_found()
    receiver = (
        assignment is not None and assignment["id"] == result["assignment_id"]
        and result["receiver_user_id"] == user["userId"]
        and result["receiver_user_generation"] == user["userGeneration"]
    )
    if receiver:
        return file, [*fence, assignment["id"], assignment["assignment_revision"],
                      result["submission_id"], result["attempt_no"]]
    if (
        publisher and result["submission_id"]
        and may_show_publisher_result(json.loads(version["config_snapshot"])["nodes"][0])
        and may_show_publisher_result(json.loads(result["result_disclosure_json"]))
    ):
        return file, [*fence, None, result["submission_id"], result["attempt_no"]]
    raise task_not_found()


def organization_fence(fence):
    return fence[-1].get("organizationRevision") if isinstance(fence[-1], dict) else None


def organization_fence_is_current(fence):
    revision = organization_fence(fence)
    with organizations.owner_errors():
        return revision is None or revision == organizations.revision()


def editable_target(db, user, kind, target_id, command):
    if kind == "asset":
        from app.repositories.private_tasks import _owned_task, _require_task_status

        task = _owned_task(db, user, target_id)
        _require_task_status(task, "draft")
        require_revision(command["expectedDraftRevision"], task["draft_revision"])
        return task["id"], None, None

    from app.repositories.private_task_runtime import _deadline, _instance_view

    node = _instance_view(db, user, node_id=target_id)
    require_revision(command["expectedAssignmentRevision"], node["assignment_revision"])
    require_revision(command["expectedDraftRevision"], node["node_draft_revision"] or 0)
    if node["node_status"] not in {"available", "draft"}:
        raise TaskError(409, "TASK_NOT_EDITABLE", "当前任务无法修改提交附件")
    if deadline_has_passed(_deadline(db, node)):
        raise TaskError(409, "TASK_EXPIRED", "该任务已超过截止时间")
    return node["flow_id"], node["version_id"], node["node_id"]


def check_capacity(db, flow_id, node_id, size):
    count, existing = db.execute(
        """SELECT COUNT(*),COALESCE(SUM(size_bytes),0) FROM task_file_snapshots
           WHERE flow_id=? AND node_instance_id IS ? AND submission_id IS NULL""",
        (flow_id, node_id),
    ).fetchone()
    if count >= MAX_TASK_FILES or existing + size > MAX_TASK_BYTES:
        raise TaskError(422, "TASK_FILE_LIMIT", "每组任务附件最多 10 个，合计不超过 100 MiB")


def advance_draft(db, flow_id, node_id, now):
    if node_id is None:
        db.execute("UPDATE flows SET draft_revision=draft_revision+1,updated_at=? WHERE id=?", (now, flow_id))
    else:
        db.execute(
            """INSERT INTO node_drafts(node_instance_id,payload,revision,updated_at) VALUES (?,'{}',1,?)
               ON CONFLICT(node_instance_id) DO UPDATE SET revision=revision+1, updated_at=excluded.updated_at""",
            (node_id, now),
        )


def remove_draft_file(db, user, kind, target_id, file_id, command):
    flow_id, version_id, node_id = editable_target(db, user, kind, target_id, command)
    row = db.execute(
        """DELETE FROM task_file_snapshots WHERE id=? AND flow_id=? AND flow_version_id IS ?
           AND node_instance_id IS ? AND submission_id IS NULL RETURNING *""",
        (file_id, flow_id, version_id, node_id),
    ).fetchone()
    if row is None:
        raise task_not_found()
    advance_draft(db, flow_id, node_id, utc_now_iso())
    return row


def add_snapshot(db, op, file, version_id, etag):
    now = utc_now_iso()
    db.execute(
        """INSERT INTO task_file_snapshots
           (id,flow_id,flow_version_id,node_instance_id,original_name,content_type,size_bytes,storage_key,sha256,etag,created_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
        (op["file_id"], op["flow_id"], version_id, op["node_instance_id"], file["name"], file["contentType"],
         op["size_bytes"], op["storage_key"], file.get("sha256"), etag, now),
    )
    advance_draft(db, op["flow_id"], op["node_instance_id"], now)


def freeze_assets(db, flow_id, version_id):
    db.execute(
        "UPDATE task_file_snapshots SET flow_version_id=? WHERE flow_id=? AND flow_version_id IS NULL AND node_instance_id IS NULL",
        (version_id, flow_id),
    )


def freeze_submission(db, node_id, submission_id):
    db.execute(
        "UPDATE task_file_snapshots SET submission_id=? WHERE node_instance_id=? AND submission_id IS NULL",
        (submission_id, node_id),
    )
