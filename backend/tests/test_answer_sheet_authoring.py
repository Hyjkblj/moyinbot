import json
from copy import deepcopy
from pathlib import Path

import pytest

from app.domain.answer_sheet import AnswerSheetSubmissionError
from app.domain.answer_sheet_authoring import ManuscriptError, parse_display_rule, parse_manuscript
from app.domain.answer_sheet_rules import SourceCatalog, preview_rules, validate_rules

TESTS = Path(__file__).parent
SAMPLE = (TESTS.parents[1] / "docs/examples/answer-sheet-v1.txt").read_text(encoding="utf8")
FIXTURE = json.loads((TESTS / "fixtures/answer_sheet_rules_v1.json").read_text(encoding="utf8"))
FORMS = FIXTURE["forms"]
CATALOG = SourceCatalog(FIXTURE["questions"], FORMS)
RULES = FIXTURE["rules"]
FIRST = FIXTURE["cases"][0]
ATOM = RULES["visibleWhen"]["q2"]


def test_teacher_example_binds_to_shared_protocol():
    draft = parse_manuscript(SAMPLE, upstream_forms=FORMS)
    assert draft.manuscript_version == 1
    assert draft.rules == RULES
    assert draft.title == "数据结构小测"
    for definition, question in zip(FIXTURE["questions"], draft.questions, strict=True):
        assert definition == {k: question[k] for k in definition}
    assert draft.lines == {"q1": 4, "q2": 12, "q3": 19}
    assert draft.rule_lines == {"q2": 32, "q3": 33}
    assert draft.grading_key["answers"]["q2"]["correctOptionIds"] == ["A", "B"]
    assert "push(2)\npop()" in draft.questions[-1]["content"]
    assert draft.question_config()["gradingPolicy"]["scoringMode"] == "equal_100"


@pytest.mark.parametrize("case", FIXTURE["cases"], ids=lambda row: row["name"])
def test_shared_projection(case):
    document = {**RULES, "visibleWhen": case.get("conditions", RULES["visibleWhen"])}
    answers = deepcopy(case["answers"])
    preview = preview_rules(document, CATALOG, answers, case["approved"])
    assert preview == {
        "states": case["states"],
        "visibleIds": case["visible"],
        "answers": {k: case["answers"][k] for k in case["kept"]},
    }
    assert case["answers"] == answers


def test_restoring_visibility_does_not_restore_answers():
    kept = preview_rules(RULES, CATALOG, FIRST["answers"], FIRST["approved"])["answers"]
    kept["q1"] = {"selectedOptionId": "B"}
    hidden = preview_rules(RULES, CATALOG, kept, FIRST["approved"])
    hidden["answers"]["q1"] = {"selectedOptionId": "A"}
    shown = preview_rules(RULES, CATALOG, hidden["answers"], FIRST["approved"])
    assert shown["visibleIds"] == ["q1", "q2"]
    assert shown["answers"] == {"q1": FIRST["answers"]["q1"]}


def test_private_markdown_and_multiple_accepted_answers():
    script = """答题卡：示例
question q1 fill_blank:
题干：|
  以下两行均属于题干
  答案：示例
  当 q1 选择“是”时，显示 q2
答案：|
  PRIVATE_42
    第二行
答案：别名"""
    draft = parse_manuscript(script.replace("\n", "\r\n"))
    assert draft.grading_key["answers"]["q1"]["acceptedAnswerMarkdowns"] == [
        "PRIVATE_42\n  第二行", "别名",
    ]
    assert draft.rules["visibleWhen"] == {}
    assert "答案：示例" in draft.questions[0]["content"]
    assert "PRIVATE_42" not in repr(draft)
    assert "PRIVATE_42" not in json.dumps([draft.question_config(), draft.rules], ensure_ascii=False)
    assert draft.preview_grade({"q1": {"answerMarkdown": "别名"}})["score"] == 100


@pytest.mark.parametrize("line, target", [
    ('show q2 when q1 == "是"', "q2"),
    ("show q2 when q1 == A", "q2"),
    ("当q1选择「是」时，显示q2。", "q2"),
    ("当 q2 选择“出栈”且学籍登记.专业属于[“软件工程”，“网络工程”]时，显示 q3", "q3"),
])
def test_two_syntaxes_one_tree(line, target):
    assert parse_display_rule(line, CATALOG) == (target, RULES["visibleWhen"][target])


def test_explicit_id_and_quoted_label_are_distinct():
    questions = deepcopy(FIXTURE["questions"])
    questions[0]["options"][1]["content"] = "A"
    catalog = SourceCatalog(questions, [])
    assert parse_display_rule("show q2 when q1 == A", catalog)[1]["value"] == "A"
    assert parse_display_rule('show q2 when q1 == "A"', catalog)[1]["value"] == "B"
    questions[0]["options"][0]["content"] = "A"
    with pytest.raises(ValueError, match="不唯一"):
        parse_display_rule('show q2 when q1 == "A"', SourceCatalog(questions, []))


def test_mixed_group_and_legacy_field_binding():
    _, tree = parse_display_rule(
        "当（q1 选择“是”或 学籍登记.专业 已填写）且 q2 包含 B 时，显示 q3", CATALOG,
    )
    assert tree["all"][0]["any"][0] == ATOM
    assert tree["all"][1]["operator"] == "contains"
    catalog = SourceCatalog(FIXTURE["questions"], [{**FORMS[0], "infoFields": ["专业"]}])
    _, atom = parse_display_rule("当 学籍登记.专业 已填写 时，显示 q3", catalog)
    assert atom["source"]["fieldId"] == "legacy-0"


@pytest.mark.parametrize("line", [
    "show q2 when q2 == A",
    "show q1 when q3 is_answered",
    "show q2 when q1 == C",
    "show q2 when q1 contains A",
    "show q2 when q1 == A or q1 == B and q1 is_answered",
    "show q3 when q2 == A",
    "show q3 when q1 == A and",
    "show q2 when q1 in []",
    "show q2 when q1 in [A, A]",
    "show q2 when q1 in A",
    'show q2 when q1 == "是" extra',
    'show q2 when form["不存在"]["专业"] == "软件工程"',
    'show q2 when 学籍登记.专业 == abc',
    'show q2 when 学籍登记.方向 == "随意填写"',
    "show q2 when 学籍登记.工具 == js",
    "show q2 when (((((q1 == A)))))",
    "show q4 when q1 == A",
    "当学生懂了再追加一道题",
])
def test_invalid_rule_rejected(line):
    with pytest.raises(ValueError):
        parse_display_rule(line, CATALOG)


@pytest.mark.parametrize("old, new, reason", [
    ("题目 q3：", "题目 q1：", "重复"),
    ("类型：填空题", "类型：简答题", "请指定"),
    ("答案：2", "", "缺少标准答案"),
    ("答案：2", "答案：2\n答案：2", "填空标准答案"),
    ("标准答案：A", "标准答案：SECRET", "正确选项不存在"),
    ("answer: A, B", "answer: B, B", "多选标准答案"),
    ("类型：单选题", "类型：单选题\n必答：否", "必答"),
    ("类型：单选题", "类型：单选题\n分值：1", "均分"),
    ("百分均分", "按题分值", "分值"),
    ("B：否", "A：否", "选项代号重复"),
    ("B：否", "", "至少需要两个选项"),
    ("显示规则：", "按专业自动生成适合他的题目", "无法识别"),
    ("显示规则：", "show q2 when q1 == B", "一条规则"),
    ("显示规则：", "当 学籍登记.专业 已填写 时，显示 q1", "始终显示"),
])
def test_incomplete_or_ambiguous_script(old, new, reason):
    with pytest.raises(ManuscriptError, match=reason) as exc:
        parse_manuscript(SAMPLE.replace(old, new), upstream_forms=FORMS)
    assert exc.value.line >= 1
    assert "SECRET" not in str(exc.value)


def test_diagnostics_point_to_question_or_rule():
    with pytest.raises(ManuscriptError, match="题目 q2") as exc:
        parse_manuscript(SAMPLE.replace("A, B", "A, D"), upstream_forms=FORMS)
    assert exc.value.line == 12
    with pytest.raises(ManuscriptError, match="不存在") as exc:
        parse_manuscript(SAMPLE)
    assert exc.value.line == 33
    with pytest.raises(ManuscriptError, match="至少需要一道题"):
        parse_manuscript("答题卡：空")


def test_ambiguous_or_unavailable_catalog():
    with pytest.raises(ManuscriptError, match="名称重复"):
        parse_manuscript(SAMPLE, upstream_forms=[*FORMS, {**FORMS[0], "id": "copy"}])
    with pytest.raises(ManuscriptError, match="标识重复"):
        parse_manuscript(SAMPLE, upstream_forms=FORMS * 2)
    with pytest.raises(ManuscriptError, match="上游信息表"):
        parse_manuscript(SAMPLE, upstream_forms=[{**FORMS[0], "kind": "notice"}])
    with pytest.raises(ValueError, match="前序"):
        validate_rules(RULES, SourceCatalog(FIXTURE["questions"][::-1], FORMS))
    with pytest.raises(ValueError, match="超出范围"):
        validate_rules(RULES, SourceCatalog(FIXTURE["questions"], []))


def test_fill_blank_can_only_be_checked_for_presence():
    catalog = SourceCatalog([*FIXTURE["questions"], {"id": "q4", "type": "fill_blank"}], [])
    with pytest.raises(ValueError):
        parse_display_rule('show q4 when q3 == "2"', catalog)
    _, condition = parse_display_rule("当 q3 已作答时，显示 q4", catalog)
    rules = {**RULES, "visibleWhen": {"q4": condition}}
    assert preview_rules(rules, catalog, FIRST["answers"], {})["states"]["q4"] == "true"
    assert preview_rules(rules, catalog, {}, {})["states"]["q4"] == "false"


def test_boundary_for_condition_count_and_depth():
    tree = {"all": [{"any": [{"all": [{"any": [ATOM] * 32}]}]}]}
    validate_rules({**RULES, "visibleWhen": {"q2": tree}}, CATALOG)


def test_reference_bound_by_id_survives_rename_but_not_deletion():
    forms = deepcopy(FORMS)
    forms[0]["infoFields"][0]["label"] = "所学专业"
    validate_rules(RULES, SourceCatalog(FIXTURE["questions"], forms))
    with pytest.raises(ManuscriptError, match="不存在"):
        parse_manuscript(SAMPLE, upstream_forms=forms)
    forms[0]["infoFields"].pop(0)
    with pytest.raises(ValueError, match="超出范围"):
        validate_rules(RULES, SourceCatalog(FIXTURE["questions"], forms))


@pytest.mark.parametrize("condition", [
    {"all": []}, {"any": []}, {"all": [ATOM], "any": [ATOM]},
    {"all": [ATOM] * 33}, {"any": [{"all": [ATOM] * 16}, {"all": [ATOM] * 17}]},
    {"all": [{"all": [{"all": [{"all": [{"all": [ATOM]}]}]}]}]},
    {"expression": "q1 == A", "variables": []}, {**ATOM, "expression": "q1 == A"},
    {**ATOM, "source": {**ATOM["source"], "name": "题目一"}},
    {**ATOM, "source": {"kind": "memory", "fieldId": "major"}},
    {**ATOM, "operator": "is_empty"}, {**ATOM, "operator": "unknown"},
    {**ATOM, "operator": "in"}, {**ATOM, "operator": "in", "value": ["A"] * 33},
    {**ATOM, "value": ["A"]}, {**ATOM, "value": "是"}, {**ATOM, "value": ""},
    {**ATOM, "value": "a" * 501},
])
def test_invalid_ast(condition):
    with pytest.raises(ValueError):
        validate_rules({**RULES, "visibleWhen": {"q2": condition}}, CATALOG)


@pytest.mark.parametrize("document", [
    {}, {**RULES, "conditionVersion": True}, {**RULES, "conditionVersion": 2},
    {**RULES, "expression": ""}, {**RULES, "visibleWhen": {"missing": ATOM}},
])
def test_invalid_version_or_document(document):
    with pytest.raises(ValueError):
        validate_rules(document, CATALOG)


def test_equal_score_uses_visible_count_and_v3_rounding():
    draft = parse_manuscript(SAMPLE, upstream_forms=FORMS)
    wrong = {**FIRST["answers"], "q3": {"answerMarkdown": "1"}}
    grade = draft.preview_grade(wrong, upstream_forms=FORMS, approved_forms=FIRST["approved"])
    assert (grade["score"], grade["maxScore"]) == (66.67, 100)
    hidden = draft.preview_grade(wrong, upstream_forms=FORMS)
    assert (hidden["score"], hidden["maxScore"]) == (100, 100)
    assert [q["questionId"] for q in hidden["questionResults"]] == ["q1", "q2"]
    assert len(draft.questions) == len(draft.grading_key["answers"]) == 3
    with pytest.raises(AnswerSheetSubmissionError) as exc:
        draft.preview_grade({"q1": wrong["q1"]}, upstream_forms=FORMS)
    assert set(exc.value.field_errors) == {"q2"}
    with pytest.raises(AnswerSheetSubmissionError):
        draft.preview_grade({"q1": {"selectedOptionId": []}}, upstream_forms=FORMS)


def test_points_mode_excludes_hidden_answers_and_regrades_with_current_key():
    script = (SAMPLE.replace("百分均分", "按题分值")
              .replace("标准答案：A", "分值：3\n标准答案：A")
              .replace("answer: A, B", "points: 2\nanswer: A, B")
              .replace("答案：2", "分值：5\n答案：2"))
    draft = parse_manuscript(script, upstream_forms=FORMS)
    sample = FIXTURE["cases"][1]
    grade = draft.preview_grade(sample["answers"], upstream_forms=FORMS, approved_forms=sample["approved"])
    assert (grade["score"], grade["maxScore"]) == (0, 3)
    draft.grading_key["answers"]["q1"]["correctOptionId"] = "B"
    grade = draft.preview_grade(sample["answers"], upstream_forms=FORMS, approved_forms=sample["approved"])
    assert (grade["score"], grade["maxScore"]) == (3, 3)
