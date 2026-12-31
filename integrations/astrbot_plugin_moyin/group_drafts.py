"""Explicit group requests create fixed OA drafts through a scoped backend API."""

from __future__ import annotations

import asyncio
import re
import uuid
from pathlib import PurePosixPath
from typing import Any

from .actions import display_text, format_time
from .client import MoyinApiError, SenderContext
from .wecom_group_files import group_mappings, requested_filenames

CREATE = re.compile(r"(?:创建|新建|建立|生成|建一个|建个).{0,12}流程")
STATUS = re.compile(r"^(?:查询建流程|查询流程草稿)(?:\s+([^\r\n]{1,160}))?\s*$", re.IGNORECASE)
PUBLISH = re.compile(r"^(?:发布|正式发布|发布流程草稿)\s+([^\r\n]{1,160})\s*$", re.I)
CLASS = re.compile(r"(?:学生(?:为|是|：|:)?|面向|对象(?:为|是|：|:)?|给|对(?:于)?|针对)\s*[“「《\"']?"
                   r"([^\s，。！？、；：:》」”\"']{1,64}?班)(?=全体|所有|学生|同学|[\s，。！？、；：:》」”\"']|$)")
TASK_STATUS_LABELS = {
    "receiving": "正在接收文件", "queued": "排队中", "processing": "处理中",
    "draft_ready": "草稿已创建", "published": "已发布", "failed": "未完成", "cancelled": "已取消",
    "needs_confirmation": "需确认",
}


def is_draft_request(text: str) -> bool:
    """Recognize direct requests only; quotations and attachment text are excluded upstream."""
    text = text.strip()
    return bool(STATUS.fullmatch(text) or PUBLISH.fullmatch(text) or (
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


def _task_label(result: dict[str, Any]) -> str:
    filename = display_text(result.get("fileName"), 160)
    class_name = display_text(result.get("className"), 128)
    label = PurePosixPath(filename).stem if filename else "群流程"
    return f"{label}（{class_name}）" if class_name else label


def render_task(result: dict[str, Any]) -> str:
    status = result.get("status")
    label = _task_label(result)
    if status == "draft_ready":
        count = result.get("studentCount")
        if isinstance(count, bool) or not isinstance(count, int) or count <= 0:
            raise ValueError("流程任务名单结果异常，请到墨印管理端核对")
        return (f"已创建「{label}」草稿，覆盖当前有效学生 {count} 人。草稿尚未发布。\n"
                "管理员请在墨印管理端按文件名和班级核对后发布，或在本群回复“发布 文件名/班级”再次确认。")
    if status == "published":
        return f"已正式发布「{label}」，当前有效名单已接收任务并进入通知流程。"
    if status in {"failed", "cancelled", "needs_confirmation"}:
        reason = result.get("error") or "请经办管理员到管理端核对"
        if not isinstance(reason, str):
            reason = "请经办管理员到管理端核对"
        return f"「{label}」草稿未完成：{reason[:300]}"
    return f"「{label}」草稿仍在处理中。稍后发送“查询建流程”查看进度。"


async def handle_group_draft(instance: Any, event: Any, text: str):
    """Fetch full original bytes only after authorization; never send a model-created action."""
    documents = instance.group_documents
    if not documents.matches(event, instance.config) or not getattr(event, "is_at_or_wake_command", False):
        return
    event.stop_event()
    # Group flow replies should not re-quote the user's full request and attachment.
    event._moyin_suppress_reply_quote = True
    sender = SenderContext(str(event.get_sender_id()), instance.client.channel_id)
    adapter, group = str(event.get_platform_id()), str(event.get_group_id())
    task_id = None
    status_query = False
    try:
        lookup = STATUS.fullmatch(text.strip())
        publish = PUBLISH.fullmatch(text.strip())
        if publish:
            reference = publish[1].strip()
            try:
                task_id = str(uuid.UUID(reference))
            except ValueError:
                response = await instance.client.group_draft_tasks(sender, adapter, group)
                tasks = response.get("tasks", []) if isinstance(response, dict) else []
                tasks = [task for task in tasks if isinstance(task, dict)] if isinstance(tasks, list) else []
                key = reference.casefold()
                matches = [task for task in tasks if task.get("status") == "draft_ready" and key in " ".join((
                    str(task.get("fileName") or ""), str(task.get("className") or ""), _task_label(task),
                )).casefold()]
                if not matches:
                    raise ValueError("当前群没有匹配的待发布草稿；请先查询建流程记录并核对文件名或班级")
                if len(matches) != 1:
                    raise ValueError("匹配到多个待发布草稿，请把文件名和班级写得更具体")
                task_id = _task_id(matches[0])
            result = await instance.client.publish_group_draft(sender, task_id, adapter, group)
            yield event.plain_result(render_task(result))
            return
        if lookup:
            status_query = True
            query = (lookup[1] or "").strip()
            if query:
                try:
                    task_id = str(uuid.UUID(query))
                except ValueError:
                    task_id = None
            if task_id:
                result = await instance.client.group_draft_status(sender, task_id, adapter, group)
            else:
                response = await instance.client.group_draft_tasks(sender, adapter, group)
                tasks = response.get("tasks", []) if isinstance(response, dict) else []
                tasks = [task for task in tasks if isinstance(task, dict)] if isinstance(tasks, list) else []
                if query:
                    query_key = query.casefold()
                    tasks = [
                        task for task in tasks
                        if query_key in " ".join((
                            _task_label(task),
                            str(task.get("fileName") or ""),
                            format_time(task.get("createdAt")),
                        )).casefold()
                    ]
                if not tasks:
                    yield event.plain_result(
                        "当前群没有匹配的建流程记录，请换用文件名、班级名称或创建日期查询。"
                        if query else "当前群没有可查询的建流程记录。"
                    )
                    return
                if len(tasks) > 1:
                    summaries = tasks[:5]
                    lines = ["最近的建流程记录："]
                    for task in summaries:
                        state = TASK_STATUS_LABELS.get(str(task.get("status")), "状态待核对")
                        created_at = format_time(task.get("createdAt"))
                        lines.append(f"{_task_label(task)} · {state} · {created_at}")
                    lines.append("请补充文件名、班级或创建日期查询具体记录。")
                    yield event.plain_result("\n".join(lines))
                    return
                result = tasks[0]
            yield event.plain_result(render_task(result))
            return
        matches = list(CLASS.finditer(text))
        names = {match[1] for match in matches}
        if len(names) != 1:
            raise ValueError("请明确一个班级，例如：学生为24软件3班全体；本次尚未创建流程")
        class_name = names.pop()
        message_id = source_message_id(event)
        permission = await instance.client.check_group_draft(sender, adapter, group, class_name)
        if not isinstance(permission, dict) or permission.get("allowed") is not True:
            raise ValueError("群创建授权未核实，未读取文件或创建流程")

        # Prefer full bytes from the current message. They are available before
        # the receipt handler parses/caches attachment excerpts.
        files = await documents.current_original_files(event)
        if files:
            requested = {name.casefold() for name in requested_filenames(text)}
            if requested:
                available = {item["fileName"].casefold() for item in files}
                if not requested.issubset(available):
                    raise ValueError("当前消息附件与指定文件不一致，请核对完整文件名")
                files = [item for item in files if item["fileName"].casefold() in requested]
            elif len(files) > 1:
                raise ValueError("当前消息包含多份文件，请写明要使用的完整文件名")
        else:
            chat_id = group_mappings(instance.config).get(group)
            reader = getattr(instance, "group_file_reader", None)
            if chat_id is None or reader is None:
                raise ValueError("本群尚未配置文件读取，未创建流程，请管理员核对群映射和 CLI")
            # History lookups are fallback only when this message has no file.
            files = await asyncio.wait_for(reader.recent_files(chat_id, text), timeout=60)
        if len(files) != 1 or not files[0].get("data"):
            raise ValueError("创建流程需要唯一的一份原文件；请写明完整 DOCX/PDF 文件名后重新发起")
        file = files[0]
        yield event.plain_result(
            f"已读取「{display_text(file['fileName'], 160)}」，正在生成流程草稿，请稍候。"
        )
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
        if status_query:
            yield event.plain_result("建流程状态暂时无法查询：" + message[:350])
            return
        suffix = "\n稍后可在本群发送“查询建流程”查看进度。" if task_id else ""
        yield event.plain_result("流程创建未确认完成：" + message[:350] + suffix)
