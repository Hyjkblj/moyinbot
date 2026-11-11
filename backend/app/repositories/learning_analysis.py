"""Bounded, read-only current facts; never converts workflow approval to mastery."""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta
import json

from app.core.database import get_connection
from app.core.extension_state import StateConflict, subject_key
from app.domain.sequence_contract import digest, now, timestamp
from app.repositories.answer_sheet_grades import calculate_answer_sheet_grade, student_grade_view
from app.repositories.answer_sheet_keys import get_version_answer_key
from app.repositories.branch_state import resolve_routes
from app.repositories.flow_runtime_state import version_config
from app.repositories.student_progress import _VISIBLE

MAPPING_VERSION = "task-category-p1-v1"
CATEGORIES = {"answer_sheet": "答题任务（仅总分）", "single_choice": "单选题",
    "multiple_choice": "多选题", "fill_blank": "填空题"}
LIMIT = 300


def collect_learning_analysis(account_id, expected_subject=None):
    # This is a current SQL snapshot, not a reconstruction of what was known at
    # an earlier prediction cutoff. Recomputed outcomes become available now.
    as_of = now()
    start = (datetime.fromisoformat(as_of) - timedelta(days=30)).isoformat()
    categories, signals, groups, configs = {}, [], defaultdict(list), {}
    excluded, retained = 0, 0
    with get_connection() as conn:
        conn.execute("BEGIN")
        subject = subject_key("student", account_id, conn)
        if expected_subject is not None and subject != expected_subject:
            raise StateConflict("学习分析期间账号代次发生变化")
        rows = conn.execute("""SELECT s.id AS submission_id, s.attempt_no, s.status,
                s.submitted_at, s.payload_snapshot, n.id AS node_instance_id, n.node_key,
                n.attempt_no AS current_attempt, visible.flow_version_id, visible.instance_id
            FROM (SELECT i.id AS instance_id, v.id AS flow_version_id
            """ + _VISIBLE + """ AND a.id=?) visible
            JOIN node_instances n ON n.flow_instance_id=visible.instance_id
            JOIN node_submissions s ON s.node_instance_id=n.id
            WHERE s.attempt_no>n.attempt_reset_no AND s.attempt_no<=n.attempt_no
            AND s.status NOT IN ('cancelled','invalidated')
            AND julianday(s.submitted_at)>=julianday(?) AND julianday(s.submitted_at)<=julianday(?)
            ORDER BY julianday(s.submitted_at) DESC, s.id DESC LIMIT ?
            """, (account_id, start, as_of, LIMIT + 1)).fetchall()
        skipped_by_instance = {}
        for row in rows[:LIMIT]:
            version = row["flow_version_id"]
            if version not in configs:
                config = version_config(conn, version)
                configs[version] = config
            node = next((n for n in configs[version]["nodes"] if str(n["id"]) == str(row["node_key"])), None)
            if node is None:
                excluded += 1
                continue
            if row["instance_id"] not in skipped_by_instance:
                skipped_by_instance[row["instance_id"]] = resolve_routes(conn, row["instance_id"], configs[version])[1]
            if str(row["node_key"]) in skipped_by_instance[row["instance_id"]]:
                continue
            groups[(row["instance_id"], row["node_key"])].append((row, node))
        repeated_nodes = improved = unchanged = decreased = compared = rejection_then_approved = 0
        scored_nodes = task_nodes = submission_count = 0
        for attempts in groups.values():
            attempts.sort(key=lambda item: (timestamp(item[0]["submitted_at"]), item[0]["attempt_no"]))
            current, node = attempts[-1]
            # Only the actual current attempt describes present performance.
            if current["attempt_no"] != current["current_attempt"]:
                excluded += len(attempts)
                continue
            submission_count += len(attempts)
            task_nodes += 1
            repeated_nodes += len(attempts) > 1
            if node.get("kind") != "answer_sheet":
                rejection_then_approved += (current["status"] == "approved"
                    and any(r["status"] == "rejected" for r, _ in attempts[:-1]))
                continue  # File/form review is not a question correctness label.
            try:
                key = get_version_answer_key(conn, current["flow_version_id"], str(current["node_key"]))
                feedback = node["answerSheet"]["gradingPolicy"]["feedback"]
                grade = calculate_answer_sheet_grade(node, key["gradingKey"], json.loads(current["payload_snapshot"]))
                view = student_grade_view(grade, feedback)
                if view is None or not view["maxScore"]:
                    excluded += 1
                    continue
                scored_nodes += 1
                rubric = digest([key["gradingHash"], key["generation"], grade["graderVersion"], node["answerSheet"]])
                base = {"authority": "objective_outcome", "subjectKey": subject,
                    "occurredAt": timestamp(current["submitted_at"]), "availableAt": as_of,
                    "disclosedAt": as_of, "availabilityBasis": "current_snapshot_recalculation",
                    "gradingHash": key["gradingHash"], "gradingGeneration": key["generation"],
                    "gradingUpdatedAt": key["updatedAt"], "rubricIdentity": rubric,
                    "mappingVersion": MAPPING_VERSION, "mappingValidated": False,
                    "assistance": "unknown", "attemptKind": "unknown" if len(attempts) == 1 else "repeat",
                    "submissionRef": current["submission_id"], "calibrated": False}
                signals.append({**base, "outcomeId": digest([current["submission_id"], rubric, "total"]),
                    "kind": "score", "score": view["score"], "maxScore": view["maxScore"]})
                if "questionResults" in view:
                    types = {q["id"]: q["type"] for q in node["answerSheet"]["questions"]}
                    entries = [(types[q["questionId"]], q["awardedPoints"], q["maxPoints"],
                        q.get("correct") if types[q["questionId"]] in {"single_choice", "multiple_choice"} else None,
                        q["questionId"]) for q in view["questionResults"]]
                else:
                    entries = [("answer_sheet", view["score"], view["maxScore"], None, None)]
                touched = set()
                for category, score, maximum, correct, question in entries:
                    bucket = categories.setdefault((category, rubric), {"category": category,
                        "categoryId": digest([subject, category, rubric])[:24], "rubricGeneration": key["generation"],
                        "label": CATEGORIES[category] + " · 评分标准批次 " + str(key["generation"]),
                        "taskCount": 0, "questionCount": 0, "correctQuestions": 0,
                        "awardedPoints": 0, "maxPoints": 0})
                    bucket["awardedPoints"] += score
                    bucket["maxPoints"] += maximum
                    bucket["questionCount"] += correct is not None
                    bucket["correctQuestions"] += correct is True
                    touched.add(category)
                    if question is not None and correct is not None and len(signals) < 400:
                        signals.append({**base, "outcomeId": digest([current["submission_id"], rubric, question]),
                            "kind": "question_result", "category": category, "correct": correct,
                            "score": score, "maxScore": maximum})
                for category in touched:
                    categories[(category, rubric)]["taskCount"] += 1
                if len(attempts) > 1:
                    first = attempts[0][0]
                    initial = calculate_answer_sheet_grade(node, key["gradingKey"], json.loads(first["payload_snapshot"]))
                    if initial is not None and initial["maxScore"] == grade["maxScore"]:
                        compared += 1
                        improved += grade["score"] > initial["score"]
                        unchanged += grade["score"] == initial["score"]
                        decreased += grade["score"] < initial["score"]
            except (ValueError, KeyError, TypeError):
                # An unavailable/corrected grading configuration is missing
                # evidence, never an invented zero. No payload enters logs.
                excluded += 1
        retained = len(rows[:LIMIT])
    available_at = now()  # Nothing recomputed here was available before this snapshot finished.
    for signal in signals:
        signal.update(availableAt=available_at, disclosedAt=available_at)
    category_view = [{**bucket, "scoreRate": bucket["awardedPoints"] / bucket["maxPoints"] if bucket["maxPoints"] else None}
        for _, bucket in sorted(categories.items(), key=lambda pair: (pair[0][0], pair[0][1]))]
    public = {"status": "observed" if task_nodes else "insufficient_evidence",
        "message": "展示最近30天当前可见任务的实际表现；评分标准修订后，历史提交按当前标准重新计算。"
            if task_nodes else "最近30天暂无可用于分析的任务记录。",
        "windowStart": start, "windowEnd": as_of, "asOf": available_at, "categories": category_view,
        "practice": {"taskNodes": task_nodes, "submissionCount": submission_count, "repeatedNodes": repeated_nodes,
            "rejectionThenApprovedNodes": rejection_then_approved},
        "subsequentAttempts": {"comparedNodes": compared, "improvedNodes": improved,
            "unchangedNodes": unchanged, "decreasedNodes": decreased},
        "mastery": None, "masteryMessage": "尚无可靠的知识点映射、独立作答证据及验证参数，暂不判断知识掌握程度。",
        "notes": ["题型合计得分率受任务难度影响，不用于跨学生能力比较。",
            "辅助情况未知；后续作答得分变化不等于独立掌握改善。",
            "只统计观察窗内的有效提交，重置前作答和已跳过节点不计入。"],
        "partial": len(rows) > LIMIT or excluded > 0}
    return {"subjectKey": subject, "generatedAt": available_at, "projection": public,
        "objectiveSignals": signals[:400], "coverage": {"retainedSubmissions": retained,
            "boundedSelection": len(rows) > LIMIT, "excluded": excluded, "scoredNodes": scored_nodes,
            "objectiveSignalsCapped": len(signals) > 400}}
