"""State-machine checks for consistency protocol version 3."""
import json
import os
from contextlib import closing

import pytest

from app.core import extension_state, private_task_migration
from app.core.audit_migration import AUDIT_JOBS_SCHEMA
from app.core.config import settings
from app.core.database import SCHEMA, _apply_unified_identity_anchors, get_connection
from app.repositories import audit_jobs, memory_candidate_supports
from test_memory_agent_integration import IsolatedOwner

DATE = "2026-01-02T00:00:00Z"
NODE = {"id": "target", "title": "信息确认", "kind": "form",
        "infoFields": [{"id": "dormitory", "type": "text", "label": "宿舍", "required": True}]}
POLICY = {"schemaVersion": 3, "mode": "enforce", "ruleText": "核对本人信息", "variables": [], "cells": []}


def _evaluation(code, outcome):
    return {"outcome": outcome, "reasonCodes": [code], "conflicts": [], "matchedRefs": [],
            "skippedPairs": [], "coverage": {"status": "complete"}, "snapshotFingerprint": "s1"}


@pytest.fixture
def v3_audit(tmp_path, monkeypatch):
    workdir = tmp_path / "owner"
    workdir.mkdir()
    monkeypatch.setattr(settings, "database_path", str(workdir / "v3.db"))
    monkeypatch.setenv("DATABASE_PATH", settings.database_path)
    monkeypatch.setattr(extension_state, "state_root", lambda: workdir / "extensions-json")
    with closing(get_connection()) as db, db:
        db.executescript(SCHEMA)
        _apply_unified_identity_anchors(db)
        private_task_migration.migrate_private_tasks()
        db.executescript(AUDIT_JOBS_SCHEMA)
        from app.core.memory_consistency_migration import SCHEMA as CONFIRMATION_SCHEMA
        db.executescript(CONFIRMATION_SCHEMA)
        config = json.dumps({"nodes": [NODE], "edges": []}, ensure_ascii=False)
        db.execute("INSERT INTO flows(id,name,status,owner_id,created_at,updated_at) "
                   "VALUES ('flow','信息确认','published','1',?,?)", (DATE, DATE))
        db.execute("INSERT INTO flow_versions(id,flow_id,version_no,config_snapshot,config_hash,"
                   "status,published_by,published_at) VALUES ('version','flow',1,?,'h','published','1',?)",
                   (config, DATE))
        db.execute("INSERT INTO student_accounts(id,student_no,name,password_hash,created_at,updated_at) "
                   "VALUES (1,'1','学生','-',?,?)", (DATE, DATE))
        db.execute("INSERT INTO flow_roster_entries(flow_id,student_no,name,created_at,updated_at,updated_by) "
                   "VALUES ('flow','1','学生',?,?,'1')", (DATE, DATE))
        db.execute("INSERT INTO flow_instances(id,flow_version_id,student_account_id,status,started_at,"
                   "last_active_at) VALUES ('instance','version',1,'in_progress',?,?)", (DATE, DATE))
        db.execute("INSERT INTO node_instances(id,flow_instance_id,node_key,status,attempt_no) "
                   "VALUES ('node','instance','target','reviewing',1)")
        db.execute("INSERT INTO node_submissions(id,node_instance_id,attempt_no,idempotency_key,"
                   "payload_snapshot,status,submitted_at) VALUES ('submission','node',1,'k',?,'reviewing',?)",
                   (json.dumps({"dormitory": "6栋302"}, ensure_ascii=False), DATE))
        job_id = audit_jobs.create_audit_job(
            db, submission_id="submission", node_instance_id="node", flow_id="flow", node_key="target",
            script_id="memory-consistency", script_generation=1, script_content_hash="x",
            policy_generation=1, policy_hash="y", script_params={}, script_settings={}, now=DATE,
            step_index=2_147_483_647, snapshot={"policy": POLICY})
        db.execute("UPDATE audit_jobs SET status='running', attempt_count=1 WHERE id=?", (job_id,))
    root = workdir / "extensions-json"
    root.mkdir(parents=True, exist_ok=True)
    owner = IsolatedOwner(root, os.environ.copy())
    owner.start()
    identity = extension_state.subject_key("student", 1)
    from app.repositories import memory_consistency_progress as progress

    def fingerprint(job_id):
        from app.repositories.memory_consistency import snapshot
        with get_connection() as db:
            data = snapshot(db, job_id)
        return data["fingerprint"] if data else ""

    def seed():
        with get_connection() as db:
            row = db.execute("SELECT id, attempt_count FROM audit_jobs").fetchone()
        epoch = progress.candidate_epoch_for(row["id"])
        assert progress.save_progress(row["id"], int(row["attempt_count"]), fingerprint(row["id"]),
                                      epoch, {"snapshot": "s1", "pages": []}) is True

    def inspect(job_id=None, *, bump_epoch=False, epoch=None):
        if bump_epoch:
            memory_candidate_supports.touch_projection(identity)
            return None
        if job_id is None:
            seed()
            with get_connection() as db:
                row = db.execute("SELECT id, attempt_count FROM audit_jobs").fetchone()
            return {"id": row["id"], "attempt": int(row["attempt_count"]),
                    "epoch": progress.candidate_epoch_for(row["id"]),
                    "fingerprint": fingerprint(row["id"])}
        with get_connection() as db:
            row = db.execute("SELECT status, snapshot_json FROM audit_jobs WHERE id=?", (job_id,)).fetchone()
            submission = db.execute("SELECT status FROM node_submissions WHERE id='submission'").fetchone()
            node = db.execute("SELECT status FROM node_instances WHERE id='node'").fetchone()
        return {"jobStatus": row["status"], "phase": json.loads(row["snapshot_json"]).get("v3", {}).get("phase"),
                "submissionStatus": submission["status"], "nodeStatus": node["status"]}

    try:
        yield inspect
    finally:
        owner.stop()


def test_incomplete_keeps_reviewing_and_pauses(v3_audit):
    job = v3_audit()
    assert audit_jobs.finish_v3_audit(job["id"], job["attempt"], job["fingerprint"], job["epoch"], "c1",
                                      _evaluation("comparison_unfinished", "incomplete")) is None
    state = v3_audit(job["id"])
    assert state["nodeStatus"] == state["submissionStatus"] == "reviewing"
    assert state["jobStatus"] == "failed"
    assert state["phase"] == "paused_error"


def test_stale_candidates_requeue_without_approval(v3_audit):
    job = v3_audit()
    v3_audit(bump_epoch=True)
    audit_jobs.finish_v3_audit(job["id"], job["attempt"], job["fingerprint"], job["epoch"], "c1",
                               _evaluation("matched_existing", "passed"))
    state = v3_audit(job["id"])
    assert state["jobStatus"] == "pending"
    assert state["nodeStatus"] == state["submissionStatus"] == "reviewing"


def test_conflict_marks_pending_confirmation_only(v3_audit):
    job = v3_audit()
    audit_jobs.finish_v3_audit(job["id"], job["attempt"], job["fingerprint"], job["epoch"], "c1",
                               _evaluation("new_incompatible_value", "conflict"))
    state = v3_audit(job["id"])
    assert state["jobStatus"] == "succeeded"
    assert state["phase"] == "awaiting_confirmation"
    assert state["nodeStatus"] == "rejected"


@pytest.mark.parametrize("change", [
    "DELETE FROM flow_roster_entries",
    "UPDATE student_accounts SET status='disabled'",
    "UPDATE flow_roster_entries SET name='another-user'",
])
def test_legacy_assignment_compatibility_still_rejects_revoked_access(v3_audit, change):
    job = v3_audit()
    with get_connection() as db:
        db.execute(change)
    from app.repositories.memory_consistency import snapshot
    from app.repositories.memory_consistency_progress import save_progress
    with get_connection() as db:
        assert snapshot(db, job["id"]) is None
    assert save_progress(job["id"], job["attempt"], job["fingerprint"], job["epoch"], {"pages": []}) is False
