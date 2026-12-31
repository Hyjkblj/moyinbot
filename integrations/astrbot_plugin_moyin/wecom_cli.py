"""Pinned official WeCom CLI transport; never falls back to a group webhook."""

from __future__ import annotations

import asyncio
import json
import os
import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .notification_errors import NotificationDeliveryError
from .wecom_pairing import WecomPairingStore


def require_notification_opt_in(preferences: list[dict[str, Any]], platform: str) -> None:
    """CLI delivery requires an explicit opt-in, including manual test sends."""
    rows = [row for row in preferences if row.get("channel") == platform]
    if len(rows) != 1 or rows[0].get("enabled") is not True or rows[0].get("optOutAt"):
        raise NotificationDeliveryError("学生未明确开启当前平台通知，已停止发送。")
    preference = rows[0]
    maximum = preference.get("maxPerDay")
    if type(maximum) is not int or maximum <= 0:
        raise NotificationDeliveryError("学生当前通知额度为零或无效，已停止发送。")
    try:
        local = datetime.now(UTC).astimezone(ZoneInfo(preference.get("timezone", "Asia/Shanghai")))
        start, end = preference.get("quietStart"), preference.get("quietEnd")
        if start is None and end is None:
            return
        if any(not isinstance(item, str) or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", item)
               for item in (start, end)):
            raise ValueError()
        current = local.strftime("%H:%M")
        if ((start <= current < end) if start < end else (current >= start or current < end)):
            raise NotificationDeliveryError("当前处于学生通知免打扰时段，已停止发送。")
    except (TypeError, ValueError, ZoneInfoNotFoundError):
        raise NotificationDeliveryError("学生通知时区或免打扰设置无效，已停止发送。") from None


@dataclass(frozen=True)
class WecomCliSettings:
    executable: str
    config_dir: str
    bot_id: str
    version: str = "1.3.4"
    timeout: float = 15
    min_interval: float = 3

    @classmethod
    def from_config(cls, config: Mapping[str, Any]) -> WecomCliSettings:
        result = cls(
            executable=str(config.get("wecom_cli_path", "")).strip(),
            config_dir=str(config.get("wecom_cli_config_dir", "")).strip(),
            bot_id=str(config.get("wecom_cli_bot_id", "")).strip(),
            version=str(config.get("wecom_cli_version", "1.3.4")).strip(),
            timeout=float(config.get("wecom_cli_timeout_seconds", 15)),
            min_interval=float(config.get("wecom_cli_min_interval_seconds", 3)),
        )
        if (
            not Path(result.executable).is_absolute()
            or not Path(result.config_dir).is_absolute()
            or not result.bot_id
            or not re.fullmatch(r"\d+\.\d+\.\d+", result.version)
            or not 1 <= result.timeout <= 20
            or not 1 <= result.min_interval <= 10
        ):
            raise ValueError("请配置 CLI 可执行文件/凭据目录的绝对路径、Bot ID、固定版本和有效超时/间隔。")
        return result


class WecomCliRunner:
    """Pinned, bounded CLI execution shared by readers and notification delivery."""

    def __init__(self, settings: WecomCliSettings):
        self.settings = settings

    async def _run(self, *args: str, json_output: bool = True, cwd: Path | None = None) -> Any:
        # Only file-backed credentials from the explicitly configured directory.
        # Inherited tokens/endpoints/logging must not change the Bot or leak payloads.
        env = {key: value for key, value in os.environ.items()
               if not key.startswith("WECOM_CLI_")}
        env["WECOM_CLI_CONFIG_DIR"] = self.settings.config_dir
        try:
            process = await asyncio.create_subprocess_exec(
                self.settings.executable, *args,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
                env=env,
                cwd=cwd,
                **({"creationflags": 0x08000000} if os.name == "nt" else {}),
            )
        except OSError:
            raise NotificationDeliveryError(
                "无法启动 wecom-cli，请检查二进制路径和执行权限。", retryable=False
            ) from None

        async def collect() -> bytes:
            chunks: list[bytes] = []
            size = 0
            while True:
                chunk = await process.stdout.read(65536)
                if not chunk:
                    break
                size += len(chunk)
                if size > 1_048_576:
                    try:
                        process.kill()
                    except ProcessLookupError:
                        pass
                    await process.wait()
                    raise NotificationDeliveryError("wecom-cli 输出超过限制，已停止本次调用。")
                chunks.append(chunk)
            await process.wait()
            return b"".join(chunks)

        try:
            raw = await asyncio.wait_for(collect(), self.settings.timeout)
        except BaseException:
            if process.returncode is None:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
            await process.wait()
            raise
        try:
            output = raw.decode("utf-8")
            data = json.loads(output) if json_output else output
        except (UnicodeError, ValueError):
            raise NotificationDeliveryError("wecom-cli 返回格式异常，请检查版本和授权。") from None
        if process.returncode != 0 or (
            isinstance(data, dict) and ("error" in data or data.get("errcode", 0) != 0)
        ):
            # Raw CLI errors can contain URLs, tokens, IDs and message bodies.
            # Keep only a bounded numeric code in the operator-facing error.
            error = data.get("error", {}) if isinstance(data, dict) else {}
            code = error.get("code") if isinstance(error, dict) else None
            if code is None and isinstance(data, dict):
                code = data.get("errcode")
            code = code if type(code) is int and 0 <= code <= 999999999 else None
            suffix = f"（错误码 {code}）" if code is not None else ""
            raise NotificationDeliveryError(
                "wecom-cli 调用失败，请检查授权、会话权限或接口限流" + suffix,
                retryable=process.returncode != 2 and code not in {10021, 893002, 893201, 893203},
            )
        return data

    async def _identity(self) -> None:
        version = await self._run("--version", json_output=False)
        if not re.match(r"^wecom-cli " + re.escape(self.settings.version) + r"(?:\s|$)", version):
            raise NotificationDeliveryError("wecom-cli 版本与固定版本不一致。", retryable=False)
        status = await self._run("auth", "show", json_output=False)
        ids = re.findall(r"^Bot ID:\s*(\S+)\s*$", status, re.MULTILINE)
        if "Status: authorized" not in status.splitlines() or ids != [self.settings.bot_id]:
            raise NotificationDeliveryError(
                "CLI 尚未授权到预期 Bot，请在独立凭据目录完成授权并核对 Bot ID。",
                retryable=False,
            )


class WecomCliSender(WecomCliRunner):
    """One serial sender per channel. CLI owns discovery and credential refresh."""

    def __init__(self, settings: WecomCliSettings, pairings: WecomPairingStore):
        super().__init__(settings)
        self.pairings = pairings
        self._lock = asyncio.Lock()
        self._next_send = 0.0

    async def preflight(self) -> None:
        """Fail startup before claiming Outbox events when credentials drift."""
        async with self._lock:
            await self._identity()
            await self._sessions()
            # Discovery also verifies that the send method exists. No message
            # is sent and no guessed HTTP path is used.
            await self._run("schema", "get", "message.aibot.send")

    async def _sessions(self) -> list[dict[str, str]]:
        result = await self._run("message", "aibot", "sessions", "list")
        if not isinstance(result, dict) or not isinstance(result.get("sessions"), list):
            raise NotificationDeliveryError("CLI 会话列表格式发生变化，已停止投递。", retryable=False)
        sessions = result["sessions"]
        if any(not isinstance(item, dict) or not isinstance(item.get("chat_id"), str)
               or not item["chat_id"] or item.get("chat_type") not in {"single", "group"}
               for item in sessions):
            raise NotificationDeliveryError("CLI 会话字段无效，已停止投递。", retryable=False)
        return sessions

    async def list_sessions(self) -> list[dict[str, str]]:
        async with self._lock:
            await self._identity()
            return await self._sessions()

    @staticmethod
    def _single(sessions: list[dict[str, str]], chat_id: str) -> str:
        matches = [item for item in sessions if item["chat_id"] == chat_id]
        if len(matches) != 1 or matches[0]["chat_type"] != "single":
            raise NotificationDeliveryError(
                "目标不在当前可发送的唯一单聊会话中，请学生先私聊机器人后重试。"
            )
        return matches[0]["chat_id"]

    async def send_to_chat(self, chat_id: str, text: str, *, validate: Callable[[], None] | None = None,
                           before_send: Callable[[], Awaitable[None]] | None = None) -> bool:
        if not text or len(text.encode("utf-8")) > 20480:
            raise NotificationDeliveryError("通知正文为空或超过 CLI Markdown 字节限制。", retryable=False)
        async with self._lock:
            loop = asyncio.get_running_loop()
            delay = self._next_send - loop.time()
            if delay > 0:
                await asyncio.sleep(delay)
            # No stale session list: revalidate after rate-limit waiting.
            await self._identity()
            current_chat_id = self._single(await self._sessions(), chat_id)
            if validate is not None:
                validate()
            if before_send is not None:
                await before_send()
                # Pairings may change while the server revalidates the lease.
                if validate is not None:
                    validate()
            try:
                result = await self._run(
                    "message", "aibot", "send", "--json",
                    json.dumps({"chat_id": current_chat_id, "msg_type": "markdown",
                                "markdown": {"content": text}}, ensure_ascii=False),
                )
                if not isinstance(result, dict):
                    raise NotificationDeliveryError("CLI 发送响应无效，投递结果未知。")
            finally:
                self._next_send = loop.time() + self.settings.min_interval
        return True

    async def send(self, user_id: str, text: str, *, account_id: str, binding_id: str = "", bound_at: str = "",
                   moyin_user_id: str = "", moyin_user_generation: str = "",
                   before_send: Callable[[], Awaitable[None]] | None = None) -> bool:
        try:
            def resolve() -> str:
                return self.pairings.resolve(user_id, account_id, binding_id=binding_id, bound_at=bound_at,
                                             moyin_user_id=moyin_user_id, moyin_user_generation=moyin_user_generation)

            chat_id = resolve()

            def validate() -> None:
                if resolve() != chat_id:
                    raise NotificationDeliveryError("通知收件人已变更，已停止发送。", retryable=False)

            # Bound by the Outbox's 120s lease, including rate waiting and all CLI calls.
            return await asyncio.wait_for(
                self.send_to_chat(chat_id, text, validate=validate, before_send=before_send), timeout=100
            )
        except asyncio.TimeoutError:
            raise NotificationDeliveryError(
                "CLI 投递超时，结果可能未知；由 Outbox 退避重试，请核对是否已收到。"
            ) from None

    async def start_pairing(self, chat_id: str, account_id: str, *, moyin_user_id: str = "",
                            moyin_user_generation: str = "") -> None:
        code = self.pairings.issue(chat_id, account_id, moyin_user_id=moyin_user_id,
                                   moyin_user_generation=moyin_user_generation)
        try:
            await self.send_to_chat(
                chat_id,
                "Moyin 主动通知配对（10 分钟内有效）：\n"
                "请先完成 Moyin 账号绑定，再在这个 Bot 私聊中发送：\n"
                f"/moyin notify {code}\n"
                "此码用于确认提醒收件人，请勿转发。若未申请，请忽略。",
            )
        except BaseException:
            self.pairings.cancel(code)
            raise
