"""Verify explicit group creation routes to real task APIs, never student tools or LLM actions."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from test_group_documents import documents, group_event  # noqa: F401
from test_moyin_commands import plugin as command_plugin  # noqa: F401

from integrations.astrbot_plugin_moyin import group_drafts

TASK_ID = "4dd80c4c-7506-42a2-855f-2c8798ebd55a"
FLOW_ID = "ff90225b-7fd7-4f86-84b0-0a7d4217201a"
TEXT = "根据刚才的年鉴表.docx在moyin创建一个流程，先读通知再收文件，学生为24软件3班全体"


@pytest.fixture
def group_creator(documents):  # noqa: F811
    plugin, _ = documents
    plugin.config["group_document_cli_groups"] = ["group-a=exact-cli-group"]
    plugin.client.base_url = "http://moyin.test"
    plugin.client.check_group_draft = AsyncMock(return_value={"allowed": True})
    plugin.client.create_group_draft = AsyncMock(return_value={"id": TASK_ID, "status": "draft_ready",
                                                              "flowId": FLOW_ID, "studentCount": 2})
    plugin.client.group_draft_status = AsyncMock(return_value={"id": TASK_ID, "status": "processing"})
    plugin.group_file_reader = SimpleNamespace(recent_files=AsyncMock(return_value=[
        {"fileName": "年鉴表.docx", "mediaId": "opaque-media", "data": b"full-original-bytes"},
    ]))
    return plugin


def event(text=TEXT, **kwargs):
    value = group_event(text=text, wake=True, **kwargs)
    value.message_obj.raw_message = {"message_data": {"msgid": "stable-platform-event"}}
    return value


def replies(plugin, value):
    async def collect():
        return [r.get_plain_text() async for r in plugin.moyin_group_draft(value)]
    return asyncio.run(collect())


def test_explicit_request_checks_authority_before_full_file_upload_and_returns_real_link(group_creator):
    plugin = group_creator
    value = event()

    async def read(*args, **kwargs):
        plugin.client.check_group_draft.assert_awaited_once()
        assert args == ("exact-cli-group", TEXT) and not kwargs
        return [{"fileName": "年鉴表.docx", "data": b"full-original-bytes"}]

    plugin.group_file_reader.recent_files.side_effect = read
    result = replies(plugin, value)
    assert value.is_stopped()
    assert len(result) == 1
    assert "真实流程草稿" in result[-1] and "2 人" in result[-1]
    assert "/academic-flow/" + FLOW_ID in result[-1]
    assert "尚未发布" in result[-1]
    payload = plugin.client.create_group_draft.await_args.kwargs
    assert payload["message_id"] == "stable-platform-event"
    assert payload["class_name"] == "24软件3班"
    assert payload["data"] == b"full-original-bytes" and payload["instruction"] == TEXT
    plugin.client.me.assert_not_awaited()
    plugin.client.parse_document.assert_not_awaited()


def test_denied_source_cannot_pull_or_create(group_creator):
    from integrations.astrbot_plugin_moyin.client import MoyinApiError
    plugin = group_creator
    plugin.client.check_group_draft.side_effect = MoyinApiError("群来源尚未授权", status_code=403)
    result = replies(plugin, event())
    assert "未确认完成" in result[-1] and "未授权" in result[-1]
    plugin.group_file_reader.recent_files.assert_not_awaited()
    plugin.client.create_group_draft.assert_not_awaited()


def test_permission_reply_must_explicitly_authorize(group_creator):
    plugin = group_creator
    plugin.client.check_group_draft.return_value = {"allowed": False}
    assert "授权未核实" in replies(plugin, event())[-1]
    plugin.group_file_reader.recent_files.assert_not_awaited()


def test_polling_failure_keeps_task_reference_without_claiming_no_write(group_creator, monkeypatch):
    from integrations.astrbot_plugin_moyin.client import MoyinApiError
    plugin = group_creator
    plugin.client.create_group_draft.return_value = {"id": TASK_ID, "status": "queued"}
    plugin.client.group_draft_status.side_effect = MoyinApiError("连接暂不可用", status_code=503)
    monkeypatch.setattr(group_drafts.asyncio, "sleep", AsyncMock())
    result = replies(plugin, event())[-1]
    assert "查询建流程 " + TASK_ID in result and "未确认完成" in result


@pytest.mark.parametrize("problem", ["missing-class", "missing-msgid", "unmapped", "multiple-files"])
def test_ambiguous_or_missing_inputs_never_create(group_creator, problem):
    plugin = group_creator
    value = event("读取文档创建流程" if problem == "missing-class" else TEXT)
    if problem == "missing-msgid":
        value.message_obj.raw_message = None
    elif problem == "unmapped":
        plugin.config["group_document_cli_groups"] = []
    elif problem == "multiple-files":
        plugin.group_file_reader.recent_files.return_value *= 2
    assert "未确认完成" in replies(plugin, value)[-1]
    plugin.client.create_group_draft.assert_not_awaited()


def test_pending_task_can_be_queried_without_redownloading_or_creating(group_creator, monkeypatch):
    plugin = group_creator
    plugin.client.create_group_draft.return_value = {"id": TASK_ID, "status": "queued"}
    monkeypatch.setattr(group_drafts.asyncio, "sleep", AsyncMock())
    result = replies(plugin, event())
    assert "查询建流程 " + TASK_ID in result[-1]
    assert "已在墨印创建" not in result[-1]
    plugin.client.group_draft_status.return_value = {"id": TASK_ID, "status": "draft_ready",
                                                    "flowId": FLOW_ID, "studentCount": 2}
    plugin.client.create_group_draft.reset_mock()
    plugin.group_file_reader.recent_files.reset_mock()
    result = replies(plugin, event("查询建流程 " + TASK_ID))
    assert "真实流程草稿" in result[-1]
    plugin.client.create_group_draft.assert_not_awaited()
    plugin.group_file_reader.recent_files.assert_not_awaited()


@pytest.mark.parametrize("text,expected", [
    (TEXT, True), (TEXT + "，不要发布", True),
    ("帮我创建流程，通知说明如何填写，学生为24软件3班", True),
    ("怎么创建流程", False), ("不要创建流程", False), ("能在墨印创建流程吗", False),
    ("读取文件截止时间", False), ("查询建流程 " + TASK_ID, True),
])
def test_creation_intent_is_explicit_and_separate_from_qa(text, expected):
    assert group_drafts.is_draft_request(text) is expected


@pytest.mark.parametrize("scope", ["private", "adapter", "sleeping", "quoted-only"])
def test_filter_does_not_expand_platform_wake_or_quoted_authority(group_creator, scope):
    from integrations.astrbot_plugin_moyin.nl_entry import ConfiguredGroupDraftFilter, configure
    plugin = group_creator
    value = event()
    if scope == "private":
        value.is_private_chat = lambda: True
    elif scope == "adapter":
        value.get_platform_id = lambda: "other-adapter"
    elif scope == "sleeping":
        value.is_at_or_wake_command = False
    else:
        from astrbot.core.message.components import Plain, Reply
        value.message_obj.message = [Reply(id="old", chain=[Plain(TEXT)]), Plain("看看上面这段")]
    configure(plugin)
    try:
        assert not ConfiguredGroupDraftFilter().filter(value, {})
    finally:
        configure(None)
