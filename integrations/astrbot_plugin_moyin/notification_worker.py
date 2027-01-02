"""Persistent Moyin notification delivery through configured transports."""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

from astrbot.api.platform import MessageType
from astrbot.core.message.message_event_result import MessageChain
from astrbot.core.platform.message_session import MessageSession
from astrbot.core.star.star_tools import StarTools

from .actions import display_flow_title
from .client import MoyinApiError, MoyinClient
from .notification_errors import NotificationDeliveryError

logger = logging.getLogger("astrbot.plugin.moyin.notifications")


SendMessage = Callable[[str, str], Awaitable[bool]]
SendEvent = Callable[[dict[str, Any], str], Awaitable[bool]]


def _text_value(payload: dict[str, Any], *keys: str) -> str:
    for key in keys:
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def render_notification(
    event: dict[str, Any], filling_preview: dict[str, Any] | None = None,
) -> str:
    """Render a bounded notification and its validated personal suggestions.

    Args:
        event: Claimed Outbox event containing the original reminder facts.
        filling_preview: Optional preview from this event's validated response.

    Returns:
        Fixed-template text retaining the complete deadline and entry link.

    Raises:
        NotificationDeliveryError: If required navigation cannot fit safely.
    """
    payload = event.get("payload")
    payload = payload if isinstance(payload, dict) else {}
    supplied = _text_value(payload, "message", "text", "body")
    event_type = str(event.get("eventType") or event.get("event_type") or "").strip()
    name = display_flow_title(
        _text_value(payload, "flowName", "nodeName", "name") or "Moyin 作业"
    )
    deadline = _text_value(payload, "deadlineAt", "deadline", "effectiveDeadline")
    link = _text_value(payload, "url", "h5Url", "loginUrl")
    open_command = _text_value(payload, "openCommand")
    entry_path = "/workspace?section=flows&view=received"
    if link:
        try:
            parsed_link = urlsplit(link)
            port = parsed_link.port
        except ValueError:
            link = entry_path
        else:
            if (parsed_link.scheme in {"http", "https"} and parsed_link.hostname
                    and parsed_link.username is None and parsed_link.password is None):
                host = parsed_link.hostname or ""
                if ":" in host:
                    host = f"[{host}]"
                authority = host + (f":{port}" if port is not None else "")
                query = parse_qs(parsed_link.query, keep_blank_values=False)
                instance_id = (query.get("instanceId") or [""])[0]
                flow_id = (query.get("openFlow") or [""])[0]
                target = ""
                if re.fullmatch(r"[A-Za-z0-9_-]{1,128}", instance_id):
                    target = "&" + urlencode({"instanceId": instance_id})
                elif re.fullmatch(r"[A-Za-z0-9_-]{1,128}", flow_id):
                    target = "&" + urlencode({"openFlow": flow_id})
                link = f"{parsed_link.scheme}://{authority}{entry_path}{target}"
            else:
                link = entry_path
    elif open_command:
        open_command = "/moyin flows"
    supplied_url = re.search(r"https?://\S+", supplied, flags=re.I) if supplied else None
    if not link and supplied_url and not open_command:
        open_command = "/moyin flows"
    if supplied and re.search(
        r"(?i)\b(?:flow(?:[_-]?instance)?[_-]?id|instance[_-]?id|node[_-]?instance[_-]?id|"
        r"node[_-]?key|task[_-]?id|account[_-]?id|student[_-]?id|binding[_-]?id|"
        r"channel[_-]?id|adapter[_-]?id|user[_-]?id|event[_-]?id|request[_-]?id)\b"
        r"|[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}"
        r"|-[0-9a-f]{8}\b"
        r"|/(?:academic-flow|student/flows)/\S+|/moyin\s+(?:open|login)\s+\S+"
        r"|(?:流程|作业|任务|实例|节点)(?:id|编号)\s*[:：=]?\s*\S+",
        supplied,
    ):
        supplied = ""
    elif supplied:
        supplied = re.sub(r"https?://\S+", "", supplied, flags=re.I).strip()
    window = _text_value(payload, "window")
    reminder_suffix = {
        "1h": "还剩约 1 小时",
        "24h": "还剩不到 24 小时",
    }.get(window, "即将截止")
    # Keep names aligned with the durable event types emitted by Moyin. The
    # aliases are retained for older queued events and plugin compatibility.
    templates = {
        "published": f"有新的作业：{name}。请打开 Moyin 查看并完成。",
        "deadline_reminder": f"提醒：{name}{reminder_suffix}，请尽快打开 Moyin 完成。",
        "deadline_overdue": f"我有点着急了：{name} 已超过截止时间，请打开 Moyin 查看处理方式。",
        "deadline": f"提醒：{name} 还没有完成。",
        "due_soon": f"提醒：{name} 即将截止，请尽快打开 Moyin 完成。",
        "overdue": f"提醒：{name} 已超过截止时间，请打开 Moyin 查看处理方式。",
        "review_rejected": f"{name} 的审核已退回，请打开 Moyin 查看原因并按要求修改。",
        "review_approved": f"{name} 已审核通过。",
    }
    body = supplied or templates.get(event_type, f"Moyin 有一条新的业务通知：{name}。")
    essential = []
    if deadline:
        essential.append(f"截止时间：{deadline}")
    if link:
        essential.append(f"打开入口：{link}")
    elif open_command:
        essential.append(f"打开入口：{open_command}")
    # Reserve complete navigation and deadline lines before shortening prose.
    footer = "\n".join(essential)
    if len(footer) > 3900 or len(footer.encode("utf-8")) > 20380:
        raise NotificationDeliveryError("通知截止时间或填写入口过长，无法完整投递。", retryable=False)
    prose_budget = 4000 - len(footer) - (1 if footer else 0)
    omitted_body = len(body) > prose_budget
    if omitted_body:
        # Do not slice through a URL embedded in a long supplied message.
        body = "Moyin 有一条新的业务通知，请打开入口查看完整通知。"
    else:
        essential = [line for line in essential if line.split("：", 1)[1] not in body]
        footer = "\n".join(essential)
    text = body + (f"\n{footer}" if footer else "")

    # Preview data comes only from validate's explicit argument, never payload.
    if isinstance(filling_preview, dict) and filling_preview.get("status") == "ready":
        items = filling_preview.get("items")
        if isinstance(items, list) and items:
            header = "\n\n待填参考（提交前请核对）："
            # A single form needs its title only once. Keep per-row titles for
            # multiple nodes, including distinct nodes with the same title.
            node_scopes = {
                (str(item.get("nodeKey") or ""),
                 " ".join(str(item.get("nodeTitle") or "").split())[:80])
                for item in items if isinstance(item, dict) and item.get("fieldLabel")
            }
            shared_title = next(iter(node_scopes))[1] if len(node_scopes) == 1 else ""
            if shared_title:
                header += f"\n{shared_title}："
            more = "\n更多字段请打开填写入口查看。"
            section = ""
            omitted = bool(filling_preview.get("hasMore"))
            for item in items:
                if not isinstance(item, dict):
                    omitted = True
                    continue
                node_title = " ".join(str(item.get("nodeTitle") or "").split())[:80]
                field_label = " ".join(str(item.get("fieldLabel") or "").split())[:100]
                if not field_label:
                    omitted = True
                    continue
                label = (f"{node_title} / {field_label}"
                         if node_title and not shared_title else field_label)
                status = item.get("status")
                value = item.get("suggestedValue")
                if (
                    status == "ready" and isinstance(value, str) and value.strip()
                    and len(value) <= 100
                    and not any(ord(char) < 32 or char in "\x85\u2028\u2029" for char in value)
                    and item.get("operation") in {"latest_value", "count_distinct_events"}
                ):
                    unit = " ".join(str(item.get("unit") or "").split())[:20]
                    display_value = value.strip()
                    if unit and not display_value.endswith(unit):
                        display_value += unit
                    qualifier = ("指定来源现存有效登记去重"
                                 if item.get("operation") == "count_distinct_events"
                                 else "最近有效记录原值")
                    line = f"\n- {label}：参考 {display_value}（{qualifier}）。"
                elif status == "partial":
                    line = f"\n- {label}：历史记录不完整，请按实际情况填写。"
                elif status == "conflict":
                    line = f"\n- {label}：历史记录存在冲突，请按实际情况填写。"
                else:
                    line = f"\n- {label}：暂无可靠历史，请按实际情况填写。"
                candidate = text + header + section + line + more
                if len(candidate) > 4000 or len(candidate.encode("utf-8")) > 20480:
                    omitted = True
                    break
                section += line
            if section:
                text += header + section + (more if omitted else "")
            elif omitted and len(text + more) <= 4000:
                text += more
    if len(text) > 4000 or len(text.encode("utf-8")) > 20480:
        raise NotificationDeliveryError("通知正文超过投递限制。", retryable=False)
    return text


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
            except TimeoutError:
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
        try:
            validated = await self.client.validate_notification(event_id)
            if not isinstance(validated, dict) or validated.get("valid") is not True:
                raise NotificationDeliveryError("通知发送前校验未通过。", retryable=False)
            event_key = event.get("eventKey") or event_id.rpartition(".")[0] or event_id
            if not isinstance(event_key, str) or validated.get("eventKey") != event_key:
                raise NotificationDeliveryError("通知事件身份已变化，已停止投递。", retryable=False)
            recipient = validated.get("recipient")
            if recipient is not None:
                required = ("bindingId", "accountRole", "accountId", "userId", "channelId", "platform")
                if not isinstance(recipient, dict) or any(
                    key not in event or recipient.get(key) is None
                    or type(recipient[key]) is not type(event[key])
                    or recipient[key] != event[key] for key in required
                ) or any(
                    key in event and (
                        type(recipient.get(key)) is not type(event[key]) or recipient.get(key) != event[key]
                    ) for key in ("boundAt", "bindingGeneration")
                ):
                    raise NotificationDeliveryError("通知收件人身份已变化，已停止投递。", retryable=False)
            preview = validated.get("fillingPreview")
            if preview is not None and (
                not isinstance(preview, dict) or preview.get("eventKey") != event_key
            ):
                raise NotificationDeliveryError("填写建议不属于当前通知，已停止投递。", retryable=False)
            # Legacy validation responses can still send the basic notification.
            text = render_notification(event, preview if recipient is not None else None)
            delivered = (
                await self._send_event(event, text)
                if self._send_event is not None
                else await self._send_message(user_id, text)
            )
            if delivered is False:
                raise RuntimeError("AstrBot 没有找到可用的消息平台会话")
        except Exception as exc:  # noqa: BLE001 -- Transport failure must report/release the existing lease.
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
