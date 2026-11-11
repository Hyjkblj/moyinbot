import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

from test_natural_language_actions import routed, plugin  # noqa: F401


def _event(text="", *, components=None, adapter="test-adapter", platform="weixin_oc", private=True):
    from astrbot.core.platform.astr_message_event import AstrMessageEvent
    from astrbot.core.platform.astrbot_message import AstrBotMessage, MessageMember
    from astrbot.core.platform.platform_metadata import PlatformMetadata
    from astrbot.api.platform import MessageType
    from astrbot.core.message.components import Plain
    message = AstrBotMessage()
    message.type = MessageType.FRIEND_MESSAGE if private else MessageType.GROUP_MESSAGE
    message.self_id, message.session_id, message.message_id = "bot", "student-user", "event-1"
    message.sender = MessageMember("student-user", "学生")
    message.message = components if components is not None else [Plain(text)]
    message.message_str, message.raw_message = text, None
    return AstrMessageEvent(text, message, PlatformMetadata(name=platform, description="test", id=adapter), "student-user")


def test_real_entry_filter_is_scoped_and_respects_wake_policy(routed):
    from integrations.astrbot_plugin_moyin.nl_entry import configure, ConfiguredEntryFilter
    configure(routed)
    entry = ConfiguredEntryFilter()
    try:
        assert entry.filter(_event("你记得我什么"), {})
        assert not entry.filter(_event("怎么绑定", adapter="wrong"), {})
        assert not entry.filter(_event("怎么绑定", platform="telegram"), {})
        assert not entry.filter(_event("怎么绑定", private=False), {})
        assert not entry.filter(_event("/moyin bind ABCD1234"), {})
        assert entry.filter(_event("Moyin 怎么绑定"), {})
        event = _event("怎么绑定")
        cfg = {"platform_settings": {"friend_message_needs_wake_prefix": True}}
        event.is_wake = True  # Another listener cannot bypass the wake policy.
        assert not entry.filter(event, cfg)
        event.is_at_or_wake_command = True
        assert entry.filter(event, cfg)
        routed.config["nl_routing_mode"] = "off"
        assert not entry.filter(event, {})
    finally:
        configure(None)


def test_registered_handler_receives_voice_after_real_stt_preprocess(routed, monkeypatch):
    from integrations.astrbot_plugin_moyin.nl_entry import configure, ConfiguredEntryFilter, was_voice_input
    from astrbot.core.message.components import Record
    from astrbot.core.pipeline.preprocess_stage import stage as preprocessing
    from astrbot.core.star.star_handler import star_handlers_registry, EventType

    async def scenario():
        configure(routed)
        event = _event(components=[Record(file="D:/voice.wav")])
        entry = ConfiguredEntryFilter()
        assert entry.filter(event, {}) and was_voice_input(event)
        handlers = star_handlers_registry.get_handlers_by_event_type(EventType.AdapterMessageEvent)
        handler = next(item for item in handlers if item.handler_name == "moyin_natural_language")
        assert any(isinstance(item, ConfiguredEntryFilter) for item in handler.event_filters)
        monkeypatch.setattr(Record, "convert_to_file_path", AsyncMock(return_value="D:/voice.wav"))
        monkeypatch.setattr(preprocessing, "ensure_wav", AsyncMock(return_value="D:/voice.wav"))
        stage = preprocessing.PreProcessStage()
        stage.config, stage.platform_settings = {}, {}
        stage.stt_settings = {"enable": True}
        stage.plugin_manager = SimpleNamespace(context=SimpleNamespace(
            get_using_stt_provider_async=AsyncMock(return_value=SimpleNamespace(get_text=AsyncMock(return_value="怎么绑定")))),
        )
        await stage.process(event)
        replies = [reply.get_plain_text() async for reply in routed.moyin_natural_language(event)]
        assert "绑定码" in replies[0]
        routed.client.bind.assert_not_awaited()

    try:
        asyncio.run(scenario())
    finally:
        configure(None)


def test_reply_text_never_authorizes_unbind(routed):
    from astrbot.core.message.components import Plain, Reply
    from integrations.astrbot_plugin_moyin.nl_entry import extract_user_text

    async def scenario():
        event = _event("确认解绑", components=[Reply(id="old", chain=[Plain("确认解绑")]), Plain("看看这句话")])
        assert extract_user_text(event) == "看看这句话"
        _ = [reply async for reply in routed.moyin_natural_language(event)]
        routed.client.unbind.assert_not_awaited()
    asyncio.run(scenario())


def test_file_context_extracts_safe_metadata_without_urls(tmp_path):
    from astrbot.core.message.components import File, Plain, Reply
    from integrations.astrbot_plugin_moyin.nl_entry import extract_file_context

    document = tmp_path / "report.docx"
    document.write_bytes(b"docx-bytes")
    event = _event(components=[
        File(name="C:\\private\\report.docx", file=str(document)),
        File(name="archive.zip", url="https://files.example.invalid/archive.zip"),
        File(name="quoted.pdf", file=str(document)),
        Reply(id="quoted", chain=[File(name="nested.pdf", file=str(document))]),
        Plain("请识别附件"),
    ])

    result = extract_file_context(event)

    assert [item["name"] for item in result] == ["report.docx", "archive.zip", "quoted.pdf"]
    assert result[0]["extension"] == ".docx"
    assert result[0]["contentType"] == "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    assert result[0]["sizeBytes"] == len(b"docx-bytes")
    assert result[0]["hasLocalFile"] is True
    assert result[1]["extension"] == ".zip"
    assert result[1]["hasRemoteReference"] is True
    assert "https://" not in str(result)
    assert "nested.pdf" not in str(result)
