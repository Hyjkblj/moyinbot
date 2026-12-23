import pytest

from app.domain.file_identity import (
    expected_filename,
    normalize_file_identity_rule,
    validate_student_filename,
)
from app.services.memory_review_documents import check_document_identity


def test_filename_rule_expands_current_account_identity_and_keeps_extension():
    rule = normalize_file_identity_rule({
        "filenamePattern": "{{学号}}_{{姓名}}_课程作业",
        "mode": "strict",
        "verifyDocumentIdentity": True,
    })

    assert expected_filename(rule, "20260071", "上传学生", ".docx") == "20260071_上传学生_课程作业.docx"
    assert validate_student_filename(
        "20260071_上传学生_课程作业.docx", rule, "20260071", "上传学生", ".docx"
    ) == []


def test_filename_rule_rejects_unsupported_or_unsafe_templates():
    with pytest.raises(ValueError, match=r"\{\{学号\}\}"):
        normalize_file_identity_rule({"filenamePattern": "{{学号}}_材料", "mode": "strict"})
    with pytest.raises(ValueError, match="文件名"):
        normalize_file_identity_rule({
            "filenamePattern": "{{学号}}_{{姓名}}/材料", "mode": "strict"
        })
    with pytest.raises(ValueError):
        normalize_file_identity_rule({
            "filenamePattern": "{{学号}}_{{姓名}}_材料", "mode": "ignore"
        })


def test_filename_mismatch_can_warn_or_block_and_extension_remains_locked():
    warning_rule = normalize_file_identity_rule({
        "filenamePattern": "{{学号}}_{{姓名}}_材料",
        "mode": "warn",
    })
    warnings = validate_student_filename(
        "wrong-name.pdf", warning_rule, "20260071", "上传学生", ".docx"
    )
    assert warnings == ["文件名建议为“20260071_上传学生_材料.docx”。"]

    strict_rule = {**warning_rule, "mode": "strict"}
    with pytest.raises(ValueError, match="20260071_上传学生_材料.docx"):
        validate_student_filename("wrong-name.pdf", strict_rule, "20260071", "上传学生", ".docx")


def test_document_identity_checks_explicit_fields_without_guessing_unlabeled_text():
    observations = [
        {"label": "姓名", "value": "上传学生", "locator": {"format": "docx", "page": 1, "block": 1}},
        {"label": "学号", "value": "20260071", "locator": {"format": "docx", "page": 1, "block": 2}},
        {"label": "", "value": "项目内容示例", "locator": {"format": "docx", "page": 1, "block": 3}},
    ]

    result = check_document_identity(observations, "上传学生", "20260071")

    assert result["status"] == "matched"
    assert {item["field"] for item in result["checks"]} == {"姓名", "学号"}


def test_document_identity_reports_mismatch_and_missing_fields_separately():
    result = check_document_identity(
        [{"label": "姓名", "value": "其他学生", "locator": {"format": "docx", "page": 1}}],
        "上传学生",
        "20260071",
    )

    assert result["status"] == "mismatch"
    assert result["checks"] == [{
        "field": "姓名",
        "status": "mismatch",
        "expected": "上传学生",
        "observed": "其他学生",
        "locator": {"format": "docx", "page": 1},
    }]
    assert result["missingFields"] == ["学号"]


def test_document_only_identity_rule_does_not_invent_a_filename_requirement():
    rule = normalize_file_identity_rule({
        "filenamePattern": "",
        "mode": "strict",
        "verifyDocumentIdentity": True,
    })
    assert validate_student_filename("任意材料.docx", rule, "20260071", "上传学生", ".docx") == []
