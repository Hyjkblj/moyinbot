import json

import pytest

from app.core.audit_migration import AUDIT_JOBS_SCHEMA
from app.core.memory_consistency_migration import SCHEMA as CONFIRMATION_SCHEMA
from app.core.config import settings
from app.core.database import SCHEMA, _apply_unified_identity_anchors, get_connection
from app.core import extension_state
from app.repositories import memory_consistency_confirmations as confirmations
from test_memory_agent_integration import IsolatedOwner

POLICY = {"schemaVersion": 3, "mode": "enforce", "ruleText": "r", "variables": [], "cells": []}
DATE = "2026-01-02T00:00:00Z"


@pytest.fixture
def confirmed(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "database_path", str(tmp_path / "confirm.db"))
    monkeypatch.setenv("DATABASE_PATH", settings.database_path)
    with get_connection() as db:
        db.executescript(SCHEMA)
        _apply_unified_identity_anchors(db)
    from app.core.private_task_migration import migrate_private_tasks
    migrate_private_tasks()
    with get_connection() as db:
        db.executescript(AUDIT_JOBS_SCHEMA)
        db.executescript(CONFIRMATION_SCHEMA)
        config = json.dumps({"nodes": [{"id": "target", "kind": "form", "infoFields": []}], "edges": []})
        for sql, args in [
            ("INSERT INTO flows(id,name,status,owner_id,created_at,updated_at) VALUES ('flow','n','published','1',?,?)", (DATE, DATE)),
            ("INSERT INTO flow_versions(id,flow_id,version_no,config_snapshot,config_hash,status,published_by,published_at) VALUES ('v','flow',1,?,'h','published','1',?)", (config, DATE)),
            ("INSERT INTO student_accounts(id,student_no,name,password_hash,created_at,updated_at) VALUES (1,'1','s','-',?,?)", (DATE, DATE)),
            ("INSERT INTO flow_roster_entries(flow_id,student_no,name,created_at,updated_at,updated_by) VALUES ('flow','1','s',?,?,'1')", (DATE, DATE)),
            ("INSERT INTO flow_instances(id,flow_version_id,student_account_id,status,started_at,last_active_at) VALUES ('i','v',1,'in_progress',?,?)", (DATE, DATE)),
            ("INSERT INTO node_instances(id,flow_instance_id,node_key,status,attempt_no) VALUES ('node','i','target','rejected',1)", ()),
            ("INSERT INTO node_submissions(id,node_instance_id,attempt_no,idempotency_key,payload_snapshot,status,submitted_at) VALUES ('sub','node',1,'k','{}','rejected',?)", (DATE,)),
        ]:
            db.execute(sql, args)
        from app.repositories.memory_consistency import snapshot
        from app.domain.sequence_contract import digest
        job_id = "job"
        db.execute("INSERT INTO audit_jobs(id,submission_id,node_instance_id,flow_id,node_key,script_id,script_generation,script_content_hash,policy_generation,policy_hash,effective_params_json,effective_settings_json,step_index,snapshot_json,status,attempt_count,next_attempt_at,created_at,updated_at,result_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                   (job_id, "sub", "node", "flow", "target", "memory-consistency", 1, "x", 1, "y", "{}", "{}", 2147483647,
                    json.dumps({"policy": POLICY}), "succeeded", 1, DATE, DATE, DATE, "{}"))
        fingerprint = snapshot(db, job_id)["fingerprint"]
        conflicts = [{"itemRef": "r1", "locator": {"fieldId": "d"}}]
        db.execute("UPDATE audit_jobs SET result_json=?", (json.dumps({"outcome": "conflict", "scopeFingerprint": fingerprint,
                                                                     "conflicts": conflicts}),))
    from types import SimpleNamespace
    fixture = SimpleNamespace(fingerprint=fingerprint)
    owner = IsolatedOwner(extension_state.state_root(), __import__("os").environ.copy())
    owner.start()
    try:
        yield fixture
    finally:
        owner.stop()


def test_same_operation_is_idempotent(confirmed):
    from app.domain.sequence_contract import digest
    conflicts = digest([{"itemRef": "r1", "locator": {"fieldId": "d"}}])
    first = confirmations.confirm("sub", "node", 1, "op-1", confirmed.fingerprint, conflicts, [{"itemRef": "r1"}])
    second = confirmations.confirm("sub", "node", 1, "op-1", confirmed.fingerprint, conflicts, [{"itemRef": "r1"}])
    assert first == second


def test_changed_request_with_same_operation_conflicts(confirmed):
    from app.domain.sequence_contract import digest
    conflicts = digest([{"itemRef": "r1", "locator": {"fieldId": "d"}}])
    confirmations.confirm("sub", "node", 1, "op-1", confirmed.fingerprint, conflicts, [{"itemRef": "r1"}])
    with pytest.raises(confirmations.ConfirmationConflict):
        confirmations.confirm("sub", "node", 1, "op-1", confirmed.fingerprint, conflicts, [{"itemRef": "r2"}])


def test_foreign_student_or_invented_item_is_rejected(confirmed):
    with pytest.raises(confirmations.ConfirmationConflict):
        confirmations.confirm("sub", "node", 2, "op-1", "t1", "c1", [{"itemRef": "r1"}])
    with pytest.raises(confirmations.ConfirmationConflict):
        confirmations.confirm("sub", "node", 1, "op-2", "t1", "c1", [{"itemRef": "unknown"}])
