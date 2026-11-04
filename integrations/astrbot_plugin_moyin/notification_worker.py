"""Persistent Moyin notification delivery through configured transports."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from astrbot.api.platform import MessageType
from astrbot.core.message.message_event_result import MessageChain
from astrbot.core.platform.message_session import MessageSession
from astrbot.core.star.star_tools import StarTools

from .client import MoyinApiError, MoyinClient

logger = logging.getLogger("astrbot.plugin.moyin.notifications")


SendMessage = Callable[[str, str], Awaitable[bool]]
SendEvent = Callable[[dict[str, Any], str], Awaitable[bool]]


def _text_value(payload: dict[str, Any], *keys: str) -> str:
    for key in keys:
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def render_notification(event: dict[str, Any]) -> str:
    """Render a bounded, fact-based message without asking the LLM to invent facts."""
    payload = event.get("payload")
    payload = payload if isinstance(payload, dict) else {}
    supplied = _text_value(payload, "message", "text", "body")
    if supplied:
        return supplied[:4000]

    event_type = str(event.get("eventType") or event.get("event_type") or "").strip()
    name = _text_value(payload, "flowName", "nodeName", "name") or "Moyin 作业"
    deadline = _text_value(payload, "deadlineAt", "deadline", "effectiveDeadline")
    link = _text_value(payload, "url", "h5Url", "loginUrl")
    open_command = _text_value(payload, "openCommand")
    suffix = f"\n截止时间：{deadline}" if deadline else ""
    link_suffix = f"\n打开入口：{link}" if link else ""
    command_suffix = f"\n可发送：{open_command}" if open_command else ""
    window = _text_value(payload, "window")
    reminder_suffix = {
        "1h": "还剩约 1 小时",
        "24h": "还剩不到 24 小时",
    }.get(window, "即将截止")
    # Keep names aligned with the durable event types emitted by Moyin. The
    # aliases are retained for older queued events and plugin compatibility.
    templates = {
        "published": f"有新的作业：{name}。请打开 Moyin 查看并完成。{suffix}{link_suffix}{command_suffix}",
        "deadline_reminder": f"提醒：{name}{reminder_suffix}，请尽快打开 Moyin 完成。{suffix}{link_suffix}{command_suffix}",
        "deadline_overdue": f"我有点着急了：{name} 已超过截止时间，请打开 Moyin 查看处理方式。{suffix}{link_suffix}{command_suffix}",
        "deadline": f"提醒：{name} 还没有完成。{suffix}{link_suffix}{command_suffix}",
        "due_soon": f"提醒：{name} 即将截止，请尽快打开 Moyin 完成。{suffix}{link_suffix}{command_suffix}",
        "overdue": f"提醒：{name} 已超过截止时间，请打开 Moyin 查看处理方式。{suffix}{link_suffix}{command_suffix}",
        "review_rejected": f"{name} 的审核已退回，请打开 Moyin 查看原因并按要求修改。{link_suffix}{command_suffix}",
        "review_approved": f"{name} 已审核通过。{link_suffix}{command_suffix}",
    }
    return templates.get(event_type, f"Moyin 有一条新的业务通知：{name}。{link_suffix}")[:4000]


class NotificationWorker:
    """Claim, deliver and acknowledge Moyin outbox events.

    The default transport uses the platform session API; an injected event
    sender can verify identity and deliver through the official WeCom CLI.
    Moyin owns leases, retries, deduplication and cancellation.
    """

    def __init__(
        self,
        client: MoyinClient,
        *,
        adapter_id: str = "weixin_oc",
        poll_seconds: float = 15.0,
        claim_limit: int = 20,
        send_message: SendMessage | None = None,
        send_event: SendEvent | None = None,
    ) -> None:
        self.client = client
        self.adapter_id = adapter_id or "weixin_oc"
        self.poll_seconds = max(1.0, float(poll_seconds))
        self.claim_limit = max(1, min(int(claim_limit), 100))
        self._send_message = send_message or self._send_via_session
        self._send_event = send_event
        self._stop = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

    async def _send_via_session(self, user_id: str, text: str) -> bool:
        session = MessageSession(
            self.adapter_id,
            MessageType.FRIEND_MESSAGE,
            user_id,
        )
        return await StarTools.send_message(session, MessageChain().message(text))

    async def start(self) -> None:
        if self._task is None or self._task.done():
            self._stop.clear()
            self._task = asyncio.create_task(self.run(), name="moyin-notification-worker")

    async def stop(self) -> None:
        self._stop.set()
        task, self._task = self._task, None
        if task is None:
            return
        if not task.done():
            task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    async def run(self) -> None:
        while not self._stop.is_set():
            try:
                events = await self.client.claim_notifications(self.claim_limit)
                for event in events:
                    await self.deliver(event)
            except asyncio.CancelledError:
                raise
            except MoyinApiError:
                logger.warning("Moyin notification claim failed", exc_info=True)
            except Exception:
                logger.exception("Unexpected Moyin notification worker error")
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self.poll_seconds)
            except asyncio.TimeoutError:
                continue

    async def deliver(self, event: dict[str, Any]) -> None:
        event_id = str(event.get("id", "")).strip()
        user_id = str(event.get("userId") or event.get("user_id") or "").strip()
        if not event_id or not user_id:
            if event_id:
                await self._safe_fail(event_id, "通知缺少事件 ID 或收件人", retryable=False)
            return
        expected_channel = self.client.channel_id
        if (
            event.get("platform") is not None
            and event["platform"] != self.client.platform
        ) or (
            event.get("channelId") is not None
            and event["channelId"] != expected_channel
        ):
            await self._safe_fail(event_id, "通知平台或渠道与当前机器人不匹配", retryable=False)
            return
        text = render_notification(event)
        try:
            delivered = (
                await self._send_event(event, text)
                if self._send_event is not None
                else await self._send_message(user_id, text)
            )
            if delivered is False:
                raise RuntimeError("AstrBot 没有找到可用的消息平台会话")
        except Exception as exc:
            retryable = getattr(exc, "retryable", True)
            await self._safe_fail(event_id, str(exc), retryable=bool(retryable))
            return
        try:
            await self.client.ack_notification(event_id)
        except Exception:
            # The lease/retry protocol will redeliver if the acknowledgement was
            # lost. Never mark a message as delivered locally without Moyin ack.
            logger.warning("Moyin notification ack failed for %s", event_id, exc_info=True)

    async def _safe_fail(self, event_id: str, error: str, *, retryable: bool) -> None:
        try:
            await self.client.fail_notification(event_id, error, retryable=retryable)
        except Exception:
            logger.warning("Moyin notification failure callback failed for %s", event_id, exc_info=True)
