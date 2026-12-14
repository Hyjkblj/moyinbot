"""Line-oriented V1 teacher manuscripts. Parsing is local, with no model or storage access."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

from app.domain.answer_sheet import (
    AnswerSheetSubmissionError,
    grade_answer_sheet,
    validate_private_answer_key,
    validate_public_answer_sheet,
)
from app.domain.answer_sheet_rules import (
    MAX_DEPTH,
    MAX_VALUES,
    PRESENCE,
    SourceCatalog,
    normal_text,
    preview_rules,
    read_answer,
    validate_condition,
    validate_rules,
)

_ID = r"[A-Za-z][A-Za-z0-9_-]{0,63}"
_FIELD = r"[A-Za-z0-9_\-\u3400-\u9fff]+"
_QUESTION = re.compile(rf"题目\s*({_ID})\s*[：:]")
_TYPED_QUESTION = re.compile(rf"question\s+({_ID})\s+([a-z_]+)\s*[：:]")
_SHOW = re.compile(rf"show\s+({_ID})\s+when\s+(.+)")
_WHEN = re.compile(rf"当(.+)时\s*[，,]\s*显示\s*({_ID})\s*。?")
_TYPES = {"单选题": "single_choice", "多选题": "multiple_choice", "填空题": "fill_blank"}
_TYPE_NAMES = {value: key for key, value in _TYPES.items()}
_ALIASES = {"答案": "标准答案", "answer": "标准答案", "prompt": "题干", "points": "分值"}
_OPS = {
    "==": "equals", "等于": "equals", "选择": "equals",
    "!=": "not_equals", "不等于": "not_equals",
    "包含": "contains", "contains": "contains",
    "不包含": "not_contains", "not_contains": "not_contains",
    "属于": "in", "in": "in",
    "已填写": "is_answered", "已作答": "is_answered", "is_answered": "is_answered",
    "为空": "is_empty", "is_empty": "is_empty",
}
_TOKEN = re.compile(
    rf'(?P<form>(?!(?:并且|或者|且|或))({_FIELD})\.({_FIELD}?))(?=\s|==|!=|等于|不等于|选择|包含|不包含|属于|已填写|已作答|为空|$)|(?P<quoted>"(?:[^"\\]|\\.)*"|“[^”]*”|「[^」]*」)'
    rf'|(?P<symbol>==|!=|[()\[\],，（）])|(?P<word>{_ID})'
    r'|(?P<chinese>并且|或者|且|或|等于|选择|不等于|包含|不包含|属于|已填写|已作答|为空)'
)
_PUNCT = {"（": "(", "）": ")", "，": ","}


class ManuscriptError(ValueError):
    """Only a location and a bounded diagnostic. Never echo a teacher's raw answer."""

    def __init__(self, line: int, message: str):
        self.line = line
        super().__init__(f"第 {line} 行，{message}")


def _tokens(text: str) -> list[tuple[str, str]]:
    result = []
    offset = 0
    while offset < len(text):
        if text[offset].isspace():
            offset += 1
            continue
        item = _TOKEN.match(text, offset)
        if not item or len(result) >= 2304:
            raise ValueError("条件语法无效或过长，请核对引号、来源和运算符")
        value = item[0]
        if item.lastgroup == "quoted":
            try:
                value = json.loads(value) if value.startswith('"') else value[1:-1]
                value.encode("utf-8")
            except ValueError:
                raise ValueError("引号内文字格式无效") from None
        else:
            value = _PUNCT.get(value, value)
        result.append((item.lastgroup, value))
        offset = item.end()
    return result


class _Predicate:
    def __init__(self, text: str, catalog: SourceCatalog, target: str):
        self.tokens = _tokens(text)
        self.index = 0
        self.catalog = catalog
        self.target = target

    def peek(self, *values: str) -> bool:
        if self.index >= len(self.tokens):
            return False
        kind, token = self.tokens[self.index]
        return kind != "quoted" and token in values

    def take(self, expected: str = "") -> tuple[str, str]:
        if self.index == len(self.tokens) or (expected and not self.peek(expected)):
            raise ValueError("条件不完整，请检查比较内容、列表和括号")
        item = self.tokens[self.index]
        self.index += 1
        return item

    def parse(self) -> dict:
        result = self.group(0)
        if self.index != len(self.tokens):
            raise ValueError("条件后有多余内容")
        validate_condition(result, self.target, self.catalog)
        return result

    def group(self, depth: int) -> dict:
        if depth > MAX_DEPTH:
            raise ValueError("条件括号嵌套过深")
        # Keep mixed connectors explicit rather than guessing the teacher's precedence.
        parts = []
        join = None
        while True:
            if self.peek("("):
                self.take()
                parts.append(self.group(depth + 1))
                self.take(")")
            else:
                parts.append(self.atom())
            if not self.peek("and", "且", "并且", "or", "或", "或者"):
                return {join: parts} if join else parts[0]
            mode = "all" if self.take()[1] in {"and", "且", "并且"} else "any"
            if join and join != mode:
                raise ValueError("且与或混用时请用括号明确分组")
            join = mode

    def atom(self) -> dict:
        kind, name = self.take()
        if kind == "form":
            ref = self.catalog.form_ref(*name.split("."))
        elif kind == "word" and name == "form" and self.peek("["):
            fields = []
            for _ in range(2):
                self.take("[")
                kind, value = self.take()
                if kind != "quoted":
                    raise ValueError("表单和字段名称请使用引号")
                fields.append(value)
                self.take("]")
            ref = self.catalog.form_ref(*fields)
        elif kind == "word" and name == "field" and self.peek("["):
            values = []
            for _ in range(2):
                self.take("[")
                token, value = self.take()
                if token != "quoted":
                    raise ValueError("字段 ID 请使用引号")
                values.append(value)
                self.take("]")
            ref = {"kind": "form_field", "nodeId": values[0], "fieldId": values[1]}
        elif kind == "word":
            ref = {"kind": "question", "questionId": name}
        else:
            raise ValueError("请引用题目标识或上游表单字段")
        source = self.catalog.resolve(ref, self.target)
        kind, raw_op = self.take()
        if kind == "quoted" or raw_op not in _OPS:
            raise ValueError("无法识别判断方式")
        op = _OPS[raw_op]
        if raw_op == "选择" and source.kind in {"checkbox", "multiple_choice"}:
            op = "contains"
        atom = {"source": ref, "operator": op}

        def literal() -> str:
            token_type, word = self.take()
            if token_type == "word" and word == "option" and self.peek("["):
                self.take("[")
                token_type, word = self.take()
                self.take("]")
                if token_type != "quoted" or not any(key == word for key, _ in source.options):
                    raise ValueError("选项代号不存在")
                return word
            if token_type != "quoted" and not (token_type == "word" and source.options):
                raise ValueError("请使用引号包围文本，或指定选项代号")
            if source.kind in {"text", "textarea"}:
                return normal_text(word)
            return source.option_id(word, quoted=token_type == "quoted")

        if op == "in":
            self.take("[")
            values = [literal()]
            while self.peek(","):
                self.take()
                if len(values) >= MAX_VALUES:
                    raise ValueError("候选列表过长")
                values.append(literal())
            self.take("]")
            atom["value"] = values
        elif op not in PRESENCE:
            atom["value"] = literal()
        return atom


def parse_display_rule(line: str, catalog: SourceCatalog) -> tuple[str, dict]:
    """Both controlled Chinese and pseudocode yield the same bound condition tree."""
    if not isinstance(line, str) or len(line) > 8192 or "\n" in line or "\r" in line:
        raise ValueError("单条显示规则最多 8192 字")
    if match := _SHOW.fullmatch(line.strip()):
        target, text = match.groups()
    elif match := _WHEN.fullmatch(line.strip()):
        text, target = match.groups()
    else:
        raise ValueError("请写成「当 … 时，显示 q2」或「show q2 when …」")
    if target not in catalog.questions:
        raise ValueError("显示目标题目不存在")
    return target, _Predicate(text, catalog, target).parse()


@dataclass
class TeacherDraft:
    """Private authoring result. The manuscript and keys never belong to a student node."""

    title: str
    questions: list[dict]
    grading_key: dict = field(repr=False)
    rules: dict
    lines: dict[str, int]
    scoring_mode: str
    manuscript_version: int = field(default=1, init=False)
    rule_lines: dict[str, int] = field(default_factory=dict)

    def question_config(self) -> dict:
        """Unconditional V3 question data for validation only. Rules are a separate contract."""
        policy = {"maxAttempts": 2, "feedback": "question_result"}
        if self.scoring_mode == "equal_100":
            policy["scoringMode"] = "equal_100"
        return {"schemaVersion": "3.0", "questions": self.questions, "gradingPolicy": policy}

    def preview_grade(self, answers: dict, *, upstream_forms: list[dict] | None = None,
                      approved_forms: dict | None = None) -> dict:
        """Grade a synthetic example with the V3 grader, projecting both sides identically."""
        catalog = SourceCatalog(self.questions, upstream_forms or [])
        if not isinstance(answers, dict) or answers.keys() - catalog.questions.keys():
            raise AnswerSheetSubmissionError({"_payload": "作答包含未知题目"})
        preview = preview_rules(self.rules, catalog, answers, approved_forms or {})
        invalid = {
            k: "作答格式无效" for k, answer in preview["answers"].items()
            if read_answer(catalog.questions[k], answer) is None
        }
        if invalid:
            raise AnswerSheetSubmissionError(invalid)
        visible = set(preview["visibleIds"])
        config = self.question_config()
        config["questions"] = [q for q in self.questions if q["id"] in visible]
        node = {"kind": "answer_sheet", "title": self.title, "answerSheet": config}
        key = {**self.grading_key, "answers": {k: self.grading_key["answers"][k] for k in visible}}
        return grade_answer_sheet(node, key, {"answers": preview["answers"]})


@dataclass
class _Question:
    key: str
    line: int
    properties: dict[str, str] = field(default_factory=dict)
    options: list[dict] = field(default_factory=list)
    answers: list[str] = field(default_factory=list)

    def add(self, key: str, text: str) -> None:
        if not text.strip():
            raise ValueError("题目属性不能为空")
        if key == "标准答案":
            self.answers.append(text)
        elif key in {"题干", "类型", "分值", "必答"}:
            if key in self.properties:
                raise ValueError("题目属性重复")
            self.properties[key] = text
        elif re.fullmatch("[A-Z]", key) or key.startswith("option:"):
            key = key.removeprefix("option:")
            if any(option["id"] == key for option in self.options):
                raise ValueError("选项代号重复")
            self.options.append({"id": key, "content": text})
        else:
            raise ValueError("无法识别题目属性")

    def build(self, mode: str) -> tuple[dict, dict]:
        kind = _TYPES.get(self.properties.get("类型"))
        if not kind:
            raise ValueError("请指定单选题、多选题或填空题")
        if self.properties.get("必答", "是") != "是":
            raise ValueError("第一版只支持可见题必答")
        points = self.properties.get("分值")
        if mode == "equal_100" and points is not None:
            raise ValueError("均分模式不能填写单题分值，请指定「计分：按题分值」")
        if mode == "points" and not re.fullmatch("[1-9][0-9]{0,5}", points or ""):
            raise ValueError("请为每题指定 1 至 999999 的整数分值")
        if not self.answers:
            raise ValueError("缺少标准答案")
        question = {
            "id": self.key, "content": self.properties.get("题干", ""), "type": kind,
            "required": True, "points": int(points or 1),
        }
        answer = {"type": kind}
        if kind == "fill_blank":
            if self.options:
                raise ValueError("精确填空不接受选项")
            question["format"] = "single_markdown_exact"
            answer.update(format="single_markdown_exact", acceptedAnswerMarkdowns=self.answers)
        else:
            question["options"] = self.options
            if len(self.answers) != 1:
                raise ValueError("选择题只能写一行标准答案")
            if kind == "single_choice":
                answer["correctOptionId"] = self.answers[0]
            else:
                answer.update(mode="exact_set", correctOptionIds=re.split(r"\s*[,，]\s*", self.answers[0]))
        return question, answer


def _read_script(text: str):
    """Read declarations. A multiline body terminates only at the next unindented line."""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    title = ""
    mode = None
    questions: dict[str, _Question] = {}
    rules = []
    current = None
    index = 0
    while index < len(lines):
        number = index + 1
        line = lines[index].strip()
        index += 1
        if not line:
            continue
        if not title:
            header = re.fullmatch(r"答题卡\s*[：:]\s*(.+)", line)
            if not header:
                raise ManuscriptError(number, "第一行请填写答题卡名称")
            title = header[1]
        elif match := re.fullmatch(r"计分\s*[：:]\s*(百分均分|按题分值)", line):
            if mode or questions:
                raise ManuscriptError(number, "计分方式只能在第一题前声明一次")
            mode = "points" if match[1] == "按题分值" else "equal_100"
        elif match := _QUESTION.fullmatch(line) or _TYPED_QUESTION.fullmatch(line):
            if match[1] in questions:
                raise ManuscriptError(number, "题目标识重复")
            current = _Question(match[1], number)
            if match.re is _TYPED_QUESTION:
                if match[2] not in _TYPE_NAMES:
                    raise ManuscriptError(number, "请指定 single_choice、multiple_choice 或 fill_blank")
                current.add("类型", _TYPE_NAMES[match[2]])
            questions[current.key] = current
        elif line in {"显示规则：", "显示规则:"}:
            current = None
        elif line.startswith("当") or re.match(r"show\s", line):
            rules.append((number, line))
            current = None
        elif current and line in {"选项：", "选项:"}:
            continue
        elif current and (match := re.fullmatch(r'(类型|必答|分值|题干|标准答案|答案|prompt|answer|points|[A-Z]|option\["(?:[^"\\]|\\.)*"\])\s*[：:]\s*(.*)', line)):
            key = _ALIASES.get(match[1], match[1])
            if key.startswith('option["'):
                key = "option:" + json.loads(key[7:-1])
            value = match[2]
            if value == "|" and key not in {"类型", "必答", "分值"}:
                body = []
                while index < len(lines) and (lines[index].startswith("  ") or not lines[index].strip()):
                    body.append(lines[index][2:])
                    index += 1
                value = "\n".join(body).rstrip("\n")
            try:
                current.add(key, value)
            except ValueError as error:
                raise ManuscriptError(number, str(error)) from None
        else:
            raise ManuscriptError(number, "无法识别该行，请核对声明格式或将自由描述留待教师确认")
    if not questions:
        raise ManuscriptError(1, "至少需要一道题目")
    return title, mode or "equal_100", questions, rules


def parse_manuscript(text: str, *, upstream_forms: list[dict] | None = None) -> TeacherDraft:
    """Parse a private V1 draft against declared upstream definitions. Does not publish it."""
    if not isinstance(text, str) or len(text) > 100_000:
        raise ManuscriptError(1, "题稿必须为不超过 100000 字的文本")
    title, mode, items, rules = _read_script(text)
    key = {"schemaVersion": "3.0", "graderVersion": "answer-sheet-v3", "answers": {}}
    draft = TeacherDraft(title, [], key, {"conditionVersion": 1, "visibleWhen": {}}, {}, mode)
    for item in items.values():
        try:
            question, answer = item.build(mode)
            # Reuse Moyin's public and private checks without adding authoring metadata to either.
            public = {**draft.question_config(), "questions": [question]}
            node = {"kind": "answer_sheet", "title": "题稿", "answerSheet": public}
            validate_public_answer_sheet(node, require_publishable=True)
            validate_private_answer_key(
                node, {**key, "answers": {item.key: answer}}, require_publishable=True,
            )
        except ValueError as error:
            detail = str(error).removeprefix("答题卡“题稿”").removeprefix("第 1 题")
            detail = detail.removeprefix(f"题目“{item.key}”")
            raise ManuscriptError(item.line, f"题目 {item.key}，{detail}") from None
        draft.questions.append(question)
        key["answers"][item.key] = answer
        draft.lines[item.key] = item.line
    try:
        catalog = SourceCatalog(draft.questions, upstream_forms or [])
    except ValueError as error:
        raise ManuscriptError(1, str(error)) from None
    for line, rule in rules:
        try:
            target, condition = parse_display_rule(rule, catalog)
            if target in draft.rules["visibleWhen"]:
                raise ValueError("同一题只能声明一条规则，请用「且」「或」组合条件")
            draft.rules["visibleWhen"][target] = condition
            draft.rule_lines[target] = line
        except ValueError as error:
            raise ManuscriptError(line, str(error)) from None
    try:
        validate_rules(draft.rules, catalog)
    except ValueError as error:
        raise ManuscriptError(rules[-1][0] if rules else 1, str(error)) from None
    return draft


def compiled_config(draft: TeacherDraft, forms: list[dict], policy: dict | None = None) -> dict:
    """Publishable shape shared by the teacher compiler and the runtime validator."""
    config = draft.question_config()
    if policy is not None:
        config["gradingPolicy"] = {**policy}
        config["gradingPolicy"].pop("scoringMode", None)
        if draft.scoring_mode == "equal_100":
            config["gradingPolicy"]["scoringMode"] = "equal_100"
    config["displayRules"] = draft.rules
    config["displaySources"] = forms
    return config
