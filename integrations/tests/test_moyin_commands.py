import asyncio
import importlib
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest


@dataclass
class FakeEvent:
    message_str: str
    private: bool = True
    platform: str = "weixin_oc"
    platform_id: str = "test-adapter"
    user_id: str = "student-user"
    stopped: bool = False

    def get_platform_name(self):
        return self.platform

    def get_platform_id(self):
        return self.platform_id

    def get_sender_id(self):
        return self.user_id

    def is_private_chat(self):
        return self.private

    def plain_result(self, text):
        return text

    def stop_event(self):
        self.stopped = True


@pytest.fixture
def plugin(monkeypatch, tmp_path):
    moyin_root = Path(__file__).resolve().parents[2]
    monkeypatch.syspath_prepend(str(moyin_root))
    monkeypatch.syspath_prepend(str(moyin_root.parent / "AstrBot"))
    monkeypatch.setenv("ASTRBOT_ROOT", str(tmp_path / "astrbot"))
    main = importlib.import_module("integrations.astrbot_plugin_moyin.main")
    instance = main.Main.__new__(main.Main)
    instance.client = SimpleNamespace(
        platform="weixin_oc",
        channel_id="test-channel",
        adapter_id="test-adapter",
        bind=AsyncMock(return_value={"role": "student", "accountId": 1}),
        unbind=AsyncMock(),
        me=AsyncMock(return_value={"role": "student", "accountId": 1}),
        flows=AsyncMock(return_value=[]),
        instances=AsyncMock(return_value=[]),
        enter_flow=AsyncMock(return_value={"id": "instance-001"}),
        sso_url=AsyncMock(return_value="https://moyin.test/one-time-login"),
    )
    instance.state = main.StudentStateStore(tmp_path / "student_state.json")
    instance._business_cache = {}
    instance.notification_worker = SimpleNamespace(_task=None)
    instance.wecom_cli_sender = None
    return instance


def invoke(plugin, event):
    async def collect():
        return [result async for result in plugin.moyin(event)]

    return asyncio.run(collect())


def test_progress_prompt_only_uses_student_facts(plugin):
    from integrations.astrbot_plugin_moyin.client import SenderContext

    plugin.client.business_snapshot = AsyncMock(return_value={
        "flows": [], "instances": [],
        "progress": [{"flowName": "材料流程", "progressState": "not_started",
                      "completedRequired": 0, "totalRequired": 2, "remainingRequired": 2,
                      "calibrated": False, "accountId": 99,
                      "risk": {"band": "high", "score": .9}}],
    })
    context = asyncio.run(plugin._business_context(SenderContext("student-user", "test-channel"), "1"))
    assert "accountId" not in context["progress"][0]
    assert "risk" not in context["progress"][0]
    prompt = plugin._prompt_context({"emotion_mode": "steady"}, context)
    assert "not_started" in prompt and "尚未校准" in prompt
    assert '"band"' not in prompt and '"score"' not in prompt


def test_psychology_support_opens_student_consent_page(plugin):
    output = invoke(plugin, FakeEvent("/moyin support"))
    assert "自愿" in output[0] and "不保证即时响应" in output[0]
    plugin.client.sso_url.assert_awaited_once()
    assert plugin.client.sso_url.await_args.args[1] == "/student/support"


def test_psychology_support_rejects_teacher_identity(plugin):
    plugin.client.me.return_value = {"role": "teacher", "accountId": 42}
    output = invoke(plugin, FakeEvent("/moyin support"))
    assert "学生账号" in output[0]
    plugin.client.sso_url.assert_not_awaited()


def test_psychology_context_only_decorates_bound_private_student(plugin):
    plugin.psychology_knowledge = SimpleNamespace(context_for=AsyncMock(return_value="reviewed-context"))
    request = SimpleNamespace(extra_user_content_parts=[])
    asyncio.run(plugin.decorate_moyin_context(FakeEvent("考试压力"), request))
    assert request.extra_user_content_parts[-1].text == "reviewed-context"
    plugin.psychology_knowledge.context_for.assert_awaited_once_with("考试压力")
    plugin.psychology_knowledge.context_for.reset_mock()
    request = SimpleNamespace(extra_user_content_parts=[])
    asyncio.run(plugin.decorate_moyin_context(FakeEvent("考试压力", private=False), request))
    plugin.psychology_knowledge.context_for.assert_not_awaited()
    assert not request.extra_user_content_parts


def assert_no_api_calls(client):
    for method in (
        "bind",
        "unbind",
        "me",
        "flows",
        "instances",
        "enter_flow",
        "sso_url",
    ):
        getattr(client, method).assert_not_awaited()


def invoke_natural_language(plugin, event):
    async def collect():
        return [
            result async for result in plugin.moyin_natural_language(event)
        ]

    return asyncio.run(collect())


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("moyin是什么机器人", "教务助手"),
        ("Moyin 怎么绑定账号", "绑定码"),
        ("请问moyin怎么查作业", "/moyin flows"),
    ],
)
def test_moyin_natural_language_faq_does_not_need_slash_command(
    plugin, message, expected
):
    event = FakeEvent(message)
    replies = invoke_natural_language(plugin, event)

    assert len(replies) == 1
    assert expected in replies[0]
    assert event.stopped is True
    assert_no_api_calls(plugin.client)


def test_unrelated_message_with_moyin_name_remains_for_normal_conversation(plugin):
    replies = invoke_natural_language(plugin, FakeEvent("我今天在看 Moyin 的文档"))

    assert replies == []
    assert_no_api_calls(plugin.client)


def test_group_faq_does_not_query_student_data(plugin):
    event = FakeEvent("Moyin 是什么机器人？", private=False)

    replies = invoke_natural_language(plugin, event)

    assert len(replies) == 1
    assert "转到 Moyin 私聊" in replies[0]
    assert_no_api_calls(plugin.client)


@pytest.mark.parametrize(
    "command",
    ["login", "open flow-1", "flows", "status", "bind code", "me", "unbind confirm"],
)
def test_group_chat_never_queries_accounts_or_returns_login_links(plugin, command):
    replies = invoke(plugin, FakeEvent(f"/moyin {command}", private=False))

    assert len(replies) == 1
    assert "私聊" in replies[0]
    assert "https://" not in replies[0]
    assert_no_api_calls(plugin.client)


@pytest.mark.parametrize(
    "identity",
    [
        {"platform": "telegram"},
        {"platform_id": "another-enterprise-adapter"},
        {"user_id": "unknown"},
        {"user_id": ""},
    ],
)
def test_untrusted_channel_or_unknown_sender_cannot_access_moyin(plugin, identity):
    replies = invoke(plugin, FakeEvent("/moyin login", **identity))

    assert len(replies) == 1
    assert any(
        message in replies[0]
        for message in ("机器人入口", "机器人实例", "无法确认机器人私聊身份")
    )
    assert "https://" not in replies[0]
    assert_no_api_calls(plugin.client)


@pytest.mark.parametrize("arguments", ["", "yes", "confirm extra"])
def test_unbind_requires_exact_explicit_confirmation(plugin, arguments):
    replies = invoke(plugin, FakeEvent(f"/moyin unbind {arguments}"))

    assert "确认请发送 /moyin unbind confirm" in replies[0]
    assert_no_api_calls(plugin.client)


def test_confirmed_unbind_only_revokes_the_authenticated_sender(plugin):
    replies = invoke(plugin, FakeEvent("/moyin unbind confirm"))

    plugin.client.unbind.assert_awaited_once()
    sender = plugin.client.unbind.await_args.args[0]
    assert (sender.user_id, sender.channel_id) == (
        "student-user",
        "test-channel",
    )
    assert "已解除绑定" in replies[0]
    plugin.client.sso_url.assert_not_awaited()


def test_wecom_notify_only_pairs_authenticated_student_in_private_chat(plugin):
    plugin.client.platform = "wecom_ai_bot"
    store = SimpleNamespace(consume=Mock(), revoke=Mock())
    plugin.wecom_cli_sender = SimpleNamespace(pairings=store)
    private = FakeEvent("/moyin notify abc", platform="wecom_ai_bot")
    assert "配对成功" in invoke(plugin, private)[0]
    store.consume.assert_called_once_with("student-user", "1", "abc")
    store.consume.reset_mock()
    plugin.client.me.reset_mock()
    group = FakeEvent("/moyin notify abc", platform="wecom_ai_bot", private=False)
    assert "私聊" in invoke(plugin, group)[0]
    store.consume.assert_not_called()
    plugin.client.me.assert_not_awaited()
    plugin.client.me.return_value = {"role": "teacher", "accountId": 1}
    assert "只有已绑定的学生" in invoke(plugin, private)[0]
    store.consume.assert_not_called()


@pytest.mark.asyncio
async def test_wecom_notification_stale_binding_does_not_send(plugin):
    from integrations.astrbot_plugin_moyin.notification_errors import (
        NotificationDeliveryError,
    )

    plugin.wecom_cli_sender = SimpleNamespace(send=AsyncMock(return_value=True))
    plugin.client.me.return_value = {"role": "student", "accountId": 1, "bindingId": "current"}
    event = {"userId": "student-user", "accountRole": "student", "accountId": 1, "bindingId": "old"}
    with pytest.raises(NotificationDeliveryError) as error:
        await plugin._send_cli_notification(event, "作业通知")
    assert error.value.retryable is False
    plugin.wecom_cli_sender.send.assert_not_awaited()
    event["bindingId"] = "current"
    assert await plugin._send_cli_notification(event, "作业通知")
    plugin.wecom_cli_sender.send.assert_awaited_once_with("student-user", "作业通知", account_id="1")


@pytest.mark.asyncio
async def test_wecom_preflight_failure_keeps_worker_stopped(plugin):
    from integrations.astrbot_plugin_moyin.notification_errors import (
        NotificationDeliveryError,
    )

    plugin.config = {"notification_worker_enabled": True}
    plugin.client.platform = "wecom_ai_bot"
    plugin.notification_worker = SimpleNamespace(start=AsyncMock())
    plugin.wecom_cli_sender = SimpleNamespace(preflight=AsyncMock(side_effect=NotificationDeliveryError("未授权")))
    await plugin.initialize()
    plugin.notification_worker.start.assert_not_awaited()
    plugin.wecom_cli_sender.preflight.side_effect = None
    await plugin.initialize()
    plugin.notification_worker.start.assert_awaited_once()


@pytest.mark.parametrize(
    "flow_id",
    [
        "",
        "../admin",
        "flow/id",
        "flow?token=secret",
        "flow#fragment",
        "a" * 129,
        "作业",
        "flow extra",
    ],
)
def test_invalid_flow_id_is_rejected_before_any_api_call(plugin, flow_id):
    replies = invoke(plugin, FakeEvent(f"/moyin open {flow_id}"))

    assert "用法：/moyin open <流程ID>" in replies[0]
    assert_no_api_calls(plugin.client)


def test_open_uses_authorized_instance_id_for_student_page(plugin):
    replies = invoke(plugin, FakeEvent("/moyin open flow-A_1"))

    plugin.client.enter_flow.assert_awaited_once()
    sender, flow_id = plugin.client.enter_flow.await_args.args
    assert flow_id == "flow-A_1"
    assert sender.user_id == "student-user"
    plugin.client.sso_url.assert_awaited_once_with(
        sender, "/student/flows/instance-001"
    )
    assert replies == ["请打开 Moyin 完成填写：\nhttps://moyin.test/one-time-login"]


@pytest.mark.parametrize("command", ["login", "登录", "login /admin"])
def test_login_always_opens_student_account_setup_page(plugin, command):
    replies = invoke(plugin, FakeEvent(f"/moyin {command}"))

    plugin.client.sso_url.assert_awaited_once()
    sender, redirect_path = plugin.client.sso_url.await_args.args
    assert sender.user_id == "student-user"
    assert redirect_path == "/student"
    assert "完成账号设置或查看作业" in replies[0]
    assert "https://moyin.test/one-time-login" in replies[0]
    plugin.client.enter_flow.assert_not_awaited()


def test_student_memory_and_expression_commands_are_account_scoped(plugin):
    replies = invoke(plugin, FakeEvent("/moyin remember 用三个要点回答"))
    assert replies == ["已记住这条偏好。"]

    replies = invoke(plugin, FakeEvent("/moyin memory"))
    assert "1. 用三个要点回答" in replies[0]

    replies = invoke(plugin, FakeEvent("/moyin forget 1"))
    assert replies == ["已删除这条个人记忆。"]

    replies = invoke(plugin, FakeEvent("/moyin emotion"))
    assert "当前表达模式" in replies[0]


def test_normal_chat_response_hook_automatically_schedules_memory(plugin):
    plugin.config = {"automatic_companion_enabled": True}
    plugin.automatic_companion = SimpleNamespace(schedule=Mock())
    plugin.client.me.return_value = {
        "role": "student", "accountId": 1, "bindingId": "binding-a", "boundAt": "time-1",
    }
    event = FakeEvent("我准备周五复习几何")
    response = SimpleNamespace(role="assistant", completion_text="可以分成两次复习", tools_call_name=[])
    asyncio.run(plugin.capture_moyin_conversation(event, response))
    call = plugin.automatic_companion.schedule.call_args
    assert call.kwargs["user_text"] == event.message_str
    assert call.args[1]["bindingId"] == "binding-a"
    source = call.kwargs["source_ref"]
    asyncio.run(plugin.capture_moyin_conversation(event, response))
    assert plugin.automatic_companion.schedule.call_args.kwargs["source_ref"] == source


def test_semantic_recall_uses_active_canonical_text_and_injects_personal_style(plugin):
    plugin.client.me.return_value = {"role": "student", "accountId": 1, "bindingId": "binding-a"}
    plugin.client.memories = AsyncMock()
    plugin.client.affect_state = AsyncMock()
    memories = [{"id": str(i), "content": f"普通偏好{i}", "status": "active"} for i in range(8)]
    memories.extend([
        {"id": "relevant", "content": "更正后的几何复习约定", "status": "active"},
        {"id": "proposed", "content": "未经验证的推测", "status": "proposed"},
    ])
    plugin.client.companion_context = AsyncMock(return_value={
        "bindingId": "binding-a", "profile": {"enabled": True, "warmth": .55, "detail": .45},
        "memories": memories, "affect": {"mode": "supportive"},
    })
    plugin.memory_index = SimpleNamespace(enabled=True, recall=AsyncMock(return_value=[
        {"text": "已删除的旧秘密", "metadata": {"canonicalMemoryId": "deleted"}},
        {"text": "过时的几何约定", "metadata": {"canonicalMemoryId": "relevant"}},
    ]))
    request = SimpleNamespace(extra_user_content_parts=[])
    asyncio.run(plugin.decorate_moyin_context(FakeEvent("我们接着聊几何吧"), request))
    text = request.extra_user_content_parts[0].text
    assert "更正后的几何复习约定" in text
    assert "已删除的旧秘密" not in text and "过时的几何约定" not in text
    assert "未经验证的推测" not in text
    assert '"warmth": 0.55' in text and "supportive" in text


def test_disabling_personalization_does_not_fall_back_to_legacy_memory(plugin):
    plugin.state.remember("1", "旧缓存个人内容")
    plugin.client.me.return_value = {"role": "student", "accountId": 1, "bindingId": "binding-a"}
    plugin.client.memories = AsyncMock()
    plugin.client.affect_state = AsyncMock()
    plugin.client.companion_context = AsyncMock(return_value={
        "bindingId": "binding-a", "profile": {"enabled": False}, "memories": [],
    })
    plugin.memory_index = SimpleNamespace(enabled=True, recall=AsyncMock())
    request = SimpleNamespace(extra_user_content_parts=[])
    asyncio.run(plugin.decorate_moyin_context(FakeEvent("聊聊今天"), request))
    assert "旧缓存个人内容" not in request.extra_user_content_parts[0].text
    plugin.memory_index.recall.assert_not_awaited()


def test_real_qq_c2c_events_reach_commands_with_openid_identity(plugin):
    from astrbot.api.platform import MessageType, PlatformMetadata
    from astrbot.core.platform.sources.qqofficial.qqofficial_message_event import (
        QQOfficialMessageEvent,
    )
    from astrbot.core.platform.sources.qqofficial.qqofficial_platform_adapter import (
        QQOfficialPlatformAdapter,
    )
    from botpy.message import C2CMessage

    plugin.client.platform = "qq_official"
    plugin.client.adapter_id = "moyin-qq-01"

    async def scenario():
        replies = []
        for command in ("help", "bind ABCD1234", "me", "flows", "open flow-A_1"):
            raw = C2CMessage(api=None, event_id="qq-event", data={
                "id": "qq-message",
                "author": {"user_openid": "opaque-qq-openid"},
                "content": f"/moyin {command}",
            })
            message = await QQOfficialPlatformAdapter._parse_from_qqofficial(
                raw, MessageType.FRIEND_MESSAGE,
            )
            message.session_id = message.sender.user_id
            event = QQOfficialMessageEvent(
                message.message_str, message,
                PlatformMetadata(name="qq_official", description="QQ test", id="moyin-qq-01"),
                message.session_id, bot=None,
            )
            replies.extend([result.get_plain_text() async for result in plugin.moyin(event)])
        assert "Moyin 指令" in replies[0]
        assert "绑定成功" in replies[1]
        assert "当前已绑定" in replies[2]
        assert "当前没有可访问" in replies[3]
        assert "https://moyin.test/one-time-login" in replies[4]

    asyncio.run(scenario())
    sender = plugin.client.bind.await_args.args[0]
    assert sender.user_id == "opaque-qq-openid"
    plugin.client.sso_url.assert_awaited_once_with(sender, "/student/flows/instance-001")


def test_wecom_ai_private_event_reaches_commands_with_userid_identity(plugin):
    plugin.client.platform = "wecom_ai_bot"
    plugin.client.adapter_id = "moyin-wecom-01"
    replies = invoke(plugin,
        FakeEvent(
            "/moyin help",
            platform="wecom_ai_bot",
            platform_id="moyin-wecom-01",
            user_id="wecom-user-001",
        )
    )
    assert "Moyin 指令" in replies[0]


def test_wecom_ai_group_never_queries_accounts_or_returns_login_links(plugin):
    plugin.client.platform = "wecom_ai_bot"
    plugin.client.adapter_id = "moyin-wecom-01"
    replies = invoke(plugin,
        FakeEvent(
            "/moyin login",
            platform="wecom_ai_bot",
            platform_id="moyin-wecom-01",
            private=False,
            user_id="wecom-user-001",
        )
    )
    assert "私聊" in replies[0]
    assert "https://" not in replies[0]
    assert_no_api_calls(plugin.client)


def test_wecom_ai_notification_worker_fails_closed(plugin):
    plugin.client.platform = "wecom_ai_bot"
    plugin.config = {"notification_worker_enabled": True}
    asyncio.run(plugin.initialize())
    assert plugin.notification_worker._task is None


@pytest.mark.parametrize("private,author", [
    (False, {"user_openid": "student-user"}),
    (True, {"id": "student-user"}),
    (True, {"user_openid": "another-user"}),
])
def test_qq_groups_guild_dms_and_mismatched_identity_are_rejected(plugin, private, author):
    plugin.client.platform = "qq_official"
    event = FakeEvent("/moyin login", platform="qq_official", private=private)
    event.message_obj = SimpleNamespace(raw_message=SimpleNamespace(author=SimpleNamespace(**author)))
    replies = invoke(plugin, event)
    assert "https://" not in replies[0]
    assert_no_api_calls(plugin.client)


@pytest.mark.parametrize("origin,allowed", [
    ("test-adapter:FriendMessage:student-user", True),
    ("another-adapter:FriendMessage:student-user", False),
    ("test-adapter:GroupMessage:student-user", False),
    ("test-adapter:FriendMessage:another-user", False),
    ("invalid", False),
])
def test_cron_uses_configured_instance_and_private_session_identity(plugin, origin, allowed):
    event = FakeEvent("/moyin me", platform="cron")
    event.unified_msg_origin = origin
    invoke(plugin, event)
    if allowed:
        plugin.client.me.assert_awaited_once()
    else:
        assert_no_api_calls(plugin.client)
