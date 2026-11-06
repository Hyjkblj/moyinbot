"""Read-only, student-safe projections for conversational workflow queries."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from app.core.database import get_connection
from app.domain.workflow_runtime import pending_node_status
from app.repositories.branch_state import resolve_routes
from app.repositories.flow_instances import _audit_history, _audit_summary
from app.repositories.flow_runtime_state import version_config, version_deadlines
from app.repositories.student_progress import _instance_snapshot, _visible_rows
from app.services.bot_integration import BotBindingError


def _review_reason(connection: Any, row: Any, node: dict[str, Any], state: str) -> str | None:
    """Use the same public reasons as H5; never expose raw audit details."""
    if row is None or state not in {"rejected", "audit_error", "expired"}:
        return None
    if node.get("kind") in {"file", "confirmation"}:
        for record in _audit_history(connection, row, node):
            if record.get("attemptNo") == row["attempt_no"] and record.get("passed") is False:
                reason = record.get("reason")
                if isinstance(reason, str) and reason:
                    return reason[:1000]
    summary = _audit_summary(row, state, node)
    reason = summary.get("reason") if isinstance(summary, dict) else None
    return reason[:1000] if isinstance(reason, str) and reason else None


def student_work_summary(
    identity: dict[str, object], *, flow_id: str | None = None,
    offset: int = 0, limit: int = 20, search: str | None = None,
) -> dict[str, Any]:
    """Read current runtime facts in one snapshot without advancing workflow state.

    ``get_instance`` intentionally mutates lazy runtime state and includes full
    drafts/submissions; this projection instead shares progress and routing
    readers and never returns those payloads, model prompts or teacher risk.
    """
    now = datetime.now(UTC)
    with get_connection() as connection:
        connection.execute("BEGIN")
        current = connection.execute(
            "SELECT status, bound_at, account_role, account_id FROM wecom_identity_bindings WHERE id = ?",
            (identity["bindingId"],),
        ).fetchone()
        if (current is None or current["status"] != "active"
                or current["bound_at"] != identity["boundAt"]
                or current["account_role"] != "student"
                or current["account_id"] != identity["accountId"]):
            raise BotBindingError("学生绑定已变更，请重新查询")
        rows = _visible_rows(connection, int(identity["accountId"]))
        if flow_id:
            rows = [row for row in rows if row["flow_id"] == flow_id]
        if search:
            rows = [row for row in rows if search.casefold() in str(row["flow_name"]).casefold()]
        total = len(rows)
        items = []
        for row in rows[offset:offset + limit]:
            snapshot = _instance_snapshot(connection, row, now)
            config = version_config(connection, row["flow_version_id"])
            instance_id = row["instance_id"]
            node_rows = connection.execute(
                """SELECT n.*, s.id AS submission_id, j.status AS audit_job_status,
                          j.attempt_count AS audit_attempt_count, j.result_json AS audit_result_json,
                          j.cancellation_reason AS audit_cancellation_reason
                   FROM node_instances n LEFT JOIN node_submissions s
                     ON s.node_instance_id = n.id AND s.attempt_no = n.attempt_no
                   LEFT JOIN audit_jobs j ON j.submission_id = s.id AND j.step_index IS NULL
                   WHERE n.flow_instance_id = ?""", (instance_id,),
            ).fetchall() if instance_id else []
            by_key = {node["node_key"]: node for node in node_rows}
            skipped, ready = set(), set()
            if instance_id:
                _, skipped, ready = resolve_routes(connection, instance_id, config)
            deadlines = version_deadlines(connection, row["flow_version_id"])
            overrides = {value["node_key"]: value["deadline_at"] for value in connection.execute(
                "SELECT node_key, deadline_at FROM node_deadline_overrides WHERE flow_instance_id = ?",
                (instance_id,),
            )} if instance_id else {}
            deadlines.update(overrides)
            nodes = []
            for node in config["nodes"]:
                key, kind = str(node["id"]), node.get("kind")
                if key in skipped or kind in {"branch", "or_gate"}:
                    continue
                stored = by_key.get(key)
                state = str(stored["status"]) if stored else "not_started"
                if stored and state in {"available", "draft", "rejected", "locked", "scheduled", "expired", "skipped"}:
                    pending = pending_node_status(key in ready, node.get("startAt"), deadlines.get(key), now, kind=kind)
                    state = state if pending == "available" and state in {"draft", "rejected"} else pending
                nodes.append({
                    "nodeKey": key, "title": str(node.get("title") or "未命名节点")[:300],
                    "kind": kind, "state": state,
                    "effectiveDeadline": deadlines.get(key),
                    "deadlineSource": "student_override" if key in overrides else "published_version",
                    "nextAction": _next_action(state, kind),
                    "studentVisibleReviewReason": _review_reason(connection, stored, node, state),
                    "requiredMaterials": {"status": "unknown"},
                    "missingMaterials": {"status": "unknown"},
                })
            items.append({
                "flowId": snapshot["flowId"], "flowVersionId": snapshot["flowVersionId"],
                "flowInstanceId": instance_id, "title": str(snapshot["flowName"])[:300],
                "state": snapshot["progressState"], "requiredTotal": snapshot["totalRequired"],
                "approvedCount": snapshot["completedRequired"], "remainingCount": snapshot["remainingRequired"],
                "submittedPendingCount": sum(node["state"] == "reviewing" for node in nodes),
                "nodes": nodes,
            })
    return {
        "bindingId": identity["bindingId"], "boundAt": identity["boundAt"],
        "asOf": now.isoformat(), "timezone": "Asia/Shanghai", "partial": False,
        "errors": [], "offset": offset, "limit": limit, "total": total,
        "hasMore": offset + len(items) < total, "items": items,
    }


def _next_action(state: str, kind: str | None) -> str:
    if state == "approved":
        return "completed"
    if state == "reviewing":
        return "wait_for_review"
    if state == "audit_error":
        return "retry_audit_on_web"
    if state in {"locked", "scheduled"}:
        return "wait_until_available"
    if state == "expired":
        return "check_deadline_on_web"
    if state == "not_started":
        return "enter_flow_on_web"
    if state == "rejected":
        return "revise_on_web"
    return "complete_on_web"
