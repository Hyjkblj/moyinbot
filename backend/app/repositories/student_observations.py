"""Student-facing facts. No private archive payload is returned by this module."""
import json

from app.core.database import get_connection
from app.repositories.answer_sheet_grades import (
    answer_sheet_condition_form_values,
    calculate_answer_sheet_grade,
    student_grade_view,
)
from app.repositories.answer_sheet_keys import get_version_answer_key
from app.repositories.student_insight_facts import (
    SUBMISSION_KINDS,
    node_projection,
    required_keys,
    valid_submissions,
    visible_contexts,
)
from app.repositories.student_progress import _instance_snapshot, _now


def task_performance(account_id=None, *, user_id=None, user_generation=None):
    if user_id is not None or user_generation is not None:
        if not user_id or not user_generation:
            raise ValueError("用户主体无效")
        from app.repositories.users import resolve_account_id_for_user
        account_id = resolve_account_id_for_user(user_id, user_generation)
    if account_id is None:
        raise ValueError("缺少学生账号")
    as_of = _now()
    flows = []
    with get_connection() as conn:
        conn.execute("BEGIN")
        conn.execute("PRAGMA query_only=ON")
        for context in visible_contexts(conn, account_id, as_of):
            row = context["row"]
            facts = _instance_snapshot(conn, row, as_of)
            config = context["config"]
            instance_id = row["instance_id"]
            required = required_keys(context)
            submissions = conn.execute("""SELECT s.id,s.status,s.submitted_at,n.node_key FROM node_submissions s
                JOIN node_instances n ON n.id=s.node_instance_id WHERE n.flow_instance_id=?""", (instance_id,)).fetchall() if instance_id else []
            eligible = [s for s in submissions if s["node_key"] in required]
            current_valid = valid_submissions(conn, context)
            submitted_nodes = len({s["node_key"] for s in current_valid})
            nodes = node_projection(context, {s["node_key"] for s in current_valid})
            decided = [s for s in eligible if s["status"] in {"approved", "rejected"}]
            approved_attempts = sum(s["status"] == "approved" for s in decided)
            # Scores use the same existing release policy as the runtime, without
            # including question answers, audit internals or teacher-only reports.
            grades = []
            if instance_id:
                for node in config["nodes"]:
                    if node.get("kind") != "answer_sheet" or str(node["id"]) not in required:
                        continue
                    current = conn.execute("""SELECT s.id, s.payload_snapshot, n.attempt_no,n.attempt_reset_no
                        FROM node_instances n JOIN node_submissions s ON s.node_instance_id=n.id AND s.attempt_no=n.attempt_no
                        WHERE n.flow_instance_id=? AND n.node_key=?
                          AND s.attempt_no > n.attempt_reset_no
                          AND s.status NOT IN ('cancelled', 'invalidated')
                          AND julianday(s.submitted_at)<=julianday(?)""",
                        (instance_id, node["id"], as_of.isoformat())).fetchone()
                    if not current or current["attempt_no"] == current["attempt_reset_no"]:
                        continue
                    try:
                        answer_key = get_version_answer_key(conn, row["flow_version_id"], node["id"])["gradingKey"]
                        form_values = answer_sheet_condition_form_values(
                            conn, str(instance_id), config
                        )
                        grade = calculate_answer_sheet_grade(
                            node, answer_key, json.loads(current["payload_snapshot"]), form_values,
                            connection=conn, submission_id=current["id"],
                        )
                        view = student_grade_view(grade, node["answerSheet"]["gradingPolicy"]["feedback"])
                    except (ValueError, KeyError, TypeError):
                        # Missing/corrected grading evidence must not hide other
                        # current task facts or be presented as a zero score.
                        continue
                    if view:
                        grades.append({"nodeName": node.get("title") or node.get("name") or "答题节点",
                            "score": view.get("score"), "maxScore": view.get("maxScore")})
            total = facts["totalRequired"]
            flows.append({"flowId": row["flow_id"], "name": row["flow_name"],
                "requiredNodes": total, "completedNodes": facts["completedRequired"],
                "submittedNodes": submitted_nodes, "submissionCoverage": submitted_nodes / total if total else None,
                "approvedAttempts": approved_attempts, "decidedAttempts": len(decided),
                "attemptPassRate": approved_attempts / len(decided) if decided else None,
                "submissionCount": len(eligible), "overdueNodes": len(facts["evidence"]["overdueNodes"]),
                "medianSubmitHours": facts["medianSubmitHours"], "grades": grades,
                "submissionRequiredNodes": sum(context["nodes"][key].get("kind") in SUBMISSION_KINDS for key in required),
                "currentSubmissionCount": len(current_valid),
                "currentApprovedAttempts": sum(s["status"] == "approved" for s in current_valid),
                "currentDecidedAttempts": sum(s["status"] in {"approved", "rejected"} for s in current_valid),
                "pendingReviewNodes": sum(n["state"] == "reviewing" for n in nodes),
                "availableNodes": sum(n["state"] in {"available", "draft", "in_progress", "rejected"}
                                      and not n["overdue"] and n["nodeKey"] in context["ready"] for n in nodes),
                "nodes": nodes})
    return {"asOf": as_of.isoformat(), "flows": flows}


def behavior_metrics(task):
    """Current descriptive ratios; no first-pass, deadline or ability inference."""
    flows = task["flows"]
    return [
        {"id": "completion", "label": "节点完成率",
         "numerator": sum(f["completedNodes"] for f in flows), "denominator": sum(f["requiredNodes"] for f in flows)},
        {"id": "submission_coverage", "label": "提交覆盖率",
         "numerator": sum(f["submittedNodes"] for f in flows), "denominator": sum(f["submissionRequiredNodes"] for f in flows)},
        {"id": "attempt_pass", "label": "已判定提交通过率",
         "numerator": sum(f["currentApprovedAttempts"] for f in flows), "denominator": sum(f["currentDecidedAttempts"] for f in flows)},
    ]
