from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2].parent / "AstrBot"))

from integrations.astrbot_plugin_moyin.notification_worker import (
    NotificationWorker,
    render_notification,
)


class FakeClient:
    platform = "weixin_oc"
    channel_id = "channel-1"

    def __init__(self) -> None:
        self.acks: list[str] = []
        self.failures: list[tuple[str, str, bool]] = []

    async def claim_notifications(self, limit: int = 20):
        return []

    async def ack_notification(self, event_id: str):
        self.acks.append(event_id)

    async def validate_notification(self, event_id: str):
        return {"valid": True, "eventKey": event_id}

    async def fail_notification(self, event_id: str, error: str, *, retryable: bool = True):
        self.failures.append((event_id, error, retryable))


def test_render_notification_uses_backend_facts_without_llm():
    text = render_notification(
        {
            "eventType": "due_soon",
            "payload": {
                "flowName": "高等数学作业",
                "deadlineAt": "2026-11-03 23:59",
                "h5Url": "https://moyin.example/student/flows/abc",
            },
        }
    )
    assert "高等数学作业" in text
    assert "2026-11-03 23:59" in text
    assert "https://moyin.example/workspace?section=flows&view=received" in text
    assert "/flows/abc" not in text


def test_render_notification_keeps_only_a_valid_direct_task_target():
    text = render_notification({
        "eventType": "published",
        "payload": {
            "flowName": "资料登记",
            "h5Url": "https://moyin.example/workspace?section=flows&view=received&openFlow=flow-12&next=https%3A%2F%2Fevil.example",
        },
    })
    assert "https://moyin.example/workspace?section=flows&view=received&openFlow=flow-12" in text
    assert "evil.example" not in text


def test_render_notification_prefers_instance_target_when_present():
    text = render_notification({
        "eventType": "deadline_reminder",
        "payload": {
            "flowName": "资料登记",
            "h5Url": "https://moyin.example/workspace?section=flows&view=received&instanceId=instance-9&openFlow=ignored",
        },
    })
    assert "https://moyin.example/workspace?section=flows&view=received&instanceId=instance-9" in text
    assert "openFlow=" not in text


def test_render_notification_matches_backend_deadline_event_names():
    text = render_notification(
        {
            "eventType": "deadline_reminder",
            "payload": {
                "flowName": "英语作业",
                "window": "1h",
                "deadlineAt": "2026-11-03T23:59:00+00:00",
                "openCommand": "/moyin open flow-1",
            },
        }
    )
    assert "还剩约 1 小时" in text
    assert "/moyin flows" in text
    assert "flow-1" not in text


@pytest.mark.asyncio
async def test_worker_acknowledges_after_successful_delivery():
    client = FakeClient()
    sent: list[tuple[str, str]] = []

    async def send(user_id: str, text: str) -> bool:
        sent.append((user_id, text))
        return True

    worker = NotificationWorker(client, send_message=send)
    await worker.deliver({"id": "evt-1", "userId": "wx-1", "eventType": "published", "payload": {}})
    assert sent and sent[0][0] == "wx-1"
    assert client.acks == ["evt-1"]
    assert client.failures == []


@pytest.mark.asyncio
async def test_worker_does_not_send_or_ack_when_backend_validation_fails():
    from integrations.astrbot_plugin_moyin.notification_errors import (
        NotificationDeliveryError,
    )
    client = FakeClient()
    sent = []
    async def invalid(_event_id):
        raise NotificationDeliveryError("绑定已撤销", retryable=False)
    async def send(user_id, text):
        sent.append((user_id, text))
    client.validate_notification = invalid
    worker = NotificationWorker(client, send_message=send)
    await worker.deliver({"id": "revoked-event", "userId": "wx-1"})
    assert not sent and not client.acks
    assert client.failures == [("revoked-event", "绑定已撤销", False)]


@pytest.mark.asyncio
async def test_worker_event_sender_acknowledges_only_after_identity_checked_delivery():
    client = FakeClient()
    events: list[tuple[str, str]] = []

    async def send(event, text):
        events.append((event["id"], text))
        return True

    worker = NotificationWorker(client, send_event=send)
    await worker.deliver({"id": "evt-event", "userId": "wx-1", "accountId": 7,
                          "bindingId": "binding-1", "eventType": "published"})
    assert events and events[0][0] == "evt-event"
    assert client.acks == ["evt-event"]


@pytest.mark.asyncio
async def test_worker_marks_platform_failure_retryable():
    client = FakeClient()

    async def send(_user_id: str, _text: str) -> bool:
        return False

    worker = NotificationWorker(client, send_message=send)
    await worker.deliver({"id": "evt-2", "userId": "wx-2", "eventType": "overdue", "payload": {}})
    assert client.acks == []
    assert client.failures and client.failures[0][0] == "evt-2"
    assert client.failures[0][2] is True


@pytest.mark.asyncio
async def test_qq_notification_targets_c2c_session_of_configured_instance(monkeypatch):
    from astrbot.core.star.star_tools import StarTools

    sessions = []

    async def send(session, chain):
        sessions.append(str(session))
        return True

    monkeypatch.setattr(StarTools, "send_message", send)
    client = FakeClient()
    worker = NotificationWorker(client, adapter_id="moyin-qq-01")
    await worker.deliver({"id": "qq-event", "userId": "qq-openid", "eventType": "published"})
    assert sessions == ["moyin-qq-01:FriendMessage:qq-openid"]
    assert client.acks == ["qq-event"]


@pytest.mark.asyncio
@pytest.mark.parametrize("identity", [
    {"platform": "weixin_oc", "channelId": "qq-main-01"},
    {"platform": "qq_official", "channelId": "wx-main-01"},
])
async def test_qq_worker_never_delivers_another_platform_or_channel(identity):
    client = FakeClient()
    client.platform = "qq_official"
    client.channel_id = "qq-main-01"

    async def send(*_):
        raise AssertionError("wrong-channel notification must not be sent")

    worker = NotificationWorker(client, adapter_id="moyin-qq-01", send_message=send)
    await worker.deliver({"id": "evt-wrong-channel", "userId": "other-user", **identity})
    assert client.acks == []
    assert client.failures == [("evt-wrong-channel", "通知平台或渠道与当前机器人不匹配", False)]


@pytest.mark.asyncio
async def test_wecom_ai_worker_accepts_channel_id():
    client = FakeClient()
    client.platform = "wecom_ai_bot"
    client.channel_id = "wecom-main-01"
    sent: list[tuple[str, str]] = []

    async def send(user_id: str, text: str) -> bool:
        sent.append((user_id, text))
        return True

    worker = NotificationWorker(client, send_message=send)
    await worker.deliver(
        {
            "id": "wecom-event",
            "userId": "wecom-user",
            "platform": "wecom_ai_bot",
            "channelId": "wecom-main-01",
            "eventType": "published",
        }
    )
    assert sent and client.acks == ["wecom-event"]


def test_overdue_notification_uses_mild_emotional_tone_without_changing_facts():
    text = render_notification(
        {
            "eventType": "deadline_overdue",
            "payload": {
                "flowName": "物理作业",
                "deadlineAt": "2026-11-03T23:59:00+00:00",
                "openCommand": "/moyin open flow-2",
            },
        }
    )
    assert "有点着急" in text
    assert "物理作业" in text
    assert "2026-11-03T23:59:00+00:00" in text
    assert "/moyin flows" in text
    assert "flow-2" not in text


def test_notification_hides_generated_flow_suffix_and_identifier_routes():
    text = render_notification({
        "eventType": "published",
        "payload": {
            "message": "新流程已发布：年鉴表（24软件3班）-4dd80c4c。",
            "flowName": "年鉴表（24软件3班）-4dd80c4c",
            "h5Url": "https://moyin.example/academic-flow/ff90225b-7fd7-4f86-84b0-0a7d4217201a",
        },
    })
    assert "年鉴表（24软件3班）" in text
    assert "4dd80c4c" not in text
    assert "ff90225b" not in text
    assert "https://moyin.example/workspace?section=flows&view=received" in text


@pytest.mark.asyncio
async def test_worker_stop_cancels_poll_loop():
    client = FakeClient()
    worker = NotificationWorker(client, poll_seconds=60, send_message=lambda *_: asyncio.sleep(0, result=True))
    await worker.start()
    await worker.stop()
    assert worker._task is None


@pytest.fixture
def personal_event():
    return {
        "id": "event-key.lease-token", "eventKey": "event-key", "userId": "wx-1",
        "bindingId": "binding-1", "accountRole": "student", "accountId": 7,
        "channelId": "channel-1", "platform": "weixin_oc",
        "boundAt": "2026-11-01T09:00:00+00:00", "bindingGeneration": "generation-1",
        "eventType": "deadline_reminder", "payload": {
            "flowName": "体测登记", "deadlineAt": "2026-11-30 17:00",
            "h5Url": "https://moyin.example/student/flows/physical-test",
        },
    }


def filling_preview():
    return {
        "status": "ready", "eventKey": "event-key", "asOf": "2026-11-15T00:00:00+00:00",
        "items": [{
            "nodeTitle": "体测表", "fieldLabel": "参加次数", "status": "ready",
            "suggestedValue": "7", "unit": "次", "operation": "count_distinct_events",
            "basis": "统计本学期本人 7 条独立有效体测记录。",
        }], "hasMore": False,
    }


def validated_event(event):
    return {
        "valid": True, "eventKey": event["eventKey"],
        "recipient": {key: event[key] for key in (
            "bindingId", "accountRole", "accountId", "userId", "channelId", "platform",
            "boundAt", "bindingGeneration",
        )},
        "fillingPreview": filling_preview(),
    }


@pytest.mark.asyncio
async def test_worker_renders_only_after_successful_validation(monkeypatch, personal_event):
    from integrations.astrbot_plugin_moyin import notification_worker

    client = FakeClient()
    calls = []

    async def validate(_event_id):
        calls.append("validated")
        return validated_event(personal_event)

    original = notification_worker.render_notification

    def render(event, filling_preview=None):
        assert calls == ["validated"]
        calls.append("rendered")
        return original(event, filling_preview)

    client.validate_notification = validate
    monkeypatch.setattr(notification_worker, "render_notification", render)
    sent = AsyncMock(return_value=True)
    worker = NotificationWorker(client, send_event=sent)
    await worker.deliver(personal_event)
    assert calls == ["validated", "rendered"]
    assert sent.await_args.args[0] is personal_event
    assert "参考 7次" in sent.await_args.args[1]
    assert client.acks == [personal_event["id"]]
    assert client.failures == []


@pytest.mark.asyncio
@pytest.mark.parametrize("valid", [False, None, 1, "true"])
async def test_worker_rejects_nontrue_validation_result(personal_event, valid):
    client = FakeClient()
    client.validate_notification = AsyncMock(return_value={"valid": valid, "eventKey": "event-key"})
    sent = AsyncMock(return_value=True)
    await NotificationWorker(client, send_message=sent).deliver(personal_event)
    sent.assert_not_awaited()
    assert not client.acks
    assert client.failures == [(personal_event["id"], "通知发送前校验未通过。", False)]


@pytest.mark.asyncio
@pytest.mark.parametrize("key,value", [
    ("bindingId", "another-binding"), ("accountRole", "teacher"), ("accountId", 8),
    ("accountId", "7"), ("userId", "wx-2"), ("channelId", "channel-2"),
    ("platform", "wecom_ai_bot"), ("boundAt", "2026-11-02T09:00:00+00:00"),
    ("bindingGeneration", "generation-2"),
])
async def test_worker_rejects_changed_preview_recipient(personal_event, key, value):
    client = FakeClient()
    response = validated_event(personal_event)
    response["recipient"][key] = value
    client.validate_notification = AsyncMock(return_value=response)
    sent = AsyncMock(return_value=True)
    await NotificationWorker(client, send_event=sent).deliver(personal_event)
    sent.assert_not_awaited()
    assert not client.acks
    assert client.failures == [(personal_event["id"], "通知收件人身份已变化，已停止投递。", False)]


@pytest.mark.asyncio
@pytest.mark.parametrize("changed", ["eventKey", "previewEventKey"])
async def test_worker_rejects_cross_event_preview(personal_event, changed):
    client = FakeClient()
    response = validated_event(personal_event)
    if changed == "eventKey":
        response["eventKey"] = "another-event"
    else:
        response["fillingPreview"]["eventKey"] = "another-event"
    client.validate_notification = AsyncMock(return_value=response)
    sent = AsyncMock(return_value=True)
    await NotificationWorker(client, send_message=sent).deliver(personal_event)
    sent.assert_not_awaited()
    assert not client.acks
    assert client.failures[0][2] is False


@pytest.mark.asyncio
async def test_legacy_validation_sends_base_without_unbound_preview(personal_event):
    client = FakeClient()
    client.validate_notification = AsyncMock(return_value={
        "valid": True, "eventKey": "event-key", "fillingPreview": filling_preview(),
    })
    sent = AsyncMock(return_value=True)
    await NotificationWorker(client, send_message=sent).deliver(personal_event)
    assert "体测登记" in sent.await_args.args[1]
    assert "：参考 " not in sent.await_args.args[1]
    assert client.acks == [personal_event["id"]]


@pytest.mark.asyncio
async def test_legacy_claim_handle_matches_validation_event_key_without_preview(personal_event):
    client = FakeClient()
    del personal_event["eventKey"]
    client.validate_notification = AsyncMock(return_value={"valid": True, "eventKey": "event-key"})
    sent = AsyncMock(return_value=True)
    await NotificationWorker(client, send_message=sent).deliver(personal_event)
    assert "体测登记" in sent.await_args.args[1]
    assert "：参考 " not in sent.await_args.args[1]
    assert client.acks == [personal_event["id"]]


@pytest.mark.asyncio
async def test_worker_rejects_incomplete_recipient_in_validation(personal_event):
    client = FakeClient()
    response = validated_event(personal_event)
    del response["recipient"]["bindingId"]
    client.validate_notification = AsyncMock(return_value=response)
    sent = AsyncMock(return_value=True)
    await NotificationWorker(client, send_message=sent).deliver(personal_event)
    sent.assert_not_awaited()
    assert not client.acks and client.failures[0][2] is False


@pytest.mark.asyncio
async def test_recipient_can_validate_claim_without_optional_generation_fields(personal_event):
    client = FakeClient()
    response = validated_event(personal_event)
    del personal_event["boundAt"]
    del personal_event["bindingGeneration"]
    client.validate_notification = AsyncMock(return_value=response)
    sent = AsyncMock(return_value=True)
    await NotificationWorker(client, send_message=sent).deliver(personal_event)
    assert "参考 7次" in sent.await_args.args[1]
    assert client.acks == [personal_event["id"]]


@pytest.mark.parametrize("message_key", ["message", "text", "body"])
def test_supplied_message_still_gets_validated_filling_preview(personal_event, message_key):
    personal_event["payload"][message_key] = "请完成你的体测登记。"
    personal_event["payload"]["fillingPreview"] = {
        "status": "ready", "items": [{"suggestedValue": "999999"}],
    }
    text = render_notification(personal_event, filling_preview())
    assert text.startswith("请完成你的体测登记。")
    assert "参考 7次" in text and "999999" not in text
    assert "https://moyin.example/workspace?section=flows&view=received" in text
    assert personal_event["payload"]["deadlineAt"] in text


def test_payload_preview_is_never_rendered(personal_event):
    personal_event["payload"]["fillingPreview"] = filling_preview()
    assert "：参考 " not in render_notification(personal_event)


@pytest.mark.parametrize("status", ["empty", "unavailable"])
def test_unavailable_preview_is_omitted(personal_event, status):
    preview = filling_preview()
    preview["status"] = status
    text = render_notification(personal_event, preview)
    assert "个人历史" not in text and "：参考 " not in text
    assert "https://moyin.example/workspace?section=flows&view=received" in text


@pytest.mark.parametrize("status", ["insufficient_evidence", "unmapped", "partial", "conflict"])
def test_incomplete_or_conflicting_facts_never_become_suggested_numbers(personal_event, status):
    preview = filling_preview()
    preview["items"][0].update(status=status, suggestedValue="999999")
    text = render_notification(personal_event, preview)
    assert "999999" not in text and "：参考 " not in text
    assert "请按实际情况填写" in text
    if status in {"insufficient_evidence", "unmapped"}:
        assert "暂无可靠历史，请按实际情况填写" in text


def test_ready_preview_requires_supported_operation_and_complete_value(personal_event):
    preview = filling_preview()
    preview["items"][0]["operation"] = "guess"
    text = render_notification(personal_event, preview)
    assert "：参考 " not in text and "暂无可靠历史" in text


@pytest.mark.parametrize("separator", ["\n", "\r", "\t", "\x85", "\u2028", "\u2029"])
def test_ready_preview_rejects_multiline_or_control_values(personal_event, separator):
    preview = filling_preview()
    preview["items"][0].update(operation="latest_value", suggestedValue=f"7{separator}999999")
    text = render_notification(personal_event, preview)
    assert "999999" not in text and "：参考 " not in text
    assert "暂无可靠历史，请按实际情况填写" in text


def test_latest_value_keeps_original_value_and_does_not_duplicate_unit(personal_event):
    preview = filling_preview()
    preview["items"][0].update(operation="latest_value", suggestedValue="7次", unit="次")
    text = render_notification(personal_event, preview)
    assert "参考 7次（最近有效记录原值）" in text and "7次次" not in text


def test_short_count_qualifier_replaces_long_basis_without_mutating_preview(personal_event):
    preview = filling_preview()
    preview["items"][0]["basis"] = "登记来源" * 100
    text = render_notification(personal_event, preview)
    assert "参考 7次（指定来源现存有效登记去重）" in text
    assert "待填参考（提交前请核对）" in text
    assert "登记来源" not in text and "依据：" not in text
    assert preview["items"][0]["basis"] == "登记来源" * 100
    assert text.count("体测表") == 1 and len(text) < 350


def test_multiple_nodes_keep_each_fields_node_title(personal_event):
    preview = filling_preview()
    prototype = preview["items"][0]
    preview["items"] = [
        {**prototype, "nodeKey": "fitness", "nodeTitle": "体测表"},
        {**prototype, "nodeKey": "activity", "nodeTitle": "活动表"},
    ]
    text = render_notification(personal_event, preview)
    assert "体测表 / 参加次数：参考 7次" in text
    assert "活动表 / 参加次数：参考 7次" in text
    # Equal display titles do not merge distinct form nodes.
    preview["items"][1]["nodeTitle"] = "体测表"
    assert render_notification(personal_event, preview).count("体测表 / 参加次数") == 2


def test_long_body_preserves_complete_deadline_and_navigation(personal_event):
    personal_event["payload"]["message"] = "很长的通知正文" * 1000
    text = render_notification(personal_event, filling_preview())
    assert len(text) <= 4000 and len(text.encode("utf-8")) <= 20480
    assert personal_event["payload"]["deadlineAt"] in text
    assert "https://moyin.example/workspace?section=flows&view=received" in text
    assert "参考 7次" in text


def test_many_preview_rows_are_removed_as_complete_lines(personal_event):
    preview = filling_preview()
    prototype = preview["items"][0]
    preview["items"] = [{**prototype, "fieldLabel": f"第{index}个填写项" + "长字段" * 12,
                         "basis": "可靠依据" * 40}
                        for index in range(100)]
    text = render_notification(personal_event, preview)
    assert len(text) <= 4000 and len(text.encode("utf-8")) <= 20480
    assert text.endswith("更多字段请打开填写入口查看。")
    assert "https://moyin.example/workspace?section=flows&view=received" in text
    assert personal_event["payload"]["deadlineAt"] in text
    lines = [line for line in text.splitlines() if "：参考 " in line]
    assert 0 < len(lines) < 100
    assert all(line.endswith("参考 7次（指定来源现存有效登记去重）。") for line in lines)
    assert "可靠依据" not in text
