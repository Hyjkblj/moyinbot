"""Transactional, one-use proof linking CLI recipients to bound chat identities."""

from __future__ import annotations

import hashlib
import secrets
import sqlite3
import time
from contextlib import contextmanager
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
                    PRIMARY KEY (scope, user_id),
                    UNIQUE (scope, chat_id)
                );
                CREATE TABLE IF NOT EXISTS challenges (
                    scope TEXT NOT NULL,
                    code_hash TEXT NOT NULL,
                    chat_id TEXT NOT NULL,
                    account_id TEXT NOT NULL,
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
            columns = {row[1] for row in db.execute("PRAGMA table_info(pairings)")}
            if "account_id" not in columns:
                db.execute("ALTER TABLE pairings ADD COLUMN account_id TEXT NOT NULL DEFAULT ''")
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

    def issue(self, chat_id: str, account_id: str) -> str:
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
                "INSERT INTO challenges(scope, code_hash, chat_id, account_id, expires_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (self.scope, self._hash(code), chat_id, account_id, time.time() + 600),
            )
        return code

    def cancel(self, code: str) -> None:
        with self._connection() as db:
            db.execute(
                "DELETE FROM challenges WHERE scope = ? AND code_hash = ?",
                (self.scope, self._hash(code)),
            )

    def consume(self, user_id: str, account_id: str, code: str) -> None:
        """Caller must first authenticate this private sender as a bound student."""
        if len(code) != 24 or any(char not in "0123456789abcdef" for char in code):
            raise ValueError("配对码无效或已过期，请联系管理员重新发起配对。")
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT chat_id, account_id FROM challenges "
                "WHERE scope = ? AND code_hash = ? AND expires_at > ?",
                (self.scope, self._hash(code), time.time()),
            ).fetchone()
            if row is None:
                raise ValueError("配对码无效或已过期，请联系管理员重新发起配对。")
            chat_id, expected_account_id = row
            if str(expected_account_id) != account_id:
                raise ValueError("配对码不是发给当前学生账号的。")
            current = db.execute(
                "SELECT user_id, chat_id, account_id FROM pairings "
                "WHERE scope = ? AND (user_id = ? OR chat_id = ?)",
                (self.scope, user_id, chat_id),
            ).fetchall()
            if any(pair != (user_id, chat_id, account_id) for pair in current):
                raise ValueError("通知收件人已与其他身份配对，请先由管理员解除旧配对。")
            db.execute(
                "INSERT OR IGNORE INTO pairings(scope, user_id, chat_id, account_id) "
                "VALUES (?, ?, ?, ?)",
                (self.scope, user_id, chat_id, account_id),
            )
            db.execute(
                "DELETE FROM challenges WHERE scope = ? AND code_hash = ?",
                (self.scope, self._hash(code)),
            )

    def resolve(self, user_id: str, account_id: str) -> str:
        with self._connection() as db:
            row = db.execute(
                "SELECT chat_id FROM pairings WHERE scope = ? AND user_id = ? AND account_id = ?",
                (self.scope, user_id, account_id),
            ).fetchone()
        if row is None:
            raise NotificationDeliveryError("学生尚未完成主动通知配对，请联系管理员发起配对。")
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
            db.execute(
                "DELETE FROM pairings WHERE scope = ? AND user_id = ?", (self.scope, user_id)
            )

    def revoke_chat(self, chat_id: str) -> None:
        with self._connection() as db:
            db.execute(
                "DELETE FROM pairings WHERE scope = ? AND chat_id = ?", (self.scope, chat_id)
            )
            db.execute(
                "DELETE FROM challenges WHERE scope = ? AND chat_id = ?", (self.scope, chat_id)
            )
