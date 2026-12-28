"""Regression coverage for canonical subjects and historical user aliases."""

from contextlib import closing
from types import SimpleNamespace

import pytest

from app.core import extension_migration, extension_state
from app.core.config import settings
from app.core.database import get_connection


@pytest.fixture
def lifecycle_state(tmp_path, monkeypatch):
    database_path = str(tmp_path / "aliases.db")
    monkeypatch.setattr(settings, "database_path", database_path)
    with closing(get_connection()) as connection, connection:
        connection.executescript(
            """
            CREATE TABLE student_accounts (
                id INTEGER PRIMARY KEY,
                student_no TEXT NOT NULL,
                name TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'active',
                account_kind TEXT NOT NULL DEFAULT 'normal',
                created_at TEXT NOT NULL,
                user_id TEXT,
                user_generation TEXT
            );
            INSERT INTO student_accounts
                (id,student_no,name,created_at,user_id,user_generation)
            VALUES (1,'20260001','统一用户','2026-12-28T00:00:00Z','u_legacy','g_1');
            """
        )
    owner = SimpleNamespace(
        data={}, key_index=None, root=tmp_path / "extensions-json", seq=0,
        last_checkpoint=0,
    )
    transaction = extension_state.Transaction(owner)
    token = extension_state._active.set(transaction)
    subject = extension_state.subject_key("student", 1)
    try:
        yield transaction, subject, owner
    finally:
        extension_state._active.reset(token)


def test_sql_deletion_keeps_tombstone_alias_for_purge(lifecycle_state):
    transaction, subject, owner = lifecycle_state
    alias = "user:u_legacy:g_1"
    transaction.put("subjects/" + alias + "/memoryAgent/fillTasks/job", {"subjectKey": alias})
    transaction.put("receipts/legacy", {"subjectKey": alias})
    transaction.put("bindings/legacy", {"subjectKey": alias, "status": "active", "generation": "b1"})
    transaction.put("bindCodes/legacy", {"issuedBy": alias, "subjectKey": subject})

    summary = extension_migration.deletion_summary("student", 1)
    assert summary["counts"]["subjects"] == 1

    extension_migration.freeze_subject("student", 1)
    tombstone = transaction.get("deletions/" + subject)
    assert tombstone["aliases"] == sorted([alias, subject])
    assert transaction.get("bindings/legacy")["status"] == "revoked"
    assert transaction.get("bindCodes/legacy") is None

    with closing(get_connection()) as connection, connection:
        connection.execute("DELETE FROM student_accounts WHERE id=1")

    extension_migration.purge_subject(subject)
    assert "subjects/" + alias + "/memoryAgent/fillTasks/job" not in owner.data | transaction.changes
    assert transaction.get("receipts/legacy") is None
    assert transaction.get("bindings/legacy") is None
    assert transaction.get("deletions/" + subject)["status"] == "purged"


def test_projection_purge_uses_aliases_from_tombstone(lifecycle_state):
    transaction, subject, _ = lifecycle_state
    alias = "user:u_legacy:g_1"
    transaction.put("deletions/" + subject, {"status": "purged", "aliases": [subject, alias]})
    store = object.__new__(extension_state.JournalStore)
    store.data = {
        "deletions/" + subject: {"status": "purged", "aliases": [subject, alias]},
        "subjects/" + alias + "/memoryAgent/receipts/old": {"subjectKey": alias},
        "outbox/old": {"subjectKey": alias},
        "subjects/student:99:other/memoryAgent/receipts/keep": {"subjectKey": "student:99:other"},
    }

    with closing(get_connection()) as connection, connection:
        connection.execute("DELETE FROM student_accounts WHERE id=1")
    token = extension_state._active.set(None)
    try:
        store._purge_projection(subject)
    finally:
        extension_state._active.reset(token)

    assert "subjects/" + alias + "/memoryAgent/receipts/old" not in store.data
    assert "outbox/old" not in store.data
    assert "subjects/student:99:other/memoryAgent/receipts/keep" in store.data


def test_maintenance_does_not_create_alias_tombstone(lifecycle_state):
    transaction, subject, _ = lifecycle_state
    alias = "user:u_legacy:g_1"
    transaction.put("subjects/" + alias + "/memoryAgent/legacy", {"subjectKey": alias})

    extension_migration.maintenance()

    assert transaction.get("deletions/" + alias) is None
    assert transaction.get("deletions/" + subject) is None
