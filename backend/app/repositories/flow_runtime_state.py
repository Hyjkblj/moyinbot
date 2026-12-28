import json
from typing import Any
from uuid import uuid4

from app.domain.flow_deadlines import resolve_deadlines
from app.domain.workflow_runtime import incoming_nodes, node_by_key, pending_node_status
from app.repositories.branch_state import resolve_routes
from app.services.security import utc_now_iso
from app.repositories.branch_state import sync_branch_states
from app.repositories.published_node_parameters import apply_node_parameters


def is_preview_instance(connection, instance_id: str) -> bool:
    row = connection.execute(
        "SELECT 1 FROM flow_preview_sessions WHERE flow_instance_id = ?",
        (instance_id,),
    ).fetchone()
    return row is not None


def effective_deadline(
    connection, instance_id: str, version_id: str, node_key: str
) -> str | None:
    if is_preview_instance(connection, instance_id):
        return None
    override = connection.execute(
        """
        SELECT deadline_at FROM node_deadline_overrides
        WHERE flow_instance_id = ? AND node_key = ?
        """,
        (instance_id, node_key),
    ).fetchone()
    if override is not None:
        return override["deadline_at"]
    return version_deadlines(connection, version_id).get(node_key)


def version_deadlines(connection, version_id: str) -> dict[str, str | None]:
    config = version_config(connection, version_id)
    deadlines = resolve_deadlines(config)
    # Branches transmit calendar constraints but have no submission deadline.
    for node in config["nodes"]:
        if node.get("kind") in {"branch", "or_gate"}:
            deadlines[node["id"]] = None
    return deadlines


def initialize_node_instances(connection, instance_id: str, version_id: str, config: dict, now: str) -> None:
    incoming = incoming_nodes(config)
    for node in config["nodes"]:
        node_key = node["id"]
        deadline = effective_deadline(connection, instance_id, version_id, node_key)
        status = pending_node_status(
            not incoming[node_key], node.get("startAt"), deadline, kind=node.get("kind"),
        )
        connection.execute(
            """INSERT INTO node_instances (id, flow_instance_id, node_key, status, opened_at)
               VALUES (?, ?, ?, ?, ?)""",
            (str(uuid4()), instance_id, node_key, status, now if status == "available" else None),
        )


def advance_downstream(
    connection, instance_id: str, version_id: str, config: dict[str, Any]
) -> None:
    sync_branch_states(connection, instance_id, config)
    statuses = {
        row["node_key"]: row["status"]
        for row in connection.execute(
            "SELECT node_key, status FROM node_instances WHERE flow_instance_id = ?",
            (instance_id,),
        ).fetchall()
    }
    now = utc_now_iso()
    preview = is_preview_instance(connection, instance_id)
    incoming, _, ready = resolve_routes(connection, instance_id, config)
    for node_key, predecessors in incoming.items():
        if statuses.get(node_key) not in {"locked", "scheduled", "expired"} or not predecessors:
            continue
        predecessors_approved = node_key in ready
        deadline = effective_deadline(connection, instance_id, version_id, node_key)
        next_status = pending_node_status(
            predecessors_approved,
            None if preview else node_by_key(config, node_key).get("startAt"),
            deadline,
            kind=node_by_key(config, node_key).get("kind"),
        )
        if next_status != statuses.get(node_key):
            connection.execute(
                """
                UPDATE node_instances SET status = ?, opened_at = ?
                WHERE flow_instance_id = ? AND node_key = ?
                """,
                (next_status, now if next_status == "available" else None, instance_id, node_key),
            )
            statuses[node_key] = next_status
    instance = connection.execute(
        "SELECT student_account_id,receiver_user_id,receiver_user_generation FROM flow_instances WHERE id=?", (instance_id,),
    ).fetchone()
    if instance is not None:
        from app.repositories.memory_prefill_jobs import enqueue_available, enqueue_available_user

        if instance["student_account_id"] is not None:
            enqueue_available(connection, instance_id, int(instance["student_account_id"]), config)
        elif instance["receiver_user_id"] and instance["receiver_user_generation"]:
            enqueue_available_user(
                connection, instance_id, instance["receiver_user_id"], instance["receiver_user_generation"], config,
            )


def complete_flow_if_ready(connection, instance_id: str, now: str) -> None:
    remaining = connection.execute(
        """
        SELECT COUNT(*) AS count FROM node_instances
        WHERE flow_instance_id = ? AND status NOT IN ('approved', 'skipped')
        """,
        (instance_id,),
    ).fetchone()["count"]
    if remaining == 0:
        connection.execute(
            """
            UPDATE flow_instances
            SET status = 'completed', completed_at = ? WHERE id = ?
            """,
            (now, instance_id),
        )


def version_config(connection, version_id: str) -> dict[str, Any]:
    row = connection.execute(
        "SELECT flow_id, status, config_snapshot FROM flow_versions WHERE id = ?", (version_id,)
    ).fetchone()
    if row is None:
        raise KeyError(version_id)
    config = json.loads(row["config_snapshot"])
    apply_node_parameters(connection, row["flow_id"], config,
                          version_id=version_id, preview=row["status"] == "preview")
    return config
