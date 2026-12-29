#!/usr/bin/env python3
"""Operator tool for pairing and testing WeCom CLI one-to-one recipients.

Run on the AstrBot host with the same config, credentials and pairing store.
Direct pairing authenticates an existing Moyin super administrator; the old
``pair`` command still sends a student challenge. No group Webhook is used.
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import ipaddress
import json
import os
import sys
import unicodedata
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from integrations.astrbot_plugin_moyin.client import MoyinApiError, MoyinClient, SenderContext
from integrations.astrbot_plugin_moyin.notification_errors import (
    NotificationDeliveryError,
)
from integrations.astrbot_plugin_moyin.wecom_cli import WecomCliSender, WecomCliSettings, require_notification_opt_in
from integrations.astrbot_plugin_moyin.wecom_pairing import WecomPairingStore

DEFAULT_CONFIG = (
    Path("/AstrBot/data/config/astrbot_plugin_moyin_config.json")
    if Path("/AstrBot/data/config").is_dir()
    else ROOT / "astrbot" / "data" / "config" / "astrbot_plugin_moyin_config.json"
    if (ROOT / "astrbot" / "data" / "config").is_dir()
    else ROOT / "deploy" / "astrbot-data" / "config" / "astrbot_plugin_moyin_config.json"
)


class TeacherSession:
    """Short-lived, in-memory reuse of the existing teacher login session."""

    def __init__(self, base_url: str):
        url = httpx.URL(base_url)
        try:
            loopback = ipaddress.ip_address(url.host).is_loopback
        except ValueError:
            loopback = False
        if (url.scheme not in {"http", "https"} or not url.host or url.username or url.password
                or url.query or url.fragment or url.path not in {"", "/"}
                or (url.scheme == "http" and not loopback)):
            raise ValueError("教师登录仅允许可信 HTTPS 或服务器本机 IP loopback 地址。")
        self.loopback_http = url.scheme == "http" and loopback
        self.client = httpx.AsyncClient(base_url=base_url, timeout=15, follow_redirects=False, trust_env=False)
        self.identity: dict[str, Any] = {}

    async def request(self, method: str, path: str, **kwargs):
        # Secure production cookies may not be automatically returned over
        # HTTP. Explicit forwarding is restricted to this fixed IP loopback.
        token = self.client.cookies.get("teacher_session") if self.loopback_http else None
        headers = {"Cookie": "teacher_session=" + token} if token else {}
        try:
            response = await self.client.request(method, path, headers=headers, **kwargs)
        except httpx.HTTPError:
            raise ValueError("墨印教师接口连接失败，请检查配置的可信入口。") from None
        if response.status_code not in {200, 204}:
            messages = {401: "教师登录已失效或凭据不正确。", 403: "仅已改初始密码的有效超级管理员可以办理。",
                        404: "学生不存在或已停用。", 409: "当前学生无唯一有效绑定，请先核对账号绑定。"}
            raise ValueError(messages.get(response.status_code, "教师接口请求失败，未继续操作。"))
        if response.status_code == 204:
            return None
        try:
            payload = response.json()
        except ValueError:
            raise ValueError("教师接口返回格式无效。") from None
        if not isinstance(payload, dict):
            raise ValueError("教师接口返回格式无效。")
        return payload

    async def login(self):
        if not sys.stdin.isatty():
            raise ValueError("教师操作需要交互终端，密码不允许放入命令参数。")
        name = input("教师姓名：").strip()
        employee = input("教师工号：").strip()
        password = getpass.getpass("教师密码（不显示）：")
        try:
            await self.request("POST", "/api/auth/teacher/login", json={"name": name, "employeeNo": employee, "password": password})
        finally:
            password = ""
        await self.check()

    async def check(self):
        identity = await self.request("GET", "/api/auth/teacher/me")
        if identity.get("role") != "super_admin" or identity.get("mustChangePassword") is not False:
            raise ValueError("仅已改初始密码的有效超级管理员可以办理。")
        if not identity.get("id") or not identity.get("employeeNo"):
            raise ValueError("教师身份缺少有效标识。")
        self.identity = identity
        return identity

    async def binding(self, account_id: str, channel_id: str):
        payload = await self.request("GET", f"/api/bot/operator/students/{int(account_id)}/binding",
                                     params={"channel_id": channel_id})
        if (str(payload.get("accountId")) != str(account_id) or payload.get("platform") != "wecom_ai_bot"
                or payload.get("channelId") != channel_id
                or any(not isinstance(payload.get(key), str) or not payload[key] for key in ("userId", "bindingId", "boundAt"))):
            raise ValueError("学生绑定返回格式或范围不符，已停止操作。")
        return payload

    async def close(self):
        try:
            if self.client.cookies:
                await self.request("POST", "/api/auth/teacher/logout")
        except (ValueError, httpx.HTTPError):
            print("教师会话退出请求未确认；本机凭据已清除，操作结果请以上方输出为准。", file=sys.stderr)
        finally:
            self.client.cookies.clear()
            await self.client.aclose()


def log_operation(sender: WecomCliSender, teacher: TeacherSession, action: str, account_id: str, **details):
    path = sender.pairings.path.with_suffix(".operations.jsonl")
    record = {"at": datetime.now(UTC).isoformat(), "action": action, "accountId": account_id,
              "actor": f"teacher:{teacher.identity['id']}:{teacher.identity['employeeNo']}", **details}
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0), 0o600)
        with os.fdopen(descriptor, "a", encoding="utf-8") as stream:
            if hasattr(os, "fchmod"):
                os.fchmod(stream.fileno(), 0o600)
            stream.write(json.dumps(record, ensure_ascii=False) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
    except OSError:
        print("运维日志落盘未确认；这不会回滚已完成操作，请用 status 核对映射。", file=sys.stderr)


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

    direct = sub.add_parser("pair-direct", help="超级管理员确认精确单聊，直接保存映射，不发送消息")
    direct.add_argument("--account-id", required=True, help="Moyin student_accounts.id")
    status = sub.add_parser("status", help="超级管理员查看学生通知映射状态，不发送消息")
    status.add_argument("--account-id", required=True, help="Moyin student_accounts.id")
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
    test.add_argument("--yes", action="store_true", help="确认发送测试消息")
    return result


def require_worker_stopped(config: dict[str, Any]):
    if config.get("notification_worker_enabled", False):
        raise ValueError("请先关闭通知 Worker 并重载插件，再执行配对、撤销或测试。")


def same_binding(left, right):
    return all(left.get(key) == right.get(key) for key in
               ("accountId", "userId", "platform", "channelId", "bindingId", "boundAt"))


async def teacher_operation(args, config, sender):
    teacher = TeacherSession(str(config.get("moyin_base_url", "")))
    try:
        await teacher.login()
        if args.command == "revoke":
            await teacher.check()
            previous = sender.pairings.lookup(user_id=args.user_id) if args.user_id else sender.pairings.lookup(chat_id=args.chat_id)
            if args.user_id and previous is None:
                raise ValueError("此用户没有已保存映射；尚未消费的挑战码请按 --chat-id 撤销。")
            if previous:
                print(f"准备撤销学生内部账号 {previous['account_id']} 的通知映射。")
            if input("确认撤销通知映射？输入 yes：").strip() != "yes":
                print("已取消。")
                return
            await teacher.check()
            if args.user_id:
                sender.pairings.revoke(args.user_id)
            else:
                sender.pairings.revoke_chat(args.chat_id)
            log_operation(sender, teacher, "revoke", previous["account_id"] if previous else "", result="revoked")
            print("REVOKED：已撤销本地通知配对并清理关联挑战码。")
            return
        account_id = str(int(args.account_id))
        binding = await teacher.binding(account_id, str(config["channel_id"]))
        previous = sender.pairings.snapshot(account_id)
        if args.command == "status":
            matched = previous and all(previous.get(key) == binding[source] for key, source in
                                      (("user_id", "userId"), ("binding_id", "bindingId"), ("bound_at", "boundAt")))
            print(f"学生：{binding['studentNo']} / {binding['name']}")
            print("通知映射：" + ("当前绑定快照有效" if matched else "未配对或待重新确认"))
            print("实际送达：本次未测试；订阅与 Worker 状态需分别核对。")
            return
        if args.command == "test":
            if binding["userId"] != args.user_id:
                raise ValueError("测试 user-id 与该学生当前绑定不一致。")
            moyin = build_moyin_client(config)
            try:
                context = SenderContext(binding["userId"], config["channel_id"])
                current = await moyin.me(context)
                if (not isinstance(current, dict) or current.get("role") != "student"
                        or str(current.get("accountId")) != account_id
                        or current.get("bindingId") != binding["bindingId"] or current.get("boundAt") != binding["boundAt"]):
                    raise ValueError("学生绑定已变化，未发送测试消息。")
                require_notification_opt_in(await moyin.notification_preferences(context), "wecom_ai_bot")
                await sender.send(binding["userId"], "墨印企业微信主动通知测试。", account_id=account_id,
                                  binding_id=binding["bindingId"], bound_at=binding["boundAt"])
            finally:
                await moyin.close()
            log_operation(sender, teacher, "test", account_id, result="accepted")
            print("TEST_SENT：固定测试消息已提交；不改变业务 Outbox 状态。")
            return
        sessions = await sender.list_sessions()
        print(f"墨印学生：{binding['studentNo']} / {binding['name']}")
        print_sessions(sessions)
        singles = [item for item in sessions if item["chat_type"] == "single"]
        if not singles:
            return
        try:
            index = int(input("选择本次精确单聊序号："))
        except ValueError:
            raise ValueError("无效单聊序号。") from None
        if not 1 <= index <= len(singles):
            raise ValueError("序号超出本次列表。")
        chat = singles[index - 1]
        print(f"目标：{chat.get('chat_name', '未命名')} / chat_id={chat['chat_id']}")
        print("昵称一致不能证明身份；必须已独立核实此精确 chat_id 对应本人。无法核实请取消并使用原 pair 挑战码。")
        evidence = input("填写独立核验依据（无法核实请留空；勿填密码或聊天原文）：").strip()
        if len(evidence) < 8 or len(evidence) > 500:
            raise ValueError("缺少足够的精确会话核验依据，未保存映射。")
        if input("确认已核实精确单聊、只保存映射且不发送消息？输入 yes：").strip() != "yes":
            print("已取消，未保存映射。")
            return
        sender._single(await sender.list_sessions(), chat["chat_id"])
        await teacher.check()
        current = await teacher.binding(account_id, str(config["channel_id"]))
        if not same_binding(binding, current):
            raise ValueError("学生绑定在确认期间已变化，请重新核对。")
        sender.pairings.confirm(binding["userId"], account_id, chat["chat_id"],
                                binding_id=binding["bindingId"], bound_at=binding["boundAt"],
                                confirmed_by=f"teacher:{teacher.identity['id']}:{teacher.identity['employeeNo']}", expected=previous,
                                moyin_user_id=str(binding.get("moyinUserId") or ""),
                                moyin_user_generation=str(binding.get("moyinUserGeneration") or ""))
        log_operation(sender, teacher, "pair-direct", account_id, verification="teacher_attested", evidence=evidence, result="confirmed")
        print("PAIRING_CONFIRMED：映射已保存；订阅未修改，MESSAGES_SENT=0。学生无需发送 /moyin notify。")
    except Exception as exc:
        if teacher.identity:
            log_operation(sender, teacher, args.command, str(getattr(args, "account_id", "")), result="failed", reason=type(exc).__name__)
        raise
    finally:
        await teacher.close()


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
    if args.command in {"pair-direct", "pair", "revoke", "test"}:
        require_worker_stopped(config)
    if args.command == "test" and not args.yes:
        raise SystemExit("测试会向真实单聊发送固定消息；确认后追加 --yes")
    sender = build_sender(config, args.config)
    if args.command in {"pair-direct", "status", "revoke", "test"}:
        await teacher_operation(args, config, sender)
        return
    if args.command == "preflight":
        await sender.preflight()
        print("PREFLIGHT_OK：版本、Bot 授权、会话和发送 schema 均通过，未发送消息。")
        return
    if args.command == "sessions":
        print_sessions(await sender.list_sessions())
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


def main() -> int:
    try:
        asyncio.run(run(parser().parse_args()))
    except (NotificationDeliveryError, MoyinApiError, ValueError) as exc:
        print(f"操作失败：{exc}", file=sys.stderr)
        return 2
    except (TimeoutError, OSError):
        print("操作失败：CLI 调用超时或本地文件不可用，请核对权限和网络后重试。", file=sys.stderr)
        return 2
    except (EOFError, KeyboardInterrupt):
        print("已取消。", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
