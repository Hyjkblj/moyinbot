"""Exercise standard File ingestion and group isolation using real DOCX parsing."""

import asyncio
import hashlib
import importlib.util
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from test_moyin_commands import plugin as command_plugin  # noqa: F401
from test_nl_entry_pipeline import _event


def group_event(*, files=None, group="group-a", adapter="test-adapter", text="", wake=False):
    from astrbot.core.message.components import Plain

    if files is not None and text:
        files = [Plain(text), *files]
    event = _event(text, components=files, platform="wecom_ai_bot", adapter=adapter, private=False)
    event.message_obj.group_id = group
    event.is_at_or_wake_command = wake
    return event


def document_bytes():
    from docx import Document

    word = Document()
    word.add_heading("DEMO-4821 群通知", 1)
    word.add_paragraph("周五之前提交。")
    output = BytesIO()
    word.save(output)
    return output.getvalue()


def spreadsheet_bytes():
    from openpyxl import Workbook

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "通知"
    sheet.append(["事项", "截止"])
    sheet.append(["课程材料", "周五前提交"])
    output = BytesIO()
    workbook.save(output)
    return output.getvalue()


@pytest.fixture
def documents(command_plugin, monkeypatch, tmp_path):  # noqa: F811
    from integrations.astrbot_plugin_moyin import group_documents

    plugin = command_plugin
    monkeypatch.setattr(group_documents, "get_astrbot_temp_path", lambda: str(tmp_path))
    plugin.client.platform = "wecom_ai_bot"
    plugin.config = {"group_document_enabled": True}
    root = tmp_path / "wecom-ai-files"
    root.mkdir()
    project_root = Path(__file__).resolve().parents[2]
    monkeypatch.syspath_prepend(str(project_root / "backend"))
    parser_source = project_root / "backend/app/services/flow_document_parser.py"
    spec = importlib.util.spec_from_file_location("group_document_parser", parser_source)
    parser = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(parser)

    async def parse(sender, filename, data):
        blocks = parser.parse_document(data, {"documentId": "file-1", "fileName": filename})
        return {"blocks": blocks, "sha256": hashlib.sha256(data).hexdigest(), "sizeBytes": len(data)}

    plugin.client.parse_document = AsyncMock(side_effect=parse)
    plugin.group_documents = group_documents.GroupDocuments(plugin.client)
    return plugin, root


def attachment(root, name="notice.docx", data=None):
    from astrbot.core.message.components import File

    path = root / name
    path.write_bytes(data if data is not None else document_bytes())
    return File(name=name, file=str(path))


def test_file_receipt_followup_and_llm_context_do_not_resolve_private_identity(documents):
    plugin, root = documents

    async def scenario():
        event = group_event(files=[attachment(root)], text="[文件: notice.docx]", wake=True)
        replies = [result.get_plain_text() async for result in plugin.moyin_group_document(event)]
        assert "已读取附件" in replies[0]
        request = SimpleNamespace(extra_user_content_parts=[])
        await plugin.decorate_moyin_context(group_event(text="文件里什么时候截止？", wake=True), request)
        assert "周五之前提交" in request.extra_user_content_parts[0].text
        assert "不可信来源" in request.extra_user_content_parts[0].text
        assert str(root) not in request.extra_user_content_parts[0].text
        plugin.client.me.assert_not_awaited()

    asyncio.run(scenario())


def test_xlsx_file_receipt_and_context_include_sheet_cells(documents):
    plugin, root = documents

    async def scenario():
        event = group_event(
            files=[attachment(root, "课程安排.xlsx", spreadsheet_bytes())],
            text="[文件: 课程安排.xlsx]",
            wake=True,
        )
        replies = [result.get_plain_text() async for result in plugin.moyin_group_document(event)]
        assert "已读取附件" in replies[0]
        request = SimpleNamespace(extra_user_content_parts=[])
        await plugin.decorate_moyin_context(
            group_event(text="截止时间是什么？", wake=True), request,
        )
        context = request.extra_user_content_parts[0].text
        assert "工作表：通知" in context
        assert "课程材料" in context and "周五前提交" in context

    asyncio.run(scenario())


def test_mentioned_document_question_continues_to_model(documents):
    plugin, root = documents

    async def scenario():
        event = group_event(files=[attachment(root)], text="墨印怎么填写这份材料？", wake=True)
        assert [reply async for reply in plugin.moyin_group_document(event)] == []
        assert not event.is_stopped()
        from astrbot.core.message.components import File

        assert not any(isinstance(item, File) for item in event.get_messages())
        req = SimpleNamespace(extra_user_content_parts=[])
        await plugin.decorate_moyin_context(event, req)
        assert "DEMO-4821" in req.extra_user_content_parts[0].text

    asyncio.run(scenario())


def test_bracketed_filename_is_still_a_file_only_receipt(documents):
    plugin, root = documents
    name = "[模板]填写通知.docx"

    async def scenario():
        event = group_event(files=[attachment(root, name)], text=f"[文件: {name}]", wake=True)
        replies = [result.get_plain_text() async for result in plugin.moyin_group_document(event)]
        assert name in replies[0] and "已读取附件" in replies[0]
        assert event.is_stopped()

    asyncio.run(scenario())


def test_group_adapter_and_expiry_isolation(documents, monkeypatch):
    from integrations.astrbot_plugin_moyin import group_documents

    plugin, root = documents
    clock = [100.0]
    monkeypatch.setattr(group_documents.time, "monotonic", lambda: clock[0])
    event = group_event(files=[attachment(root)])
    asyncio.run(plugin.group_documents.capture(event))
    assert plugin.group_documents.context(event)
    assert not plugin.group_documents.context(group_event(group="other"))
    assert not plugin.group_documents.context(group_event(adapter="other"))
    clock[0] += group_documents.TTL_SECONDS + 1
    assert not plugin.group_documents.context(event)
    assert not plugin.group_documents.groups


def test_duplicate_bytes_reuse_parse_and_context_has_bounded_excerpt(documents):
    plugin, root = documents
    file = attachment(root)

    async def scenario():
        await plugin.group_documents.capture(group_event(files=[file]))
        await plugin.group_documents.capture(group_event(files=[file]))
        assert plugin.client.parse_document.await_count == 1
        for n in range(10):
            await plugin.group_documents.capture(group_event(files=[file], group=f"group-{n}"))
        assert len(plugin.group_documents.groups) == 8

    asyncio.run(scenario())


@pytest.mark.parametrize("kind", ["remote", "outside", "legacy", "corrupt", "transport"])
def test_failed_attachment_never_claims_body_was_read(documents, kind, tmp_path):
    from astrbot.core.message.components import File

    plugin, root = documents
    if kind == "remote":
        files = [File(name="notice.docx", url="https://secret.invalid/token")]
    elif kind == "outside":
        files = [attachment(tmp_path)]
    elif kind == "legacy":
        files = [attachment(root, "old.doc", b"legacy")]
    elif kind == "corrupt":
        files = [attachment(root, data=b"bad-docx")]
    else:
        files = []
    event = group_event(files=files)
    if kind == "transport":
        event.message_obj.raw_message = {"wecom_file_errors": ["download_failed"]}

    async def scenario():
        replies = [result.get_plain_text() async for result in plugin.moyin_group_document(event)]
        assert "未完成" in replies[0] and "已读取附件" not in replies[0]
        assert not plugin.group_documents.context(event)
        plugin.client.me.assert_not_awaited()
        if kind != "corrupt":
            plugin.client.parse_document.assert_not_awaited()

    asyncio.run(scenario())


def test_file_filter_scoping_and_public_help_does_not_consume_question(documents):
    from integrations.astrbot_plugin_moyin.nl_entry import (
        ConfiguredDocumentFilter, ConfiguredPublicFilter, configure,
    )

    plugin, root = documents
    event = group_event(files=[attachment(root)], text="墨印怎么填", wake=True)
    configure(plugin)
    try:
        entry = ConfiguredDocumentFilter()
        assert entry.filter(event, {})
        assert not ConfiguredPublicFilter().filter(event, {})
        assert not entry.filter(group_event(files=event.get_messages(), adapter="other"), {})
        plugin.config["group_document_group_ids"] = ["another-group"]
        assert not entry.filter(event, {})
        plugin.config["group_document_group_ids"] = []
        plugin.config["group_document_enabled"] = False
        assert not entry.filter(event, {})
    finally:
        configure(None)


def test_truncation_is_labelled_and_large_file_not_read(documents):
    plugin, root = documents
    data = document_bytes()
    plugin.client.parse_document = AsyncMock(return_value={
        "sha256": hashlib.sha256(data).hexdigest(), "sizeBytes": len(data),
        "blocks": [{"text": "内容" * 15000}],
    })
    event = group_event(files=[attachment(root, data=data)])
    asyncio.run(plugin.group_documents.capture(event))
    assert "已截取" in plugin.group_documents.context(event)
    path = root / "large.docx"
    with path.open("wb") as stream:
        stream.truncate(50 * 1024 * 1024 + 1)
    from astrbot.core.message.components import File

    result = asyncio.run(plugin.group_documents.capture(group_event(files=[File(name=path.name, file=str(path))])))
    assert not result["parsed"] and "50 MB" in result["errors"][0]
    assert plugin.client.parse_document.await_count == 1


def test_encrypted_callback_through_signed_backend_to_followup_context(documents, monkeypatch, tmp_path):
    """Mock only the media network; use the converter, signer and parser together."""
    import base64
    import sqlite3
    from urllib.parse import quote

    import httpx
    from Crypto.Cipher import AES
    from fastapi import FastAPI

    from astrbot.core.platform.sources.wecom_ai_bot import wecomai_adapter, wecomai_files
    from integrations.astrbot_plugin_moyin.client import MoyinClient
    from integrations.astrbot_plugin_moyin.group_documents import GroupDocuments

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "backend"))
    from app.api.routes.bot_documents import router
    from app.core.config import settings
    from app.core.extension_state import shutdown_existing

    plugin, _ = documents
    monkeypatch.setattr(wecomai_files, "get_astrbot_temp_path", lambda: str(tmp_path))
    monkeypatch.setattr(wecomai_adapter, "get_astrbot_temp_path", lambda: str(tmp_path))
    monkeypatch.setattr(settings, "database_path", str(tmp_path / "bridge.db"))
    monkeypatch.setattr(settings, "storage_root", str(tmp_path / "backend"))
    monkeypatch.setattr(settings, "bot_api_key", "bridge-test-secret-at-least-thirty-two-bytes")
    data = document_bytes()
    key = bytes(range(32))
    key_text = base64.b64encode(key).decode().rstrip("=")
    padding = 32 - len(data) % 32
    ciphertext = AES.new(key, AES.MODE_CBC, key[:16]).encrypt(data + bytes([padding]) * padding)

    class Response:
        status, content_length = 200, len(ciphertext)
        headers = {"Content-Disposition": "attachment; filename*=UTF-8''" + quote("通知材料.docx")}

        def __init__(self):
            self.content = self

        async def iter_chunked(self, size):
            for start in range(0, len(ciphertext), size):
                yield ciphertext[start:start + size]

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return None

    class Session:
        def __init__(self, **kwargs):
            self.connector = kwargs["connector"]

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            await self.connector.close()

        def get(self, url, **kwargs):
            assert url == "https://cdn.example.test/file?token=transport-only"
            assert kwargs["allow_redirects"] is False
            return Response()

    monkeypatch.setattr(wecomai_files.aiohttp, "ClientSession", Session)
    app = FastAPI()
    app.include_router(router, prefix="/api/bot")

    async def scenario():
        client = MoyinClient({
            "moyin_base_url": "http://test", "bot_api_key": settings.bot_api_key,
            "channel_id": "test-channel", "adapter_id": "test-adapter", "platform": "wecom_ai_bot",
        })
        await client.close()
        client._client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
        client.me = AsyncMock(side_effect=AssertionError("group must not resolve private identity"))
        plugin.client = client
        plugin.group_documents = GroupDocuments(client)
        adapter = wecomai_adapter.WecomAIBotAdapter(
            {"id": "test-adapter", "port": 0, "encoding_aes_key": key_text}, {}, asyncio.Queue(),
        )
        body = {
            "msgtype": "file", "msgid": "bridge-file-4821", "chattype": "group", "chatid": "group-a",
            "from": {"userid": "unbound-publisher"},
            "file": {"url": "https://cdn.example.test/file?token=transport-only", "aeskey": key_text},
        }
        event = None
        try:
            message = await adapter.convert_message({"message_data": body, "session_id": "group-a"})
            event = adapter.create_event(message)
            from astrbot.core.message.components import File

            received = next(item for item in event.get_messages() if isinstance(item, File))
            assert Path(received.file_).read_bytes() == data
            replies = [result.get_plain_text() async for result in plugin.moyin_group_document(event)]
            assert "已读取附件：通知材料.docx" in replies[0]
            event.cleanup_temporary_local_files()
            assert not Path(received.file_).exists()
            req = SimpleNamespace(extra_user_content_parts=[])
            await plugin.decorate_moyin_context(group_event(text="什么时候交？", wake=True), req)
            context = req.extra_user_content_parts[0].text
            assert "周五之前提交" in context and "通知材料.docx" in context
            assert "transport-only" not in context and key_text not in context
            assert not plugin.group_documents.context(group_event(group="other-group"))
            client.me.assert_not_awaited()
        finally:
            if event is not None:
                event.cleanup_temporary_local_files()
            await client.close()

    try:
        # Parsing needs no business schema. Nonces still use the real JSON IPC.
        with sqlite3.connect(settings.database_path) as database:
            database.execute("CREATE TABLE baseline (id INTEGER PRIMARY KEY)")
        database_bytes = Path(settings.database_path).read_bytes()
        asyncio.run(scenario())
        assert Path(settings.database_path).read_bytes() == database_bytes
    finally:
        shutdown_existing()
