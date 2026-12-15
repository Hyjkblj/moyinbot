"""Verify CLI history-to-parser ingestion without enterprise credentials or network."""
# ruff: noqa: F811

import asyncio
import json
import sys
from datetime import datetime, timedelta
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from openpyxl import Workbook

from test_group_documents import document_bytes, documents, group_event  # noqa: F401
from test_moyin_commands import plugin as command_plugin  # noqa: F401

from integrations.astrbot_plugin_moyin.wecom_cli import WecomCliRunner, WecomCliSettings
from integrations.astrbot_plugin_moyin.wecom_group_files import WecomGroupFileReader, group_mappings


def xlsx_bytes():
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "报名表"
    sheet.append(["姓名", "材料"])
    sheet.append(["林同学", "周五前提交"])
    output = BytesIO()
    workbook.save(output)
    return output.getvalue()


class FakeReader(WecomGroupFileReader):
    def __init__(self, directory, names=None):
        super().__init__(WecomCliSettings(sys.executable, str(directory), "test-bot"), directory)
        self._identity = AsyncMock()
        self.calls = []
        self.names = names or ["notice.docx"]
        self.page_more = False
        self.mode = "normal"
        self.data = document_bytes()

    async def _run(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        work = kwargs["cwd"]
        assert work.parent == self.directory.resolve()
        if args[:3] == ("chat", "messages", "list"):
            payload = json.loads(args[4])
            assert payload["chat_id"] == "opaque-cli-group"
            end = datetime.strptime(payload["end_time"], "%Y-%m-%d %H:%M:%S")
            return {"has_more": self.page_more, "next_cursor": "next", "messages": [
                {"msg_type": "file", "send_time": (end - timedelta(seconds=10)).strftime("%Y-%m-%d %H:%M:%S"),
                 "file": {"file_name": name, "media_id": f"media-{i}"}}
                for i, name in enumerate(self.names)
            ]}
        assert args[:3] == ("message", "files", "get")
        if self.mode == "slow":
            await asyncio.Event().wait()
        path = work / "download.docx"
        path.write_bytes(self.data)
        if self.mode == "outside":
            path = self.directory / "outside.docx"
            path.write_bytes(self.data)
        result = {"file_path": str(path)}
        if self.mode == "wrong-id":
            result["media_id"] = "wrong"
        return {"media_item": result}


def configured(plugin, tmp_path):
    plugin.config["group_document_cli_groups"] = ["group-a=opaque-cli-group"]
    plugin.group_file_reader = FakeReader(tmp_path / "cli-pulls")
    return plugin.group_file_reader


def test_cli_separate_file_question_real_parser_cache_and_scope(documents, tmp_path):
    plugin, _ = documents
    reader = configured(plugin, tmp_path)

    async def scenario():
        event = group_event(text="文件里什么时候截止？", wake=True)
        replies = [reply async for reply in plugin.moyin_group_document(event)]
        assert replies == [] and not event.is_stopped()
        req = SimpleNamespace(extra_user_content_parts=[])
        await plugin.decorate_moyin_context(event, req)
        assert "周五之前提交" in req.extra_user_content_parts[0].text
        assert "不可信来源" in req.extra_user_content_parts[0].text
        assert "opaque-cli-group" not in req.extra_user_content_parts[0].text
        assert "media-0" not in req.extra_user_content_parts[0].text
        assert str(tmp_path) not in req.extra_user_content_parts[0].text
        assert len(reader.calls) == 2  # Handler and request hook share one result.
        followup = group_event(text="文档的截止时间？", wake=True)
        assert [r async for r in plugin.moyin_group_document(followup)] == []
        assert len(reader.calls) == 3  # Requery history, do not redownload known bytes.
        assert plugin.client.parse_document.await_count == 1
        assert not plugin.group_documents.context(group_event(group="other"))
        plugin.client.me.assert_not_awaited()
    asyncio.run(scenario())
    assert not list(reader.directory.iterdir())


@pytest.mark.parametrize("change", ["private", "adapter", "platform", "sleeping", "ordinary", "disabled"])
def test_cli_does_not_expand_group_wake_or_private_scope(documents, tmp_path, change):
    plugin, _ = documents
    reader = configured(plugin, tmp_path)
    event = group_event(text="读取文件", wake=True)
    if change == "private":
        event.is_private_chat = lambda: True
    elif change == "adapter":
        event.get_platform_id = lambda: "other"
    elif change == "platform":
        event.get_platform_name = lambda: "other"
    elif change == "sleeping":
        event.is_at_or_wake_command = False
    elif change == "ordinary":
        event.message_str = "早上好"
    else:
        plugin.config["group_document_enabled"] = False
    asyncio.run(plugin.group_documents.prepare_cli(event, plugin.config, reader))
    assert not reader.calls


def test_unmapped_group_does_not_query_other_groups_or_use_old_text(documents, tmp_path):
    plugin, _ = documents
    reader = configured(plugin, tmp_path)
    event = group_event(group="unmapped", text="读取文件", wake=True)
    replies = asyncio.run(_replies(plugin, event))
    assert "不能读取其他群" in replies[0]
    assert event.is_stopped() and not reader.calls
    assert not plugin.group_documents.context(event)


async def _replies(plugin, event):
    return [reply.get_plain_text() async for reply in plugin.moyin_group_document(event)]


def test_failed_refresh_never_reuses_successful_old_context(documents, tmp_path):
    plugin, _ = documents
    configured(plugin, tmp_path)

    async def scenario():
        await _replies(plugin, group_event(text="读取文件", wake=True))
        failed = group_event(text="读取 missing.docx", wake=True)
        replies = await _replies(plugin, failed)
        assert "未找到全部指定文件" in replies[0]
        assert "已读取附件" not in replies[0]
        assert not plugin.group_documents.context(failed)
    asyncio.run(scenario())


@pytest.mark.parametrize("mappings", [["bad"], ["a=x", "b=x"], ["a=x", "a=y"],
    ["a=with space"], ["=x"], {"a": "x"}, ["a=x"] * 9])
def test_ambiguous_or_malformed_mappings_fail_closed(mappings):
    with pytest.raises(ValueError):
        group_mappings({"group_document_cli_groups": mappings})


@pytest.mark.parametrize("mode", ["outside", "wrong-id"])
def test_cli_download_path_and_identity_rejected(tmp_path, mode):
    reader = FakeReader(tmp_path / "cli")
    reader.mode = mode
    with pytest.raises(ValueError):
        asyncio.run(reader.recent_files("opaque-cli-group", "读取文件"))
    assert not list(reader.directory.glob("pull-*"))


def test_pagination_is_bounded_and_no_download_on_incomplete_history(tmp_path):
    reader = FakeReader(tmp_path / "cli")
    reader.page_more = True
    with pytest.raises(ValueError, match="分页不完整"):
        asyncio.run(reader.recent_files("opaque-cli-group", "读取文件"))
    assert len(reader.calls) == 2
    assert all(call[0][0] == "chat" for call in reader.calls)


def test_many_files_require_filename_and_explicit_filename_narrows(tmp_path):
    reader = FakeReader(tmp_path / "cli", names=[f"notice-{i}.docx" for i in range(4)])
    with pytest.raises(ValueError, match="超过 3"):
        asyncio.run(reader.recent_files("opaque-cli-group", "读取文件"))
    files = asyncio.run(reader.recent_files("opaque-cli-group", "读取 notice-2.docx"))
    assert [f["fileName"] for f in files] == ["notice-2.docx"]


def test_same_name_same_timestamp_versions_are_ambiguous(tmp_path):
    reader = FakeReader(tmp_path / "cli", names=["notice.docx", "notice.docx"])
    with pytest.raises(ValueError, match="同名附件"):
        asyncio.run(reader.recent_files("opaque-cli-group", "读取文件"))


@pytest.mark.parametrize("question", ["读取 missing-notice.docx", "读取 notice.docx 和 missing.pdf"])
def test_missing_filename_cannot_match_a_suffix_or_be_silently_ignored(tmp_path, question):
    reader = FakeReader(tmp_path / "cli")
    with pytest.raises(ValueError, match="未找到全部指定文件"):
        asyncio.run(reader.recent_files("opaque-cli-group", question))
    assert len(reader.calls) == 1


def test_quoted_filename_with_spaces_is_exact(tmp_path):
    reader = FakeReader(tmp_path / "cli", names=["my notice.docx", "notice.docx"])
    files = asyncio.run(reader.recent_files("opaque-cli-group", '读取 "my notice.docx"'))
    assert [item["fileName"] for item in files] == ["my notice.docx"]


@pytest.mark.parametrize("extension", [".xlsx", ".xls"])
def test_requested_excel_filename_is_recognized(tmp_path, extension):
    from integrations.astrbot_plugin_moyin.wecom_group_files import requested_filenames
    from integrations.astrbot_plugin_moyin.group_documents import GroupDocuments

    reader = FakeReader(tmp_path / "cli", names=[f"登记表{extension}"])
    reader.data = xlsx_bytes()
    files = asyncio.run(reader.recent_files(
        "opaque-cli-group",
        f'请读取 "登记表{extension}"',
    ))
    assert [item["fileName"] for item in files] == [f"登记表{extension}"]
    assert requested_filenames(f"读取 登记表{extension}") == {f"登记表{extension}".casefold()}
    assert GroupDocuments.is_document_question(f"读取 登记表{extension}")


def test_cli_downloaded_xlsx_is_parsed_into_group_context(documents, tmp_path):
    plugin, _ = documents
    reader = configured(plugin, tmp_path)
    reader.names = ["登记表.xlsx"]
    reader.data = xlsx_bytes()

    async def scenario():
        event = group_event(text="读取 登记表.xlsx", wake=True)
        assert await _replies(plugin, event) == []
        context = plugin.group_documents.context(event)
        assert "工作表：报名表" in context
        assert "林同学" in context and "周五前提交" in context

    asyncio.run(scenario())


def test_download_size_limit_and_cancellation_cleanup(tmp_path, monkeypatch):
    from integrations.astrbot_plugin_moyin import wecom_group_files

    reader = FakeReader(tmp_path / "cli")
    monkeypatch.setattr(wecom_group_files, "MAX_BYTES", 10)
    with pytest.raises(ValueError, match="50 MB"):
        asyncio.run(reader.recent_files("opaque-cli-group", "读取文件"))
    reader.mode = "slow"

    async def scenario():
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(reader.recent_files("opaque-cli-group", "读取文件"), timeout=0.1)
    asyncio.run(scenario())
    assert not list(reader.directory.iterdir())


@pytest.mark.parametrize("status", ["version", "bot", "unauthorized"])
def test_reader_requires_pinned_version_authorized_expected_bot(tmp_path, status):
    reader = FakeReader(tmp_path / "cli")
    reader._run = AsyncMock(side_effect=[
        "wecom-cli 9.0.0" if status == "version" else "wecom-cli 1.3.4 (build)",
        "Bot ID: wrong\nStatus: authorized" if status == "bot"
        else "Bot ID: test-bot\nStatus: unauthorized",
    ])
    from integrations.astrbot_plugin_moyin.notification_errors import NotificationDeliveryError
    with pytest.raises(NotificationDeliveryError):
        asyncio.run(WecomCliRunner._identity(reader))


def test_shared_runner_strips_inherited_credentials_and_uses_private_cwd(tmp_path, monkeypatch):
    monkeypatch.setenv("WECOM_CLI_ACCESS_TOKEN", "must-not-inherit")
    runner = WecomCliRunner(WecomCliSettings(sys.executable, str(tmp_path), "test-bot"))
    code = "import json,os; print(json.dumps({'cwd':os.getcwd(),'token':os.getenv('WECOM_CLI_ACCESS_TOKEN')}))"
    result = asyncio.run(runner._run("-c", code, cwd=tmp_path))
    assert Path(result["cwd"]) == tmp_path and result["token"] is None


def test_document_filter_and_help_do_not_compete_for_cli_question(documents, tmp_path):
    from integrations.astrbot_plugin_moyin.nl_entry import ConfiguredDocumentFilter, ConfiguredPublicFilter, configure

    plugin, _ = documents
    configured(plugin, tmp_path)
    configure(plugin)
    try:
        event = group_event(text="墨印怎么填写这个文件？", wake=True)
        assert ConfiguredDocumentFilter().filter(event, {})
        assert not ConfiguredPublicFilter().filter(event, {})
        assert not ConfiguredDocumentFilter().filter(group_event(text="读取文件", wake=False), {})
    finally:
        configure(None)


def test_live_mapping_removal_hides_cli_context_and_busy_group_returns_prompt(documents, tmp_path):
    plugin, _ = documents
    configured(plugin, tmp_path)

    async def scenario():
        event = group_event(text="读取文件", wake=True)
        await _replies(plugin, event)
        assert plugin.group_documents.context(event, plugin.config)
        plugin.config["group_document_cli_groups"] = []
        assert not plugin.group_documents.context(event, plugin.config)
        plugin.config["group_document_cli_groups"] = ["group-a=opaque-cli-group"]
        await plugin.group_documents.lock.acquire()
        try:
            busy = group_event(text="读取文件", wake=True)
            replies = await _replies(plugin, busy)
            assert "正在读取" in replies[0]
            assert not plugin.group_documents.context(busy)
        finally:
            plugin.group_documents.lock.release()
    asyncio.run(scenario())


def test_cli_pdf_uses_existing_text_pdf_parser(documents, tmp_path):
    import fitz

    plugin, _ = documents
    reader = configured(plugin, tmp_path)
    reader.names = ["notice.pdf"]
    with fitz.open() as pdf:
        pdf.new_page().insert_text((30, 50), "CLI-PDF-4825 deadline November 28")
        reader.data = pdf.tobytes()

    async def scenario():
        event = group_event(text="读取 notice.pdf", wake=True)
        assert await _replies(plugin, event) == []
        assert "CLI-PDF-4825" in plugin.group_documents.context(event)
        plugin.client.me.assert_not_awaited()
    asyncio.run(scenario())


def test_cli_ignores_out_of_window_messages_and_cleans_real_subprocess(tmp_path):
    reader = FakeReader(tmp_path / "cli")
    original = reader._run

    async def run(*args, **kwargs):
        result = await original(*args, **kwargs)
        if args[0] == "chat":
            result["messages"][0]["send_time"] = "2000-01-01 00:00:00"
        return result
    reader._run = run
    assert asyncio.run(reader.recent_files("opaque-cli-group", "读取文件")) == []
    assert not list(reader.directory.iterdir())
