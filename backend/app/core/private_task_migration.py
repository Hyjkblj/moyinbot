"""Extend the existing workflow records for user-owned, single-node tasks."""

import re
from contextlib import closing

from app.core.database import get_connection
from app.services.security import utc_now_iso

MIGRATION_ID = "unified_private_tasks_v1"

COLUMNS = {
    "flows": (
        "authoring_mode TEXT NOT NULL DEFAULT 'legacy' CHECK (authoring_mode IN ('legacy','simple'))",
        "publisher_user_id TEXT",
        "publisher_user_generation TEXT CHECK (authoring_mode = 'legacy' OR "
        "(publisher_user_id IS NOT NULL AND publisher_user_generation IS NOT NULL))",
        "visibility TEXT NOT NULL DEFAULT 'private' CHECK (visibility IN ('private','organization','authenticated'))",
        "acl_revision INTEGER NOT NULL DEFAULT 1 CHECK (acl_revision > 0)",
        "recipient_revision INTEGER NOT NULL DEFAULT 0 CHECK (recipient_revision >= 0)",
        "draft_revision INTEGER NOT NULL DEFAULT 1 CHECK (draft_revision > 0)",
        "closure_reason TEXT",
    ),
    "flow_versions": ("published_by_user_id TEXT", "published_by_user_generation TEXT"),
    "flow_roster_entries": (
        "receiver_user_id TEXT",
        "receiver_user_generation TEXT",
        "binding_state TEXT NOT NULL DEFAULT 'legacy' CHECK ("
        "(binding_state = 'legacy' AND student_no IS NOT NULL "
        "AND receiver_user_id IS NULL AND receiver_user_generation IS NULL) OR "
        "(binding_state = 'bound' AND student_no IS NULL "
        "AND receiver_user_id IS NOT NULL AND receiver_user_generation IS NOT NULL))",
        "assignment_revision INTEGER NOT NULL DEFAULT 1 CHECK (assignment_revision > 0)",
        "received_at TEXT",
    ),
    "flow_instances": (
        "receiver_user_id TEXT",
        "receiver_user_generation TEXT",
        "assignment_id INTEGER REFERENCES flow_roster_entries(id) ON DELETE RESTRICT CHECK ("
        "(student_account_id IS NOT NULL AND assignment_id IS NULL "
        "AND receiver_user_id IS NULL AND receiver_user_generation IS NULL) OR "
        "(student_account_id IS NULL AND assignment_id IS NOT NULL "
        "AND receiver_user_id IS NOT NULL AND receiver_user_generation IS NOT NULL))",
    ),
    "node_submissions": (
        "acceptance_kind TEXT NOT NULL DEFAULT 'legacy' "
        "CHECK (acceptance_kind IN ('legacy','self_submitted','business_approved'))",
        "result_disclosure_json TEXT NOT NULL DEFAULT '{}'",
    ),
}

INDEXES = (
    "CREATE UNIQUE INDEX idx_assignment_user ON flow_roster_entries"
    "(flow_id, receiver_user_id, receiver_user_generation) WHERE binding_state = 'bound'",
    "CREATE UNIQUE INDEX idx_instance_receiver ON flow_instances"
    "(flow_version_id, receiver_user_id, receiver_user_generation) WHERE assignment_id IS NOT NULL",
    "CREATE INDEX idx_received_tasks ON flow_roster_entries"
    "(receiver_user_id, receiver_user_generation, status, received_at, id) WHERE binding_state = 'bound'",
    "CREATE INDEX idx_published_tasks ON flows"
    "(publisher_user_id, publisher_user_generation, created_at, id) WHERE authoring_mode = 'simple'",
    "CREATE INDEX idx_private_instance_assignment ON flow_instances(assignment_id) WHERE assignment_id IS NOT NULL",
    "CREATE UNIQUE INDEX idx_unified_operation ON audit_logs(entity_id)"
    " WHERE action = 'unified_operation_committed' AND entity_type = 'user_operation'",
    "CREATE UNIQUE INDEX idx_unified_task_event ON audit_logs(entity_id) WHERE entity_type = 'unified_task_event'",
)

# SQLite INTEGER PRIMARY KEY can allocate a fresh row when inserted with NULL.
# The existing student graph triggers must only receive actual student account IDs.
GRAPH_INSERT = re.compile(
    r"(INSERT OR IGNORE INTO student_memory_graph_revisions\(student_account_id\)\s+)"
    r"(SELECT\b[^;]+|VALUES\((?:NEW|OLD)\.student_account_id\));",
    re.IGNORECASE,
)


def _nullable_column(connection, table: str, column: str, datatype: str) -> None:
    original = connection.execute(
        "SELECT sql FROM sqlite_schema WHERE type='table' AND name=?", (table,),
    ).fetchone()["sql"]
    temporary = f"{table}_unified_migration"
    statement, table_count = re.subn(
        rf'^CREATE TABLE\s+(?:IF NOT EXISTS\s+)?(?:"{table}"|{table})(?=\s|\()',
        f'CREATE TABLE "{temporary}"', original, count=1, flags=re.IGNORECASE,
    )
    statement, column_count = re.subn(
        rf"(\b{column}\s+{datatype})\s+NOT NULL\b", r"\1", statement, count=1, flags=re.IGNORECASE,
    )
    if table_count != 1 or column_count != 1:
        raise RuntimeError(f"统一任务迁移无法识别 {table}.{column} 的结构")
    index_sql = [row["sql"] for row in connection.execute(
        "SELECT sql FROM sqlite_schema WHERE type='index' AND tbl_name=? AND sql IS NOT NULL", (table,),
    )]
    columns = ", ".join(
        '"' + row["name"].replace('"', '""') + '"'
        for row in connection.execute(f'PRAGMA table_info("{table}")')
    )
    sequence = None
    if "AUTOINCREMENT" in original.upper():
        sequence = connection.execute("SELECT seq FROM sqlite_sequence WHERE name=?", (table,)).fetchone()
    connection.execute(statement)
    connection.execute(f'INSERT INTO "{temporary}" ({columns}) SELECT {columns} FROM "{table}"')
    connection.execute(f'DROP TABLE "{table}"')
    connection.execute(f'ALTER TABLE "{temporary}" RENAME TO "{table}"')
    if sequence is not None:
        connection.execute("DELETE FROM sqlite_sequence WHERE name=?", (table,))
        connection.execute("INSERT INTO sqlite_sequence(name, seq) VALUES (?, ?)", (table, sequence["seq"]))
    for statement in index_sql:
        connection.execute(statement)


def _guard_student_graph_triggers(connection) -> None:
    def keep_non_null(match):
        head, value = match.groups()
        if "AS graph_student" in value:
            return match[0]
        if value.startswith("VALUES"):
            value = f"SELECT {value[7:-1]} AS student_account_id"
        return (
            f"{head}SELECT graph_student.student_account_id FROM ({value}) AS graph_student "
            "WHERE graph_student.student_account_id IS NOT NULL;"
        )

    affected = connection.execute(
        "SELECT name,sql FROM sqlite_schema WHERE type='trigger' AND name GLOB 'memory_graph_*'",
    ).fetchall()
    for trigger in affected:
        before = trigger["sql"]
        after = GRAPH_INSERT.sub(keep_non_null, before)
        if after != before:
            name = trigger["name"].replace('"', '""')
            connection.execute(f'DROP TRIGGER "{name}"')
            connection.execute(after)


def migrate_private_tasks() -> None:
    with closing(get_connection()) as connection:
        # Rebuilding parents requires foreign keys off on this dedicated connection.
        # References and side effects are checked before the transaction commits.
        connection.execute("PRAGMA foreign_keys=OFF")
        connection.execute("PRAGMA legacy_alter_table=ON")
        with connection:
            connection.execute("BEGIN IMMEDIATE")
            applied = connection.execute("SELECT 1 FROM schema_migrations WHERE id=?", (MIGRATION_ID,)).fetchone()
            if applied is None:
                triggers = connection.execute(
                    "SELECT name,sql FROM sqlite_schema WHERE type='trigger' AND sql IS NOT NULL",
                ).fetchall()
                for trigger in triggers:
                    name = trigger["name"].replace('"', '""')
                    connection.execute(f'DROP TRIGGER "{name}"')
                _nullable_column(connection, "flow_roster_entries", "student_no", "TEXT")
                _nullable_column(connection, "flow_instances", "student_account_id", "INTEGER")
                for table, definitions in COLUMNS.items():
                    for definition in definitions:
                        connection.execute(f'ALTER TABLE "{table}" ADD COLUMN {definition}')
                for statement in INDEXES:
                    connection.execute(statement)
                for trigger in triggers:
                    connection.execute(trigger["sql"])
                if connection.execute("PRAGMA foreign_key_check").fetchone():
                    raise RuntimeError("统一任务迁移后外键校验失败")
                connection.execute(
                    "INSERT INTO schema_migrations(id,applied_at) VALUES (?,?)", (MIGRATION_ID, utc_now_iso()),
                )
            # The legacy initializer can reinstall its own triggers at every startup.
            _guard_student_graph_triggers(connection)
