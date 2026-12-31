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
    plugin.client.create_group_draft = AsyncMock(return_value={
        "id": TASK_ID, "status": "draft_ready", "flowId": FLOW_ID, "studentCount": 2,
        "fileName": "年鉴表.docx", "className": "24软件3班",
    })
    plugin.client.group_draft_status = AsyncMock(return_value={"id": TASK_ID, "status": "processing"})
    plugin.client.group_draft_tasks = AsyncMock(return_value={"tasks": []})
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


def test_explicit_request_checks_authority_before_upload_and_hides_internal_ids(group_creator):
    plugin = group_creator
    value = event()

    async def read(*args, **kwargs):
        plugin.client.check_group_draft.assert_awaited_once()
        assert args == ("exact-cli-group", TEXT) and not kwargs
        return [{"fileName": "年鉴表.docx", "data": b"full-original-bytes"}]

    plugin.group_file_reader.recent_files.side_effect = read
    result = replies(plugin, value)
    assert value.is_stopped()
    assert len(result) == 2
    assert "正在生成流程草稿" in result[0]
    assert "已创建「年鉴表（24软件3班）」草稿" in result[-1] and "2 人" in result[-1]
    assert "尚未发布" in result[-1]
    assert FLOW_ID not in result[-1] and TASK_ID not in result[-1]
    assert "/academic-flow/" not in result[-1]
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


def test_polling_failure_suggests_id_free_status_query(group_creator, monkeypatch):
    from integrations.astrbot_plugin_moyin.client import MoyinApiError
    plugin = group_creator
    plugin.client.create_group_draft.return_value = {"id": TASK_ID, "status": "queued"}
    plugin.client.group_draft_status.side_effect = MoyinApiError("连接暂不可用", status_code=503)
    monkeypatch.setattr(group_drafts.asyncio, "sleep", AsyncMock())
    result = replies(plugin, event())[-1]
    assert "未确认完成" in result and "查询建流程”查看进度" in result
    assert TASK_ID not in result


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
    assert "稍后发送“查询建流程”查看进度" in result[-1]
    assert "已创建" not in result[-1]
    assert TASK_ID not in result[-1]
    plugin.client.group_draft_tasks.return_value = {"tasks": [{
        "id": TASK_ID,
        "status": "draft_ready",
        "flowId": FLOW_ID,
        "fileName": "年鉴表.docx",
        "className": "24软件3班",
        "studentCount": 2,
    }]}
    plugin.client.create_group_draft.reset_mock()
    plugin.group_file_reader.recent_files.reset_mock()
    result = replies(plugin, event("查询建流程"))
    assert "已创建「年鉴表（24软件3班）」草稿" in result[-1]
    assert TASK_ID not in result[-1] and FLOW_ID not in result[-1]
    plugin.client.group_draft_tasks.assert_awaited_once()
    plugin.client.create_group_draft.assert_not_awaited()
    plugin.group_file_reader.recent_files.assert_not_awaited()


def test_explicit_publish_uses_task_id_and_does_not_read_attachment(group_creator):
    plugin = group_creator
    plugin.client.publish_group_draft = AsyncMock(return_value={
        "id": TASK_ID, "status": "published", "fileName": "年鉴表.docx", "className": "24软件3班",
    })
    result = replies(plugin, event("发布 " + TASK_ID))[-1]
    assert "已正式发布「年鉴表（24软件3班）」" in result
    assert TASK_ID not in result and FLOW_ID not in result
    plugin.client.publish_group_draft.assert_awaited_once()
    assert plugin.client.publish_group_draft.await_args.args[1:] == (
        TASK_ID, "test-adapter", "group-a",
    )
    plugin.client.create_group_draft.assert_not_awaited()
    plugin.group_file_reader.recent_files.assert_not_awaited()


def test_publish_requires_an_explicit_task_id(group_creator):
    plugin = group_creator
    plugin.client.publish_group_draft = AsyncMock()
    result = replies(plugin, event("发布 年鉴表"))[-1]
    assert "没有匹配的待发布草稿" in result
    plugin.client.publish_group_draft.assert_not_awaited()
    plugin.client.create_group_draft.assert_not_awaited()


def test_publish_by_filename_resolves_one_current_group_draft(group_creator):
    plugin = group_creator
    plugin.client.group_draft_tasks.return_value = {"tasks": [
        {"id": TASK_ID, "status": "draft_ready", "fileName": "年鉴表.docx", "className": "24软件3班"},
        {"id": "88ac3282-5eac-47d1-9ab7-7b17299894a4", "status": "failed",
         "fileName": "旧通知.docx", "className": "24软件2班"},
    ]}
    plugin.client.publish_group_draft = AsyncMock(return_value={
        "id": TASK_ID, "status": "published", "fileName": "年鉴表.docx", "className": "24软件3班",
    })
    result = replies(plugin, event("发布 24软件3班"))[-1]
    assert "已正式发布「年鉴表（24软件3班）」" in result
    assert TASK_ID not in result
    plugin.client.publish_group_draft.assert_awaited_once()
    assert plugin.client.publish_group_draft.await_args.args[1:] == (TASK_ID, "test-adapter", "group-a")


def test_publish_by_filename_requires_unambiguous_draft(group_creator):
    plugin = group_creator
    plugin.client.publish_group_draft = AsyncMock()
    plugin.client.group_draft_tasks.return_value = {"tasks": [
        {"id": TASK_ID, "status": "draft_ready", "fileName": "通知一.docx", "className": "24软件3班"},
        {"id": "88ac3282-5eac-47d1-9ab7-7b17299894a4", "status": "draft_ready",
         "fileName": "通知二.docx", "className": "24软件3班"},
    ]}
    result = replies(plugin, event("发布 24软件3班"))[-1]
    assert "匹配到多个待发布草稿" in result
    plugin.client.publish_group_draft.assert_not_awaited()


def test_status_query_can_filter_by_file_and_keep_legacy_uuid_support(group_creator):
    plugin = group_creator
    plugin.client.group_draft_tasks.return_value = {"tasks": [
        {"id": TASK_ID, "status": "failed", "fileName": "旧通知.docx", "className": "24软件2班"},
        {"id": "7a950823-7b0e-4119-a242-19f02799ca66", "status": "processing",
         "fileName": "年鉴表.docx", "className": "24软件3班"},
    ]}

    result = replies(plugin, event("查询建流程 年鉴表"))[-1]
    assert "年鉴表" in result and "处理中" in result
    assert TASK_ID not in result

    result = replies(plugin, event("查询建流程 " + TASK_ID))[-1]
    assert "旧通知" not in result
    status_call = plugin.client.group_draft_status.await_args
    assert status_call.args[1] == TASK_ID
    assert status_call.args[3] == "group-a"


def test_multiple_status_results_use_names_and_times_without_identifiers(group_creator):
    plugin = group_creator
    first_id = "7a950823-7b0e-4119-a242-19f02799ca66"
    second_id = "88ac3282-5eac-47d1-9ab7-7b17299894a4"
    plugin.client.group_draft_tasks.return_value = {"tasks": [
        {"id": first_id, "status": "processing", "fileName": "年鉴表.docx",
         "className": "24软件3班", "createdAt": "2026-12-06T03:00:00+00:00"},
        {"id": second_id, "status": "queued", "fileName": "实习通知.pdf",
         "className": "24软件2班", "createdAt": "2026-12-06T02:00:00+00:00"},
    ]}

    result = replies(plugin, event("查询建流程"))[-1]

    assert "年鉴表（24软件3班） · 处理中" in result
    assert "实习通知（24软件2班） · 排队中" in result
    assert "2026-12-06" in result and "补充文件名" in result
    assert first_id not in result and second_id not in result


@pytest.mark.parametrize("text,expected", [
    (TEXT, True), (TEXT + "，不要发布", True),
    ("帮我创建流程，通知说明如何填写，学生为24软件3班", True),
    ("怎么创建流程", False), ("不要创建流程", False), ("能在墨印创建流程吗", False),
    ("读取文件截止时间", False), ("查询建流程", True),
    ("查询建流程 年鉴表", True), ("查询建流程 " + TASK_ID, True),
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


def test_progress_receipt_precedes_creation_request(group_creator):
    plugin = group_creator

    async def scenario():
        stream = plugin.moyin_group_draft(event())
        first = await anext(stream)
        assert "正在生成流程草稿" in first.get_plain_text()
        plugin.client.check_group_draft.assert_awaited_once()
        plugin.client.create_group_draft.assert_not_awaited()
        final = await anext(stream)
        assert "尚未发布" in final.get_plain_text()
        plugin.client.create_group_draft.assert_awaited_once()
        await stream.aclose()

    asyncio.run(scenario())


def test_current_attachment_works_without_history_mapping(documents):  # noqa: F811
    from test_group_documents import attachment

    plugin, root = documents
    # Reuse the task API fixture, but deliberately remove historical file access.
    plugin.client.check_group_draft = AsyncMock(return_value={"allowed": True})
    plugin.client.create_group_draft = AsyncMock(return_value={
        "id": TASK_ID, "status": "draft_ready", "flowId": FLOW_ID,
        "studentCount": 2, "fileName": "年鉴表.docx", "className": "24软件3班",
    })
    plugin.config["group_document_cli_groups"] = []
    plugin.group_file_reader = SimpleNamespace(recent_files=AsyncMock())
    file = attachment(root, name="年鉴表.docx")
    value = event(files=[file])
    result = replies(plugin, value)
    assert "正在生成流程草稿" in result[0] and "已创建" in result[-1]
    assert value._moyin_suppress_reply_quote
    assert plugin.client.create_group_draft.await_args.kwargs["data"] == root.joinpath("年鉴表.docx").read_bytes()
    plugin.group_file_reader.recent_files.assert_not_awaited()


@pytest.mark.parametrize("problem", ["denied", "mismatch", "ambiguous", "expired"])
def test_current_attachment_failure_never_falls_back_or_creates(group_creator, tmp_path, problem):
    from test_group_documents import attachment

    plugin = group_creator
    root = tmp_path / "wecom-ai-files"
    file = attachment(root, name="年鉴表.docx")
    value = event(files=[file])
    if problem == "denied":
        plugin.client.check_group_draft.return_value = {"allowed": False}
    elif problem == "mismatch":
        value = event(text="根据“其他.docx”创建流程，学生为24软件3班", files=[file])
    elif problem == "ambiguous":
        value = event(text="创建流程，面向24软件3班", files=[
            file, attachment(root, name="另一份.docx"),
        ])
    else:
        root.joinpath("年鉴表.docx").unlink()
    result = replies(plugin, value)
    assert len(result) == 1 and "未确认完成" in result[-1]
    plugin.client.create_group_draft.assert_not_awaited()
    plugin.group_file_reader.recent_files.assert_not_awaited()


def test_creation_failure_after_receipt_does_not_claim_success(group_creator):
    from integrations.astrbot_plugin_moyin.client import MoyinApiError

    plugin = group_creator
    plugin.client.create_group_draft.side_effect = MoyinApiError("服务暂不可用", status_code=503)
    result = replies(plugin, event())
    assert "正在生成流程草稿" in result[0]
    assert "未确认完成" in result[-1] and "已创建" not in result[-1]
