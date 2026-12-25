from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest
from docx import Document
from docx.shared import Inches

HANDLER_PATH = (
    Path(__file__).resolve().parents[1]
    / "scripts"
    / "docx-completion-audit"
    / "handler.py"
)


@pytest.fixture()
def handler() -> ModuleType:
    module_name = "docx_markdown_completion_audit_handler"
    spec = importlib.util.spec_from_file_location(module_name, HANDLER_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


def _block(
    handler: ModuleType,
    block_id: str,
    kind: str,
    markdown: str,
    heading_path: tuple[str, ...] = (),
) -> object:
    return handler.MarkdownBlock(block_id, kind, heading_path, markdown)


def _settings() -> dict[str, object]:
    return {
        "temperature": 0,
        "requestTimeoutSeconds": 60,
        "maximumInputCharacters": 120000,
    }


def _payload(path: Path) -> dict[str, object]:
    return {
        "schemaVersion": "1.0",
        "files": [{"id": "file-1", "path": str(path), "extension": ".docx"}],
        "context": {
            "scriptParams": {"documentReviewPrompt": "# 基本信息\n\n学号不能为空。"},
            "scriptSettings": _settings(),
        },
        "modelConfig": {
            "baseUrl": "https://example.invalid",
            "apiKey": "test-key",
            "model": "test-model",
        },
    }


def test_split_document_separates_section_and_table(handler: ModuleType) -> None:
    markdown = """# 第一章

正文

| 字段 | 内容 |
| --- | --- |
| 姓名 | 张三 |
"""

    blocks = handler.split_document_markdown(markdown)

    assert [block.id for block in blocks] == ["chunk-001", "chunk-002"]
    assert blocks[0].kind == "section"
    assert blocks[1].kind == "table"
    assert blocks[1].heading_path == ("第一章",)


def test_split_review_rules_supports_unheaded_and_repeated_headings(
    handler: ModuleType,
) -> None:
    markdown = "前置要求\n\n# 表格\n\n填写姓名\n\n# 表格\n\n填写学号"

    blocks = handler.split_review_rules(markdown)

    assert [block.id for block in blocks] == ["rule-001", "rule-002", "rule-003"]
    assert blocks[0].heading_path == ()
    assert blocks[1].heading_path == ("表格",)
    assert blocks[2].heading_path == ("表格",)


def test_long_section_splits_only_at_blank_lines(handler: ModuleType) -> None:
    paragraph = "甲" * 7000

    blocks = handler.split_document_markdown(f"# 章节\n\n{paragraph}\n\n{paragraph}")

    assert len(blocks) == 2
    assert all(block.kind == "section" for block in blocks)
    assert all(block.heading_path == ("章节",) for block in blocks)
    assert "\n\n" not in blocks[1].markdown


def test_large_table_repeats_header_when_split(handler: ModuleType) -> None:
    rows = "\n".join(f"| {index} | {'甲' * 800} |" for index in range(20))
    markdown = f"| 序号 | 内容 |\n| --- | --- |\n{rows}"

    blocks = handler.split_document_markdown(markdown)

    assert len(blocks) > 1
    assert all(block.kind == "table" for block in blocks)
    assert all(block.markdown.startswith("| 序号 | 内容 |\n| --- | --- |") for block in blocks)


def test_structure_annotation_reports_empty_cell(handler: ModuleType, tmp_path: Path) -> None:
    path = tmp_path / "sample.docx"
    document = Document()
    document.add_heading("第一章", level=1)
    document.add_paragraph("正文")
    table = document.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "字段"
    table.cell(0, 1).text = "内容"
    table.cell(1, 0).text = "姓名"
    document.save(path)
    blocks = handler.split_document_markdown(
        "# 第一章\n\n正文\n\n| 字段 | 内容 |\n| --- | --- |\n| 姓名 | |"
    )

    annotated = handler.annotate_document_structure(path, blocks)

    assert [block.id for block in annotated] == ["chunk-001", "chunk-002"]
    assert 'empty_cells="R2C2"' in annotated[1].markdown


def test_structure_annotation_deduplicates_merged_cells(
    handler: ModuleType, tmp_path: Path
) -> None:
    path = tmp_path / "merged.docx"
    document = Document()
    table = document.add_table(rows=1, cols=2)
    table.cell(0, 0).merge(table.cell(0, 1))
    document.save(path)
    blocks = [
        _block(handler, "chunk-001", "table", "| 内容 | 内容 |\n| --- | --- |\n| | |")
    ]

    annotated = handler.annotate_document_structure(path, blocks)

    assert 'empty_cells="R1C1"' in annotated[0].markdown
    assert "R1C2" not in annotated[0].markdown


def test_structure_annotation_keeps_large_table_chunks_with_their_source_table(
    handler: ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    path = tmp_path / "two-tables.docx"
    document = Document()
    document.add_table(rows=2, cols=2)
    document.add_table(rows=2, cols=2)
    document.save(path)
    monkeypatch.setattr(handler, "MAX_CHUNK_CHARACTERS", 60)
    long_cell = "甲" * 50
    blocks = handler.split_document_markdown(
        "| 表一 | 内容 |\n| --- | --- |\n"
        f"| 1 | {long_cell} |\n| 2 | {long_cell} |\n\n"
        "| 表二 | 内容 |\n| --- | --- |\n| 1 | |"
    )

    annotated = handler.annotate_document_structure(path, blocks)

    assert len(annotated) == 3
    assert "table=1" in annotated[0].markdown
    assert "table=1" in annotated[1].markdown
    assert "table=2" in annotated[2].markdown


def test_structure_annotation_collects_header_table_text(
    handler: ModuleType, tmp_path: Path
) -> None:
    path = tmp_path / "header.docx"
    document = Document()
    header_table = document.sections[0].header.add_table(rows=1, cols=1, width=Inches(4))
    header_table.cell(0, 0).text = "页眉表格文字"
    document.add_paragraph("正文")
    document.save(path)
    blocks = [_block(handler, "chunk-001", "section", "正文")]

    annotated = handler.annotate_document_structure(path, blocks)

    assert len(annotated) == 2
    assert "页眉表格文字" in annotated[1].markdown


def test_build_model_messages_contains_every_rule_and_chunk(handler: ModuleType) -> None:
    rules = [
        _block(handler, "rule-001", "rule", "姓名不能为空"),
        _block(handler, "rule-002", "rule", "学号不能为空"),
    ]
    chunks = [
        _block(handler, "chunk-001", "section", "# 基本信息"),
        _block(handler, "chunk-002", "table", "| 学号 |\n| --- |\n| |"),
    ]

    messages = handler.build_model_messages(rules, chunks, 10000)
    system = messages[0]["content"]
    user = messages[1]["content"]

    assert [message["role"] for message in messages] == ["system", "user"]
    assert "你是文档审核员" in system
    assert user.count("<review_specification_json>") == 1
    assert user.count("<submitted_document_json>") == 1
    assert all(item.id in user for item in [*rules, *chunks])
    assert '"passed"' in system


def test_build_model_messages_rejects_oversized_input(handler: ModuleType) -> None:
    rules = [_block(handler, "rule-001", "rule", "审核要求")]
    chunks = [_block(handler, "chunk-001", "section", "正文")]

    with pytest.raises(ValueError, match="输入内容超过限制"):
        handler.build_model_messages(rules, chunks, 10)


def test_validate_model_result_accepts_failed_issue(handler: ModuleType) -> None:
    issues = handler.validate_model_result({
        "passed": False,
        "issues": ["基本信息 / 学号：学号为空"],
    })

    assert issues == ["基本信息 / 学号：学号为空"]


@pytest.mark.parametrize(
    "value",
    [
        {"passed": True, "issues": [], "extra": True},
        {"passed": True, "issues": ["不应同时通过"]},
        {"passed": False, "issues": []},
        {"passed": False, "issues": "学号为空"},
        {"passed": False, "issues": ["  "]},
        {"passed": False, "issues": ["重复问题", "重复问题"]},
        {"passed": False, "issues": ["甲" * 1001]},
    ],
)
def test_validate_model_result_rejects_invalid_protocol(
    handler: ModuleType, value: object
) -> None:
    with pytest.raises(ValueError):
        handler.validate_model_result(value)


def test_merge_issues_only_exposes_escaped_issue_text(handler: ModuleType) -> None:
    issues = ["基本信息 * 学号 原文为空。", "请填写本人完整学号。"]

    reason = handler.merge_issues_to_markdown(issues)

    assert "基本信息 \\* 学号 原文为空。" in reason
    assert "请填写本人完整学号。" in reason
    assert reason.splitlines() == [
        "- 基本信息 \\* 学号 原文为空。",
        "- 请填写本人完整学号。",
    ]


def test_run_returns_empty_reason_when_every_rule_passes(
    handler: ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    path = tmp_path / "sample.docx"
    Document().save(path)
    monkeypatch.setattr(handler, "convert_docx", lambda _: "# 基本信息\n\n学号：20260001")

    class PassingClient:
        def __init__(self, config: object) -> None:
            assert config

        def request_json(self, **_: object) -> dict[str, object]:
            return {"passed": True, "issues": []}

    monkeypatch.setattr(handler, "AuditLLMClient", PassingClient)

    result = handler.run(_payload(path))

    assert result["passed"] is True
    assert result["reason"] == ""
    assert result["details"]["issues"] == []


def test_run_returns_only_failed_corrections(
    handler: ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    path = tmp_path / "sample.docx"
    Document().save(path)
    monkeypatch.setattr(handler, "convert_docx", lambda _: "# 基本信息\n\n学号：")

    class FailingClient:
        def __init__(self, config: object) -> None:
            assert config

        def request_json(self, **_: object) -> dict[str, object]:
            return {"passed": False, "issues": ["基本信息 / 学号：学号为空"]}

    monkeypatch.setattr(handler, "AuditLLMClient", FailingClient)

    result = handler.run(_payload(path))

    assert result["passed"] is False
    assert result["details"]["checkedFileCount"] == 1
    assert result["details"]["issues"] == [
        {
            "fileId": "file-1",
            "code": "CONTENT_REQUIREMENT_NOT_MET",
            "message": "基本信息 / 学号：学号为空",
        }
    ]
    assert "基本信息 / 学号：学号为空" in result["reason"]


@pytest.mark.parametrize("failure", [ValueError("转换失败"), RuntimeError("请求失败")])
def test_run_propagates_system_failures(
    handler: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    failure: Exception,
) -> None:
    path = tmp_path / "sample.docx"
    Document().save(path)

    def fail(_: Path) -> str:
        raise failure

    monkeypatch.setattr(handler, "convert_docx", fail)

    with pytest.raises(type(failure)):
        handler.run(_payload(path))
