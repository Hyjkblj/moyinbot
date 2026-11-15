"""Explicit group requests create fixed OA drafts through a scoped backend API."""

from __future__ import annotations

import asyncio
import re
import uuid
from typing import Any

from .client import MoyinApiError, SenderContext
from .wecom_group_files import group_mappings

CREATE = re.compile(r"(?:创建|新建|建立|生成|建一个|建个).{0,12}流程")
STATUS = re.compile(r"^(?:查询建流程|查询流程草稿)\s+([0-9a-f-]{36})\s*$", re.I)
CLASS = re.compile(r"(?:学生(?:为|是|：|:)?|面向|对象(?:为|是|：|:)?|给)\s*[“「《\"']?"
                   r"([^\s，。！？、；：:》」”\"']{1,64}?班)(?=全体|所有|学生|同学|[\s，。！？、；：:》」”\"']|$)")


def is_draft_request(text: str) -> bool:
    """Recognize direct requests only; quotations and attachment text are excluded upstream."""
    text = text.strip()
    return bool(STATUS.fullmatch(text) or (
        CREATE.search(text) and not re.search(
            r"(?:不要|别|不需要|无需|不)(?:为我|帮我|给我|再)?(?:创建|新建|建立|生成|建一个|建个)"
            r"|(?:如何|怎么|能否|是否|能不能).{0,20}(?:创建|新建|建立|生成).{0,12}流程"
            r"|[？?]|(?:吗|么)[。！!]?\s*$", text,
        )
    ))


def source_message_id(event: Any) -> str:
    """Require the platform event ID, rather than a locally generated UUID."""
    raw = getattr(getattr(event, "message_obj", None), "raw_message", None)
    if isinstance(raw, dict):
        body = raw.get("message_data", raw)
        if isinstance(body, dict):
            value = body.get("msgid")
            if isinstance(value, str) and 1 <= len(value) <= 256 and not any(ord(c) < 32 for c in value):
                return value
    raise ValueError("本条消息缺少平台消息标识，未发起创建，请重新发送创建请求")


def _task_id(result: dict[str, Any]) -> str:
    try:
        return str(uuid.UUID(str(result["id"])))
    except (KeyError, TypeError, ValueError, AttributeError):
        raise ValueError("流程任务返回格式异常，请在墨印管理端核对，不要反复创建") from None


def render_task(result: dict[str, Any]) -> str:
    task_id = _task_id(result)
    status = result.get("status")
    if status == "draft_ready":
        flow_id = str(uuid.UUID(str(result["flowId"])))
        count = result.get("studentCount")
        if isinstance(count, bool) or not isinstance(count, int) or count <= 0:
            raise ValueError("流程任务名单结果异常，请到墨印管理端核对")
        # The API origin is usually an internal loopback port, not the web UI.
        # Expose the known web route without inventing a public server origin.
        return (f"已在墨印创建真实流程草稿，名单为当前有效学生 {count} 人。\n"
                "步骤：阅读通知并下载原文 → 上传本人填写文件。\n"
                f"教师登录墨印后打开：/academic-flow/{flow_id}\n"
                "草稿尚未发布；请核对截止时间、提交格式和名单后发布。\n"
                f"任务编号：{task_id}")
    if status in {"failed", "cancelled", "needs_confirmation"}:
        reason = result.get("error") or "请经办教师到管理端核对"
        if not isinstance(reason, str):
            reason = "请经办教师到管理端核对"
        return f"流程草稿尚未完成：{reason[:300]}\n任务编号：{task_id}"
    return (f"后台正在建立流程草稿，尚未完成。\n任务编号：{task_id}\n"
            f"稍后在本群发送：查询建流程 {task_id}")


async def handle_group_draft(instance: Any, event: Any, text: str):
    """Fetch full original bytes only after authorization; never send a model-created action."""
    documents = instance.group_documents
    if not documents.matches(event, instance.config) or not getattr(event, "is_at_or_wake_command", False):
        return
    event.stop_event()
    sender = SenderContext(str(event.get_sender_id()), instance.client.channel_id)
    adapter, group = str(event.get_platform_id()), str(event.get_group_id())
    task_id = None
    try:
        lookup = STATUS.fullmatch(text.strip())
        if lookup:
            task_id = str(uuid.UUID(lookup[1]))
            result = await instance.client.group_draft_status(sender, task_id, adapter, group)
            yield event.plain_result(render_task(result))
            return
        matches = list(CLASS.finditer(text))
        names = {match[1] for match in matches}
        if len(names) != 1:
            raise ValueError("请明确一个班级，例如：学生为24软件3班全体；本次尚未创建流程")
        class_name = names.pop()
        message_id = source_message_id(event)
        chat_id = group_mappings(instance.config).get(group)
        reader = getattr(instance, "group_file_reader", None)
        if chat_id is None or reader is None:
            raise ValueError("本群尚未配置文件读取，未创建流程，请管理员核对群映射和 CLI")
        permission = await instance.client.check_group_draft(sender, adapter, group, class_name)
        if not isinstance(permission, dict) or permission.get("allowed") is not True:
            raise ValueError("群创建授权未核实，未读取文件或创建流程")
        # No cached excerpts or media-only records: creation needs complete bytes.
        files = await asyncio.wait_for(reader.recent_files(chat_id, text), timeout=60)
        if len(files) != 1 or not files[0].get("data"):
            raise ValueError("创建流程需要唯一的一份原文件；请写明完整 DOCX/PDF 文件名后重新发起")
        file = files[0]
        result = await instance.client.create_group_draft(
            sender, adapter=adapter, group=group, message_id=message_id,
            filename=file["fileName"], class_name=class_name, instruction=text, data=file["data"],
        )
        task_id = _task_id(result)
        # Short polling only. The backend owns the task and survives plugin unload/restart.
        for _ in range(4):
            if result.get("status") in {"draft_ready", "failed", "cancelled", "needs_confirmation"}:
                break
            await asyncio.sleep(1)
            result = await instance.client.group_draft_status(sender, task_id, adapter, group)
            if _task_id(result) != task_id:
                raise ValueError("流程查询结果标识不一致，请到墨印管理端核对")
        yield event.plain_result(render_task(result))
    except (MoyinApiError, ValueError, OSError, TimeoutError) as exc:
        message = str(exc) if isinstance(exc, (MoyinApiError, ValueError)) else "文件读取暂时失败，请稍后重试"
        suffix = f"\n可在本群查询：查询建流程 {task_id}" if task_id else ""
        yield event.plain_result("流程创建未确认完成：" + message[:350] + suffix)
