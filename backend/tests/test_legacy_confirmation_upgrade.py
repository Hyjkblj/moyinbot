"""Upgrade populated pre-unification receipts without loss or partial rebuilds."""
import sqlite3
from contextlib import closing

import pytest

from app.core.config import SuperAdminConfig, settings
from app.core.database import (
    SCHEMA,
    _apply_unified_identity_anchors,
    get_connection,
    initialize_database,
)
from app.core.memory_consistency_migration import ensure_confirmations
from app.core.private_task_migration import migrate_private_tasks

DATE = "2026-12-01T00:00:00+00:00"
LEGACY_RECEIPTS = """
CREATE TABLE memory_consistency_confirmations (
    id TEXT PRIMARY KEY,
    student_account_id INTEGER NOT NULL REFERENCES student_accounts(id) ON DELETE CASCADE,
    subject_generation TEXT NOT NULL,
    node_instance_id TEXT NOT NULL REFERENCES node_instances(id) ON DELETE CASCADE,
    submission_id TEXT NOT NULL REFERENCES node_submissions(id) ON DELETE CASCADE,
    attempt_no INTEGER NOT NULL, operation_id TEXT NOT NULL, request_hash TEXT NOT NULL,
    target_fingerprint TEXT NOT NULL, conflict_fingerprint TEXT NOT NULL,
    items_json TEXT NOT NULL, receipt_json TEXT NOT NULL,
    session_captured_at TEXT, created_at TEXT NOT NULL,
    UNIQUE(student_account_id,node_instance_id,operation_id)
);
"""


@pytest.fixture
def old_database(tmp_path, monkeypatch):
    path = str(tmp_path / "storage" / "app.db")
    monkeypatch.setattr(settings, "database_path", path)
    monkeypatch.setenv("DATABASE_PATH", path)
    monkeypatch.setattr(settings, "storage_root", str(tmp_path / "storage"))
    monkeypatch.setattr(settings, "super_admins", [
        SuperAdminConfig(name="隔离管理员", account="91000", password="Isolated-upgrade-password"),
    ])
    with closing(get_connection()) as db, db:
        db.executescript(SCHEMA)
        _apply_unified_identity_anchors(db)
        db.executescript(LEGACY_RECEIPTS)
        db.execute("INSERT INTO student_accounts(id,student_no,name,password_hash,created_at,updated_at) "
                   "VALUES (1,'20260001','旧用户','unused',?,?)", (DATE, DATE))
        db.execute("INSERT INTO flows(id,name,owner_id,created_at,updated_at) VALUES ('f','旧任务','1',?,?)", (DATE, DATE))
        db.execute("INSERT INTO flow_versions(id,flow_id,version_no,config_snapshot,config_hash,published_by,published_at) "
                   "VALUES ('v','f',1,'{\"nodes\":[],\"edges\":[]}','hash','1',?)", (DATE,))
        db.execute("INSERT INTO flow_roster_entries(flow_id,student_no,name,created_at,updated_at,updated_by) "
                   "VALUES ('f','20260001','旧用户',?,?,'1')", (DATE, DATE))
        db.execute("INSERT INTO flow_instances(id,flow_version_id,student_account_id,started_at,last_active_at) "
                   "VALUES ('i','v',1,?,?)", (DATE, DATE))
        db.execute("INSERT INTO node_instances(id,flow_instance_id,node_key,status,attempt_no) "
                   "VALUES ('n','i','form','rejected',1)")
        db.execute("INSERT INTO node_submissions(id,node_instance_id,attempt_no,idempotency_key,payload_snapshot,status,submitted_at) "
                   "VALUES ('s','n',1,'submit','{\"answer\":\"旧内容\"}','rejected',?)", (DATE,))
        db.execute("INSERT INTO memory_consistency_confirmations VALUES "
                   "('receipt',1,'old-generation','n','s',1,'op','request','target','conflict',"
                   "'[{\"itemRef\":\"r1\"}]','{\"status\":\"confirmed\"}',NULL,?)", (DATE,))
        before = dict(db.execute("SELECT * FROM memory_consistency_confirmations").fetchone())
    return before


def test_failed_rebuild_keeps_original_table_and_receipt(old_database):
    # Missing assignment columns emulate the interrupted old deployment startup.
    with pytest.raises(sqlite3.OperationalError, match="assignment_revision"):
        ensure_confirmations()
    with closing(get_connection()) as db:
        assert dict(db.execute("SELECT * FROM memory_consistency_confirmations").fetchone()) == old_database
        assert db.execute("SELECT name FROM sqlite_master WHERE name LIKE '%__legacy'").fetchall() == []
    migrate_private_tasks()
    ensure_confirmations()
    with closing(get_connection()) as db:
        assert db.execute("SELECT receipt_json FROM memory_consistency_confirmations").fetchone()[0] == '{"status":"confirmed"}'


def test_full_upgrade_preserves_receipts_and_is_repeatable(old_database):
    initialize_database()
    initialize_database()
    with closing(get_connection()) as db, db:
        after = dict(db.execute("SELECT * FROM memory_consistency_confirmations").fetchone())
        assert {key: after[key] for key in old_database} == old_database
        assert db.execute("SELECT payload_snapshot FROM node_submissions WHERE id='s'").fetchone()[0] == '{"answer":"旧内容"}'
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        # A canonical receiver without a legacy account must not cause graph
        # triggers to allocate a phantom INTEGER PRIMARY KEY for NULL.
        before = db.execute("SELECT count(*) FROM student_memory_graph_revisions").fetchone()[0]
        roster = db.execute("INSERT INTO flow_roster_entries(flow_id,student_no,name,receiver_user_id,"
                            "receiver_user_generation,binding_state,created_at,updated_at,updated_by) "
                            "VALUES ('f',NULL,'新用户','user-2','generation-2','bound',?,?,'1')", (DATE, DATE)).lastrowid
        db.execute("INSERT INTO flow_instances(id,flow_version_id,student_account_id,receiver_user_id,"
                   "receiver_user_generation,assignment_id,started_at,last_active_at) "
                   "VALUES ('canonical','v',NULL,'user-2','generation-2',?,?,?)", (roster, DATE, DATE))
        db.execute("INSERT INTO node_instances(id,flow_instance_id,node_key,status,attempt_no) "
                   "VALUES ('canonical-node','canonical','form','reviewing',1)")
        db.execute("INSERT INTO node_submissions(id,node_instance_id,attempt_no,idempotency_key,payload_snapshot,status,submitted_at) "
                   "VALUES ('canonical-submission','canonical-node',1,'canonical-submit','{}','reviewing',?)", (DATE,))
        assert db.execute("SELECT count(*) FROM student_memory_graph_revisions").fetchone()[0] == before
