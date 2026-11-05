"""Upgrade frozen progress records without losing the rules-v1 history."""

import sqlite3
from datetime import UTC, datetime


def migrate_progress_cache(connection: sqlite3.Connection) -> None:
    migration_id = "20261105_student_progress_cache_v2"
    if connection.execute(
        "SELECT 1 FROM schema_migrations WHERE id = ?", (migration_id,)
    ).fetchone():
        return
    connection.execute("BEGIN IMMEDIATE")
    # not_started belongs to a published version and has no runtime instance.
    connection.execute("""CREATE TABLE student_progress_snapshots_v2 (
        id TEXT PRIMARY KEY, snapshot_key TEXT NOT NULL UNIQUE,
        account_id INTEGER NOT NULL REFERENCES student_accounts(id) ON DELETE CASCADE,
        flow_instance_id TEXT REFERENCES flow_instances(id) ON DELETE CASCADE,
        flow_version_id TEXT NOT NULL REFERENCES flow_versions(id) ON DELETE CASCADE,
        as_of TEXT NOT NULL,
        completed_required INTEGER NOT NULL CHECK(completed_required >= 0),
        total_required INTEGER NOT NULL CHECK(total_required >= 0),
        remaining_required INTEGER NOT NULL CHECK(remaining_required >= 0),
        pace_7d REAL NOT NULL DEFAULT 0 CHECK(pace_7d >= 0),
        pace_30d REAL NOT NULL DEFAULT 0 CHECK(pace_30d >= 0),
        median_submit_hours REAL, overdue_hours REAL NOT NULL DEFAULT 0 CHECK(overdue_hours >= 0),
        rejection_rate REAL NOT NULL DEFAULT 0 CHECK(rejection_rate BETWEEN 0 AND 1),
        last_active_at TEXT, predicted_finish_at TEXT,
        completion_probability REAL CHECK(completion_probability IS NULL OR completion_probability BETWEEN 0 AND 1),
        confidence_interval_json TEXT NOT NULL DEFAULT '{}',
        model_version TEXT NOT NULL, evidence_json TEXT NOT NULL DEFAULT '{}',
        created_at TEXT NOT NULL, payload_json TEXT
    )""")
    columns = [
        row["name"] for row in connection.execute("PRAGMA table_info(student_progress_snapshots)")
    ]
    names = ", ".join(columns)
    connection.execute(
        f"INSERT INTO student_progress_snapshots_v2 ({names}) SELECT {names} FROM student_progress_snapshots"
    )
    connection.execute("DROP TABLE student_progress_snapshots")
    connection.execute(
        "ALTER TABLE student_progress_snapshots_v2 RENAME TO student_progress_snapshots"
    )
    connection.execute("""CREATE INDEX idx_student_progress_account_as_of
        ON student_progress_snapshots(account_id, as_of DESC)""")
    connection.execute("""CREATE INDEX idx_student_progress_instance_as_of
        ON student_progress_snapshots(flow_instance_id, as_of DESC)""")
    connection.execute("""CREATE INDEX idx_student_progress_version_model
        ON student_progress_snapshots(account_id, flow_version_id, model_version, as_of DESC)""")
    connection.execute(
        "ALTER TABLE student_risk_assessments ADD COLUMN source_refs_json TEXT NOT NULL DEFAULT '[]'"
    )
    connection.execute("""CREATE INDEX IF NOT EXISTS idx_student_risk_scope_model_account_time
        ON student_risk_assessments(scope_owner_id, source_model_version, account_id, as_of DESC)""")
    connection.execute("""CREATE TABLE student_progress_refresh_state (
        id INTEGER PRIMARY KEY CHECK(id = 1), after_account_id INTEGER NOT NULL DEFAULT 0,
        completed_at TEXT, updated_at TEXT NOT NULL
    )""")
    connection.execute(
        "INSERT INTO schema_migrations(id, applied_at) VALUES (?, ?)",
        (migration_id, datetime.now(UTC).isoformat()),
    )
    connection.commit()
