"""Private, expiring self-report and human-support records; no companion-memory links."""

import sqlite3
from datetime import UTC, datetime


def migrate_psychology(connection: sqlite3.Connection) -> None:
    migration_id = "20261105_private_psychology_support"
    if connection.execute("SELECT 1 FROM schema_migrations WHERE id=?", (migration_id,)).fetchone():
        return
    connection.commit()
    connection.execute("BEGIN IMMEDIATE")
    connection.execute("""
        CREATE TABLE psychology_sessions (
            id TEXT PRIMARY KEY,
            account_id INTEGER NOT NULL REFERENCES student_accounts(id) ON DELETE CASCADE,
            scale_id TEXT NOT NULL, scale_version TEXT NOT NULL, scale_fingerprint TEXT NOT NULL,
            status TEXT NOT NULL CHECK(status IN ('in_progress','completed','deleted','expired')),
            payload_encrypted TEXT,
            submit_request_key TEXT,
            created_at TEXT NOT NULL, completed_at TEXT, expires_at TEXT NOT NULL
        )
    """)
    connection.execute("CREATE INDEX idx_psychology_sessions_student ON psychology_sessions(account_id,created_at DESC)")
    connection.execute("""
        CREATE TABLE psychology_support_requests (
            id TEXT PRIMARY KEY,
            account_id INTEGER NOT NULL REFERENCES student_accounts(id) ON DELETE CASCADE,
            status TEXT NOT NULL CHECK(status IN ('pending','accepted','contacted','closed','withdrawn','expired')),
            payload_encrypted TEXT,
            request_key TEXT NOT NULL,
            version INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL, expires_at TEXT NOT NULL,
            UNIQUE(account_id,request_key)
        )
    """)
    connection.execute("CREATE INDEX idx_psychology_support_status ON psychology_support_requests(status,created_at)")
    connection.execute("""
        CREATE TABLE psychology_audit_events (
            id TEXT PRIMARY KEY,
            account_id INTEGER NOT NULL REFERENCES student_accounts(id) ON DELETE CASCADE,
            record_id TEXT NOT NULL,
            record_type TEXT NOT NULL CHECK(record_type IN ('session','request')),
            actor_role TEXT NOT NULL CHECK(actor_role IN ('student','staff','system')),
            actor_id INTEGER,
            status TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
    """)
    connection.execute("INSERT INTO schema_migrations(id,applied_at) VALUES (?,?)",
                       (migration_id, datetime.now(UTC).isoformat()))
    connection.commit()
