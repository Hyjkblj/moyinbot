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
    def __init__(self) -> None:
        self.acks: list[str] = []
        self.failures: list[tuple[str, str, bool]] = []

    async def claim_notifications(self, limit: int = 20):
        return []

    async def ack_notification(self, event_id: str):
        self.acks.append(event_id)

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
    assert "/moyin open flow-1" in text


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
async def test_worker_marks_platform_failure_retryable():
    client = FakeClient()

    async def send(_user_id: str, _text: str) -> bool:
        return False

    worker = NotificationWorker(client, send_message=send)
    await worker.deliver({"id": "evt-2", "userId": "wx-2", "eventType": "overdue", "payload": {}})
    assert client.acks == []
    assert client.failures and client.failures[0][0] == "evt-2"
    assert client.failures[0][2] is True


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
    assert "/moyin open flow-2" in text


@pytest.mark.asyncio
async def test_worker_stop_cancels_poll_loop():
    client = FakeClient()
    worker = NotificationWorker(client, poll_seconds=60, send_message=lambda *_: asyncio.sleep(0, result=True))
    await worker.start()
    await worker.stop()
    assert worker._task is None
