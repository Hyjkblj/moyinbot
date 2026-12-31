"""Idempotent business receipt for student consistency confirmations."""
from app.core.database import get_connection

MIGRATION_ID = "20261211_memory_consistency_v3"
SCHEMA = """
CREATE TABLE IF NOT EXISTS memory_consistency_confirmations (
    id TEXT PRIMARY KEY,
    student_account_id INTEGER REFERENCES student_accounts(id) ON DELETE CASCADE,
    user_id TEXT,
    user_generation TEXT,
    assignment_revision INTEGER,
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
    UNIQUE(student_account_id, node_instance_id, operation_id),
    CHECK ((user_id IS NULL) = (user_generation IS NULL)),
    CHECK (student_account_id IS NOT NULL OR user_id IS NOT NULL)
);
"""


def ensure_confirmations() -> None:
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        table = connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='memory_consistency_confirmations'"
        ).fetchone()
        if table is None:
            connection.execute(SCHEMA)
        else:
            columns = {row["name"]: row for row in connection.execute(
                "PRAGMA table_info(memory_consistency_confirmations)"
            )}
            if "user_id" not in columns or columns["student_account_id"]["notnull"]:
                connection.execute("ALTER TABLE memory_consistency_confirmations RENAME TO memory_consistency_confirmations__legacy")
                # executescript implicitly commits the preceding rename. Keep
                # the rebuild and copy atomic so an error preserves old receipts.
                connection.execute(SCHEMA)
                connection.execute(
                    """INSERT INTO memory_consistency_confirmations
                       (id,student_account_id,user_id,user_generation,assignment_revision,subject_generation,
                        node_instance_id,submission_id,attempt_no,operation_id,request_hash,target_fingerprint,
                        conflict_fingerprint,items_json,receipt_json,session_captured_at,created_at)
                       SELECT c.id,c.student_account_id,a.user_id,a.user_generation,
                              (SELECT r.assignment_revision FROM node_instances n
                                JOIN flow_instances i ON i.id=n.flow_instance_id
                                JOIN flow_roster_entries r ON r.id=i.assignment_id
                               WHERE n.id=c.node_instance_id),
                              c.subject_generation,c.node_instance_id,c.submission_id,c.attempt_no,
                              c.operation_id,c.request_hash,c.target_fingerprint,c.conflict_fingerprint,
                              c.items_json,c.receipt_json,c.session_captured_at,c.created_at
                         FROM memory_consistency_confirmations__legacy c
                         LEFT JOIN student_accounts a ON a.id=c.student_account_id"""
                )
                connection.execute("DROP TABLE memory_consistency_confirmations__legacy")
        connection.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_memory_consistency_confirmation_user_operation "
            "ON memory_consistency_confirmations(user_id,user_generation,node_instance_id,operation_id) "
            "WHERE user_id IS NOT NULL AND user_generation IS NOT NULL"
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_memory_consistency_confirmation_submission "
            "ON memory_consistency_confirmations(submission_id,node_instance_id)"
        )
        connection.execute("INSERT OR IGNORE INTO schema_migrations (id, applied_at) VALUES (?, datetime('now'))",
                           (MIGRATION_ID,))
