"""Student-facing facts. No private archive payload is returned by this module."""
from app.core.database import get_connection
from app.repositories.student_progress import _visible_rows, _instance_snapshot, _now
from app.repositories.branch_state import resolve_routes
from app.repositories.flow_runtime_state import version_config


def task_performance(account_id):
    as_of = _now()
    flows = []
    with get_connection() as conn:
        conn.execute("BEGIN")
        for row in _visible_rows(conn, account_id):
            facts = _instance_snapshot(conn, row, as_of)
            config = version_config(conn, row["flow_version_id"])
            instance_id = row["instance_id"]
            skipped = resolve_routes(conn, instance_id, config)[1] if instance_id else set()
            required = {str(n["id"]) for n in config["nodes"] if n.get("kind") not in {"branch", "or_gate"}} - skipped
            submissions = conn.execute("""SELECT s.*, n.node_key, n.attempt_reset_no FROM node_submissions s
                JOIN node_instances n ON n.id=s.node_instance_id WHERE n.flow_instance_id=?""", (instance_id,)).fetchall() if instance_id else []
            eligible = [s for s in submissions if s["node_key"] in required]
            current_valid = [s for s in eligible if s["attempt_no"] > s["attempt_reset_no"] and s["status"] not in {"cancelled", "invalidated"}]
            submitted_nodes = len({s["node_key"] for s in current_valid})
            decided = [s for s in eligible if s["status"] in {"approved", "rejected"}]
            approved_attempts = sum(s["status"] == "approved" for s in decided)
            # Scores use the same existing release policy as the runtime, without
            # including question answers, audit internals or teacher-only reports.
            grades = []
            if instance_id:
                from app.repositories.flow_instances import get_version_answer_key
                from app.repositories.answer_sheet_grades import calculate_answer_sheet_grade, student_grade_view
                import json
                for node in config["nodes"]:
                    if node.get("kind") != "answer_sheet" or str(node["id"]) not in required:
                        continue
                    current = conn.execute("""SELECT s.payload_snapshot, n.attempt_no,n.attempt_reset_no
                        FROM node_instances n JOIN node_submissions s ON s.node_instance_id=n.id AND s.attempt_no=n.attempt_no
                        WHERE n.flow_instance_id=? AND n.node_key=?
                          AND s.attempt_no > n.attempt_reset_no
                          AND s.status NOT IN ('cancelled', 'invalidated')""", (instance_id, node["id"])).fetchone()
                    if not current or current["attempt_no"] == current["attempt_reset_no"]:
                        continue
                    answer_key = get_version_answer_key(conn, row["flow_version_id"], node["id"])["gradingKey"]
                    grade = calculate_answer_sheet_grade(node, answer_key, json.loads(current["payload_snapshot"]))
                    view = student_grade_view(grade, "score_only")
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
                "medianSubmitHours": facts["medianSubmitHours"], "grades": grades})
    return {"asOf": as_of.isoformat(), "flows": flows}
