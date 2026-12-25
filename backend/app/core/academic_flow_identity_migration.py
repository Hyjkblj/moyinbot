"""Backfill workflow publishers from verified account anchors."""
from contextlib import closing

from app.core.database import get_connection

MIGRATION_ID = "academic_flow_publisher_identity_v1"
RECIPIENT_MIGRATION_ID = "academic_flow_recipient_identity_v1"
RECIPIENT_REPAIR_MIGRATION_ID = "academic_flow_recipient_identity_repair_v2"

# Student-authored flows already store the unified ID as owner_id.
# Older teacher-authored flows store an account ID. Its anchor must predate the flow.
CREATE_PUBLISHER_VIEW = """
CREATE VIEW academic_flow_publisher_candidates AS
WITH candidates AS (
SELECT f.id AS flow_id, a.user_id, a.user_generation
  FROM flows f JOIN student_accounts a ON a.user_id=f.owner_id
 WHERE f.kind='normal' AND f.authoring_mode='legacy' AND a.account_kind='normal'
   AND a.user_generation IS NOT NULL
UNION ALL
SELECT f.id AS flow_id, a.user_id, a.user_generation
  FROM flows f JOIN teacher_accounts a ON CAST(a.id AS TEXT)=f.owner_id
 WHERE f.kind='normal' AND f.authoring_mode='legacy'
   AND a.user_id IS NOT NULL AND a.user_generation IS NOT NULL
   AND julianday(f.created_at)>=julianday(a.created_at)
)
SELECT flow_id, user_id, user_generation FROM candidates GROUP BY flow_id HAVING COUNT(*)=1
"""

ATTACH_PUBLISHER = """
UPDATE flows SET (publisher_user_id, publisher_user_generation) = (
    SELECT p.user_id, p.user_generation FROM academic_flow_publisher_candidates p
    WHERE p.flow_id=flows.id
)
WHERE authoring_mode='legacy' AND kind='normal'
  AND publisher_user_id IS NULL AND publisher_user_generation IS NULL
"""

def migrate_academic_flow_publishers() -> None:
    with closing(get_connection()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM schema_migrations WHERE id=?", (MIGRATION_ID,)).fetchone():
            return
        columns = {row["name"] for row in db.execute("PRAGMA table_info(flows)")}
        if not {"authoring_mode", "publisher_user_id", "publisher_user_generation"} <= columns:
            return
        db.execute(CREATE_PUBLISHER_VIEW)
        db.execute(ATTACH_PUBLISHER + """
            AND EXISTS (SELECT 1 FROM academic_flow_publisher_candidates p WHERE p.flow_id=flows.id)
        """)
        db.execute(f"""
            CREATE TRIGGER academic_flow_attach_publisher AFTER INSERT ON flows
            WHEN NEW.kind='normal' AND NEW.authoring_mode='legacy'
            BEGIN {ATTACH_PUBLISHER} AND id=NEW.id; END
        """)
        for table in ("teacher_accounts", "student_accounts"):
            db.execute(f"""
                CREATE TRIGGER academic_flow_bind_{table} AFTER UPDATE OF user_id,user_generation ON {table}
                WHEN NEW.user_id IS NOT NULL AND NEW.user_generation IS NOT NULL
                BEGIN
                    {ATTACH_PUBLISHER}
                    AND id IN (
                        SELECT flow_id FROM academic_flow_publisher_candidates
                         WHERE user_id=NEW.user_id AND user_generation=NEW.user_generation
                    );
                END
            """)
        db.execute("INSERT INTO schema_migrations(id,applied_at) VALUES (?, CURRENT_TIMESTAMP)", (MIGRATION_ID,))


def migrate_bound_student_assignments() -> None:
    from app.repositories.flow_roster import bind_legacy_student_roster

    with closing(get_connection()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM schema_migrations WHERE id=?", (RECIPIENT_MIGRATION_ID,)).fetchone():
            return
        columns = {row["name"] for row in db.execute("PRAGMA table_info(student_accounts)")}
        if {"user_id", "user_generation"} <= columns:
            accounts = db.execute("""SELECT * FROM student_accounts
                WHERE account_kind='normal' AND status='active'
                  AND user_id IS NOT NULL AND user_generation IS NOT NULL""").fetchall()
            for account in accounts:
                bind_legacy_student_roster(db, account)
        db.execute("INSERT INTO schema_migrations(id,applied_at) VALUES (?, CURRENT_TIMESTAMP)", (RECIPIENT_MIGRATION_ID,))


def repair_bound_assignment_legacy_accounts() -> None:
    """Restore the historical student FK while retaining unified receiver identity."""
    with closing(get_connection()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM schema_migrations WHERE id=?", (RECIPIENT_REPAIR_MIGRATION_ID,)).fetchone():
            return
        columns = {row["name"] for row in db.execute("PRAGMA table_info(flow_instances)")}
        if not {"receiver_user_id", "receiver_user_generation"} <= columns:
            return
        db.execute("""
            UPDATE flow_instances
               SET student_account_id = (
                   SELECT a.id FROM student_accounts a
                    WHERE a.user_id=flow_instances.receiver_user_id
                      AND a.user_generation=flow_instances.receiver_user_generation
                      AND a.account_kind='normal'
                    ORDER BY a.id LIMIT 1)
             WHERE student_account_id IS NULL
               AND receiver_user_id IS NOT NULL
               AND receiver_user_generation IS NOT NULL
               AND EXISTS (SELECT 1 FROM student_accounts a
                            WHERE a.user_id=flow_instances.receiver_user_id
                              AND a.user_generation=flow_instances.receiver_user_generation
                              AND a.account_kind='normal')
        """)
        db.execute("INSERT INTO schema_migrations(id,applied_at) VALUES (?, CURRENT_TIMESTAMP)", (RECIPIENT_REPAIR_MIGRATION_ID,))
