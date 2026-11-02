import asyncio
import importlib
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest


@dataclass
class FakeEvent:
    message_str: str
    private: bool = True
    platform: str = "weixin_oc"
    platform_id: str = "test-adapter"
    user_id: str = "student-user"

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


@pytest.fixture
def plugin(monkeypatch, tmp_path):
    moyin_root = Path(__file__).resolve().parents[2]
    monkeypatch.syspath_prepend(str(moyin_root))
    monkeypatch.syspath_prepend(str(moyin_root.parent / "AstrBot"))
    monkeypatch.setenv("ASTRBOT_ROOT", str(tmp_path / "astrbot"))
    main = importlib.import_module("integrations.astrbot_plugin_moyin.main")
    instance = main.Main.__new__(main.Main)
    instance.client = SimpleNamespace(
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
    return instance


def invoke(plugin, event):
    async def collect():
        return [result async for result in plugin.moyin(event)]

    return asyncio.run(collect())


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
        for message in ("个人微信入口", "个人微信 Bot", "无法确认个人微信身份")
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
