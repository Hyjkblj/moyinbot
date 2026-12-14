"""Teacher text export preserves question and option IDs."""

import json


def quote(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def condition_text(tree: dict, catalog) -> str:
    if "all" in tree or "any" in tree:
        name = "all" if "all" in tree else "any"
        connector = " and " if name == "all" else " or "
        return "(" + connector.join(condition_text(c, catalog) for c in tree[name]) + ")"
    ref = tree["source"]
    source = (
        ref["questionId"]
        if ref["kind"] == "question"
        else (f"field[{quote(ref['nodeId'])}][{quote(ref['fieldId'])}]")
    )
    definition = (
        catalog.questions[ref["questionId"]]
        if ref["kind"] == "question"
        else (catalog.fields[(ref["nodeId"], ref["fieldId"])])
    )
    op = tree["operator"]
    if op in {"is_empty", "is_answered"}:
        return f"{source} {op}"

    def literal(value):
        return f"option[{quote(value)}]" if definition.options else quote(value)

    value = tree["value"]
    rendered = "[" + ", ".join(literal(v) for v in value) + "]" if op == "in" else literal(value)
    return f"{source} { {'equals': '==', 'not_equals': '!='}.get(op, op) } {rendered}"


def export_manuscript(title: str, config: dict, key: dict) -> str:
    from app.domain.answer_sheet_rules import SourceCatalog

    catalog = SourceCatalog(config["questions"], config.get("displaySources", []))
    lines = [
        "答题卡：" + title,
        "计分："
        + ("百分均分" if config["gradingPolicy"].get("scoringMode") == "equal_100" else "按题分值"),
    ]

    def block(name, value):
        lines.append(name + "：|")
        lines.extend("  " + line for line in value.split("\n"))

    for question in config["questions"]:
        if question["type"] == "fill_blank" and question.get("format") != "single_markdown_exact":
            raise ValueError("旧版多空题需先确认转换为精确填空")
        lines.extend(["", f"question {question['id']} {question['type']}:"])
        block("题干", question["content"])
        if config["gradingPolicy"].get("scoringMode") != "equal_100":
            lines.append(f"分值：{question['points']}")
        for option in question.get("options", []):
            block(f"option[{quote(option['id'])}]", option["content"])
        answer = key["answers"][question["id"]]
        if question["type"] == "single_choice":
            lines.append("答案：" + answer["correctOptionId"])
        elif question["type"] == "multiple_choice":
            lines.append("答案：" + ", ".join(answer["correctOptionIds"]))
        else:
            for value in answer.get("acceptedAnswerMarkdowns", [answer.get("answerMarkdown", "")]):
                block("答案", value)
    lines.extend(["", "显示规则："])
    for target, tree in config.get("displayRules", {}).get("visibleWhen", {}).items():
        lines.append(f"show {target} when {condition_text(tree, catalog)}")
    return "\n".join(lines) + "\n"
