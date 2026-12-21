"""Add generation-scoped drive ownership and durable OSS operation records."""

from contextlib import closing

from app.core.database import get_connection
from app.core.private_task_migration import _nullable_column
from app.services.security import utc_now_iso

MIGRATION_ID = "unified_drive_v1"

SCHEMA = (
    """CREATE INDEX idx_drive_user ON teacher_drive_files
       (owner_user_id, owner_user_generation, state, created_at, id)""",
    """CREATE TABLE task_file_snapshots (
        id TEXT PRIMARY KEY,
        flow_id TEXT NOT NULL REFERENCES flows(id),
        flow_version_id TEXT REFERENCES flow_versions(id),
        node_instance_id TEXT REFERENCES node_instances(id),
        submission_id TEXT REFERENCES node_submissions(id),
        original_name TEXT NOT NULL,
        content_type TEXT NOT NULL,
        size_bytes INTEGER NOT NULL CHECK(size_bytes >= 0),
        storage_key TEXT NOT NULL UNIQUE,
        sha256 TEXT,
        etag TEXT,
        created_at TEXT NOT NULL,
        CHECK (node_instance_id IS NOT NULL OR submission_id IS NULL),
        CHECK (node_instance_id IS NULL OR flow_version_id IS NOT NULL)
    )""",
    "CREATE INDEX idx_task_files_flow ON task_file_snapshots(flow_id, flow_version_id) WHERE node_instance_id IS NULL",
    "CREATE INDEX idx_task_files_node ON task_file_snapshots(node_instance_id, submission_id)",
    """CREATE TABLE user_file_operations (
        id TEXT PRIMARY KEY,
        request_key TEXT NOT NULL UNIQUE,
        request_hash TEXT NOT NULL,
        actor_id TEXT NOT NULL,
        actor_generation TEXT NOT NULL,
        teacher_id INTEGER,
        teacher_created_at TEXT,
        actor_json TEXT NOT NULL,
        kind TEXT NOT NULL CHECK(kind IN ('upload','import','asset','submission','delete_drive','delete_task')),
        file_id TEXT NOT NULL,
        flow_id TEXT,
        node_instance_id TEXT,
        storage_key TEXT NOT NULL,
        size_bytes INTEGER NOT NULL CHECK(size_bytes >= 0),
        command_json TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','discarding','ready','failed')),
        error_code TEXT,
        lease_token TEXT,
        purge_on_finish INTEGER NOT NULL DEFAULT 0,
        available_at TEXT NOT NULL,
        created_at TEXT NOT NULL
    )""",
    "CREATE INDEX idx_file_ops_available ON user_file_operations(available_at, id) WHERE status IN ('pending','discarding')",
    "CREATE INDEX idx_file_ops_user ON user_file_operations(actor_id, actor_generation, status)",
    "CREATE INDEX idx_file_ops_teacher ON user_file_operations(teacher_id, teacher_created_at, status)",
    "CREATE INDEX idx_file_ops_flow ON user_file_operations(flow_id)",
    "CREATE INDEX idx_file_ops_node ON user_file_operations(node_instance_id)",
)


def migrate_drive() -> None:
    with closing(get_connection()) as connection:
        connection.execute("PRAGMA foreign_keys=OFF")
        connection.execute("PRAGMA legacy_alter_table=ON")
        with connection:
            connection.execute("BEGIN IMMEDIATE")
            if connection.execute("SELECT 1 FROM schema_migrations WHERE id=?", (MIGRATION_ID,)).fetchone():
                return
            _nullable_column(connection, "teacher_drive_files", "owner_teacher_id", "INTEGER")
            for definition in (
                "owner_user_id TEXT",
                "owner_user_generation TEXT",
                "owner_account_created_at TEXT",
                "state TEXT NOT NULL DEFAULT 'ready' CHECK(state IN ('ready','deleting','deleted'))",
                "revision INTEGER NOT NULL DEFAULT 1",
                "sha256 TEXT",
                "etag TEXT",
                "source_json TEXT",
            ):
                connection.execute(f"ALTER TABLE teacher_drive_files ADD COLUMN {definition}")
            connection.execute(
                """UPDATE teacher_drive_files AS f SET
                   (owner_user_id, owner_user_generation, owner_account_created_at) =
                   (SELECT a.user_id, a.user_generation, a.created_at FROM teacher_accounts a
                    WHERE a.id=f.owner_teacher_id)"""
            )
            connection.execute(
                """CREATE TRIGGER init_legacy_drive_owner AFTER INSERT ON teacher_drive_files
                   WHEN NEW.owner_teacher_id IS NOT NULL AND NEW.owner_account_created_at IS NULL
                   BEGIN
                       UPDATE teacher_drive_files SET
                           (owner_user_id, owner_user_generation, owner_account_created_at) =
                           (SELECT user_id, user_generation, created_at FROM teacher_accounts
                            WHERE id=NEW.owner_teacher_id)
                       WHERE id=NEW.id;
                   END"""
            )
            for statement in SCHEMA:
                connection.execute(statement)
            if connection.execute("PRAGMA foreign_key_check").fetchone():
                raise RuntimeError("个人云盘迁移后外键校验失败")
            connection.execute(
                "INSERT INTO schema_migrations(id,applied_at) VALUES (?,?)", (MIGRATION_ID, utc_now_iso()),
            )
