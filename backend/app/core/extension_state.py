"""Single-writer JSON persistence for extensions; SQLite keeps upstream tables.

All clients use authenticated, local IPC. Domain commands execute in the owner
process and share one copy-on-write transaction. Only a synced JSONL record can
make changes visible. Never import this module to create persistent SQL tables.
"""
from __future__ import annotations

import contextvars
import bisect
import copy
import functools
import hashlib
import hmac
import heapq
import importlib
import json
import logging
import os
from pathlib import Path
import re
import secrets
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
from datetime import UTC, datetime, timedelta
from multiprocessing import AuthenticationError
from multiprocessing.connection import Client, Listener
from typing import Any

MAX_BYTES = 64 * 1024 * 1024
MODULES = frozenset({
    "app.repositories.users",
    "app.repositories.organizations",
    "app.repositories.unified_memory_owner",
    "app.core.extension_state", "app.core.extension_migration",
    "app.services.bot_integration", "app.services.bot_class_codes",
    "app.repositories.bot_outbox", "app.repositories.student_companion",
    "app.repositories.student_reflection", "app.repositories.cognitive_sequence",
    "app.repositories.sequence_sources",
    "app.repositories.memory_flow_sessions",
    "app.repositories.memory_agent_jobs",
    "app.repositories.memory_document_sources",
    "app.repositories.memory_agent_fill",
    "app.repositories.student_chat_memory",
    "app.repositories.stubuddy",
    "app.repositories.memory_consistency",
    "app.repositories.memory_variable_projection",
    "app.repositories.memory_consistency_progress",
    "app.repositories.memory_consistency_confirmations",
    "app.repositories.memory_candidate_supports",
    "app.repositories.memory_lifecycle",
    "app.repositories.memory_history_backfill",
    "app.repositories.memory_graph_projection",
    "app.repositories.memory_graph_migration",
    "app.services.memory_agent_gateway",
    "app.repositories.student_assessment",
    "app.repositories.student_insight_timeline",
    "app.repositories.group_flow_tasks",
    "app.repositories.content_template_jobs",
    "app.repositories.excel_memory_jobs",
    "app.repositories.personal_filling",
})
_active: contextvars.ContextVar[Any] = contextvars.ContextVar("json_transaction", default=None)
_start_lock = threading.Lock()
logger = logging.getLogger(__name__)


class StateUnavailable(RuntimeError):
    pass


class StateConflict(ValueError):
    pass


def _encode(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def state_root() -> Path:
    from app.core.config import settings
    return Path(settings.database_path).resolve().parent / "extensions-json"


def _sync_directory(path: Path) -> None:
    if os.name != "nt":
        fd = os.open(path, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _atomic_file(path: Path, value: Any) -> None:
    temp = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    with temp.open("xb") as stream:
        stream.write(_encode(value))
        stream.flush()
        os.fsync(stream.fileno())
    os.chmod(temp, 0o600)
    os.replace(temp, path)
    _sync_directory(path.parent)


class Transaction:
    def __init__(self, owner: "JournalStore"):
        self.owner = owner
        self.changes: dict[str, Any] = {}
        self.deleted: set[str] = set()
        self.subject_reads: set[str] = set()
        self.binding_reads: set[str] = set()
        self.request_hash: str | None = None
        self.checkpoint_requested: bool | None = None
        self.shutdown_requested = False
        self.archive_cleanup_subjects: set[str] = set()

    def get(self, key: str, default: Any = None) -> Any:
        if key.startswith("bindings/"):
            self.binding_reads.add(key[9:])
        if key in self.deleted:
            return copy.deepcopy(default)
        return copy.deepcopy(self.changes.get(key, self.owner.data.get(key, default)))

    def _mark_memory_graph_changed(self, subject: str, *, privacy_fence: bool) -> None:
        source_key = f"subjects/{subject}/contentRendering/graphSourceRevision"
        source_revision = int(self.get(source_key, 0)) + 1
        self.changes[source_key] = source_revision
        fence_key = f"subjects/{subject}/contentRendering/privacyFenceRevision"
        fence_revision = int(self.get(fence_key, 0)) + int(privacy_fence)
        if privacy_fence:
            self.changes[fence_key] = fence_revision

        dirty_key = "memoryGraphProjection/dirty/" + hashlib.sha256(subject.encode()).hexdigest()
        previous = self.get(dirty_key, {})
        self.changes[dirty_key] = {
            "subjectKey": subject,
            "sourceRevision": source_revision,
            "privacyFenceRevision": fence_revision,
            "attempts": int(previous.get("attempts", 0)),
            "nextAttemptAt": previous.get("nextAttemptAt", datetime.now(UTC).isoformat()),
            "lease": previous.get("lease"),
        }
        subject_index_key = "memoryGraphProjection/subjects/" + hashlib.sha256(subject.encode()).hexdigest()
        self.changes[subject_index_key] = {"subjectKey": subject}

    @staticmethod
    def _session_append_only(previous: Any, value: Any) -> bool:
        if not isinstance(previous, dict) or not isinstance(value, dict):
            return False
        if previous.get("meta") != value.get("meta"):
            return False
        old_events, new_events = previous.get("events"), value.get("events")
        return (isinstance(old_events, list) and isinstance(new_events, list)
                and len(new_events) >= len(old_events)
                and new_events[:len(old_events)] == old_events)

    def _note_graph_mutation(self, key: str, previous: Any, value: Any, *, deleted: bool = False) -> None:
        if not deleted and previous == value:
            return
        subject = None
        privacy_fence = False
        if key.startswith("subjects/student:"):
            parts = key.split("/", 2)
            if len(parts) != 3:
                return
            subject, path = parts[1], parts[2]
            if path.startswith(("memories/", "memoryAgent/relations/")):
                privacy_fence = deleted or previous is not None
            elif path.startswith("memoryAgent/graphEvents/"):
                event = value if isinstance(value, dict) else previous
                privacy_fence = deleted or not isinstance(event, dict) or event.get("eventType") == "memory.source_invalidated"
            elif path.startswith("stubuddy/sessions/"):
                privacy_fence = deleted or previous is not None and not self._session_append_only(previous, value)
            elif path == "profile":
                previous_enabled = previous.get("enabled", True) if isinstance(previous, dict) else True
                next_enabled = value.get("enabled", True) if isinstance(value, dict) else True
                if bool(previous_enabled) == bool(next_enabled):
                    return
                privacy_fence = True
            elif path == "sequence/privateErasureAt":
                privacy_fence = True
            else:
                return
        elif key.startswith("memorySessions/flowOutbox/"):
            item = value if isinstance(value, dict) else previous
            subject = item.get("subjectKey") if isinstance(item, dict) else None
            if not isinstance(subject, str) or not subject.startswith("student:"):
                return
            kind = item.get("kind")
            privacy_fence = (
                item.get("eventType") == "memory.source_invalidated"
                or item.get("status") == "rejected"
                or kind == "review" and item.get("status") == "rejected"
            )
        elif key.startswith("deletions/student:"):
            subject = key[len("deletions/"):]
            privacy_fence = True
        elif key.startswith("bindings/"):
            binding = value if isinstance(value, dict) else previous
            subject = binding.get("subjectKey") if isinstance(binding, dict) else None
            old_subject = previous.get("subjectKey") if isinstance(previous, dict) else None
            if isinstance(old_subject, str) and old_subject.startswith("student:") and old_subject != subject:
                self._mark_memory_graph_changed(old_subject, privacy_fence=True)
            if not isinstance(subject, str) or not subject.startswith("student:"):
                return
            privacy_fence = (deleted or not isinstance(value, dict)
                             or previous is not None and (
                                 previous.get("status") != value.get("status")
                                 or previous.get("generation") != value.get("generation")
                             ))
        else:
            return

        self._mark_memory_graph_changed(subject, privacy_fence=privacy_fence)

    def scan(self, prefix: str, *, after: str | None = None, limit: int | None = None,
             reverse: bool = False, key_segment: str | None = None) -> list[tuple[str, Any]]:
        # Read a prefix through the in-memory key directory without sorting all
        # students' metadata for each page. Domain transactions remain COW.
        directory = self.owner.key_index
        if directory is None:
            directory = sorted(self.owner.data)
        start = bisect.bisect_left(directory, prefix)
        end = bisect.bisect_left(directory, prefix + chr(0x10ffff)) if prefix else len(directory)
        if after is not None:
            if reverse:
                end = min(end, bisect.bisect_left(directory, after))
            else:
                start = max(start, bisect.bisect_right(directory, after))
        existing = (directory[i] for i in (range(end - 1, start - 1, -1) if reverse else range(start, end)))
        changed = sorted((key for key in self.changes if key.startswith(prefix)
            and (after is None or (key < after if reverse else key > after))), reverse=reverse)
        result, seen = [], set()
        for key in heapq.merge(existing, changed, reverse=reverse):
            if key in seen or key in self.deleted:
                continue
            if key_segment is not None and key_segment not in key:
                continue
            seen.add(key)
            result.append((key, self.get(key)))
            if limit is not None and len(result) >= limit:
                break
        return result

    def put(self, key: str, value: Any) -> None:
        if not isinstance(key, str) or not key or len(key) > 2048:
            raise ValueError("JSON 记录键无效")
        _encode(value)
        if key.startswith("bindings/"):
            self.binding_reads.add(key[9:])
        previous = self.get(key)
        self.deleted.discard(key)
        self.changes[key] = copy.deepcopy(value)
        self._note_graph_mutation(key, previous, value)
        if previous != value:
            if ((key.startswith("subjects/student:") and (
                    "/memories/" in key or key.endswith(("/profile", "/affect"))))
                    or key.startswith("reflections/")):
                from app.repositories.cognitive_sequence import capture_extension_change
                capture_extension_change(key, previous, value)
            if key.startswith("subjects/student:") and "/memories/" in key:
                subject = key.split("/", 2)[1]
                revision_key = f"subjects/{subject}/contentRendering/memoryRevision"
                self.changes[revision_key] = int(self.get(revision_key, 0)) + 1

    def delete(self, key: str) -> None:
        if key.startswith("deletions/"):
            raise ValueError("删除墓碑不能随业务数据清理")
        if key.startswith("bindings/"):
            self.binding_reads.add(key[9:])
        previous = self.get(key)
        self.changes.pop(key, None)
        self.deleted.add(key)
        if previous is not None:
            self._note_graph_mutation(key, previous, None, deleted=True)
        if previous is not None and key.startswith("subjects/student:") and "/memories/" in key:
            subject = key.split("/", 2)[1]
            revision_key = f"subjects/{subject}/contentRendering/memoryRevision"
            self.changes[revision_key] = int(self.get(revision_key, 0)) + 1
            self.deleted.discard(revision_key)

    def next_seq(self, name: str) -> int:
        key = "control/sequences/" + name
        value = int(self.get(key, 0)) + 1
        self.put(key, value)
        return value


def current_state() -> Transaction:
    tx = _active.get()
    if tx is None:
        raise StateUnavailable("JSON 状态只能通过本机服务访问")
    return tx


def subject_key(role: str, account_id: int, connection: Any = None, *,
                allow_frozen: bool = False, allow_inactive: bool = False) -> str:
    from app.core.database import get_connection
    if role not in {"student", "teacher"}:
        raise ValueError("账号角色无效")
    own = connection is None
    conn = connection or get_connection()
    try:
        row = conn.execute(f"SELECT * FROM {role}_accounts WHERE id = ?", (int(account_id),)).fetchone()
        if row is None or (not allow_inactive and (row["status"] != "active" or
                (role == "student" and row["account_kind"] != "normal"))):
            raise ValueError("墨印账号已停用或不存在")
        key = f"{role}:{int(account_id)}:" + hashlib.sha256(str(row["created_at"]).encode()).hexdigest()[:24]
        tx = _active.get()
        if tx is not None and not allow_frozen and tx.get("deletions/" + key) is not None:
            raise ValueError("账号正在删除或已删除")
        if tx is not None:
            tx.subject_reads.add(key)
        return key
    finally:
        if own:
            conn.close()


def subject_identity(subject: str) -> tuple[str, int]:
    role, number, _ = subject.split(":", 2)
    if role not in {"student", "teacher"}:
        raise ValueError("账号引用无效")
    return role, int(number)


def subject_aliases(subject: str, *, tombstone: Any = None) -> set[str]:
    """Return the storage subject and historical user namespace aliases."""
    aliases = {subject}
    if tombstone is None:
        tx = _active.get()
        if tx is not None:
            tombstone = tx.get("deletions/" + subject)
    stored = tombstone.get("aliases") if isinstance(tombstone, dict) else None
    if isinstance(stored, list):
        aliases.update(item for item in stored if isinstance(item, str))
    try:
        role, account_id = subject_identity(subject)
    except ValueError:
        return aliases
    from app.core.database import get_connection
    try:
        with get_connection() as connection:
            row = connection.execute(
                f"SELECT user_id,user_generation FROM {role}_accounts WHERE id=?",
                (account_id,),
            ).fetchone()
    except sqlite3.DatabaseError:
        row = None
    if row and row["user_id"] and row["user_generation"]:
        aliases.add(f"user:{row['user_id']}:{row['user_generation']}")
    return aliases


def validate_subject(subject: str) -> tuple[str, int]:
    role, account_id = subject_identity(subject)
    if subject_key(role, account_id) != subject:
        raise ValueError("账号代次已变更")
    return role, account_id


def _receipt_expiration(receipt: dict[str, Any]) -> datetime:
    try:
        value = receipt.get("expiresAt")
        expires = datetime.fromisoformat(value) if value else datetime.fromisoformat(receipt["at"]) + timedelta(hours=1)
        if expires.tzinfo is None:
            raise ValueError("receipt timestamp has no timezone")
        return expires.astimezone(UTC)
    except (KeyError, TypeError, ValueError) as exc:
        raise StateUnavailable("JSON 回放凭据格式无效") from exc


def _authorize_receipt(receipt: dict[str, Any], request_hash: str, tx: Transaction) -> None:
    if receipt.get("requestHash") != request_hash:
        raise StateConflict("JSON 操作编号与原请求不一致或回放凭据已过期")
    if not isinstance(receipt.get("subjects"), list) or not isinstance(receipt.get("bindings"), list):
        raise StateConflict("旧回放结果缺少身份依据，不能继续返回")
    for subject in receipt["subjects"]:
        validate_subject(subject)
    for expected in receipt["bindings"]:
        current = tx.get("bindings/" + expected["id"])
        if expected.get("absent"):
            if current is not None:
                raise StateConflict("平台身份已变更，请重新发起请求")
        elif current is None or any(current.get(field) != expected.get(field)
                                    for field in ("generation", "status", "subjectKey")):
            raise StateConflict("平台绑定代次已变更，不能回放旧结果")


def _authorize_call(authorization: Any, tx: Transaction) -> None:
    if authorization is None:
        return
    if not isinstance(authorization, dict):
        raise StateConflict("机器人授权上下文无效")
    try:
        role = authorization["role"]
        account_id = int(authorization["accountId"])
        binding_id = str(authorization["bindingId"])
        bound_at = authorization["boundAt"]
        if not binding_id or not isinstance(bound_at, str) or not bound_at:
            raise ValueError("missing binding generation")
        subject = subject_key(role, account_id)
        binding = tx.get("bindings/" + binding_id)
        if (binding is None or binding.get("status") != "active" or binding.get("subjectKey") != subject
                or binding.get("boundAt") != bound_at
                or (authorization.get("bindingGeneration") is not None
                    and binding.get("generation") != authorization["bindingGeneration"])):
            raise ValueError("binding changed")
        for expected, stored in (("platform", "platform"), ("corpId", "channelId"), ("wecomUserId", "externalUserId")):
            if expected in authorization and authorization[expected] != binding.get(stored):
                raise ValueError("external identity changed")
    except (KeyError, TypeError, ValueError) as exc:
        raise StateConflict("账号绑定已变更，请重新获取身份") from exc


class JournalStore:
    def __init__(self, root: Path):
        root = Path(root).resolve()
        self.root = root
        self.data: dict[str, Any] = {}
        self.key_index: list[str] | None = None
        self.seq = 0
        self.failed = False
        self.last_checkpoint = 0
        self.root.mkdir(parents=True, exist_ok=True)
        os.chmod(self.root, 0o700)
        self.lock = (root / "writer.lock").open("a+b")
        if self.lock.seek(0, 2) == 0:
            self.lock.write(b"0")
            self.lock.flush()
        self.lock.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(self.lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(self.lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            (root / "journal").mkdir(exist_ok=True)
            (root / "checkpoints").mkdir(exist_ok=True)
            self._recover()
            self._merge_deletions()
            self.key_index = sorted(self.data)
            from app.repositories.cognitive_sequence import cleanup_deleted_archives
            cleanup_deleted_archives(self)
            self.log_path = root / "journal" / f"{self.seq + 1:020d}.jsonl"
            self.log = self.log_path.open("ab", buffering=0)
            os.chmod(self.log_path, 0o600)
            _sync_directory(self.log_path.parent)
            from app.repositories.cognitive_sequence import resume_archive_privacy
            resume_archive_privacy(self)
        except BaseException:
            self.failed = True
            if hasattr(self, "log"):
                self.log.close()
            self.lock.close()
            raise

    def _recover(self) -> None:
        current = self.root / "current.json"
        if current.exists():
            pointer = json.loads(current.read_bytes())
            generation = str(pointer["generation"])
            if Path(generation).name != generation:
                raise StateUnavailable("JSON 检查点路径无效")
            folder = self.root / "checkpoints" / generation
            manifest_bytes = (folder / "manifest.json").read_bytes()
            if hashlib.sha256(manifest_bytes).hexdigest() != pointer["checksum"]:
                raise StateUnavailable("JSON 检查点校验失败")
            manifest = json.loads(manifest_bytes)
            if manifest["schemaVersion"] != 1:
                raise StateUnavailable("JSON 检查点格式不支持")
            for entry in manifest["files"]:
                filename = entry["name"]
                if Path(filename).name != filename:
                    raise StateUnavailable("JSON 快照路径无效")
                raw = (folder / filename).read_bytes()
                if hashlib.sha256(raw).hexdigest() != entry["checksum"]:
                    raise StateUnavailable("JSON 快照校验失败")
                part = json.loads(raw)
                if set(part) & set(self.data):
                    raise StateUnavailable("JSON 快照记录重复")
                self.data.update(part)
            self.seq = self.last_checkpoint = int(manifest["seq"])
        paths = sorted((self.root / "journal").glob("*.jsonl"))
        for path in paths:
            with path.open("rb+") as stream:
                while True:
                    offset = stream.tell()
                    raw = stream.readline(MAX_BYTES + 1)
                    if not raw:
                        break
                    if len(raw) > MAX_BYTES:
                        raise StateUnavailable("JSON 日志记录超限")
                    if not raw.endswith(b"\n"):
                        if path != paths[-1] or stream.read(1):
                            raise StateUnavailable("JSON 日志中段不完整")
                        stream.seek(offset)
                        stream.truncate()
                        stream.flush()
                        os.fsync(stream.fileno())
                        break
                    record = json.loads(raw)
                    checksum = record.pop("checksum", None)
                    if not isinstance(checksum, str) or not hmac.compare_digest(checksum, hashlib.sha256(_encode(record)).hexdigest()):
                        raise StateUnavailable("JSON 日志校验失败，禁止跳过损坏记录")
                    if record.get("schemaVersion") != 1:
                        raise StateUnavailable("JSON 日志格式不支持")
                    seq = int(record["seq"])
                    if seq <= self.last_checkpoint:
                        continue
                    if seq != self.seq + 1:
                        raise StateUnavailable("JSON 日志提交序号不连续")
                    self._apply(record["changes"])
                    self.seq = seq

    def _apply(self, changes: list[dict[str, Any]]) -> None:
        for item in changes:
            if item["op"] == "put":
                if self.key_index is not None and item["key"] not in self.data:
                    bisect.insort(self.key_index, item["key"])
                self.data[item["key"]] = item["value"]
            elif item["op"] == "delete":
                if self.key_index is not None and item["key"] in self.data:
                    self.key_index.pop(bisect.bisect_left(self.key_index, item["key"]))
                self.data.pop(item["key"], None)
            else:
                raise StateUnavailable("JSON 日志操作无效")

    def commit(self, tx: Transaction, operation_id: str, result: Any) -> None:
        if self.failed:
            raise StateUnavailable("JSON 日志写入故障，需要恢复后重试")
        now_dt = datetime.now(UTC)
        now = now_dt.isoformat()
        for key, receipt in tx.scan("receipts/"):
            if _receipt_expiration(receipt) <= now_dt:
                tx.delete(key)
        if not tx.changes and not tx.deleted:
            return
        bindings = []
        for binding_id in sorted(tx.binding_reads):
            binding = tx.get("bindings/" + binding_id)
            if binding is None:
                bindings.append({"id": binding_id, "absent": True})
            else:
                bindings.append({"id": binding_id, "generation": binding.get("generation"),
                                 "status": binding.get("status"), "subjectKey": binding.get("subjectKey")})
                if binding.get("subjectKey"):
                    tx.subject_reads.add(binding["subjectKey"])
        tx.put("receipts/" + operation_id, {
            "at": now, "expiresAt": (now_dt + timedelta(hours=1)).isoformat(), "result": result,
            "subjects": sorted(tx.subject_reads), "bindings": bindings, "requestHash": tx.request_hash,
        })
        changes = [{"op": "put", "key": key, "value": value} for key, value in sorted(tx.changes.items())]
        changes += [{"op": "delete", "key": key} for key in sorted(tx.deleted)]
        record = {"schemaVersion": 1, "seq": self.seq + 1, "operationId": operation_id,
                  "at": now, "changes": changes}
        record["checksum"] = hashlib.sha256(_encode(record)).hexdigest()
        raw = _encode(record) + b"\n"
        if len(raw) > MAX_BYTES:
            raise ValueError("JSON 事务过大，请分批处理")
        try:
            written = self.log.write(raw)
            if written != len(raw):
                raise OSError("short JSON journal write")
            os.fsync(self.log.fileno())
        except BaseException:
            self.failed = True
            raise
        try:
            self._apply(changes)
            self.seq += 1
            # An acknowledged deletion requires both the synced journal and the
            # independent restore fence. Any metadata error poisons this owner.
            if any(key.startswith("deletions/") for key in tx.changes):
                self._save_deletions()
            if self.seq - self.last_checkpoint >= 500 or self.log.tell() >= 16 * 1024 * 1024:
                self.checkpoint()
        except BaseException:
            self.failed = True
            raise

    def _safe_checkpoint_path(self, path: Path) -> Path:
        base = (self.root / "checkpoints").resolve(strict=True)
        if path.is_symlink() or not re.fullmatch(r"\d{20}-[0-9a-f]{32}", path.name):
            raise StateUnavailable("拒绝清理未知检查点路径")
        target = path.resolve(strict=True)
        if target.parent != base or target == base:
            raise StateUnavailable("检查点清理路径越界")
        return target

    def checkpoint(self, compact_deleted: bool = False) -> None:
        if self.failed:
            raise StateUnavailable("JSON 存储故障，不能生成检查点")
        try:
            generation = f"{self.seq:020d}-{uuid.uuid4().hex}"
            folder = self.root / "checkpoints" / generation
            folder.mkdir()
            files = []
            items = sorted(self.data.items())
            for start in range(0, max(1, len(items)), 500):
                name = f"state-{start // 500:05d}.json"
                value = dict(items[start:start + 500])
                _atomic_file(folder / name, value)
                files.append({"name": name, "checksum": hashlib.sha256(_encode(value)).hexdigest()})
            manifest = {"schemaVersion": 1, "seq": self.seq, "files": files}
            _atomic_file(folder / "manifest.json", manifest)
            _sync_directory(folder)
            _sync_directory(folder.parent)
            _atomic_file(self.root / "current.json", {"generation": generation,
                "checksum": hashlib.sha256(_encode(manifest)).hexdigest()})
            self.last_checkpoint = self.seq
            self.log.close()
            self.log_path = self.root / "journal" / f"{self.seq + 1:020d}.jsonl"
            self.log = self.log_path.open("ab", buffering=0)
            os.chmod(self.log_path, 0o600)
            _sync_directory(self.log_path.parent)
            # Retain the preceding complete checkpoint together with all log
            # records needed to advance it. Deletion compaction retains none.
            candidates = []
            for old in (self.root / "checkpoints").iterdir():
                if old == folder or not old.is_dir():
                    continue
                target = self._safe_checkpoint_path(old)
                manifest_path = target / "manifest.json"
                if manifest_path.exists():
                    old_manifest = json.loads(manifest_path.read_bytes())
                    old_seq = int(old_manifest["seq"])
                    if old_seq > self.seq:
                        raise StateUnavailable("检查点序号超前")
                    candidates.append((old_seq, target.name, target))
            candidates.sort(reverse=True)
            previous = candidates[0] if candidates and not compact_deleted else None
            covered = previous[0] if previous else self.seq
            keep = {folder.resolve()}
            if previous:
                keep.add(previous[2])
            for old in (self.root / "checkpoints").iterdir():
                if not old.is_dir():
                    continue
                target = self._safe_checkpoint_path(old)
                if target not in keep:
                    shutil.rmtree(target)
            journal_root = (self.root / "journal").resolve(strict=True)
            for path in (self.root / "journal").glob("*.jsonl"):
                if path.is_symlink() or not re.fullmatch(r"\d{20}\.jsonl", path.name):
                    raise StateUnavailable("日志清理路径无效")
                target = path.resolve(strict=True)
                if target.parent != journal_root:
                    raise StateUnavailable("日志清理路径越界")
                if int(path.stem) <= covered and path != self.log_path:
                    target.unlink()
            _sync_directory(self.root / "checkpoints")
            _sync_directory(journal_root)
        except BaseException:
            self.failed = True
            raise

    def _ledger_path(self) -> Path:
        return self.root.parent / "extension-deletions.json"

    def _save_deletions(self) -> None:
        try:
            tombstones = {key[10:]: value for key, value in self.data.items() if key.startswith("deletions/")}
            _atomic_file(self._ledger_path(), {"schemaVersion": 1, "subjects": tombstones})
        except BaseException:
            self.failed = True
            raise

    def _merge_deletions(self) -> None:
        path = self._ledger_path()
        try:
            if path.exists():
                ledger = json.loads(path.read_bytes())
                if ledger.get("schemaVersion") != 1 or not isinstance(ledger.get("subjects"), dict):
                    raise StateUnavailable("删除记录格式无效")
                for subject, value in ledger["subjects"].items():
                    subject_identity(subject)
                    if not isinstance(value, dict):
                        raise StateUnavailable("删除墓碑格式无效")
                    # The ledger may be newer than a restored snapshot; the
                    # recovered journal may be newer after a metadata failure.
                    # Presence always wins. Keep both sets of tombstones and
                    # never overwrite a recovered operation with older fields.
                    key = "deletions/" + subject
                    current = self.data.get(key)
                    if isinstance(current, dict):
                        if value.get("status") == "purged" or current.get("status") == "purged":
                            # A completed deletion is the strongest restore
                            # fence. Never resurrect an old SQL deletion intent
                            # from a snapshot over a newer completed ledger.
                            completed = value if value.get("status") == "purged" else current
                            self.data[key] = {"status": "purged", "at": completed.get("at")}
                        else:
                            self.data[key] = {**value, **current}
                    else:
                        self.data[key] = value
            elif self.data:
                raise StateUnavailable("缺少独立删除账本，禁止恢复旧备份后开放身份")
            for key in list(self.data):
                if key.startswith("deletions/"):
                    self._purge_projection(key[10:])
            # Also creates the independent, empty ledger on a fresh install.
            self._save_deletions()
        except BaseException:
            self.failed = True
            raise

    def _purge_projection(self, subject: str) -> None:
        try:
            aliases = subject_aliases(subject, tombstone=self.data.get("deletions/" + subject))
        except (ValueError, sqlite3.DatabaseError):
            aliases = {subject}
        binding_ids = {key[9:] for key, value in self.data.items()
                       if key.startswith("bindings/") and isinstance(value, dict)
                       and value.get("subjectKey") in aliases}
        for key, value in list(self.data.items()):
            if key.startswith("deletions/"):
                continue
            related = isinstance(value, dict) and (
                value.get("subjectKey") in aliases or value.get("issuedBy") in aliases
                or any(item in aliases for item in value.get("subjects", []))
                or (isinstance(value.get("event"), dict)
                    and value["event"].get("subjectKey") in aliases)
                or value.get("bindingId") in binding_ids
                or (isinstance(value.get("lease"), dict) and value["lease"].get("bindingId") in binding_ids)
            )
            if any(key.startswith("subjects/" + alias + "/") for alias in aliases) or related:
                self.data.pop(key, None)


def _address(root: Path) -> tuple[str, str]:
    if os.name == "nt":
        tag = hashlib.sha256(str(root).encode()).hexdigest()[:24]
        return r"\\.\pipe\moyin-json-" + tag, "AF_PIPE"
    return str(root / "state.sock"), "AF_UNIX"


def _auth_key(root: Path) -> bytes:
    key = (root / "ipc.key").read_bytes()
    if len(key) != 32:
        raise StateUnavailable("JSON 本机身份密钥损坏")
    return key


def _connect(root: Path):
    address, family = _address(root)
    return Client(address, family=family, authkey=_auth_key(root))


def ensure_server() -> None:
    root = state_root()
    with _start_lock:
        try:
            connection = _connect(root)
            connection.close()
            return
        except (OSError, EOFError):
            pass
        except AuthenticationError as exc:
            raise StateUnavailable("JSON 本机身份验证失败，拒绝启动替代服务") from exc
        root.mkdir(parents=True, exist_ok=True)
        from app.core.config import settings
        env = os.environ.copy()
        env["DATABASE_PATH"] = str(Path(settings.database_path).resolve())
        env["PYTHONNOUSERSITE"] = "1"
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        # OpenBLAS reserves a large buffer per CPU thread at import time; on a 24-thread
        # host `import numpy` alone commits ~750 MB, so keep state servers single-threaded.
        env.setdefault("OPENBLAS_NUM_THREADS", "1")
        backend = Path(__file__).resolve().parents[2]
        log = (root / "service.log").open("ab")
        try:
            kwargs: dict[str, Any] = {"cwd": str(backend), "env": env, "stdin": subprocess.DEVNULL,
                                      "stdout": log, "stderr": log}
            if os.name == "nt":
                kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
            else:
                kwargs["start_new_session"] = True
            subprocess.Popen([sys.executable, "-B", "-c",
                              "from app.core.extension_state import serve; serve()"], **kwargs)
        finally:
            log.close()
        for _ in range(100):
            try:
                connection = _connect(root)
                connection.close()
                return
            except (OSError, EOFError):
                time.sleep(0.1)
            except AuthenticationError as exc:
                raise StateUnavailable("JSON 本机身份验证失败") from exc
        raise StateUnavailable("JSON 状态服务未启动，请检查本机服务日志")


def _rpc(method: str, args: tuple[Any, ...], kwargs: dict[str, Any], *, authorization: Any = None) -> Any:
    root = state_root()
    stopping = method == "app.core.extension_state:shutdown_state"
    if not stopping:
        ensure_server()
    else:
        try:
            connection = _connect(root)
            connection.close()
        except (OSError, EOFError):
            return {"stopped": True, "alreadyStopped": True, "pid": None}
    request = {"method": method, "args": args, "kwargs": kwargs,
               "authorization": authorization, "operationId": uuid.uuid4().hex}
    raw = _encode(request)
    if len(raw) > MAX_BYTES:
        raise ValueError("JSON 请求过大")
    for attempt in range(2):
        try:
            with _connect(root) as connection:
                connection.send_bytes(raw)
                if not connection.poll(30):
                    raise StateUnavailable("JSON 状态服务响应超时，请重试")
                response = json.loads(connection.recv_bytes(MAX_BYTES))
            if response.get("ok"):
                return response.get("result")
            error = response.get("error", {})
            module, name = error.get("module"), error.get("type")
            if module in MODULES:
                cls = getattr(importlib.import_module(module), str(name), ValueError)
                if isinstance(cls, type) and issubclass(cls, Exception):
                    exception = cls(error.get("message", "JSON 操作失败"))
                    code = error.get("statusCode")
                    if hasattr(exception, "status_code") and isinstance(code, int) and 400 <= code <= 599:
                        exception.status_code = code
                    raise exception
            raise ValueError(error.get("message", "JSON 操作失败"))
        except (EOFError, OSError) as exc:
            if stopping:
                raise StateUnavailable("停止请求的结果不明，请检查服务进程") from exc
            if attempt:
                raise StateUnavailable("JSON 状态连接中断") from exc
            ensure_server()
        except AuthenticationError as exc:
            raise StateUnavailable("JSON 本机身份验证失败") from exc
    raise StateUnavailable("JSON 操作未完成")


def command(function=None, *, read_only=False):
    if function is None:
        return functools.partial(command, read_only=read_only)

    @functools.wraps(function)
    def wrapper(*args, **kwargs):
        authorization = kwargs.pop("_authorization", None)
        if _active.get() is not None:
            _authorize_call(authorization, current_state())
            request_id = kwargs.get("request_id")
            if request_id and current_state().get("legacyRequestIds/" + hashlib.sha256(str(request_id).encode()).hexdigest()):
                raise StateConflict("此请求属于迁移前的旧操作，请重新发起")
            return function(*args, **kwargs)
        if kwargs.get("connection") is not None or any(isinstance(item, sqlite3.Connection) for item in args):
            raise ValueError("跨存储操作必须先写原审计事务，不能向 JSON 服务传递数据库连接")
        return _rpc(function.__module__ + ":" + function.__name__, args, kwargs, authorization=authorization)
    wrapper._json_command = True
    wrapper._json_read_only = read_only
    return wrapper


def shutdown_existing() -> dict[str, Any]:
    """Stop an existing local owner without bootstrapping one during cleanup."""
    try:
        connection = _connect(state_root())
        connection.close()
    except (OSError, EOFError, AuthenticationError, StateUnavailable):
        return {"stopped": False, "available": False, "pid": None}
    try:
        return _rpc("app.core.extension_state:shutdown_state", (), {})
    except (StateUnavailable, ValueError):
        logger.warning("Could not confirm shutdown of existing JSON owner")
        return {"stopped": False, "available": True, "pid": None}


@command
def status() -> dict[str, Any]:
    tx = current_state()
    return {"seq": tx.owner.seq, "records": len(tx.owner.data), "schemaVersion": 1,
            "pid": os.getpid(), "failed": tx.owner.failed,
            "auditCursor": tx.get("control/auditCursor", 0)}


@command
def checkpoint_state(compact_deleted: bool = False) -> dict[str, Any]:
    tx = current_state()
    tx.checkpoint_requested = bool(compact_deleted)
    return {"seq": tx.owner.seq, "compactDeleted": bool(compact_deleted), "pid": os.getpid()}


@command
def shutdown_state() -> dict[str, Any]:
    tx = current_state()
    tx.shutdown_requested = True
    return {"stopped": True, "pid": os.getpid()}


@command
def reserve_nonce(nonce_hash: str, expires_at: int, now: int) -> bool:
    tx = current_state()
    clock = int(tx.get("control/lastClock", 0))
    if now < clock - 30:
        raise ValueError("服务器时间回退，请校准后重试")
    tx.put("control/lastClock", max(clock, now))
    for key, value in tx.scan("nonces/"):
        if int(value["expiresAt"]) < now:
            tx.delete(key)
    key = "nonces/" + nonce_hash
    if tx.get(key) is not None:
        return False
    tx.put(key, {"expiresAt": expires_at})
    return True


def serve() -> None:
    root = state_root()
    owner = JournalStore(root)
    listener = None
    address, family = _address(root)
    try:
        # The owner OS lock is held before either auth-key creation or stale
        # socket removal. Competing starters can never replace a live key.
        auth_path = root / "ipc.key"
        if not auth_path.exists():
            # Clients poll during startup. Publish only a fully written key so
            # they cannot observe an empty file and report corruption.
            temp_auth = root / ("ipc.key." + uuid.uuid4().hex + ".tmp")
            try:
                descriptor = os.open(temp_auth, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(descriptor, "wb") as stream:
                    stream.write(secrets.token_bytes(32))
                    stream.flush()
                    os.fsync(stream.fileno())
                os.link(temp_auth, auth_path)
            finally:
                temp_auth.unlink(missing_ok=True)
            _sync_directory(root)
        key = _auth_key(root)
        if family == "AF_UNIX":
            Path(address).unlink(missing_ok=True)
        listener = Listener(address, family=family, authkey=key)
        while True:
            try:
                connection = listener.accept()
            except (AuthenticationError, EOFError):
                logger.warning("Rejected invalid local JSON IPC handshake")
                continue
            except OSError:
                logger.warning("Local JSON IPC accept failed")
                time.sleep(.1)
                continue
            stop_after_reply = False
            try:
                if not connection.poll(5):
                    continue
                request = json.loads(connection.recv_bytes(MAX_BYTES))
                method = str(request["method"])
                module_name, name = method.split(":", 1)
                if module_name not in MODULES or name.startswith("__"):
                    raise ValueError("JSON 命令未注册")
                function = getattr(importlib.import_module(module_name), name)
                if not getattr(function, "_json_command", False):
                    raise ValueError("JSON 命令无效")
                administrative_read = method in {
                    "app.core.extension_state:status", "app.core.extension_state:shutdown_state",
                }
                read_only = getattr(function, "_json_read_only", False)
                maintenance = administrative_read or read_only or method == "app.core.extension_state:checkpoint_state"
                if owner.failed and not administrative_read:
                    raise StateUnavailable("JSON 存储故障，请恢复服务")
                operation_id = str(request["operationId"])
                if not re.fullmatch(r"[A-Za-z0-9:_-]{1,160}", operation_id):
                    raise ValueError("JSON 操作编号无效")
                request_hash = hashlib.sha256(_encode({"method": method,
                    "args": request.get("args", []), "kwargs": request.get("kwargs", {}),
                    "authorization": request.get("authorization")})).hexdigest()
                tx = Transaction(owner)
                tx.request_hash = request_hash
                token = _active.set(tx)
                try:
                    _authorize_call(request.get("authorization"), tx)
                    receipt = owner.data.get("receipts/" + operation_id) if not maintenance else None
                    if receipt is not None and _receipt_expiration(receipt) > datetime.now(UTC):
                        _authorize_receipt(receipt, request_hash, tx)
                        result = copy.deepcopy(receipt["result"])
                    else:
                        if receipt is not None:
                            tx.delete("receipts/" + operation_id)
                        result = function(*request.get("args", []), **request.get("kwargs", {}))
                        _encode(result)
                        if read_only and (tx.changes or tx.deleted or tx.checkpoint_requested is not None
                                          or tx.shutdown_requested or tx.archive_cleanup_subjects):
                            raise ValueError("JSON 只读命令不能修改状态")
                        if not administrative_read and not read_only:
                            owner.commit(tx, operation_id, result)
                        if tx.checkpoint_requested is not None:
                            owner.checkpoint(compact_deleted=tx.checkpoint_requested)
                            from app.repositories.cognitive_sequence import cleanup_deleted_archives
                            cleanup_deleted_archives(owner)
                        if tx.archive_cleanup_subjects:
                            owner.checkpoint(compact_deleted=True)
                            from app.repositories.cognitive_sequence import settle_archive_cleanup
                            settle_archive_cleanup(owner, tx.archive_cleanup_subjects)
                    stop_after_reply = tx.shutdown_requested
                finally:
                    _active.reset(token)
                connection.send_bytes(_encode({"ok": True, "result": result}))
            except (EOFError, BrokenPipeError):
                pass
            except Exception as exc:
                try:
                    error = {"module": type(exc).__module__, "type": type(exc).__name__, "message": str(exc)}
                    code = getattr(exc, "status_code", None)
                    if isinstance(code, int) and 400 <= code <= 599:
                        error["statusCode"] = code
                    connection.send_bytes(_encode({"ok": False, "error": error}))
                except (EOFError, OSError):
                    pass
            finally:
                connection.close()
            if stop_after_reply:
                break
    except BaseException:
        owner.failed = True
        raise
    finally:
        if listener is not None:
            listener.close()
        if family == "AF_UNIX":
            Path(address).unlink(missing_ok=True)
        if hasattr(owner, "log") and not owner.log.closed:
            owner.log.close()
        owner.lock.close()


if __name__ == "__main__":
    # Preserve canonical exception module names even for an explicit `-m` run.
    from app.core.extension_state import serve as _serve
    _serve()
