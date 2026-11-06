"""Retire web self-assessments/support queues without touching Bot knowledge."""

import logging
import os
import re
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

MIGRATION_ID = "20261106_remove_private_psychology_support"
RETIRED_TABLES = (
    "psychology_sessions",
    "psychology_support_requests",
    "psychology_audit_events",
)
_TABLE_REFERENCE = re.compile(r"\b(?:" + "|".join(RETIRED_TABLES) + r")\b", re.IGNORECASE)
logger = logging.getLogger(__name__)


def _identifier(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _check_external_dependencies(connection: sqlite3.Connection) -> None:
    for kind, name, table, sql in connection.execute(
        "SELECT type, name, tbl_name, sql FROM sqlite_master "
        "WHERE type IN ('table', 'view', 'trigger')"
    ):
        if table.casefold() in RETIRED_TABLES:
            continue
        if kind == "table":
            references = connection.execute(f"PRAGMA foreign_key_list({_identifier(name)})")
            if any(row[2].casefold() in RETIRED_TABLES for row in references):
                raise RuntimeError(f"Cannot remove psychology tables: foreign key in {name}")
        elif _TABLE_REFERENCE.search(sql or ""):
            raise RuntimeError(f"Cannot remove psychology tables: dependent {kind} {name}")


def _backup_before_removal(connection: sqlite3.Connection) -> Path:
    database_file = next(
        (row[2] for row in connection.execute("PRAGMA database_list") if row[1] == "main"),
        "",
    )
    if not database_file:
        raise RuntimeError("Psychology removal requires a file database for its backup")
    database_path = Path(database_file).resolve()
    backup_dir = database_path.parent / "backups"
    backup_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    backup_path = backup_dir / (
        f"{database_path.stem}.pre-psychology-removal-{timestamp}-{uuid4().hex[:8]}.db"
    )
    # The backup includes private legacy data; do not grant other users read access.
    descriptor = os.open(backup_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(descriptor)
    try:
        # BEGIN IMMEDIATE on the caller prevents concurrent writers. A separate
        # reader can snapshot committed data without waiting on our own transaction.
        with (
            closing(sqlite3.connect(database_path.as_uri() + "?mode=ro", uri=True)) as source,
            closing(sqlite3.connect(backup_path)) as backup,
        ):
            source.backup(backup)
            if backup.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                raise RuntimeError("Psychology removal backup failed integrity check")
    except Exception:
        backup_path.unlink(missing_ok=True)
        raise
    return backup_path


def remove_psychology_workflows(connection: sqlite3.Connection) -> None:
    connection.commit()
    connection.execute("BEGIN IMMEDIATE")
    try:
        if connection.execute(
            "SELECT 1 FROM schema_migrations WHERE id = ?", (MIGRATION_ID,)
        ).fetchone():
            connection.commit()
            return
        existing = {
            row[0].casefold()
            for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
        if existing.intersection(RETIRED_TABLES):
            _check_external_dependencies(connection)
            backup_path = _backup_before_removal(connection)
            logger.info("Database backup before psychology removal: %s", backup_path)
        for table in RETIRED_TABLES:
            connection.execute(f"DROP TABLE IF EXISTS {_identifier(table)}")
        connection.execute(
            "INSERT INTO schema_migrations(id, applied_at) VALUES (?, ?)",
            (MIGRATION_ID, datetime.now(UTC).isoformat()),
        )
        connection.commit()
    except Exception:
        connection.rollback()
        raise
