#!/usr/bin/env python3
"""Operator tool for pairing and testing WeCom CLI one-to-one recipients.

This tool only talks to the pinned local ``wecom-cli`` binary and the shared
pairing SQLite database. It never uses the fixed group Webhook URL. Run it
inside the AstrBot container with the optional Compose mounts, so the operator
and plugin use the same credentials, decryption environment and database.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import unicodedata
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from integrations.astrbot_plugin_moyin.client import MoyinApiError, MoyinClient
from integrations.astrbot_plugin_moyin.notification_errors import (
    NotificationDeliveryError,
)
from integrations.astrbot_plugin_moyin.wecom_cli import WecomCliSender, WecomCliSettings
from integrations.astrbot_plugin_moyin.wecom_pairing import WecomPairingStore

DEFAULT_CONFIG = (
    Path("/AstrBot/data/config/astrbot_plugin_moyin_config.json")
    if Path("/AstrBot/data/config").is_dir()
    else ROOT / "deploy" / "astrbot-data" / "config" / "astrbot_plugin_moyin_config.json"
)


def load_config(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text("utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise SystemExit(f"无法读取插件配置：{path}（{exc}）") from None
    if not isinstance(data, dict):
        raise SystemExit("插件配置必须是 JSON 对象")
    if data.get("platform") != "wecom_ai_bot":
        raise SystemExit("插件 platform 必须为 wecom_ai_bot")
    if not data.get("channel_id") or not data.get("adapter_id"):
        raise SystemExit("插件必须先配置 channel_id 和 adapter_id")
    return data


def build_sender(config: dict[str, Any], config_path: Path) -> WecomCliSender:
    if config.get("notification_transport") != "wecom_cli":
        raise SystemExit("插件 notification_transport 必须为 wecom_cli")
    settings = WecomCliSettings.from_config(config)
    pairing_value = str(config.get("wecom_cli_pairing_db", "")).strip()
    if pairing_value:
        pairing_path = Path(pairing_value)
        if not pairing_path.is_absolute():
            raise SystemExit("wecom_cli_pairing_db 必须是绝对路径")
    else:
        # This mirrors the plugin's data-dir fallback when the tool is run in
        # the same filesystem namespace. For container deployments, set an
        # explicit shared path in the config instead.
        pairing_path = config_path.parent.parent / "plugin_data" / "astrbot_plugin_moyin" / "wecom_pairings.db"
    pairings = WecomPairingStore(
        pairing_path,
        channel_id=str(config["channel_id"]),
        adapter_id=str(config["adapter_id"]),
        bot_id=settings.bot_id,
    )
    return WecomCliSender(settings, pairings)


def build_moyin_client(config: dict[str, Any]) -> MoyinClient:
    try:
        return MoyinClient(config)
    except (TypeError, ValueError) as exc:
        raise SystemExit(f"无法读取 Moyin 学生信息：{exc}") from None


def normalize_display_name(value: object) -> str:
    """Normalize names conservatively for candidate matching only."""
    text = unicodedata.normalize("NFKC", str(value or ""))
    return " ".join(text.replace("\u3000", " ").split()).casefold()


def matching_single_sessions(
    sessions: list[dict[str, str]], student_name: str
) -> list[dict[str, str]]:
    expected = normalize_display_name(student_name)
    if not expected:
        return []
    return [
        item
        for item in sessions
        if item.get("chat_type") == "single"
        and normalize_display_name(item.get("chat_name", "")) == expected
    ]


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description="配对企业微信智能机器人主动通知单聊")
    result.add_argument("--config", type=Path, default=DEFAULT_CONFIG,
                        help=f"AstrBot Moyin 配置 JSON（默认 {DEFAULT_CONFIG}）")
    sub = result.add_subparsers(dest="command", required=True)
    sub.add_parser("preflight", help="检查版本、授权、会话和发送 schema，不发消息")
    sub.add_parser("sessions", help="列出当前 CLI 可见的会话，不发消息")

    pair = sub.add_parser("pair", help="向指定当前单聊发送一次性配对码")
    pair.add_argument("--account-id", required=True, help="Moyin student_accounts.id")
    pair.add_argument("--chat-id", help="当前 sessions list 中的单聊 chat_id")
    pair.add_argument(
        "--allow-name-mismatch",
        action="store_true",
        help="允许姓名未匹配时继续；仍需 --yes 或交互确认",
    )
    pair.add_argument(
        "--yes", action="store_true", help="确认向选定的单聊发送配对消息"
    )

    revoke = sub.add_parser("revoke", help="撤销本地通知配对，不发消息")
    group = revoke.add_mutually_exclusive_group(required=True)
    group.add_argument("--user-id", help="Moyin 后端绑定的企业微信 from.userid")
    group.add_argument("--chat-id", help="CLI chat_id")

    test = sub.add_parser("test", help="向已经配对的学生发送一次测试消息")
    test.add_argument("--user-id", required=True, help="Moyin 后端绑定的企业微信 from.userid")
    test.add_argument("--account-id", required=True, help="Moyin student_accounts.id")
    test.add_argument("--text", default="Moyin 企业微信主动通知测试成功。",
                      help="测试正文")
    test.add_argument("--yes", action="store_true", help="确认发送测试消息")
    return result


def print_sessions(sessions: list[dict[str, str]]) -> None:
    singles = [item for item in sessions if item["chat_type"] == "single"]
    if not singles:
        print("当前没有可发送的单聊。请让学生先私聊机器人，再重新执行 sessions。")
        return
    print("当前可发送单聊（序号只对本次列表有效）：")
    for index, item in enumerate(singles, 1):
        print(f"{index}. {item.get('chat_name', '未命名')}  最近消息={item.get('last_msg_time', '未知')}")
    groups = len(sessions) - len(singles)
    if groups:
        print(f"已隐藏群聊 {groups} 个；群聊不能用于学生主动通知。")


def print_student_match(
    student: dict[str, Any], session: dict[str, str], *, matched: bool
) -> None:
    student_name = str(student.get("name") or "未命名")
    chat_name = str(session.get("chat_name") or "未命名")
    print(f"Moyin 学生：{student.get('studentNo', '未知')} / {student_name}")
    print(f"企业微信单聊：{chat_name}")
    if matched:
        print("姓名校对：唯一精确匹配")
    else:
        print("姓名校对：未匹配，请管理员确认这确实是目标学生")


async def select_pair_session(
    *,
    sender: WecomCliSender,
    student: dict[str, Any],
    chat_id: str | None,
    allow_name_mismatch: bool,
    confirmed: bool,
) -> str | None:
    """Select a single chat while retaining an explicit administrator check."""
    sessions = await sender.list_sessions()
    singles = [item for item in sessions if item["chat_type"] == "single"]
    if not singles:
        print_sessions(sessions)
        return None

    if chat_id:
        selected = next((item for item in singles if item["chat_id"] == chat_id), None)
        if selected is None:
            sender._single(sessions, chat_id)
            return None
        matched = bool(matching_single_sessions([selected], str(student.get("name", ""))))
        print_student_match(student, selected, matched=matched)
        if not matched and not allow_name_mismatch:
            raise SystemExit(
                "姓名未匹配；如确认是昵称或备注，请追加 --allow-name-mismatch。"
            )
        if confirmed:
            return selected["chat_id"]
        if not sys.stdin.isatty():
            raise SystemExit("配对会向真实企业微信单聊发消息；确认后追加 --yes")
        if input("确认向此单聊发送配对消息？输入 yes：").strip() != "yes":
            raise SystemExit("已取消，未发送消息")
        return selected["chat_id"]

    matches = matching_single_sessions(singles, str(student.get("name", "")))
    if len(matches) == 1:
        selected = matches[0]
        print_student_match(student, selected, matched=True)
        if confirmed:
            return selected["chat_id"]
        if not sys.stdin.isatty():
            raise SystemExit("姓名匹配到唯一单聊；确认后追加 --yes")
        if input("确认向此单聊发送配对消息？输入 yes：").strip() != "yes":
            raise SystemExit("已取消，未发送消息")
        return selected["chat_id"]

    if len(matches) > 1:
        print("姓名匹配到多个企业微信单聊，不能自动选择。")
    else:
        print("没有找到姓名完全匹配的企业微信单聊，请管理员手动选择。")
    print_sessions(sessions)
    if confirmed or not sys.stdin.isatty():
        raise SystemExit(
            "存在多个或没有姓名匹配候选；请使用交互终端选择，或显式提供 --chat-id。"
        )
    try:
        index = int(input("选择上面本次列表的单聊序号："))
    except (ValueError, EOFError):
        raise SystemExit("无效选择，未发送消息") from None
    if not 1 <= index <= len(singles):
        raise SystemExit("序号超出本次单聊列表，未发送消息")
    selected = singles[index - 1]
    print_student_match(
        student,
        selected,
        matched=bool(matching_single_sessions([selected], str(student.get("name", "")))),
    )
    if input("确认向此单聊发送配对消息？输入 yes：").strip() != "yes":
        raise SystemExit("已取消，未发送消息")
    return selected["chat_id"]


async def run(args: argparse.Namespace) -> None:
    config = load_config(args.config)
    sender = build_sender(config, args.config)
    if args.command == "preflight":
        await sender.preflight()
        print("PREFLIGHT_OK：版本、Bot 授权、会话和发送 schema 均通过，未发送消息。")
        return
    if args.command == "sessions":
        print_sessions(await sender.list_sessions())
        return
    if args.command == "revoke":
        if args.user_id:
            sender.pairings.revoke(args.user_id)
        else:
            sender.pairings.revoke_chat(args.chat_id)
        print("REVOKED：已撤销本地通知配对。")
        return
    if args.command == "pair":
        moyin = build_moyin_client(config)
        try:
            try:
                student = await moyin.operator_student(args.account_id)
            except MoyinApiError as exc:
                raise SystemExit(f"无法读取 Moyin 学生信息：{exc}") from None
        finally:
            await moyin.close()
        chat_id = await select_pair_session(
            sender=sender,
            student=student,
            chat_id=args.chat_id,
            allow_name_mismatch=args.allow_name_mismatch,
            confirmed=args.yes,
        )
        if chat_id is None:
            return
        await sender.start_pairing(chat_id, args.account_id)
        print("PAIRING_SENT：配对消息已发送。学生完成 Moyin 绑定后，请在同一私聊发送 /moyin notify <配对码>。")
        return
    if args.command == "test":
        if not args.yes:
            raise SystemExit("测试会向真实企业微信单聊发消息；确认后追加 --yes")
        await sender.send(args.user_id, args.text, account_id=args.account_id)
        print("TEST_SENT：测试消息已发送。")


def main() -> int:
    try:
        asyncio.run(run(parser().parse_args()))
    except (NotificationDeliveryError, ValueError) as exc:
        print(f"操作失败：{exc}", file=sys.stderr)
        return 2
    except (TimeoutError, OSError):
        print("操作失败：CLI 调用超时或本地文件不可用，请核对权限和网络后重试。", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
