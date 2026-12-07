"""Student-facing rendering and entity selection for the shared bot actions."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo


STATE_LABELS = {
    "not_started": "尚未开始", "in_progress": "进行中", "completed": "已完成",
    "approved": "已通过", "reviewing": "审核中", "rejected": "已退回",
    "available": "待完成", "draft": "草稿", "locked": "尚未开放",
    "scheduled": "尚未到开始时间", "expired": "已截止", "audit_error": "审核服务异常",
    "skipped": "已跳过",
}


def display_text(value: Any, limit: int = 300) -> str:
    """Render untrusted names as bounded plain text, never as instructions."""
    return " ".join(str(value or "").split())[:limit]


def display_flow_title(value: Any, limit: int = 300) -> str:
    """Hide the generated task suffix from group-flow titles in chat."""
    title = display_text(value, limit)
    return re.sub(r"(（[^（）]{1,128}）)-[a-f0-9]{8}$", r"\1", title, flags=re.I)


def display_state(value: Any) -> str:
    """Return a concise Chinese label for a known workflow state."""
    return STATE_LABELS.get(str(value), "状态待核对")


def format_time(value: Any) -> str:
    """Display server timestamps in the student's default China timezone."""
    if not value:
        return "未设置"
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            return "时间时区未提供，请在墨印网页核对"
        return parsed.astimezone(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d %H:%M（北京时间）")
    except (ValueError, TypeError):
        return "时间不可用，请在墨印网页核对"


def find_flow(items: list[dict[str, Any]], slots: dict[str, Any]) -> list[dict[str, Any]]:
    """Resolve only IDs supplied by a trusted candidate or server response."""
    flow_id = str(slots.get("flow_id") or "")
    if flow_id:
        return [item for item in items if str(item.get("flowId")) == flow_id]
    name = display_text(slots.get("object_text"), 160).casefold()
    if name in {"", "那个", "这个", "它", "我的作业", "我的流程", "作业", "流程"}:
        return items
    exact = [item for item in items if display_text(item.get("title")).casefold() == name]
    return exact or [item for item in items if name in display_text(item.get("title")).casefold()]


def render_work(items: list[dict[str, Any]], intent: str) -> str:
    """Use actual deadlines and approved-node counts without model inference."""
    if not items:
        return "当前没有可访问的已发布流程。"
    lines = []
    for index, item in enumerate(items, 1):
        title = display_flow_title(item.get("title") or "未命名流程")
        label = display_state(item.get("state"))
        lines.append(f"{index}. {title} · {label}")
        nodes = [node for node in item.get("nodes", []) if isinstance(node, dict)]
        if intent == "list_flows":
            continue
        if intent == "query_progress":
            lines.append(
                f"必需节点共 {item.get('requiredTotal', 0)} 个，已通过 {item.get('approvedCount', 0)} 个，"
                f"剩余 {item.get('remainingCount', 0)} 个尚未通过。"
            )
            for node in nodes:
                if node.get("state") in {"rejected", "audit_error"}:
                    reason = display_text(node.get("studentVisibleReviewReason"), 500)
                    if reason:
                        lines.append(f"{display_text(node.get('title'))}：{reason}")
        elif intent == "query_deadline":
            relevant = [node for node in nodes if node.get("state") not in {"approved", "skipped"}]
            if not relevant:
                lines.append("当前没有待完成节点。")
            for node in relevant[:12]:
                lines.append(f"{display_text(node.get('title'))}：{format_time(node.get('effectiveDeadline'))}")
        elif intent == "query_requirements":
            relevant = [node for node in nodes if node.get("state") not in {"approved", "skipped"}]
            for node in relevant[:12]:
                state = STATE_LABELS.get(str(node.get("state")), "待核对")
                lines.append(f"{display_text(node.get('title'))} · {state}")
            lines.append("具体缺失材料尚无可靠明细，请在墨印网页查看各节点要求。")
    return "\n".join(lines)
