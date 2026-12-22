"""Keep historical teacher foreign keys and allow unified workflow publishers."""

from contextlib import closing

from app.core.database import get_connection
from app.core.private_task_migration import _nullable_column
from app.services.security import utc_now_iso

MIGRATION = "unified_flow_publishers_v1"
GROUP_MIGRATION = "unified_flow_groups_v1"
ASSIGNMENT_COMPATIBILITY_MIGRATION = "unified_assignment_compatibility_v1"


def migrate_flow_actors() -> None:
    with closing(get_connection()) as db:
        db.execute("PRAGMA foreign_keys=OFF")
        db.execute("PRAGMA legacy_alter_table=ON")
        with db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM schema_migrations WHERE id=?", (MIGRATION,)).fetchone():
                return
            for table, legacy, unified in (
                ("material_export_jobs", "teacher_id", "owner_user_id"),
                ("teacher_review_remarks", "teacher_id", "owner_user_id"),
                ("flow_assets", "created_by", "created_by_user_id"),
            ):
                _nullable_column(db, table, legacy, "INTEGER")
                db.execute(f"ALTER TABLE {table} ADD COLUMN {unified} TEXT "
                           f"CHECK (({legacy} IS NULL) <> ({unified} IS NULL))")
            db.execute("""CREATE UNIQUE INDEX active_unified_material_export_job
                ON material_export_jobs(owner_user_id, version_id)
                WHERE owner_user_id IS NOT NULL AND status IN ('pending', 'running')""")
            db.execute("""CREATE UNIQUE INDEX unified_review_remark_defaults
                ON teacher_review_remarks(owner_user_id, default_index) WHERE owner_user_id IS NOT NULL""")
            if db.execute("PRAGMA foreign_key_check").fetchone():
                raise RuntimeError("流程发布者迁移后外键校验失败")
            db.execute("INSERT INTO schema_migrations(id,applied_at) VALUES (?,?)", (MIGRATION, utc_now_iso()))


def migrate_flow_group_owners() -> None:
    with closing(get_connection()) as db:
        db.execute("PRAGMA foreign_keys=OFF")
        db.execute("PRAGMA legacy_alter_table=ON")
        with db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM schema_migrations WHERE id=?", (GROUP_MIGRATION,)).fetchone():
                return
            _nullable_column(db, "flow_groups", "owner_teacher_id", "INTEGER")
            db.execute("""ALTER TABLE flow_groups ADD COLUMN owner_user_id TEXT
                          CHECK ((owner_teacher_id IS NULL) <> (owner_user_id IS NULL))""")
            db.execute("""CREATE UNIQUE INDEX idx_flow_groups_user_name
                          ON flow_groups(owner_user_id,name) WHERE owner_user_id IS NOT NULL""")
            if db.execute("PRAGMA foreign_key_check('flows')").fetchone():
                raise RuntimeError("流程分组迁移后外键校验失败")
            db.execute("INSERT INTO schema_migrations(id,applied_at) VALUES (?,?)", (GROUP_MIGRATION, utc_now_iso()))


def migrate_assignment_compatibility() -> None:
    with closing(get_connection()) as db:
        db.execute("PRAGMA foreign_keys=OFF")
        db.execute("PRAGMA legacy_alter_table=ON")
        with db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM schema_migrations WHERE id=?",
                          (ASSIGNMENT_COMPATIBILITY_MIGRATION,)).fetchone():
                return
            table_sql = db.execute(
                "SELECT sql FROM sqlite_schema WHERE type='table' AND name='flow_instances'"
            ).fetchone()["sql"]
            old_rule = """(student_account_id IS NOT NULL AND assignment_id IS NULL
                AND receiver_user_id IS NULL AND receiver_user_generation IS NULL) OR
                (student_account_id IS NULL AND assignment_id IS NOT NULL
                AND receiver_user_id IS NOT NULL AND receiver_user_generation IS NOT NULL)"""
            new_rule = f"({old_rule}) OR (student_account_id IS NOT NULL AND assignment_id IS NOT NULL AND receiver_user_id IS NOT NULL AND receiver_user_generation IS NOT NULL)"
            if old_rule.replace("\n", " ") not in table_sql.replace("\n", " "):
                raise RuntimeError("统一接收人迁移无法识别流程实例约束")
            old_compact = " ".join(old_rule.split())
            new_compact = " ".join(new_rule.split())
            table_sql = " ".join(table_sql.split()).replace(old_compact, new_compact)
            if table_sql == " ".join(db.execute(
                "SELECT sql FROM sqlite_schema WHERE type='table' AND name='flow_instances'"
            ).fetchone()["sql"].split()):
                raise RuntimeError("统一接收人迁移未能更新流程实例约束")
            triggers = [row["sql"] for row in db.execute(
                "SELECT sql FROM sqlite_schema WHERE type='trigger' AND tbl_name='flow_instances' AND sql IS NOT NULL"
            )]
            indexes = [row["sql"] for row in db.execute(
                "SELECT sql FROM sqlite_schema WHERE type='index' AND tbl_name='flow_instances' AND sql IS NOT NULL"
            )]
            columns = ", ".join(
                '"' + row["name"].replace('"', '""') + '"'
                for row in db.execute("PRAGMA table_info(flow_instances)")
            )
            temp = table_sql.replace('CREATE TABLE "flow_instances"', 'CREATE TABLE "flow_instances_unified"')
            db.execute("DROP TRIGGER IF EXISTS memory_graph_flow_instance_update")
            db.execute("DROP TRIGGER IF EXISTS memory_graph_flow_instance_delete")
            db.execute(temp)
            db.execute(f'INSERT INTO flow_instances_unified ({columns}) SELECT {columns} FROM flow_instances')
            db.execute("DROP TABLE flow_instances")
            db.execute("ALTER TABLE flow_instances_unified RENAME TO flow_instances")
            for statement in indexes:
                db.execute(statement)
            for statement in triggers:
                db.execute(statement)
            if db.execute("PRAGMA foreign_key_check").fetchone():
                raise RuntimeError("统一接收人迁移后外键校验失败")
            db.execute("INSERT INTO schema_migrations(id,applied_at) VALUES (?,?)",
                       (ASSIGNMENT_COMPATIBILITY_MIGRATION, utc_now_iso()))
