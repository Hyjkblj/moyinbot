"""Read-only current authorization and metadata shared by student charts."""
from app.domain.flow_deadlines import resolve_deadlines
from app.domain.workflow_runtime import incoming_nodes, pending_node_status
from app.repositories.branch_state import resolve_routes
from app.repositories.flow_runtime_state import version_config
from app.repositories.personal_observation_scope import visible_query
from app.repositories.student_progress import _parse

SUBMISSION_KINDS = {"form", "file", "confirmation", "answer_sheet", "announcement"}


def visible_contexts(connection, account_id, as_of, *, user_id=None, user_generation=None):
    contexts = []
    query, args = visible_query(connection, account_id, user_id=user_id, user_generation=user_generation)
    for row in connection.execute(query, args):
        instance_id = row["instance_id"]
        if instance_id:
            instance = connection.execute("SELECT status FROM flow_instances WHERE id=?", (instance_id,)).fetchone()
            if not instance or instance["status"] in {"cancelled", "invalidated"}:
                continue
        config = version_config(connection, row["flow_version_id"])
        nodes = {str(n["id"]): n for n in config["nodes"]}
        stored = {n["node_key"]: dict(n) for n in connection.execute(
            "SELECT * FROM node_instances WHERE flow_instance_id=?", (instance_id,))} if instance_id else {}
        if instance_id:
            _, skipped, ready = resolve_routes(connection, instance_id, config)
        else:
            skipped = set()
            ready = {key for key, parents in incoming_nodes(config).items() if not parents}
        deadlines = resolve_deadlines(config)
        if instance_id:
            deadlines.update({r["node_key"]: r["deadline_at"] for r in connection.execute(
                "SELECT node_key,deadline_at FROM node_deadline_overrides WHERE flow_instance_id=?", (instance_id,))})
        contexts.append({"row": row, "config": config, "nodes": nodes, "stored": stored,
                         "skipped": skipped, "ready": ready, "deadlines": deadlines, "asOf": as_of})
    return contexts


def required_keys(context):
    return {key for key, node in context["nodes"].items()
            if node.get("kind") not in {"branch", "or_gate"} and key not in context["skipped"]}


def valid_submissions(connection, context, *, start=None, end=None):
    """Metadata only; one SQL row is one formal submission, never a sync event."""
    instance_id = context["row"]["instance_id"]
    if not instance_id:
        return []
    rows = connection.execute("""SELECT s.id,s.node_instance_id,s.attempt_no,s.status,s.submitted_at,
            n.node_key,n.attempt_reset_no,n.attempt_no AS current_attempt
        FROM node_submissions s JOIN node_instances n ON n.id=s.node_instance_id
        WHERE n.flow_instance_id=? AND s.attempt_no>n.attempt_reset_no AND s.attempt_no<=n.attempt_no
          AND s.status NOT IN ('cancelled','invalidated')
          AND julianday(s.submitted_at)<=julianday(?)
          AND (? IS NULL OR julianday(s.submitted_at)>=julianday(?))
          AND (? IS NULL OR julianday(s.submitted_at)<julianday(?))
        ORDER BY julianday(s.submitted_at),s.id""",
        (instance_id, context["asOf"].isoformat(), start, start, end, end)).fetchall()
    keys = required_keys(context)
    return [dict(r) for r in rows if r["node_key"] in keys
            and context["nodes"][r["node_key"]].get("kind") in SUBMISSION_KINDS]


def node_projection(context, submitted_keys):
    result = []
    required = required_keys(context)
    for key, node in context["nodes"].items():
        if key not in required:
            continue
        stored = context["stored"].get(key)
        state = stored["status"] if stored else "locked"
        pending = pending_node_status(key in context["ready"], node.get("startAt"),
                                      context["deadlines"].get(key), context["asOf"], kind=node.get("kind"))
        reset = bool(stored and stored["attempt_reset_no"] > 0
                     and stored["attempt_no"] <= stored["attempt_reset_no"])
        if state in {"locked", "scheduled", "expired", "available", "draft", "in_progress", "rejected"} or reset:
            state = state if pending == "available" and not reset and state in {"draft", "in_progress", "rejected"} else pending
        deadline = _parse(context["deadlines"].get(key))
        overdue = bool(deadline and deadline <= context["asOf"] and state != "approved")
        result.append({"nodeId": stored["id"] if stored else None, "nodeKey": key,
            "name": node.get("title") or node.get("name") or "任务节点", "kind": node.get("kind"),
            "state": state, "required": True, "submitted": key in submitted_keys,
            "dueAt": deadline.isoformat() if deadline else None, "overdue": overdue,
            "canOpen": True})
    return result
