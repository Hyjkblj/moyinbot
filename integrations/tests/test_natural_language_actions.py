import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from test_moyin_commands import FakeEvent, plugin  # noqa: F401


@pytest.fixture
def routed(plugin):
    plugin.config = {"nl_routing_mode": "enabled"}
    plugin.client.me.return_value = {
        "role": "student", "accountId": 1, "bindingId": "binding-1", "boundAt": "time-1",
    }
    plugin.client.work_summary = AsyncMock(return_value={
        "bindingId": "binding-1", "boundAt": "time-1", "asOf": "2026-11-06T01:00:00Z",
        "total": 2, "hasMore": False, "items": [
            {"flowId": "flow-1", "title": "实习周报", "state": "not_started",
             "requiredTotal": 2, "approvedCount": 0, "remainingCount": 2, "nodes": []},
            {"flowId": "flow-2", "title": "实验报告", "state": "in_progress",
             "requiredTotal": 5, "approvedCount": 2, "remainingCount": 3,
             "nodes": [{"title": "实验材料", "state": "available", "effectiveDeadline": "2026-11-08T10:00:00Z"}]},
        ],
    })
    plugin.client.set_notifications_enabled = AsyncMock()
    return plugin


async def say(plugin, text, **kwargs):
    event = FakeEvent(text, **kwargs)
    replies = [reply async for reply in plugin.moyin_natural_language(event)]
    return event, replies


def test_binding_help_then_bare_code_uses_guarded_shared_action(routed):
    from integrations.astrbot_plugin_moyin.client import MoyinApiError

    async def scenario():
        event, replies = await say(routed, "怎么绑定")
        assert event.stopped and "绑定码" in replies[0]
        routed.client.me.assert_not_awaited()
        routed.client.me.side_effect = MoyinApiError("Moyin 请求失败 (403)：聊天账号尚未绑定")
        _, replies = await say(routed, "ABC-12345")
        assert "绑定成功" in replies[0]
        assert routed.client.bind.await_args.args[1] == "ABC-12345"
        assert routed.client.bind.await_args.kwargs["expected_unbound"] is True
        assert routed.client.bind.await_args.kwargs["request_id"]

    asyncio.run(scenario())


def test_list_selection_and_follow_up_keep_same_server_entity(routed):
    async def scenario():
        _, replies = await say(routed, "看看我的作业")
        assert "实习周报" in replies[0] and "实验报告" in replies[0]
        _, replies = await say(routed, "第二个现在怎么样")
        assert "实验报告" in replies[0] and "剩余 3" in replies[0]
        _, replies = await say(routed, "还差几项")
        assert "剩余 3" in replies[0]
        assert routed.client.work_summary.await_args.kwargs["flow_id"] == "flow-2"
        _, replies = await say(routed, "这个作业还差几项")
        assert "剩余 3" in replies[0]
        _, replies = await say(routed, "那什么时候截止")
        assert "2026-11-08 18:00" in replies[0]
        assert "预计" not in replies[0]

    asyncio.run(scenario())


@pytest.mark.parametrize("text", ["老师今天讲得很好", "我整理了几个文件", "不想写作业了", "别查我的作业"])
def test_casual_and_negative_messages_do_not_query(routed, text):
    event, replies = asyncio.run(say(routed, text))
    assert not replies and not event.stopped
    routed.client.me.assert_not_awaited()
    routed.client.work_summary.assert_not_awaited()


def test_unbind_requires_pending_and_exact_confirmation(routed):
    async def scenario():
        _, replies = await say(routed, "确认解绑")
        assert "没有有效" in replies[0]
        routed.client.unbind.assert_not_awaited()
        _, replies = await say(routed, "我要解绑墨印")
        assert "两分钟" in replies[0]
        _, replies = await say(routed, "确认解绑")
        assert "已解除绑定" in replies[0]
        assert routed.client.unbind.await_args.kwargs["binding_id"] == "binding-1"

    asyncio.run(scenario())


def test_cancel_or_rebind_invalidates_unbind(routed):
    async def scenario():
        await say(routed, "我要解绑墨印")
        await say(routed, "取消")
        _, replies = await say(routed, "确认解绑")
        assert "没有有效" in replies[0]
        await say(routed, "我要解绑墨印")
        routed.client.me.return_value = {"role": "student", "accountId": 2, "bindingId": "binding-2", "boundAt": "time-2"}
        _, replies = await say(routed, "确认解绑")
        assert "绑定已变更" in replies[0]
        routed.client.unbind.assert_not_awaited()

    asyncio.run(scenario())


def test_notification_enabled_only_and_explicit_channel(routed):
    _, replies = asyncio.run(say(routed, "关闭这个机器人的作业通知"))
    assert "微信机器人渠道" in replies[0]
    assert routed.client.set_notifications_enabled.await_args.args[1] is False
    assert routed.client.set_notifications_enabled.await_args.kwargs["binding_id"] == "binding-1"


def test_notification_all_channels_is_clarified(routed):
    _, replies = asyncio.run(say(routed, "关闭所有渠道的作业通知"))
    assert "当前机器人渠道" in replies[0]
    routed.client.set_notifications_enabled.assert_not_awaited()


def test_model_read_classification_requires_evidence_and_no_tools(routed):
    routed.context = SimpleNamespace(
        get_current_chat_provider_id=AsyncMock(return_value="provider"),
        llm_generate=AsyncMock(return_value=SimpleNamespace(completion_text=json.dumps({
            "intent": "query_progress", "object_text": "实验报告", "reference": "", "filters": {},
            "evidence": [{"source": "current_user", "text": "实验报告怎样了"}],
            "needs_clarification": False,
        }))),
    )
    _, replies = asyncio.run(say(routed, "实验报告怎样了"))
    assert "剩余 3" in replies[0]
    assert "tools" not in routed.context.llm_generate.await_args.kwargs


def test_slow_model_cannot_execute_after_cancel(routed):
    async def scenario():
        entered, release = asyncio.Event(), asyncio.Event()

        async def classify(*args, **kwargs):
            entered.set()
            await release.wait()
            from integrations.astrbot_plugin_moyin.intent_router import IntentDecision
            return IntentDecision("list_flows", "execute")

        routed._classify_natural = classify
        older = asyncio.create_task(say(routed, "看看我的作业"))
        await entered.wait()
        await say(routed, "取消")
        release.set()
        _, replies = await older
        assert not replies
        routed.client.work_summary.assert_not_awaited()

    asyncio.run(scenario())


def test_duplicate_event_does_not_repeat_binding(routed):
    async def scenario():
        for _ in range(2):
            event = FakeEvent("帮我绑定，绑定码是 ABCD1234")
            event.message_obj = SimpleNamespace(message_id="same-event")
            _ = [reply async for reply in routed.moyin_natural_language(event)]
        assert routed.client.bind.await_count == 1

    asyncio.run(scenario())


def test_pagination_and_named_search_reach_all_authorized_flows(routed):
    items = [dict(routed.client.work_summary.return_value["items"][0],
                  flowId=f"flow-{index}", title=f"第{index}周报告") for index in range(12)]

    async def summary(sender, *, flow_id=None, search=None, offset=0, limit=8):
        matches = [item for item in items if (not search or search in item["title"])
                   and (not flow_id or flow_id == item["flowId"])]
        return {"bindingId": "binding-1", "boundAt": "time-1", "total": len(matches),
                "hasMore": offset + limit < len(matches), "items": matches[offset:offset + limit]}

    routed.client.work_summary.side_effect = summary

    async def scenario():
        _, replies = await say(routed, "看看我的作业")
        assert "下一页" in replies[0] and "第8周报告" not in replies[0]
        _, replies = await say(routed, "下一页")
        assert "第8周报告" in replies[0] and "最后一页" in replies[0]
        assert routed.client.work_summary.await_args.kwargs["offset"] == 8
        _, replies = await say(routed, "第二个")
        assert "第9周报告" in replies[0]
        assert routed.client.work_summary.await_args.kwargs["flow_id"] == "flow-9"
        _, replies = await say(routed, "查询第11周报告进度")
        assert "第11周报告" in replies[0]
        assert routed.client.work_summary.await_args.kwargs["search"] == "第11周报告"

    asyncio.run(scenario())


def test_memory_api_failure_never_returns_old_local_cache(routed):
    from integrations.astrbot_plugin_moyin.client import MoyinApiError

    routed.client.memories = AsyncMock(side_effect=MoyinApiError("temporary error"))
    routed.state.list_memories = Mock(return_value=["STALE_PRIVATE_MEMORY"])
    _, replies = asyncio.run(say(routed, "你记得我什么"))
    assert "稍后重试" in replies[0] and "STALE_PRIVATE_MEMORY" not in replies[0]
    routed.state.list_memories.assert_not_called()


def test_cancel_during_pairing_identity_check_prevents_code_consumption(routed):
    async def scenario():
        entered, release = asyncio.Event(), asyncio.Event()
        identity, calls = routed.client.me.return_value, 0

        async def me(sender):
            nonlocal calls
            calls += 1
            if calls == 2:
                entered.set()
                await release.wait()
            return identity

        consume = Mock()
        routed.wecom_cli_sender = SimpleNamespace(pairings=SimpleNamespace(consume=consume))
        routed.client.me.side_effect = me
        older = asyncio.create_task(say(routed, "通知配对码是 PAIR1234"))
        await entered.wait()
        await say(routed, "取消")
        release.set()
        _, replies = await older
        assert not replies
        consume.assert_not_called()

    asyncio.run(scenario())


@pytest.mark.parametrize("mode", ["shadow", "read_only"])
def test_restricted_modes_never_execute_natural_writes(routed, mode):
    routed.config["nl_routing_mode"] = mode
    asyncio.run(say(routed, "帮我绑定，绑定码是 ABCD1234"))
    routed.client.bind.assert_not_awaited()
    routed.client.me.assert_not_awaited()


def test_classifier_failure_clarifies_and_cools_down(routed):
    routed.context = SimpleNamespace(
        get_current_chat_provider_id=AsyncMock(return_value="provider"),
        llm_generate=AsyncMock(side_effect=TimeoutError()),
    )

    async def scenario():
        for _ in range(2):
            _, replies = await say(routed, "实验报告怎样了")
            assert "明确" in replies[0]
        routed.context.llm_generate.assert_awaited_once()
        routed.client.work_summary.assert_not_awaited()
        routed.client.bind.assert_not_awaited()

    asyncio.run(scenario())


def test_rebinding_during_query_does_not_reveal_old_summary(routed):
    first = routed.client.me.return_value
    routed.client.me.side_effect = [first, {**first, "bindingId": "new-binding"}]
    _, replies = asyncio.run(say(routed, "看看我的作业"))
    assert "绑定已变更" in replies[0]
    assert "实习周报" not in replies[0]


@pytest.mark.parametrize("text", ["不要关闭作业通知好吗", "他说关掉提醒，可以吗"])
def test_rejected_operations_cannot_be_reclassified_by_model(routed, text):
    routed.context = SimpleNamespace(llm_generate=AsyncMock())
    event, replies = asyncio.run(say(routed, text))
    assert not replies and not event.stopped
    routed.context.llm_generate.assert_not_awaited()
    routed.client.me.assert_not_awaited()


def test_fullwidth_credential_is_never_forwarded_to_chat_or_binding(routed):
    async def scenario():
        await say(routed, "怎么绑定")
        event, replies = await say(routed, "ＡＢＣＤ＿１２３４")
        assert event.stopped and "没有执行" in replies[0]
        routed.client.bind.assert_not_awaited()

    asyncio.run(scenario())
