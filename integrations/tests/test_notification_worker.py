from __future__ import annotations

import asyncio
import sys
from pathlib import Path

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
    assert "https://moyin.example/student/flows/abc" in text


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
    assert "/moyin open flow-1" not in text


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
    from integrations.astrbot_plugin_moyin.notification_errors import NotificationDeliveryError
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
    assert "/moyin open flow-2" not in text


@pytest.mark.asyncio
async def test_worker_stop_cancels_poll_loop():
    client = FakeClient()
    worker = NotificationWorker(client, poll_seconds=60, send_message=lambda *_: asyncio.sleep(0, result=True))
    await worker.start()
    await worker.stop()
    assert worker._task is None
