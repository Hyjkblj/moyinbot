"""Academic workflow execution for recipients bound to a unified user."""
import json
from uuid import uuid4

from app.domain.content_templates import enabled
from app.domain.node_assets import node_asset_references
from app.domain.task_access import TaskError
from app.domain.workflow import confirmation_requires_scans
from app.domain.workflow_runtime import pending_node_status
from app.repositories.branch_state import resolve_routes, sync_branch_states
from app.repositories.flow_runtime_state import (
    advance_downstream, complete_flow_if_ready, effective_deadline, initialize_node_instances, version_config,
)
from app.repositories.private_tasks import task_transaction
from app.services.security import utc_now_iso

ASSIGNMENTS = """
    FROM flow_roster_entries r
    JOIN flows f ON f.id=r.flow_id
    JOIN flow_versions v ON v.flow_id=f.id AND v.status='published'
    LEFT JOIN flow_instances i ON i.flow_version_id=v.id AND i.assignment_id=r.id
        AND i.receiver_user_id=r.receiver_user_id AND i.receiver_user_generation=r.receiver_user_generation
    WHERE f.kind='normal' AND f.authoring_mode='legacy' AND f.status='published'
      AND r.binding_state='bound' AND r.status='active'
      AND r.receiver_user_id=? AND r.receiver_user_generation=?
"""


def pair(user):
    return user["userId"], user["userGeneration"]


def assignments(user):
    with task_transaction(user) as db:
        return [dict(row) for row in db.execute(
            """SELECT f.id AS flowId, f.name, i.id AS instanceId, v.published_at AS publishedAt,
                      i.last_active_at AS lastActiveAt, COALESCE(i.status, 'not_started') AS status"""
            + ASSIGNMENTS + """
            AND v.id=(SELECT id FROM flow_versions WHERE flow_id=f.id AND status='published'
                      ORDER BY version_no DESC LIMIT 1)
            ORDER BY v.published_at DESC, f.id""", pair(user))]


def unsupported_capabilities(config):
    capabilities = []
    if enabled(config, "description"):
        capabilities.append("flow.description")
    for node in config["nodes"]:
        node_id = str(node.get("id", "unknown"))
        kind = node.get("kind")
        if kind not in {"confirmation", "announcement"}:
            capabilities.append(f"node:{node_id}:{kind}")
        if confirmation_requires_scans(node):
            capabilities.append(f"node:{node_id}:scan_audit")
        if node_asset_references(node):
            capabilities.append(f"node:{node_id}:assets")
        if enabled(node, "requirement"):
            capabilities.append(f"node:{node_id}:requirement")
        if node.get("auditScriptId"):
            capabilities.append(f"node:{node_id}:audit_script")
        if node.get("fileReviewSteps"):
            capabilities.append(f"node:{node_id}:file_review")
    return capabilities


def require_supported(config):
    unsupported = unsupported_capabilities(config)
    if unsupported:
        raise TaskError(
            422,
            "UNSUPPORTED_CAPABILITY",
            "统一办理能力尚未覆盖：" + ",".join(unsupported[:20]),
        )


def enter(user, flow_id):
    with task_transaction(user, write=True) as db:
        target = db.execute(
            "SELECT v.id AS version_id, r.id AS roster_id, i.id AS instance_id" + ASSIGNMENTS
            + " AND f.id=? ORDER BY v.version_no DESC LIMIT 1", (*pair(user), flow_id),
        ).fetchone()
        if target is None:
            raise KeyError(flow_id)
        config = version_config(db, target["version_id"])
        require_supported(config)
        if target["instance_id"]:
            return target["instance_id"]
        instance_id, now = str(uuid4()), utc_now_iso()
        db.execute(
            """INSERT INTO flow_instances
               (id, flow_version_id, assignment_id, student_account_id, receiver_user_id,
                receiver_user_generation, started_at, last_active_at)
               VALUES (?, ?, ?,
                 (SELECT id FROM student_accounts
                    WHERE user_id=? AND user_generation=? AND account_kind='normal'
                    ORDER BY id LIMIT 1),
                 ?, ?, ?, ?)""",
            (instance_id, target["version_id"], target["roster_id"], *pair(user), *pair(user), now, now),
        )
        initialize_node_instances(db, instance_id, target["version_id"], config, now)
        return instance_id


def write_node(user, node_id, payload, expected_revision, *, operation=None):
    with task_transaction(user, write=True) as db:
        row = db.execute(
            "SELECT i.id AS instance_id, v.id AS version_id" + ASSIGNMENTS
            + " AND EXISTS(SELECT 1 FROM node_instances WHERE id=? AND flow_instance_id=i.id)",
            (*pair(user), node_id),
        ).fetchone()
        if row is None:
            raise KeyError(node_id)
        config = version_config(db, row["version_id"])
        require_supported(config)
        instance_id = row["instance_id"]
        sync_branch_states(db, instance_id, config)
        state = db.execute("SELECT * FROM node_instances WHERE id=?", (node_id,)).fetchone()
        node = next(node for node in config["nodes"] if node["id"] == state["node_key"])
        deadline = effective_deadline(db, instance_id, row["version_id"], state["node_key"])
        _, _, ready = resolve_routes(db, instance_id, config)
        status = pending_node_status(state["node_key"] in ready, node.get("startAt"), deadline, kind=node["kind"])
        confirmed = payload.get("confirmed")
        if set(payload) - {"confirmed"} or (confirmed is not None and type(confirmed) is not bool):
            raise TaskError(422, "INVALID_SUBMISSION", "当前节点只接受确认操作")
        if operation is not None:
            if confirmed is False:
                raise TaskError(422, "INVALID_SUBMISSION", "请确认后再提交")
            payload = {"confirmed": True}
        snapshot = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        if operation is not None:
            duplicate = db.execute(
                "SELECT payload_snapshot FROM node_submissions WHERE node_instance_id=? AND idempotency_key=?",
                (node_id, operation),
            ).fetchone()
            if duplicate:
                if json.loads(duplicate["payload_snapshot"]) != payload:
                    raise TaskError(409, "IDEMPOTENCY_CONFLICT", "该提交编号已用于其他内容")
                return instance_id
        if status != "available" or state["status"] not in {"available", "draft", "locked", "scheduled", "expired"}:
            raise TaskError(409, "NODE_NOT_EDITABLE", "当前节点不可提交或保存")
        draft = db.execute("SELECT revision FROM node_drafts WHERE node_instance_id=?", (node_id,)).fetchone()
        revision = draft["revision"] if draft else 0
        if expected_revision is not None and expected_revision != revision:
            raise TaskError(409, "DRAFT_REVISION_CONFLICT", "草稿已更新，请刷新后重试")
        now = utc_now_iso()
        if operation is None:
            db.execute(
                """INSERT INTO node_drafts(node_instance_id,payload,revision,updated_at) VALUES(?,?,?,?)
                   ON CONFLICT(node_instance_id) DO UPDATE SET
                     payload=excluded.payload, revision=excluded.revision, updated_at=excluded.updated_at""",
                (node_id, snapshot, revision + 1, now),
            )
            db.execute("UPDATE node_instances SET status='draft' WHERE id=?", (node_id,))
        else:
            attempt = state["attempt_no"] + 1
            db.execute(
                """INSERT INTO node_submissions
                   (id,node_instance_id,attempt_no,idempotency_key,payload_snapshot,status,submitted_at,acceptance_kind)
                   VALUES (?,?,?,?,?,'approved',?,'self_submitted')""",
                (str(uuid4()), node_id, attempt, operation, snapshot, now),
            )
            db.execute("DELETE FROM node_drafts WHERE node_instance_id=?", (node_id,))
            db.execute(
                "UPDATE node_instances SET status='approved',attempt_no=?,submitted_at=?,approved_at=? WHERE id=?",
                (attempt, now, now, node_id),
            )
            advance_downstream(db, instance_id, row["version_id"], config)
            complete_flow_if_ready(db, instance_id, now)
        db.execute("UPDATE flow_instances SET last_active_at=? WHERE id=?", (now, instance_id))
        return instance_id
