"""V1 display rules for teacher-authored drafts. No lookup, publication or persistence."""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass
from typing import Literal

from app.domain.form_fields import normalize_form_fields, validate_form_config

Truth = Literal["true", "false", "unknown"]
MAX_DEPTH = 4
MAX_ATOMS = 32
MAX_VALUES = 32
MAX_LITERAL = 500
PRESENCE = frozenset({"is_answered", "is_empty"})
SCALAR = PRESENCE | {"equals", "not_equals", "in"}
MEMBERSHIP = PRESENCE | {"contains", "not_contains"}
OPERATORS = {
    "single_choice": SCALAR, "multiple_choice": MEMBERSHIP, "fill_blank": PRESENCE,
    "radio": SCALAR, "checkbox": MEMBERSHIP,
    "text": SCALAR | MEMBERSHIP, "textarea": SCALAR | MEMBERSHIP,
}


def upstream_forms(config: dict, target: str) -> list[dict]:
    parents: dict[str, list[str]] = {}
    for edge in config.get("edges", []):
        parents.setdefault(edge["target"], []).append(edge["source"])
    seen = set()
    pending = list(parents.get(target, []))
    while pending:
        key = pending.pop()
        if key in seen or key == target:
            continue
        seen.add(key)
        pending.extend(parents.get(key, []))
    return [
        {"id": n["id"], "kind": "form", "title": n["title"], "infoFields": n.get("infoFields", [])}
        for n in config.get("nodes", []) if n["id"] in seen and n.get("kind") == "form"
    ]


def normal_text(value: str) -> str:
    # Explicit set so Python and the browser trim exactly the same characters.
    return unicodedata.normalize("NFC", value.replace("\r\n", "\n").replace("\r", "\n")).strip(
        "\t\n\v\f\r \u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007"
        "\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000\ufeff"
    )


def _identifier(value: object) -> bool:
    return isinstance(value, str) and bool(normal_text(value)) and value == value.strip()


@dataclass(frozen=True)
class Source:
    kind: str
    options: tuple[tuple[str, str], ...]
    position: int = -1
    blank_ids: tuple[str, ...] = ()

    def option_id(self, label: str, *, quoted: bool) -> str:
        if not quoted:
            if any(key == label for key, _ in self.options):
                return label
            raise ValueError("选项代号不存在，请核对代号或用引号包围选项文字")
        matches = {key for key, name in self.options if normal_text(name) == normal_text(label)}
        if len(matches) != 1:
            raise ValueError("选项不存在或含义不唯一，请核对选项标识")
        return matches.pop()


class SourceCatalog:
    """The caller supplies an allowlist of upstream definitions, never student submissions."""

    def __init__(self, questions: list[dict], upstream_forms: list[dict]):
        self.questions: dict[str, Source] = {}
        self.fields: dict[tuple[str, str], Source] = {}
        self.names: dict[tuple[str, str], list[tuple[str, str]]] = {}
        for index, question in enumerate(questions):
            if not isinstance(question, dict) or question.get("type") not in (
                "single_choice", "multiple_choice", "fill_blank"
            ):
                raise ValueError("题目来源类型无效")
            key = question.get("id")
            if not _identifier(key) or key in self.questions:
                raise ValueError("题目标识为空或重复")
            options = question.get("options", [])
            if not isinstance(options, list) or any(
                not isinstance(o, dict) or not _identifier(o.get("id"))
                or not isinstance(o.get("content"), str) for o in options
            ):
                raise ValueError("题目选项配置无效")
            choices = tuple((o["id"], o["content"]) for o in options)
            if len({key for key, _ in choices}) != len(choices):
                raise ValueError("题目选项标识重复")
            self.questions[key] = Source(question["type"], choices, index, tuple(b["id"] for b in question.get("blanks", [])))
        node_ids = set()
        for node in upstream_forms:
            if (not isinstance(node, dict) or node.get("kind") != "form"
                    or not _identifier(node.get("id")) or not _identifier(node.get("title"))):
                raise ValueError("条件来源必须是上游信息表")
            if node["id"] in node_ids:
                raise ValueError("上游信息表标识重复")
            node_ids.add(node["id"])
            validate_form_config(node)
            for field in normalize_form_fields(node.get("infoFields", [])):
                key = (node["id"], field["id"])
                if not _identifier(field["id"]) or key in self.fields or not isinstance(field["label"], str):
                    raise ValueError("信息表字段标识为空或重复")
                choices = tuple((o["id"], o["label"]) for o in field.get("options") or [])
                if field.get("allowOther") is True:
                    choices += (("other", "其他"),)
                self.fields[key] = Source(field["type"], choices)
                name = (normal_text(node["title"]), normal_text(field["label"]))
                self.names.setdefault(name, []).append(key)

    def form_ref(self, title: str, label: str) -> dict:
        matches = self.names.get((normal_text(title), normal_text(label)), [])
        if len(matches) != 1:
            raise ValueError("上游信息表或字段不存在或名称重复")
        node, field = matches[0]
        return {"kind": "form_field", "nodeId": node, "fieldId": field}

    def resolve(self, ref: dict, target: str) -> Source:
        if not isinstance(ref, dict):
            raise ValueError("条件缺少来源")  # noqa: TRY004
        if ref.get("kind") == "question" and set(ref) == {"kind", "questionId"}:
            key = ref["questionId"]
            source = self.questions.get(key) if _identifier(key) else None
            if target not in self.questions or source is None or source.position >= self.questions[target].position:
                raise ValueError("只能引用当前答题卡的前序题目")
            return source
        if ref.get("kind") == "form_field" and set(ref) == {"kind", "nodeId", "fieldId"}:
            pair = (ref["nodeId"], ref["fieldId"])
            if all(map(_identifier, pair)) and pair in self.fields:
                return self.fields[pair]
        raise ValueError("条件来源无效或超出范围")


def validate_condition(tree: dict, target: str, catalog: SourceCatalog) -> None:
    """Check one bound tree, including type/option compatibility and finite complexity."""
    if not _identifier(target) or target not in catalog.questions:
        raise ValueError("显示目标题目不存在")
    remaining = MAX_ATOMS

    def visit(node: object, depth: int) -> None:
        nonlocal remaining
        if not isinstance(node, dict):
            raise ValueError("条件必须是比较或逻辑组")  # noqa: TRY004
        if set(node) in ({"all"}, {"any"}):
            children = next(iter(node.values()))
            if depth >= MAX_DEPTH or not isinstance(children, list) or not 1 <= len(children) <= MAX_ATOMS:
                raise ValueError("逻辑组不能为空或超过层数、数量限制")
            for child in children:
                visit(child, depth + 1)
            return
        remaining -= 1
        if remaining < 0:
            raise ValueError("每道题最多允许 32 个条件")
        source = catalog.resolve(node.get("source"), target)
        op = node.get("operator")
        if not isinstance(op, str) or op not in OPERATORS.get(source.kind, ()):
            raise ValueError("判断方式与来源类型不匹配")
        expected = {"source", "operator"} if op in PRESENCE else {"source", "operator", "value"}
        if set(node) != expected:
            raise ValueError("比较值缺失或条件含多余字段")
        if op in PRESENCE:
            return
        values = node["value"] if op == "in" else [node["value"]]
        if not isinstance(values, list) or not 1 <= len(values) <= MAX_VALUES:
            raise ValueError("候选列表必须包含 1 至 32 个值")
        for item in values:
            if not _identifier(item) or len(item) > MAX_LITERAL:
                raise ValueError("比较内容必须是去除首尾空白的 1 至 500 字文本")
            if source.kind in {"text", "textarea"}:
                if normal_text(item) != item:
                    raise ValueError("比较文本须规范化")
            elif not any(key == item for key, _ in source.options):
                raise ValueError("比较选项不存在")
        if len(set(values)) != len(values):
            raise ValueError("候选值不能重复")

    visit(tree, 0)


def validate_rules(document: dict, catalog: SourceCatalog) -> None:
    if (not isinstance(document, dict) or set(document) != {"conditionVersion", "visibleWhen"}
            or type(document["conditionVersion"]) is not int or document["conditionVersion"] != 1
            or not isinstance(document["visibleWhen"], dict)):
        raise ValueError("条件协议格式或版本无效")
    rules = document["visibleWhen"]
    for target, tree in rules.items():
        validate_condition(tree, target, catalog)
    if not catalog.questions.keys() - rules.keys():
        raise ValueError("答题卡至少需要一道始终显示的题目")


def read_answer(source: Source, raw: object) -> str | list[str] | None:
    """None means unknown. An empty string or empty list is a known blank."""
    if source.kind in {"text", "textarea"}:
        return normal_text(raw) if isinstance(raw, str) else None
    if not isinstance(raw, dict):
        return None
    if source.position >= 0 and len(raw) != 1:
        return None
    if source.kind == "fill_blank":
        if source.blank_ids:
            values = raw.get("blankValues")
            if (not isinstance(values, dict) or set(values) - set(source.blank_ids)
                    or any(not isinstance(v, str) for v in values.values())):
                return None
            return "answered" if all(normal_text(values.get(key, "")) for key in source.blank_ids) else ""
        text = raw.get("answerMarkdown")
        return normal_text(text) if isinstance(text, str) else None
    options = {key for key, _ in source.options}
    if source.kind in {"radio", "single_choice"}:
        if "selectedOptionId" not in raw:
            return None
        item = raw["selectedOptionId"]
        if item is None or item == "":
            return ""
        return item if isinstance(item, str) and item in options else None
    values = raw.get("selectedOptionIds")
    if (source.kind in {"checkbox", "multiple_choice"}
            and isinstance(values, list) and all(isinstance(v, str) and v in options for v in values)
            and len(values) == len(set(values))):
        return values
    return None


def _compare(node: dict, actual: str | list[str] | None) -> Truth:
    op = node["operator"]
    if actual is None or (not actual and op not in PRESENCE):
        return "unknown"
    if op in PRESENCE:
        match = bool(actual) == (op == "is_answered")
    elif op == "in":
        match = actual in node["value"]
    elif op in {"equals", "not_equals"}:
        match = (actual == node["value"]) == (op == "equals")
    else:
        match = (node["value"] in actual) == (op == "contains")
    return "true" if match else "false"


def preview_rules(document: dict, catalog: SourceCatalog, answers: dict, approved_forms: dict) -> dict:
    """Reference semantics for isolated examples, using only caller-supplied sample values."""
    validate_rules(document, catalog)
    states: dict[str, Truth] = {}
    kept = {}

    def evaluate(node: dict) -> Truth:
        if "all" in node or "any" in node:
            decisive: Truth = "false" if "all" in node else "true"
            outcomes = {evaluate(child) for child in next(iter(node.values()))}
            if decisive in outcomes:
                return decisive
            if "unknown" in outcomes:
                return "unknown"
            return "true" if "all" in node else "false"
        ref = node["source"]
        if ref["kind"] == "question":
            key = ref["questionId"]
            if states.get(key) != "true":
                return "unknown"
            actual = read_answer(catalog.questions[key], answers[key]) if key in answers else ""
        else:
            pair = (ref["nodeId"], ref["fieldId"])
            row = approved_forms.get(pair[0])
            raw = row.get(pair[1]) if isinstance(row, dict) else None
            actual = read_answer(catalog.fields[pair], raw)
        return _compare(node, actual)

    for key in catalog.questions:
        condition = document["visibleWhen"].get(key)
        states[key] = evaluate(condition) if condition else "true"
        if states[key] == "true" and key in answers:
            kept[key] = answers[key]
    return {
        "states": states,
        "visibleIds": [key for key, outcome in states.items() if outcome == "true"],
        "answers": kept,
    }
