import hashlib
import io
import os
import json
import textwrap
import zipfile
from pathlib import Path

import pytest

from app.core.config import settings
from app.services.audit_script_runtime import AuditScriptRuntimeDescriptor
from app.services.audit_script_parameters import AuditScriptConfig
from app.services.audit_script_executor import (
    AuditMaterial,
    AuditScriptExecutionError,
    execute_audit_script,
    stage_audit_materials,
)


class MemoryStorage:
    def __init__(self, objects: dict[str, bytes]):
        self.objects = objects

    def download_to_file(self, key: str, destination: Path) -> None:
        destination.write_bytes(self.objects[key])


def material(key: str, name: str, content: bytes, *, file_id: str = "file-1") -> AuditMaterial:
    return AuditMaterial(
        id=file_id,
        name=name,
        storage_key=key,
        content_type="application/octet-stream",
        size=len(content),
        sha256=hashlib.sha256(content).hexdigest(),
    )


def ooxml_bytes(folder: str) -> bytes:
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        archive.writestr("[Content_Types].xml", "<Types />")
        archive.writestr(f"{folder}/document.xml", "<root />")
    return output.getvalue()


def runtime_descriptor(path: Path, language: str) -> AuditScriptRuntimeDescriptor:
    return AuditScriptRuntimeDescriptor(
        script_id="script-id",
        generation=1,
        content_hash=hashlib.sha256(path.read_bytes()).hexdigest(),
        language=language,
        entry_path=path,
        config=AuditScriptConfig((), (), (), 4, "0" * 64),
    )


def runtime_materials() -> tuple[list[AuditMaterial], MemoryStorage]:
    pdf = b"%PDF-1.4\n%%EOF"
    png = b"\x89PNG\r\n\x1a\ncontent"
    return (
        [
            material("pdf-key", "申请.pdf", pdf, file_id="pdf-1"),
            material("png-key", "图片.png", png, file_id="png-1"),
        ],
        MemoryStorage({"pdf-key": pdf, "png-key": png}),
    )


def assert_runtime_root_clean(root: Path) -> None:
    assert root.exists()
    assert list(root.iterdir()) == []


def test_audit_runtime_has_explicit_node_configuration() -> None:
    assert settings.audit_node_executable
    assert Path(settings.audit_node_modules_path).name == "node_modules"


def test_docker_runtime_points_executor_at_installed_node_modules() -> None:
    dockerfile = Path(__file__).resolve().parents[1] / "Dockerfile"

    assert "AUDIT_NODE_MODULES_PATH=/opt/audit-runtime/node_modules" in dockerfile.read_text(
        "utf-8"
    )


def test_stage_audit_materials_validates_and_stages_multiple_files(tmp_path: Path) -> None:
    pdf = b"%PDF-1.4\n%%EOF"
    png = b"\x89PNG\r\n\x1a\ncontent"
    storage = MemoryStorage({"pdf-key": pdf, "png-key": png})

    staged = stage_audit_materials(
        [
            material("pdf-key", "申请.PDF", pdf, file_id="pdf-1"),
            material("png-key", "图片.png", png, file_id="png-1"),
        ],
        tmp_path,
        storage,
    )

    assert [item["extension"] for item in staged] == [".pdf", ".png"]
    assert all(Path(str(item["path"])).is_relative_to(tmp_path.resolve()) for item in staged)
    assert [Path(str(item["path"])).name for item in staged] == ["pdf-1.pdf", "png-1.png"]


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("unsafe.exe", b"MZ"),
        ("fake.pdf", b"not-a-pdf"),
        ("fake.docx", ooxml_bytes("xl")),
        ("fake.xlsx", ooxml_bytes("ppt")),
        ("fake.pptx", ooxml_bytes("word")),
    ],
)
def test_stage_audit_materials_rejects_unsupported_or_forged_files(
    tmp_path: Path, name: str, content: bytes
) -> None:
    storage = MemoryStorage({"secret/storage-key": content})

    with pytest.raises(AuditScriptExecutionError) as exc_info:
        stage_audit_materials([material("secret/storage-key", name, content)], tmp_path, storage)

    assert str(tmp_path) not in str(exc_info.value)
    assert "secret/storage-key" not in str(exc_info.value)


def test_stage_audit_materials_rejects_hash_mismatch(tmp_path: Path) -> None:
    content = b"%PDF-1.4\n%%EOF"
    wrong = material("pdf-key", "file.pdf", content)
    wrong = AuditMaterial(**{**wrong.__dict__, "sha256": "0" * 64})

    with pytest.raises(AuditScriptExecutionError):
        stage_audit_materials([wrong], tmp_path, MemoryStorage({"pdf-key": content}))


def test_stage_audit_materials_rejects_duplicate_file_ids(tmp_path: Path) -> None:
    first = b"%PDF-1.4\n%%EOF"
    second = b"%PDF-1.5\n%%EOF"
    storage = MemoryStorage({"first": first, "second": second})

    with pytest.raises(AuditScriptExecutionError, match="标识"):
        stage_audit_materials(
            [
                material("first", "first.pdf", first, file_id="duplicate"),
                material("second", "second.pdf", second, file_id="duplicate"),
            ],
            tmp_path,
            storage,
        )


@pytest.mark.skipif(os.name == "nt", reason="audit script pipe selector is POSIX-only")
@pytest.mark.parametrize("language", ["py", "js"])
def test_execute_audit_script_runs_multifile_json_protocol(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, language: str
) -> None:
    audit_root = tmp_path / "audit"
    monkeypatch.setattr(settings, "audit_temp_root", str(audit_root))
    monkeypatch.setenv("OSS_ACCESS_KEY_SECRET", "must-not-leak")
    suffix = ".py" if language == "py" else ".js"
    entry = tmp_path / f"handler{suffix}"
    if language == "py":
        entry.write_text(
            textwrap.dedent(
                """
                import json, os, sys
                payload = json.loads(sys.stdin.read())
                valid = (
                    len(payload["files"]) == 2
                    and payload["context"] == {"nodeId": "node-1"}
                    and "OSS_ACCESS_KEY_SECRET" not in os.environ
                )
                print(json.dumps({
                    "schemaVersion": "1.0", "passed": valid, "reason": "",
                    "details": {"checkedFileCount": len(payload["files"]), "issues": []}
                }))
                """
            ),
            "utf-8",
        )
    else:
        entry.write_text(
            """
            const fs = require("node:fs");
            const payload = JSON.parse(fs.readFileSync(0, "utf8"));
            const valid = payload.files.length === 2
              && payload.context.nodeId === "node-1"
              && !("OSS_ACCESS_KEY_SECRET" in process.env);
            process.stdout.write(JSON.stringify({schemaVersion: "1.0", passed: valid,
              reason: "", details: {checkedFileCount: payload.files.length, issues: []}}));
            """,
            "utf-8",
        )
    materials, storage = runtime_materials()

    result = execute_audit_script(
        runtime_descriptor(entry, language),
        materials,
        {"nodeId": "node-1"},
        storage=storage,
    )

    assert result["passed"] is True
    assert result["details"] == {"checkedFileCount": 2, "issues": []}
    assert_runtime_root_clean(audit_root)


def test_execute_audit_script_rejects_empty_materials(tmp_path: Path) -> None:
    entry = tmp_path / "handler.py"
    entry.write_text("pass", "utf-8")

    with pytest.raises(AuditScriptExecutionError, match="不能为空"):
        execute_audit_script(runtime_descriptor(entry, "py"), [], {}, storage=MemoryStorage({}))


@pytest.mark.skipif(os.name == "nt", reason="audit script pipe selector is POSIX-only")
@pytest.mark.parametrize(
    ("source", "setting", "limit", "message"),
    [
        ("import time; time.sleep(1)", "audit_script_timeout_seconds", 0.05, "超时"),
        ("import sys; sys.exit(2)", None, None, "执行失败"),
        ("print('not-json')", None, None, "输出协议无效"),
        (
            'print(\'{"schemaVersion":"2.0","passed":true,"reason":"","details":{"checkedFileCount":2,"issues":[]}}\')',
            None,
            None,
            "输出协议无效",
        ),
        (
            'print(\'{"schemaVersion":"1.0","passed":true,"reason":"","details":{"checkedFileCount":1,"issues":[]}}\')',
            None,
            None,
            "文件数量不一致",
        ),
        ("print('x' * 100)", "audit_script_stdout_max_bytes", 32, "标准输出超限"),
        (
            "import sys; sys.stderr.write('x' * 100); print('{}')",
            "audit_script_stderr_max_bytes",
            32,
            "标准错误超限",
        ),
    ],
)
def test_execute_audit_script_rejects_runtime_failures_and_cleans_temp_directory(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    source: str,
    setting: str | None,
    limit: float | int | None,
    message: str,
) -> None:
    audit_root = tmp_path / "audit"
    monkeypatch.setattr(settings, "audit_temp_root", str(audit_root))
    if setting:
        monkeypatch.setattr(settings, setting, limit)
    entry = tmp_path / "handler.py"
    entry.write_text(source, "utf-8")
    materials, storage = runtime_materials()

    with pytest.raises(AuditScriptExecutionError, match=message):
        execute_audit_script(runtime_descriptor(entry, "py"), materials, {}, storage=storage)

    assert_runtime_root_clean(audit_root)
