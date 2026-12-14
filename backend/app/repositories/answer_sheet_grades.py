"""Compute current grades without writing scores or changing submission state."""
from typing import Any

from app.domain.answer_sheet import grade_answer_sheet
from app.domain.form_fields import normalize_form_fields
import json


def calculate_answer_sheet_grade(node: dict[str, Any], answer_key: dict[str, Any] | None,
                                 payload: dict[str, Any] | None,
                                 form_values: dict[str, dict[str, Any]] | None = None,
                                 *, connection=None, submission_id: str | None = None) -> dict[str, Any] | None:
    if node.get("kind") != "answer_sheet" or payload is None or answer_key is None:
        return None
    context = None
    if "displayRules" in node.get("answerSheet", {}):
        from app.domain.answer_sheet import AnswerSheetConfigError
        row = connection.execute(
            "SELECT answer_sheet_context_json FROM node_submissions WHERE id = ?", (submission_id,),
        ).fetchone() if connection is not None and submission_id else None
        if row is None:
            return None
        try:
            context = json.loads(row["answer_sheet_context_json"])
            return grade_answer_sheet(node, answer_key, payload, form_values=form_values, context=context)
        except (AnswerSheetConfigError, json.JSONDecodeError, TypeError, AttributeError):
            return None
    return grade_answer_sheet(node, answer_key, payload, form_values=form_values, context=context)


def answer_sheet_condition_form_values(
    connection, flow_instance_id: str, config: dict[str, Any]
) -> dict[str, dict[str, Any]]:
    forms_by_key = {
        str(node["id"]): node
        for node in config.get("nodes", [])
        if isinstance(node, dict) and node.get("kind") == "form"
    }
    if not forms_by_key:
        return {}
    rows = connection.execute(
        """SELECT n.node_key, s.payload_snapshot
           FROM node_instances n
           JOIN node_submissions s
             ON s.node_instance_id = n.id AND s.attempt_no = n.attempt_no
           WHERE n.flow_instance_id = ? AND n.status = 'approved'""",
        (flow_instance_id,),
    ).fetchall()
    values = {}
    for row in rows:
        source = forms_by_key.get(row["node_key"])
        if source is None:
            continue
        try:
            payload = json.loads(row["payload_snapshot"])
        except (TypeError, json.JSONDecodeError):
            continue
        if isinstance(payload, dict):
            try:
                fields = normalize_form_fields(source.get("infoFields", []))
            except (TypeError, ValueError):
                continue
            values[str(source["id"])] = {
                str(field["id"]): payload[field["answerKey"]]
                for field in fields
                if field.get("answerKey") in payload
            }
    return values


def student_grade_view(
    grade: dict[str, Any] | None,
    feedback: str,
    *,
    answer_key: dict[str, Any] | None = None,
    after_deadline: bool = False,
) -> dict[str, Any] | None:
    if grade is None:
        return None
    visible = {
        "schemaVersion": grade.get("schemaVersion"),
        "graderVersion": grade.get("graderVersion"),
        "score": grade.get("score"),
        "maxScore": grade.get("maxScore"),
        "passed": grade.get("passed"),
    }
    if feedback != "score_only":
        visible["questionResults"] = grade.get("questionResults", [])
    if feedback == "full_after_deadline" and after_deadline and answer_key is not None:
        visible_ids = {item.get("questionId") for item in grade.get("questionResults", [])}
        visible["standardAnswers"] = {
            question_id: answer
            for question_id, answer in answer_key.get("answers", {}).items()
            if question_id in visible_ids
        }
    return visible
