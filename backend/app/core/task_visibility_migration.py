"""Extend unified tasks with organization scopes and a catalog revision."""

from contextlib import closing

from app.core.database import get_connection
from app.services.security import utc_now_iso

MIGRATION_ID = "unified_task_visibility_v1"


def migrate_task_visibility() -> None:
    with closing(get_connection()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM schema_migrations WHERE id=?", (MIGRATION_ID,)).fetchone():
            return
        db.execute("""ALTER TABLE flows ADD COLUMN visibility_org_ids_json TEXT NOT NULL DEFAULT '[]'
                      CHECK (json_valid(visibility_org_ids_json) AND json_type(visibility_org_ids_json)='array')""")
        db.execute("""ALTER TABLE flows ADD COLUMN include_descendants INTEGER NOT NULL DEFAULT 0
                      CHECK (include_descendants IN (0,1))""")
        db.execute("ALTER TABLE flow_roster_entries ADD COLUMN source_json TEXT NOT NULL DEFAULT '{}'")
        db.execute("""CREATE TABLE unified_task_catalog (
                          id INTEGER PRIMARY KEY CHECK (id=1),
                          revision INTEGER NOT NULL CHECK (revision>=0)
                      )""")
        db.execute("INSERT INTO unified_task_catalog(id,revision) VALUES (1,0)")
        # Every change to discovery, including deletion through account cleanup, invalidates cursors.
        for operation, scope in (
            ("INSERT", "NEW.authoring_mode='simple'"),
            ("UPDATE", "OLD.authoring_mode='simple' OR NEW.authoring_mode='simple'"),
            ("DELETE", "OLD.authoring_mode='simple'"),
        ):
            db.execute(f"""CREATE TRIGGER unified_task_catalog_{operation.lower()} AFTER {operation} ON flows
                           WHEN {scope}
                           BEGIN
                               UPDATE unified_task_catalog SET revision=revision+1 WHERE id=1;
                           END""")
        db.execute("""CREATE INDEX idx_visible_tasks ON flows(created_at,id)
                      WHERE authoring_mode='simple' AND kind='normal' AND status='published'""")
        db.execute("INSERT INTO schema_migrations(id,applied_at) VALUES (?,?)", (MIGRATION_ID, utc_now_iso()))
