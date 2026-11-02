"""Upgrade an earlier prototype database without retaining unbound SSO tokens."""

from app.core.config import SuperAdminConfig, settings
from app.core.database import get_connection, initialize_database
from app.services.bot_integration import (
    consume_bind_code,
    consume_sso_token,
    create_bind_code,
    create_sso_token,
    resolve_binding,
)


def test_legacy_sso_upgrade_preserves_binding_and_is_idempotent(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "database_path", str(tmp_path / "legacy.db"))
    monkeypatch.setattr(
        settings,
        "super_admins",
        [SuperAdminConfig(name="admin", account="00001", password="Pass1234")],
    )
    initialize_database()
    code, _ = create_bind_code(account_role="teacher", account_id=1, created_by_teacher_id=1)
    identity = consume_bind_code(
        code=code, corp_id="corp", platform="wecom", wecom_user_id="teacher"
    )
    with get_connection() as connection:
        connection.execute("DROP TABLE bot_sso_tokens")
        connection.execute(
            """CREATE TABLE bot_sso_tokens (
                id TEXT PRIMARY KEY, token_hash TEXT NOT NULL UNIQUE, account_role TEXT NOT NULL,
                account_id INTEGER NOT NULL, redirect_path TEXT NOT NULL, expires_at TEXT NOT NULL,
                used_at TEXT, created_at TEXT NOT NULL)"""
        )
        connection.execute(
            "INSERT INTO bot_sso_tokens VALUES ('legacy','old-hash','teacher',1,'/academic-flow',"
            "'2099-01-01T00:00:00+00:00',NULL,'2026-10-31T00:00:00+00:00')"
        )
    initialize_database()
    with get_connection() as connection:
        assert "binding_id" in {
            row["name"] for row in connection.execute("PRAGMA table_info(bot_sso_tokens)")
        }
        assert connection.execute("SELECT COUNT(*) FROM bot_sso_tokens").fetchone()[0] == 0
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
    assert (
        resolve_binding(corp_id="corp", platform="wecom", wecom_user_id="teacher")["bindingId"]
        == identity["bindingId"]
    )
    token, _ = create_sso_token(
        account_role="teacher",
        account_id=1,
        binding_id=identity["bindingId"],
        redirect_path="/academic-flow",
    )
    initialize_database()
    assert consume_sso_token(token)["accountId"] == 1
