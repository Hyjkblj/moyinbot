"""Transactional, one-use proof linking CLI recipients to bound chat identities."""

from __future__ import annotations

import hashlib
import secrets
import sqlite3
import time
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from .notification_errors import NotificationDeliveryError


class WecomPairingStore:
    """Shared by the local operator tool and the AstrBot plugin, on one host."""

    def __init__(self, path: Path, *, channel_id: str, adapter_id: str, bot_id: str):
        self.path = path
        self.scope = hashlib.sha256(
            "\0".join((channel_id, adapter_id, bot_id)).encode("utf-8")
        ).hexdigest()
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        path.parent.chmod(0o700)
        with self._connection() as db:
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS pairings (
                    scope TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    chat_id TEXT NOT NULL,
                    account_id TEXT NOT NULL,
                    moyin_user_id TEXT,
                    moyin_user_generation TEXT,
                    PRIMARY KEY (scope, user_id),
                    UNIQUE (scope, chat_id)
                );
                CREATE TABLE IF NOT EXISTS challenges (
                    scope TEXT NOT NULL,
                    code_hash TEXT NOT NULL,
                    chat_id TEXT NOT NULL,
                    account_id TEXT NOT NULL,
                    moyin_user_id TEXT,
                    moyin_user_generation TEXT,
                    expires_at REAL NOT NULL,
                    PRIMARY KEY (scope, code_hash)
                );
                """
            )
            columns = {row[1] for row in db.execute("PRAGMA table_info(challenges)")}
            if "account_id" not in columns:
                db.execute(
                    "ALTER TABLE challenges ADD COLUMN account_id TEXT NOT NULL DEFAULT ''"
                )
            for field in ("moyin_user_id", "moyin_user_generation"):
                if field not in columns:
                    db.execute(f"ALTER TABLE challenges ADD COLUMN {field} TEXT")
            columns = {row[1] for row in db.execute("PRAGMA table_info(pairings)")}
            if "account_id" not in columns:
                db.execute("ALTER TABLE pairings ADD COLUMN account_id TEXT NOT NULL DEFAULT ''")
            for field in ("moyin_user_id", "moyin_user_generation"):
                if field not in columns:
                    db.execute(f"ALTER TABLE pairings ADD COLUMN {field} TEXT")
            for field in ("binding_id", "bound_at", "confirmed_by", "confirmed_at"):
                if field not in columns:
                    db.execute(f"ALTER TABLE pairings ADD COLUMN {field} TEXT NOT NULL DEFAULT ''")
        path.chmod(0o600)

    @contextmanager
    def _connection(self):
        db = sqlite3.connect(self.path, timeout=5)
        try:
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def _hash(code: str) -> str:
        return hashlib.sha256(code.encode("ascii")).hexdigest()

    def issue(self, chat_id: str, account_id: str, *, moyin_user_id: str = "", moyin_user_generation: str = "") -> str:
        """Create a ten-minute proof; a new proof invalidates old ones for this chat."""
        if not chat_id or not account_id:
            raise ValueError("配对必须包含目标会话和学生账号")
        code = secrets.token_hex(12)
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM challenges WHERE expires_at <= ?", (time.time(),))
            db.execute(
                "DELETE FROM challenges WHERE scope = ? AND chat_id = ?",
                (self.scope, chat_id),
            )
            db.execute(
                "INSERT INTO challenges(scope, code_hash, chat_id, account_id, moyin_user_id, moyin_user_generation, expires_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (self.scope, self._hash(code), chat_id, account_id, moyin_user_id or None,
                 moyin_user_generation or None, time.time() + 600),
            )
        return code

    def cancel(self, code: str) -> None:
        with self._connection() as db:
            db.execute(
                "DELETE FROM challenges WHERE scope = ? AND code_hash = ?",
                (self.scope, self._hash(code)),
            )

    @staticmethod
    def _binding_snapshot(binding_id: str, bound_at: str) -> None:
        if not isinstance(binding_id, str) or not binding_id.strip() or not isinstance(bound_at, str) or not bound_at.strip():
            raise ValueError("缺少当前账号绑定快照，请重新读取学生身份。")

    def _save(self, db, user_id, account_id, chat_id, binding_id, bound_at, confirmed_by,
              moyin_user_id: str = "", moyin_user_generation: str = ""):
        self._binding_snapshot(binding_id, bound_at)
        if not all(isinstance(value, str) and value.strip() for value in (user_id, account_id, chat_id, confirmed_by)):
            raise ValueError("通知映射缺少身份或确认人。")
        rows = db.execute(
            "SELECT user_id, chat_id, account_id FROM pairings "
            "WHERE scope = ? AND (user_id = ? OR chat_id = ? OR account_id = ?)",
            (self.scope, user_id, chat_id, account_id),
        ).fetchall()
        if any(row != (user_id, chat_id, account_id) for row in rows):
            raise ValueError("通知收件人已与其他身份配对，请先由管理员解除旧配对。")
        db.execute(
            "INSERT INTO pairings(scope,user_id,chat_id,account_id,moyin_user_id,moyin_user_generation,binding_id,bound_at,confirmed_by,confirmed_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?) ON CONFLICT(scope,user_id) DO UPDATE SET "
            "moyin_user_id=excluded.moyin_user_id,moyin_user_generation=excluded.moyin_user_generation,"
            "binding_id=excluded.binding_id,bound_at=excluded.bound_at,"
            "confirmed_by=excluded.confirmed_by,confirmed_at=excluded.confirmed_at",
            (self.scope, user_id, chat_id, account_id, moyin_user_id or None, moyin_user_generation or None,
             binding_id, bound_at, confirmed_by, datetime.now(UTC).isoformat()),
        )
        db.execute("DELETE FROM challenges WHERE scope = ? AND (chat_id = ? OR account_id = ?)",
                   (self.scope, chat_id, account_id))

    def snapshot(self, account_id: str) -> dict[str, str] | None:
        with self._connection() as db:
            db.row_factory = sqlite3.Row
            rows = db.execute("SELECT * FROM pairings WHERE scope = ? AND account_id = ?",
                              (self.scope, account_id)).fetchall()
        if len(rows) > 1:
            raise ValueError("当前学生有多条旧通知映射，请先核对并撤销。")
        return dict(rows[0]) if rows else None

    def lookup(self, *, user_id: str | None = None, chat_id: str | None = None) -> dict[str, str] | None:
        if (user_id is None) == (chat_id is None):
            raise ValueError("请指定一个通知收件人。")
        column, value = ("user_id", user_id) if user_id is not None else ("chat_id", chat_id)
        with self._connection() as db:
            db.row_factory = sqlite3.Row
            row = db.execute(f"SELECT * FROM pairings WHERE scope = ? AND {column} = ?", (self.scope, value)).fetchone()
        return dict(row) if row else None

    def confirm(self, user_id: str, account_id: str, chat_id: str, *, binding_id: str,
                bound_at: str, confirmed_by: str, expected: dict[str, str] | None,
                moyin_user_id: str = "", moyin_user_generation: str = "") -> None:
        """Trusted local operator confirms a verified chat; never sends a message."""
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            db.row_factory = sqlite3.Row
            rows = db.execute("SELECT * FROM pairings WHERE scope = ? AND account_id = ?",
                              (self.scope, account_id)).fetchall()
            current = dict(rows[0]) if len(rows) == 1 else None
            if len(rows) > 1 or current != expected:
                raise ValueError("通知映射已被其他操作修改，请重新核对。")
            db.row_factory = None
            if current and all(current.get(key) == value for key, value in {
                "user_id": user_id, "chat_id": chat_id, "binding_id": binding_id, "bound_at": bound_at,
                "moyin_user_id": moyin_user_id or None,
                "moyin_user_generation": moyin_user_generation or None,
            }.items()):
                db.execute("DELETE FROM challenges WHERE scope = ? AND (chat_id = ? OR account_id = ?)",
                           (self.scope, chat_id, account_id))
                return
            self._save(db, user_id, account_id, chat_id, binding_id, bound_at, confirmed_by,
                       moyin_user_id, moyin_user_generation)

    def consume(self, user_id: str, account_id: str, code: str, *, binding_id: str, bound_at: str,
                moyin_user_id: str = "", moyin_user_generation: str = "") -> None:
        """Caller must first authenticate this private sender as a bound student."""
        if len(code) != 24 or any(char not in "0123456789abcdef" for char in code):
            raise ValueError("配对码无效或已过期，请联系管理员重新发起配对。")
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT chat_id, account_id, moyin_user_id, moyin_user_generation FROM challenges "
                "WHERE scope = ? AND code_hash = ? AND expires_at > ?",
                (self.scope, self._hash(code), time.time()),
            ).fetchone()
            if row is None:
                raise ValueError("配对码无效或已过期，请联系管理员重新发起配对。")
            chat_id, expected_account_id, expected_user_id, expected_generation = row
            if str(expected_account_id) != account_id:
                raise ValueError("配对码不是发给当前学生账号的。")
            if expected_user_id and (expected_user_id, expected_generation) != (moyin_user_id, moyin_user_generation):
                raise ValueError("配对码对应的用户代次已变化。")
            self._save(db, user_id, account_id, chat_id, binding_id, bound_at, "student:" + account_id,
                       moyin_user_id, moyin_user_generation)

    def resolve(self, user_id: str, account_id: str, *, binding_id: str = "", bound_at: str = "",
                moyin_user_id: str = "", moyin_user_generation: str = "") -> str:
        with self._connection() as db:
            row = db.execute(
                "SELECT chat_id,binding_id,bound_at,moyin_user_id,moyin_user_generation FROM pairings WHERE scope = ? AND user_id = ? AND account_id = ?",
                (self.scope, user_id, account_id),
            ).fetchone()
        if row is None:
            raise NotificationDeliveryError("学生尚未完成主动通知配对，请联系管理员发起配对。")
        if (row[3] or row[4] or moyin_user_id or moyin_user_generation) and (
                not moyin_user_id or not moyin_user_generation
                or (row[3], row[4]) != (moyin_user_id, moyin_user_generation)):
            raise NotificationDeliveryError("通知映射的用户代次已变更，请重新确认配对。", retryable=False)
        if not binding_id or not bound_at or (row[1], row[2]) != (binding_id, bound_at):
            raise NotificationDeliveryError("通知映射的账号绑定已变更或尚未核实，请重新确认配对。", retryable=False)
        return str(row[0])

    def chat_ids(self) -> set[str]:
        with self._connection() as db:
            return {
                row[0]
                for row in db.execute(
                    "SELECT chat_id FROM pairings WHERE scope = ?", (self.scope,)
                )
            }

    def is_paired(self, chat_id: str, account_id: str) -> bool:
        with self._connection() as db:
            return db.execute(
                "SELECT 1 FROM pairings WHERE scope = ? AND chat_id = ? AND account_id = ?",
                (self.scope, chat_id, account_id),
            ).fetchone() is not None

    def revoke(self, user_id: str) -> None:
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                "DELETE FROM challenges WHERE scope = ? AND (chat_id IN "
                "(SELECT chat_id FROM pairings WHERE scope = ? AND user_id = ?) OR account_id IN "
                "(SELECT account_id FROM pairings WHERE scope = ? AND user_id = ?))",
                (self.scope, self.scope, user_id, self.scope, user_id),
            )
            db.execute(
                "DELETE FROM pairings WHERE scope = ? AND user_id = ?", (self.scope, user_id)
            )

    def revoke_chat(self, chat_id: str) -> None:
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM challenges WHERE scope = ? AND account_id IN "
                       "(SELECT account_id FROM pairings WHERE scope = ? AND chat_id = ?)",
                       (self.scope, self.scope, chat_id))
            db.execute(
                "DELETE FROM pairings WHERE scope = ? AND chat_id = ?", (self.scope, chat_id)
            )
            db.execute(
                "DELETE FROM challenges WHERE scope = ? AND chat_id = ?", (self.scope, chat_id)
            )
