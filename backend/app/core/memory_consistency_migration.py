"""Idempotent business receipt for student consistency confirmations."""
from app.core.database import get_connection

MIGRATION_ID = "20261211_memory_consistency_v3"
SCHEMA = """
CREATE TABLE IF NOT EXISTS memory_consistency_confirmations (
    id TEXT PRIMARY KEY,
    student_account_id INTEGER NOT NULL REFERENCES student_accounts(id) ON DELETE CASCADE,
    subject_generation TEXT NOT NULL,
    node_instance_id TEXT NOT NULL REFERENCES node_instances(id) ON DELETE CASCADE,
    submission_id TEXT NOT NULL REFERENCES node_submissions(id) ON DELETE CASCADE,
    attempt_no INTEGER NOT NULL,
    operation_id TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    target_fingerprint TEXT NOT NULL,
    conflict_fingerprint TEXT NOT NULL,
    items_json TEXT NOT NULL,
    receipt_json TEXT NOT NULL,
    session_captured_at TEXT,
    created_at TEXT NOT NULL,
    UNIQUE(student_account_id, node_instance_id, operation_id)
);
"""


def ensure_confirmations() -> None:
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        connection.executescript(SCHEMA)
        connection.execute("INSERT OR IGNORE INTO schema_migrations (id, applied_at) VALUES (?, datetime('now'))",
                           (MIGRATION_ID,))
