"""Track delivery of schemaVersion 2 activity without duplicating business events."""

from contextlib import closing

from app.core.database import get_connection
from app.services.security import utc_now_iso

MIGRATION_ID = "unified_memory_timeline_v1"

_EVENT_COLUMNS = """
    json_extract({payload},'$.subjectUserId'),
    json_extract({payload},'$.subjectGeneration')
"""
_EVENT_FILTER = """
    {entity}='unified_task_event' AND json_extract(
        CASE WHEN json_valid({payload}) THEN {payload} END, '$.schemaVersion'
    )=2
"""


def migrate_unified_memory():
    with closing(get_connection()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM schema_migrations WHERE id=?", (MIGRATION_ID,)).fetchone():
            return
        db.execute("""CREATE TABLE unified_memory_event_delivery (
                          audit_id INTEGER PRIMARY KEY REFERENCES audit_logs(id) ON DELETE CASCADE,
                          user_id TEXT NOT NULL,
                          user_generation TEXT NOT NULL,
                          session_ref TEXT,
                          retry_at TEXT NOT NULL DEFAULT '',
                          attempts INTEGER NOT NULL DEFAULT 0 CHECK(attempts>=0)
                      )""")
        db.execute("""CREATE INDEX idx_unified_memory_user ON unified_memory_event_delivery(
                          user_id,user_generation,audit_id DESC
                      )""")
        db.execute("""CREATE INDEX idx_unified_memory_pending ON unified_memory_event_delivery(retry_at,audit_id)
                      WHERE session_ref IS NULL""")
        db.execute(f"""INSERT INTO unified_memory_event_delivery(audit_id,user_id,user_generation)
                       SELECT id,{_EVENT_COLUMNS.format(payload='after_data')}
                       FROM audit_logs
                       WHERE {_EVENT_FILTER.format(entity='entity_type', payload='after_data')}""")
        db.execute(f"""CREATE TRIGGER unified_memory_enqueue AFTER INSERT ON audit_logs
                       WHEN {_EVENT_FILTER.format(entity='NEW.entity_type', payload='NEW.after_data')}
                       BEGIN
                           INSERT INTO unified_memory_event_delivery(audit_id,user_id,user_generation)
                           VALUES (NEW.id,{_EVENT_COLUMNS.format(payload='NEW.after_data')});
                       END""")
        db.execute("INSERT INTO schema_migrations(id,applied_at) VALUES (?,?)", (MIGRATION_ID, utc_now_iso()))
