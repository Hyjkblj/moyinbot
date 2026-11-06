"""Upgrades must preserve unrelated data and a usable pre-removal snapshot."""

import asyncio
import sqlite3
from contextlib import closing

import httpx
import pytest
from pydantic import ValidationError

from app.core.config import RETIRED_PSYCHOLOGY_SETTINGS, Settings, SuperAdminConfig, settings
from app.core.database import get_connection, initialize_database
from app.core.psychology_removal_migration import (
    MIGRATION_ID,
    RETIRED_TABLES,
    remove_psychology_workflows,
)
from app.main import app
from app.services.bot_integration import BotSsoError, _safe_redirect_path

LEGACY_MIGRATION_ID = "20261105_private_psychology_support"


def _tables(connection):
    return {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}


@pytest.fixture(params=["DELETE", "WAL"])
def legacy_database(tmp_path, request):
    path = tmp_path / "legacy.db"
    with closing(sqlite3.connect(path)) as connection:
        connection.execute(f"PRAGMA journal_mode={request.param}")
        connection.execute("PRAGMA foreign_keys=ON")
        connection.executescript("""
            CREATE TABLE schema_migrations(id TEXT PRIMARY KEY, applied_at TEXT NOT NULL);
            CREATE TABLE student_accounts(id INTEGER PRIMARY KEY, name TEXT);
            INSERT INTO student_accounts VALUES (1, 'Student');
            CREATE TABLE student_memory(id TEXT PRIMARY KEY, account_id INTEGER, content TEXT);
            INSERT INTO student_memory VALUES ('memory-1', 1, 'keep memory');
            CREATE TABLE notification_preferences(account_id INTEGER PRIMARY KEY, enabled INTEGER);
            INSERT INTO notification_preferences VALUES (1, 1);
            CREATE TABLE bot_outbox(id TEXT PRIMARY KEY, account_id INTEGER, status TEXT);
            INSERT INTO bot_outbox VALUES ('event-1', 1, 'pending');
        """)
        connection.execute(
            "INSERT INTO schema_migrations VALUES (?, '2026-11-05')", (LEGACY_MIGRATION_ID,)
        )
        for table in RETIRED_TABLES:
            connection.execute(f"""
                CREATE TABLE {table} (
                    id TEXT PRIMARY KEY,
                    account_id INTEGER REFERENCES student_accounts(id) ON DELETE CASCADE,
                    payload_encrypted TEXT
                )
            """)
            connection.execute(f"INSERT INTO {table} VALUES ('legacy-1', 1, 'encrypted-fixture')")
        connection.commit()
        yield connection, path


def test_legacy_upgrade_backs_up_and_preserves_unrelated_data(legacy_database):
    connection, path = legacy_database
    preserved = ("student_accounts", "student_memory", "notification_preferences", "bot_outbox")
    original = {table: connection.execute(f"SELECT * FROM {table}").fetchall() for table in preserved}
    remove_psychology_workflows(connection)
    assert not set(RETIRED_TABLES).intersection(_tables(connection))
    for table in preserved:
        assert connection.execute(f"SELECT * FROM {table}").fetchall() == original[table]
    assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
    assert connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert connection.execute(
        "SELECT count(*) FROM schema_migrations WHERE id IN (?, ?)",
        (LEGACY_MIGRATION_ID, MIGRATION_ID),
    ).fetchone()[0] == 2
    backups = list((path.parent / "backups").glob("*.db"))
    assert len(backups) == 1
    with closing(sqlite3.connect(backups[0])) as backup:
        assert set(RETIRED_TABLES).issubset(_tables(backup))
        for table in RETIRED_TABLES:
            assert backup.execute(f"SELECT payload_encrypted FROM {table}").fetchone()[0] == "encrypted-fixture"
        for table in preserved:
            assert backup.execute(f"SELECT * FROM {table}").fetchall() == original[table]
        assert backup.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert backup.execute("SELECT 1 FROM schema_migrations WHERE id=?", (MIGRATION_ID,)).fetchone() is None
    remove_psychology_workflows(connection)
    assert list((path.parent / "backups").glob("*.db")) == backups


@pytest.mark.parametrize("dependency", [
    "CREATE TABLE external_link(id TEXT REFERENCES psychology_sessions(id) ON DELETE CASCADE)",
    "CREATE VIEW external_results AS SELECT id FROM psychology_support_requests",
    ("CREATE TRIGGER external_audit AFTER INSERT ON student_accounts "
     "BEGIN DELETE FROM psychology_audit_events; END"),
])
def test_external_dependency_blocks_removal(legacy_database, dependency):
    connection, path = legacy_database
    connection.execute(dependency)
    connection.commit()
    with pytest.raises(RuntimeError, match="Cannot remove psychology tables"):
        remove_psychology_workflows(connection)
    assert set(RETIRED_TABLES).issubset(_tables(connection))
    assert connection.execute("SELECT 1 FROM schema_migrations WHERE id=?", (MIGRATION_ID,)).fetchone() is None
    assert not (path.parent / "backups").exists()


def test_backup_failure_keeps_legacy_records(legacy_database, monkeypatch):
    connection, _ = legacy_database

    def fail_backup(_):
        raise OSError("backup disk full")

    monkeypatch.setattr(
        "app.core.psychology_removal_migration._backup_before_removal", fail_backup
    )
    with pytest.raises(OSError, match="backup disk full"):
        remove_psychology_workflows(connection)
    for table in RETIRED_TABLES:
        assert connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 1
    assert not connection.in_transaction


def test_fresh_initialization_never_creates_retired_tables(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "database_path", str(tmp_path / "fresh.db"))
    monkeypatch.setattr(settings, "super_admins", [
        SuperAdminConfig(name="Test admin", account="00001", password="Pass1234")
    ])
    initialize_database()
    initialize_database()
    with closing(get_connection()) as connection:
        tables = _tables(connection)
        assert not set(RETIRED_TABLES).intersection(tables)
        assert {
            "student_memory", "student_affect_state", "personality_events",
            "student_interaction_profiles", "student_reflections",
            "notification_preferences", "bot_outbox", "wecom_identity_bindings",
            "flows", "student_accounts",
        }.issubset(tables)
        assert connection.execute("SELECT count(*) FROM schema_migrations WHERE id=?", (MIGRATION_ID,)).fetchone()[0] == 1
    assert not (tmp_path / "backups").exists()


def test_legacy_dotenv_is_ignored_without_relaxing_other_validation(tmp_path):
    env = tmp_path / "legacy.env"
    env.write_text("\n".join(f"{key.upper()}=retired-unparsed-value" for key in RETIRED_PSYCHOLOGY_SETTINGS), encoding="utf-8")
    config = Settings(_env_file=env)
    assert all(not hasattr(config, key) for key in RETIRED_PSYCHOLOGY_SETTINGS)
    env.write_text("UNKNOWN_SETTING_FROM_TYPO=bad\n", encoding="utf-8")
    with pytest.raises(ValidationError):
        Settings(_env_file=env)


def test_retired_api_routes_are_not_exposed():
    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            for prefix in ("/api/student/psychology", "/api/bot/student/psychology"):
                for method, suffix in (
                    ("GET", "/catalog"), ("GET", "/scales/scale"),
                    ("POST", "/sessions"), ("POST", "/sessions/session/submit"),
                    ("GET", "/results"), ("DELETE", "/results/result"),
                    ("GET", "/requests"), ("POST", "/requests"),
                    ("DELETE", "/requests/request"),
                ):
                    response = await client.request(method, prefix + suffix)
                    assert response.status_code == 404, (method, prefix + suffix)
            for method, suffix in (("GET", ""), ("PUT", "/request")):
                response = await client.request(method, "/api/psychology-support/requests" + suffix)
                assert response.status_code == 404

    asyncio.run(run())
    with pytest.raises(BotSsoError):
        _safe_redirect_path("/student/support", "student")
