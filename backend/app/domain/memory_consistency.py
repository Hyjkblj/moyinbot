"""Published configuration for OA memory consistency checks."""

import re

SCRIPT_ID = "memory-consistency"
CONSISTENCY_STEP = 2_147_483_647
SEMANTIC_VERSION = 2
PROTOCOL_VERSION = 3
DOCUMENT_ADAPTER_VERSION = 1
REVIEW_FILE_FORMATS = frozenset({"xlsx", "xls", "doc", "docx", "pdf", "txt", "md", "markdown", "csv", "tsv", "pptx"})
_VARIABLE = re.compile(r"\{\{([^{}\r\n]{1,120})\}\}")
_LABEL = re.compile(r"[\w\s·、，：:./（）-]+")


CONSISTENCY_KINDS = frozenset({"form", "file", "answer_sheet"})
DEFAULT_RULE_TEXT = (
    "比对本次提交的每个字段值与学生的已有记录，判断是否为同一事实且值一致。"
    "仅在同主体、同属性、同时间段内值明确不兼容时判定冲突。"
    "信息缺失或无法确定时标记为未决，不判定冲突。"
)


def private_submission(node: dict) -> bool:
    return node.get("kind") in CONSISTENCY_KINDS


def should_run_consistency(node: dict, files: list[dict], *, adapter_version=0) -> dict:
    """Select the supported parts of a formal submission, independently of visibility."""
    from pathlib import PurePosixPath

    admitted = []
    excluded = set()
    if node.get("kind") == "file":
        for file in files:
            suffix = PurePosixPath(str(file.get("original_name", ""))).suffix.lower()
            if suffix.lstrip(".") in (REVIEW_FILE_FORMATS if adapter_version == 1 else {"xlsx"}):
                admitted.append(file["id"])
            else:
                excluded.add(suffix or "unknown")
    return {"applicable": node.get("kind") == "form" or bool(admitted),
            "admittedFileIds": admitted, "excludedFormats": sorted(excluded)}


def compile_consistency(node: dict) -> dict | None:
    if node.get("kind") not in CONSISTENCY_KINDS:
        return None
    from app.core.config import settings
    rule = node.get("consistencyReview")
    v3 = settings.memory_consistency_v3_enabled and node.get("kind") in {"form", "file"}
    if rule is None:
        return {"schemaVersion": PROTOCOL_VERSION if v3 else SEMANTIC_VERSION, "mode": "enforce",
                "ruleText": DEFAULT_RULE_TEXT, "variables": [], "cells": [],
                **({"alignmentContextVersion": 1, "documentAdapterVersion": DOCUMENT_ADAPTER_VERSION} if v3 else {})}
    if (not isinstance(rule, dict) or set(rule) - {"mode", "ruleText", "generatedRuleText", "ruleSource", "generatedAt", "modelCardId", "cells"}
            or rule.get("mode", "enforce") not in ("observe", "enforce")
            or node.get("kind") not in {"form", "file"}):
        raise ValueError("记忆一致性审核配置无效")
    text = rule.get("generatedRuleText") or rule.get("ruleText")
    if not isinstance(text, str) or not 1 <= len(text.strip()) <= 3000:
        raise ValueError("请输入 1 至 3000 字的记忆一致性审核规则")
    variables = [
        {"ref": f"v{index}", "expression": match[1].strip()}
        for index, match in enumerate(_VARIABLE.finditer(text), 1)
    ]
    remainder = _VARIABLE.sub("", text)
    if (not (0 if v3 else 1) <= len(variables) <= 8 or "{{" in remainder or "}}" in remainder
            or any(not _LABEL.fullmatch(item["expression"]) or "(" in item["expression"]
                   or ")" in item["expression"] for item in variables)):
        raise ValueError("请使用 1 至 8 个有效的 {{变量}} 引用")
    cells = rule.get("cells", [])
    if node["kind"] == "file":
        template = node.get("templateAsset")
        if (
            (not v3 and (not isinstance(template, dict) or not str(template.get("originalName", "")).lower().endswith(".xlsx")))
            or not isinstance(cells, list) or len(cells) > 50
        ):
            raise ValueError("文件一致性审核需要固定 XLSX 模板，最多登记 50 个校验单元格")
        normalized = []
        for cell in cells:
            if (
                not isinstance(cell, dict) or set(cell) != {"sheet", "cell", "label"}
                or not isinstance(cell["sheet"], str) or not 1 <= len(cell["sheet"].strip()) <= 31
                or not isinstance(cell["cell"], str) or not re.fullmatch(r"[A-Za-z]{1,3}[1-9][0-9]{0,6}", cell["cell"])
                or not isinstance(cell["label"], str) or not 1 <= len(cell["label"].strip()) <= 160
            ):
                raise ValueError("请填写有效的工作表、单元格和字段名称")
            from openpyxl.utils.cell import coordinate_to_tuple
            row, column = coordinate_to_tuple(cell["cell"])
            if row > 1_048_576 or column > 16_384:
                raise ValueError("Excel 单元格超出范围")
            normalized.append({**cell, "cell": cell["cell"].upper()})
        cells = normalized
        if len({(item["sheet"].casefold(), item["cell"]) for item in cells}) != len(cells):
            raise ValueError("Excel 单元格已重复登记")
    elif cells:
        raise ValueError("表单规则使用已发布的表单字段")
    return {"schemaVersion": PROTOCOL_VERSION if v3 else SEMANTIC_VERSION, "mode": "enforce",
            "ruleText": text.strip(), "variables": variables, "cells": cells,
            **({"alignmentContextVersion": 1, "documentAdapterVersion": DOCUMENT_ADAPTER_VERSION} if v3 else {})}
