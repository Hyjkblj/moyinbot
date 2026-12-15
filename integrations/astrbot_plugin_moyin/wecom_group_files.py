"""Read recent files from one explicitly mapped CLI group, without sending messages."""

from __future__ import annotations

import asyncio
import json
import re
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from .notification_errors import NotificationDeliveryError
from .wecom_cli import WecomCliRunner, WecomCliSettings

MAX_BYTES = 50 * 1024 * 1024
SUPPORTED_GROUP_EXTENSIONS = frozenset({".docx", ".pdf", ".xlsx", ".xls"})
SUPPORTED_GROUP_FORMATS_TEXT = "DOCX、PDF 或 Excel（XLSX/XLS）"
SUPPORTED_GROUP_SUFFIX_PATTERN = "(?:" + "|".join(
    re.escape(suffix[1:])
    for suffix in sorted(SUPPORTED_GROUP_EXTENSIONS, key=len, reverse=True)
) + ")"


def requested_filenames(question: str) -> set[str]:
    """Require full filename tokens; a missing-prefixed name cannot match a suffix."""
    quoted = re.findall(
        rf'["“「《]([^"”」》\n]+\.' rf'{SUPPORTED_GROUP_SUFFIX_PATTERN})["”」》]',
        question,
        re.IGNORECASE,
    )
    remainder = re.sub(r'["“「《][^"”」》\n]+["”」》]', ' ', question)
    tokens = re.findall(
        rf'[^\s，。！？、；：()（）「」“”"\'《》/\\<>:=]+\.'
        rf'{SUPPORTED_GROUP_SUFFIX_PATTERN}'
        rf'(?=$|[\s，。！？、；：()（）「」“”"\'《》])',
        remainder,
        re.IGNORECASE,
    )
    return {name.casefold() for name in (*quoted, *tokens)}


def group_mappings(config: Any) -> dict[str, str]:
    """Parse operator-owned mappings; both sides must uniquely identify a group."""
    values = config.get("group_document_cli_groups", [])
    if not isinstance(values, list) or len(values) > 8:
        raise ValueError("群文件 CLI 映射必须为最多 8 项的列表")
    result: dict[str, str] = {}
    for value in values:
        if not isinstance(value, str) or "=" not in value:
            raise ValueError("群文件 CLI 映射格式应为 AstrBot群ID=CLI群ID")
        source, target = value.split("=", 1)
        if any(not part or len(part) > 256 or any(c.isspace() or ord(c) < 32 for c in part)
               for part in (source, target)):
            raise ValueError("群文件 CLI 映射包含无效标识")
        if source in result or target in result.values():
            raise ValueError("群文件 CLI 映射必须一一对应，不可重复")
        result[source] = target
    return result


class WecomGroupFileReader(WecomCliRunner):
    """CLI history IDs remain opaque; never use global search to infer a group."""

    def __init__(self, settings: WecomCliSettings, directory: Path):
        super().__init__(settings)
        self.directory = directory
        self.lock = asyncio.Lock()

    async def recent_files(self, chat_id: str, question: str,
                           known: dict[str, int] | None = None) -> list[dict[str, Any]]:
        """Download at most three recent documents to a fresh private directory."""
        async with self.lock:
            if self.directory.is_symlink():
                raise ValueError("群文件暂存目录无效")
            self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(prefix="pull-", dir=self.directory) as temporary:
                work = Path(temporary).resolve()
                try:
                    await self._identity()
                    return await self._read(chat_id, question, work, known or {})
                except (NotificationDeliveryError, TimeoutError):
                    raise ValueError("群文件查询或下载失败，请管理员检查 CLI 授权、版本和群权限") from None

    async def _read(self, chat_id: str, question: str, work: Path,
                    known: dict[str, int]) -> list[dict[str, Any]]:
        end = datetime.now(ZoneInfo("Asia/Shanghai")).replace(microsecond=0)
        begin = end - timedelta(minutes=15)
        payload = {"chat_id": chat_id, "begin_time": begin.strftime("%Y-%m-%d %H:%M:%S"),
                   "end_time": end.strftime("%Y-%m-%d %H:%M:%S")}
        rows, cursors = [], set()
        for _ in range(2):
            page = await self._run("chat", "messages", "list", "--json",
                                   json.dumps(payload), cwd=work)
            if not isinstance(page, dict) or not isinstance(page.get("messages"), list):
                raise ValueError("群消息查询返回格式异常")
            rows.extend(page["messages"])
            if len(rows) > 200:
                raise ValueError("最近群消息过多，请稍后重试或重新发送目标文件")
            if page.get("has_more") is False:
                break
            cursor = page.get("next_cursor")
            if not isinstance(cursor, str) or not cursor or cursor in cursors or len(cursor) > 256:
                raise ValueError("群消息分页不完整，尚未读取文件")
            cursors.add(cursor)
            payload["cursor"] = cursor
        else:
            raise ValueError("最近群消息超过查询范围，请稍后重试或重新发送目标文件")

        candidates = {}
        for row in rows:
            if not isinstance(row, dict):
                raise ValueError("群消息条目格式异常")
            if row.get("msg_type") != "file":
                continue
            file = row.get("file")
            if not isinstance(file, dict):
                raise ValueError("群附件条目格式异常")
            name, media = file.get("file_name"), file.get("media_id")
            if not isinstance(name, str) or not name or len(name) > 255:
                continue
            if (Path(name.replace("\\", "/")).name != name
                    or any(ord(c) < 32 for c in name)):
                raise ValueError("群附件文件名无效")
            if Path(name).suffix.lower() not in SUPPORTED_GROUP_EXTENSIONS:
                continue
            if not isinstance(media, str) or not 1 <= len(media) <= 256:
                raise ValueError("群附件缺少有效下载标识")
            try:
                sent = datetime.strptime(row["send_time"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=end.tzinfo)
            except (KeyError, TypeError, ValueError):
                raise ValueError("群附件时间无效") from None
            if begin <= sent <= end:
                if media in candidates and candidates[media]["name"] != name:
                    raise ValueError("群附件标识冲突")
                candidates[media] = {"name": name, "media": media, "sent": sent}
        versions = {}
        for item in sorted(candidates.values(), key=lambda item: item["sent"]):
            previous = versions.get(item["name"])
            if previous and previous["sent"] == item["sent"] and previous["media"] != item["media"]:
                raise ValueError("同一时刻存在多份同名附件，请重新发送目标文件")
            versions[item["name"]] = item
        files = list(versions.values())
        # An explicit filename narrows the selection, rather than silently
        # answering from another cached document when the named one is absent.
        requested = requested_filenames(question)
        if requested:
            if not requested.issubset({item["name"].casefold() for item in files}):
                raise ValueError("最近 15 分钟未找到全部指定文件，请核对完整文件名并用空格或引号分隔")
            files = [item for item in files if item["name"].casefold() in requested]
        elif any(
            suffix in question.casefold() for suffix in SUPPORTED_GROUP_EXTENSIONS
        ):
            raise ValueError("最近 15 分钟未找到指定文件，请核对文件名或重新发送")
        if len(files) > 3:
            raise ValueError("最近文档超过 3 份，请在问题中写明完整文件名")
        downloaded, total = [], 0
        for file in files:
            if file["media"] in known:
                total += known[file["media"]]
                if total > MAX_BYTES:
                    raise ValueError("附件总大小超过 50 MB，请写明目标文件名")
                downloaded.append({"fileName": file["name"], "mediaId": file["media"], "data": None})
                continue
            result = await self._run("message", "files", "get", "--json",
                                     json.dumps({"media_id": file["media"]}),
                                     "--output-dir", str(work), cwd=work)
            if not isinstance(result, dict):
                raise ValueError("附件下载响应格式异常")
            item = result.get("media_item", {})
            if not isinstance(item, dict):
                raise ValueError("附件下载响应格式异常")
            if item.get("media_id", file["media"]) != file["media"]:
                raise ValueError("附件下载标识不一致")
            if item.get("media_type", "file") != "file":
                raise ValueError("下载结果不是文件附件")
            saved = item.get("file_path") or result.get("file_path")
            if not isinstance(saved, str) or not saved:
                raise ValueError("附件下载未返回本地文件")
            supplied = Path(saved)
            if not supplied.is_absolute():
                supplied = work / supplied
            path = supplied.resolve(strict=True)
            if supplied.is_symlink() or path.parent != work or not path.is_file():
                raise ValueError("附件下载路径无效")
            if not 0 < path.stat().st_size <= MAX_BYTES - total:
                raise ValueError("附件为空或总大小超过 50 MB")
            data = await asyncio.to_thread(self._read_bounded, path, MAX_BYTES - total)
            total += len(data)
            if not data or total > MAX_BYTES:
                raise ValueError("附件为空或总大小超过 50 MB")
            downloaded.append({"fileName": file["name"], "mediaId": file["media"], "data": data})
            path.unlink()
        return downloaded

    @staticmethod
    def _read_bounded(path: Path, maximum: int) -> bytes:
        with path.open("rb") as stream:
            return stream.read(maximum + 1)
