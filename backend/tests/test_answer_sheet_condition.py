import pytest

from app.domain.answer_sheet import AnswerSheetConfigError, validate_public_answer_sheet


def _config(questions):
    return {"schemaVersion": "3.0", "questions": questions,
            "gradingPolicy": {"maxAttempts": 1, "feedback": "score_only"}}


def _node(questions):
    return {"kind": "answer_sheet", "title": "测试答题卡", "answerSheet": _config(questions)}


def _question(qid="q1", condition=None):
    question = {"id": qid, "type": "fill_blank", "content": "题目", "required": True,
                "blanks": [{"id": "b1", "points": 1}]}
    if condition is not None:
        question["condition"] = condition
    return question


def _condition(expression="{{分数}} < 90"):
    return {"expression": expression, "variables": [{"ref": "v1", "expression": "分数"}]}


def test_question_without_condition_accepted():
    validate_public_answer_sheet(_node([_question()]), require_publishable=False)


def test_question_with_condition_accepted():
    validate_public_answer_sheet(_node([_question(condition=_condition())]), require_publishable=False)


def test_condition_rejects_unknown_key():
    with pytest.raises(AnswerSheetConfigError):
        validate_public_answer_sheet(
            _node([_question(condition={"expression": "x", "bogus": 1})]), require_publishable=False)


def test_condition_requires_expression():
    with pytest.raises(AnswerSheetConfigError):
        validate_public_answer_sheet(
            _node([_question(condition={"expression": "", "variables": []})]), require_publishable=False)


def test_condition_limits_variables_to_eight():
    variables = [{"ref": f"v{i}", "expression": "x"} for i in range(9)]
    with pytest.raises(AnswerSheetConfigError):
        validate_public_answer_sheet(
            _node([_question(condition={"expression": "x", "variables": variables})]), require_publishable=False)


def test_condition_variable_shape():
    with pytest.raises(AnswerSheetConfigError):
        validate_public_answer_sheet(
            _node([_question(condition={"expression": "x", "variables": [{"ref": "v1"}]})]),
            require_publishable=False)
