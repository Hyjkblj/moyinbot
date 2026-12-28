"""Published filename and account-identity checks for student file uploads."""

from __future__ import annotations

import re
import unicodedata
from pathlib import PurePosixPath
from typing import Any

_TOKENS = {"{{学号}}": "student_no", "{{姓名}}": "student_name",
           "{{用户编号}}": "user_number", "{{用户姓名}}": "user_name"}
_TOKEN_PATTERN = re.compile(r"\{\{[^{}\r\n]{1,80}\}\}")
_INVALID_FILENAME = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


def normalize_file_identity_rule(value: Any) -> dict[str, object]:
    if not isinstance(value, dict) or set(value) - {
        "filenamePattern", "mode", "verifyDocumentIdentity", "documentIdentityFields",
    }:
        raise ValueError("文件身份校验配置无效")
    pattern = value.get("filenamePattern", "")
    if not isinstance(pattern, str) or len(pattern) > 120:
        raise ValueError("文件名模板最多 120 个字符")
    pattern = unicodedata.normalize("NFC", pattern.strip())
    if pattern:
        tokens = set(_TOKEN_PATTERN.findall(pattern))
        legacy_tokens = {"{{学号}}", "{{姓名}}"}
        user_tokens = {"{{用户编号}}", "{{用户姓名}}"}
        if not (legacy_tokens <= tokens or user_tokens <= tokens):
            raise ValueError(
                "文件名模板必须同时包含 {{学号}}/{{姓名}} 或 {{用户编号}}/{{用户姓名}}"
            )
        remainder = _TOKEN_PATTERN.sub("", pattern)
        if "{{" in remainder or "}}" in remainder or _INVALID_FILENAME.search(remainder):
            raise ValueError("文件名模板包含不支持的占位符或文件名字符")
        if pattern in {".", ".."} or pattern.endswith((".", " ")):
            raise ValueError("文件名模板格式无效")
    mode = value.get("mode", "strict")
    if mode not in {"strict", "warn"}:
        raise ValueError("文件名规则模式只能为严格拦截或上传提醒")
    verify_document_identity = value.get("verifyDocumentIdentity", False)
    if type(verify_document_identity) is not bool:
        raise ValueError("正文身份核验设置无效")
    if not pattern and not verify_document_identity:
        raise ValueError("请填写文件名模板或开启正文身份核验")
    default_fields = (
        ["userNumber", "userName"]
        if pattern and {"{{用户编号}}", "{{用户姓名}}"} <= set(_TOKEN_PATTERN.findall(pattern))
        else ["studentNo", "name"]
    )
    fields = value.get("documentIdentityFields", default_fields)
    if (not isinstance(fields, list) or not fields
            or any(item not in {"studentNo", "name", "userNumber", "userName"} for item in fields)
            or len(set(fields)) != len(fields)):
        raise ValueError("正文身份核验至少选择编号或姓名中的一项")
    if not verify_document_identity and "documentIdentityFields" in value:
        raise ValueError("关闭正文身份核验时不能保留校验字段")
    return {
        "filenamePattern": pattern,
        "mode": mode,
        "verifyDocumentIdentity": verify_document_identity,
        "documentIdentityFields": fields if verify_document_identity else [],
    }


def expected_filename(rule: dict[str, object], student_no: str, student_name: str, suffix: str) -> str:
    values = {
        "{{学号}}": student_no, "{{姓名}}": student_name,
        "{{用户编号}}": student_no, "{{用户姓名}}": student_name,
    }
    rendered = str(rule["filenamePattern"])
    for token in _TOKENS:
        value = unicodedata.normalize("NFC", str(values[token]).strip())
        if not value or _INVALID_FILENAME.search(value):
            raise ValueError("当前账号身份信息无法用于文件名校验，请联系教师")
        rendered = rendered.replace(token, value)
    clean_suffix = str(suffix).lower()
    if clean_suffix and not clean_suffix.startswith("."):
        clean_suffix = f".{clean_suffix}"
    if not clean_suffix or not re.fullmatch(r"\.[a-z0-9]{1,12}", clean_suffix):
        raise ValueError("无法确定上传文件格式")
    return f"{unicodedata.normalize('NFC', rendered)}{clean_suffix}"


def validate_student_filename(
    uploaded_filename: str,
    rule: dict[str, object],
    student_no: str,
    student_name: str,
    required_suffix: str,
) -> list[str]:
    if not str(rule.get("filenamePattern") or "").strip():
        return []
    expected = expected_filename(rule, student_no, student_name, required_suffix)
    actual = unicodedata.normalize("NFC", PurePosixPath(str(uploaded_filename).replace("\\", "/")).name.strip())
    if actual.casefold() == expected.casefold():
        return []
    message = f"文件名建议为“{expected}”。"
    if rule["mode"] == "strict":
        raise ValueError(f"文件名必须为“{expected}”。")
    return [message]


def validate_template_suffix(uploaded_filename: str, template_filename: str) -> None:
    uploaded = PurePosixPath(str(uploaded_filename).replace("\\", "/")).suffix.lower()
    expected = PurePosixPath(str(template_filename).replace("\\", "/")).suffix.lower()
    if expected and uploaded != expected:
        raise ValueError(f"上传文件格式必须与模板一致（{expected}）。")


def validate_user_filename(
    uploaded_filename: str,
    rule: dict[str, object],
    user_number: str,
    user_name: str,
    required_suffix: str,
) -> list[str]:
    """Validate a canonical user's published filename identity rule."""
    return validate_student_filename(
        uploaded_filename, rule, user_number, user_name, required_suffix,
    )
