"""Historical backfill recovery against isolated SQL, ledgers and owner state."""
import copy
import json
from contextlib import closing

import pytest
from test_memory_agent_jobs import _complete_flow

from app.core.database import get_connection
from app.repositories import memory_agent_jobs as jobs
from app.repositories import memory_agent_queries as queries
from app.repositories import memory_flow_sessions as sessions
from app.repositories import memory_history_backfill as backfill
from app.repositories import users

pytest_plugins = ("test_memory_agent_gateway",)
CUTOFF = "2099-01-01T00:00:00Z"


def _apply_first(first):
    _complete_flow(first)
    run = backfill.start_backfill(1, CUTOFF, dry_run=False)
    result = backfill.enqueue_backfill_extraction(1, run["runId"])
    return run, result


def _receipt(tx, first):
    return tx.get(f"subjects/{first['subject']}/memoryAgent/backfillCoverage/instance-1")


def test_historical_snapshot_pins_actual_ledger_and_waits_for_worker_receipt(query_state):
    tx, (first, _) = query_state
    run, result = _apply_first(first)
    assert result["queued"] == 1
    assert result["enumerationComplete"] is True
    assert backfill.coverage(1)["complete"] is False
    job = jobs.claim_next_memory_agent_job("history-worker")
    assert _receipt(tx, first)["status"] == "leased"
    assert job["scope"]["sourceWatermarks"][first["sid"]] > 1
    snapshot = queries.load_session(job["scope"], first["sid"])
    assert job["sourceVersion"] == snapshot["sourceVersion"]
    assert any(event["eventType"] == "task.completed" for event in snapshot["events"])
    jobs.finish_memory_agent_job(job["jobId"], job["leaseToken"], "no_change")
    assert _receipt(tx, first)["status"] == "completed"
    assert backfill.coverage(1)["complete"] is True
    assert backfill.enqueue_backfill_extraction(1, run["runId"])["queued"] == 0


def test_empty_and_repeated_apply_keep_the_cursor_stable(query_state):
    _, (first, _) = query_state
    run, first_page = _apply_first(first)
    second_page = backfill.enqueue_backfill_extraction(1, run["runId"])
    assert second_page["queued"] == 0
    assert second_page["cursor"] == first_page["cursor"] == "instance-1"
    empty = backfill.start_backfill(1, "2000-01-01T00:00:00Z", dry_run=False)
    assert backfill.enqueue_backfill_extraction(1, empty["runId"])["enumerationComplete"] is True
    assert backfill.enqueue_backfill_extraction(1, empty["runId"])["queued"] == 0


def test_historical_release_retry_and_attempt_limit_update_same_receipt(query_state):
    tx, (first, _) = query_state
    _apply_first(first)
    job = jobs.claim_next_memory_agent_job("history-worker")
    assert jobs.release_memory_agent_job(job["jobId"], job["leaseToken"])
    assert _receipt(tx, first)["status"] == "queued"
    job = jobs.claim_next_memory_agent_job("history-worker")
    jobs.fail_memory_agent_job(job["jobId"], job["leaseToken"], "runner_unavailable")
    assert _receipt(tx, first)["status"] == "queued"
    key = jobs._job_key(first["subject"], job["jobId"])
    current = tx.get(key)
    current.update(status="leased", attempts=jobs.MAX_ATTEMPTS, leaseUntil="2000-01-01T00:00:00Z")
    tx.put(key, current)
    assert jobs.claim_next_memory_agent_job("history-worker") is None
    assert _receipt(tx, first)["status"] == "failed"
    assert backfill.coverage(1)["complete"] is False


def test_revocation_cancels_unstarted_flow_but_preserves_pending_commit(query_state):
    tx, (first, _) = query_state
    _apply_first(first)
    receipt = _receipt(tx, first)
    key = jobs._job_key(first["subject"], receipt["jobId"])
    original = copy.deepcopy(tx.get(key))
    with closing(get_connection()) as db, db:
        db.execute("UPDATE flow_roster_entries SET status='revoked' WHERE student_no='1'")
    assert jobs.claim_next_memory_agent_job("history-worker") is None
    assert _receipt(tx, first)["status"] == "cancelled"
    original["pendingCommit"] = {"scope": copy.deepcopy(original["scope"]), "input": {
        "operationId": original["operationId"], "validatedPatchRef": "exact-handle", "validationHash": "a" * 64}}
    tx.put(key, original)
    recovered = jobs.claim_next_memory_agent_job("recovery-worker")
    assert recovered["pendingCommit"] == original["pendingCommit"]
    jobs.finish_memory_agent_job(recovered["jobId"], recovered["leaseToken"], "committed", "a" * 64)
    assert tx.get(key)["pendingCommit"] == original["pendingCommit"]
    assert _receipt(tx, first)["status"] == "partial"
    assert backfill.coverage(1)["complete"] is False


def test_no_change_cannot_finish_after_source_revocation(query_state):
    tx, (first, _) = query_state
    _apply_first(first)
    job = jobs.claim_next_memory_agent_job("history-worker")
    with closing(get_connection()) as db, db:
        db.execute("UPDATE flow_roster_entries SET status='revoked' WHERE student_no='1'")
    with pytest.raises(queries.MemoryAccessError, match="forbidden"):
        jobs.finish_memory_agent_job(job["jobId"], job["leaseToken"], "no_change")
    assert _receipt(tx, first)["status"] == "leased"
    assert backfill.coverage(1)["complete"] is False


def test_canonical_actor_late_submission_is_included_in_completed_watermark(query_state):
    _, (first, _) = query_state
    _complete_flow(first)
    before = len(queries._read_records(first["path"])[1])
    event = sessions._append_flow_event(
        first["path"], first["meta"], first["flow"], event_type="flow.node_submitted", key="late-user",
        actor="user", occurred_at="2026-11-28T10:00:00Z", payload={"payloadSnapshot": {}},
        source={"entityType": "node_submission", "submissionId": "late-submission",
                "nodeKey": "form", "nodeInstanceId": "node", "attemptNo": 1, "sourceRevision": 1})
    assert queries._eligible(event)
    meta, events, _ = queries._read_records(first["path"])
    with closing(get_connection()) as db:
        assert len(jobs._completed_flow_events(db, meta, events)) == before + 1


def _seed_unified_events(count, start=0):
    with closing(get_connection()) as db, db:
        for number in range(start, start + count):
            row = db.execute("INSERT INTO audit_logs(actor_id,action,entity_type,entity_id,after_data,created_at) "
                             "VALUES ('u','task.completed','unified_task_event',?,'{}','2026-01-01T00:00:00Z')",
                             (f"history-{number}",))
            db.execute("INSERT INTO unified_memory_event_delivery(audit_id,user_id,user_generation,session_ref) "
                       "VALUES (?,?,?,?)", (row.lastrowid, "u_history", "g1", f"unified-task-history-{number}"))


def test_unified_apply_resumes_across_preview_pages_and_freezes_upper_bound(query_state, monkeypatch):
    tx, _ = query_state
    monkeypatch.setattr(backfill, "_queue_has_capacity", lambda identity: True)
    monkeypatch.setattr(jobs.settings, "memory_history_backfill_enabled", True)
    _seed_unified_events(5)
    plan = backfill.preview_unified_task_backfill(cutoff=CUTOFF, limit=2)
    assert len(plan["items"]) == 2 and plan["hasMore"]
    _seed_unified_events(1, start=10)  # A later audit ID is outside this preview range.
    monkeypatch.setattr(queries, "load_session", lambda scope, ref: {
        "subjectKey": "history-subject", "sourceVersion": ref + ":1:version", "coverage": "complete"})
    outputs = [backfill.apply_unified_task_backfill(plan["runId"], limit=1) for _ in range(5)]
    assert [output["status"] for output in outputs] == ["running"] * 4 + ["complete"]
    assert sum(output["queued"] for output in outputs) == 5
    assert len([key for key, _ in tx.scan("subjects/") if "/memoryAgent/jobs/" in key]) == 5
    assert backfill.apply_unified_task_backfill(plan["runId"])["queued"] == 0
    coverage = backfill.unified_task_backfill_coverage(plan["runId"])
    assert coverage["enumerationComplete"] and not coverage["complete"]
    for key, receipt in tx.scan("subjects/history-subject/memoryAgent/backfillCoverage/"):
        tx.put(key, {**receipt, "status": "completed", "sourceCoverage": "complete", "documentCoverage": "complete"})
    assert backfill.unified_task_backfill_coverage(plan["runId"])["complete"] is True


def test_capacity_pause_does_not_skip_unprocessed_flows(query_state, monkeypatch):
    _, (first, _) = query_state
    _complete_flow(first)
    run = backfill.start_backfill(1, CUTOFF, dry_run=False)
    monkeypatch.setattr(backfill, "_queue_has_capacity", lambda identity: False)
    paused = backfill.enqueue_backfill_extraction(1, run["runId"])
    assert paused["blocked"] and paused["cursor"] == ""
    assert paused["enumerationComplete"] is False
    monkeypatch.setattr(backfill, "_queue_has_capacity", lambda identity: True)
    assert backfill.enqueue_backfill_extraction(1, run["runId"])["items"] == ["instance-1"]


def test_periodic_discovery_rotates_over_canonical_users_and_defers_unmapped(query_state, monkeypatch):
    tx, (first, second) = query_state
    _complete_flow(first)
    _complete_flow(second)
    identities = [users.ensure_mapping("student", number, session["subject"])
                  for number, session in [(1, first), (2, second)]]
    with closing(get_connection()) as db, db:
        for number, identity in enumerate(identities, 1):
            db.execute("UPDATE student_accounts SET user_id=?,user_generation=? WHERE id=?",
                       (identity["userId"], identity["userGeneration"], number))
    monkeypatch.setattr(jobs.settings, "memory_history_backfill_enabled", True)
    for _ in range(2):
        result = backfill.discover_backfill_subjects(limit=1, cutoff=CUTOFF)
        assert result["started"] == 1
    runs = [value for key, value in tx.scan("subjects/") if backfill.RUN_KEY in key]
    assert {run["userId"] for run in runs} == {identity["userId"] for identity in identities}
    assert all(run["dryRun"] is True and run["processed"] == 0 for run in runs)


def _canonical_first(first):
    identity = users.ensure_mapping("student", 1, first["subject"])
    with closing(get_connection()) as db, db:
        db.execute("UPDATE student_accounts SET user_id=?,user_generation=? WHERE id=1",
                   (identity["userId"], identity["userGeneration"]))
        roster_id = db.execute("SELECT id FROM flow_roster_entries WHERE student_no='1'").fetchone()[0]
        db.execute("UPDATE flow_roster_entries SET receiver_user_id=?,receiver_user_generation=?,"
                   "binding_state='bound',student_no=NULL,assignment_revision=1,received_at=? WHERE student_no='1'",
                   (identity["userId"], identity["userGeneration"], "2026-11-28T10:00:00Z"))
        db.execute("UPDATE flow_instances SET assignment_id=?,receiver_user_id=?,receiver_user_generation=? "
                   "WHERE id='instance-1'", (roster_id, identity["userId"], identity["userGeneration"]))
    return identity


def test_mapped_canonical_backfill_archives_submissions_both_file_tables_and_review(query_state):
    tx, (first, _) = query_state
    identity = _canonical_first(first)
    created = "2026-11-28T10:00:00Z"
    with closing(get_connection()) as db, db:
        db.execute("UPDATE flow_versions SET config_snapshot=?", (json.dumps({"nodes": [
            {"id": "form", "kind": "form", "infoFields": [{"id": "field", "type": "text", "label": "内容"}]}]}),))
        db.execute("INSERT INTO node_instances(id,flow_instance_id,node_key,status,attempt_no,opened_at) "
                   "VALUES ('history-node','instance-1','form','approved',1,?)", (created,))
        db.execute("INSERT INTO node_submissions(id,node_instance_id,attempt_no,idempotency_key,"
                   "payload_snapshot,status,submitted_at) VALUES ('history-sub','history-node',1,"
                   "'history-submit','{\"field\":\"原始提交\"}','approved',?)", (created,))
        db.execute("INSERT INTO student_uploaded_files(id,node_instance_id,student_account_id,submission_id,"
                   "storage_key,original_name,content_type,size_bytes,sha256,etag,created_at) "
                   "VALUES ('old-file','history-node',1,'history-sub','old','old.txt','text/plain',1,?,'-',?)",
                   ("a" * 64, created))
        db.execute("INSERT INTO receiver_uploaded_files(id,node_instance_id,receiver_user_id,receiver_user_generation,"
                   "submission_id,storage_key,original_name,content_type,size_bytes,sha256,etag,created_at) "
                   "VALUES ('new-file','history-node',?,?,'history-sub','new','new.txt','text/plain',1,?,'-',?)",
                   (identity["userId"], identity["userGeneration"], "b" * 64, created))
        db.execute("INSERT INTO audit_manual_reviews(id,flow_instance_id,node_instance_id,node_key,evidence_hash,"
                   "evidence_snapshot,teacher_id,created_at) VALUES ('review','instance-1','history-node','form','h',?,1,?)",
                   (json.dumps({"sources": [{"submissionId": "history-sub"}], "passed": True}), created))
    _complete_flow(first, archive=False)
    run = backfill.start_user_backfill(identity["userId"], identity["userGeneration"], CUTOFF, dry_run=False)
    result = backfill.enqueue_user_backfill_extraction(identity["userId"], identity["userGeneration"], run["runId"])
    assert result["queued"] == 1
    job = jobs.claim_next_memory_agent_job("canonical-history")
    snapshot = queries.load_session(job["scope"], job["sourceSessionRef"])
    submitted = [event for event in snapshot["events"] if event["eventType"] == "flow.node_submitted"]
    assert len(submitted) == 1 and submitted[0]["payload"]["payloadSnapshot"] == {"field": "原始提交"}
    assert submitted[0]["actor"] == "user"
    assert {event["payload"]["attachment"]["resourceType"] for event in snapshot["events"]
            if event["eventType"] == "attachment.registered"} == {"student_upload", "user_upload"}
    assert any(event["eventType"] == "flow.node_approved" for event in snapshot["events"])
    jobs.finish_memory_agent_job(job["jobId"], job["leaseToken"], "no_change")
    assert _receipt(tx, first)["status"] == "partial"  # Documents have not been read.
    assert backfill.user_coverage(identity["userId"], identity["userGeneration"])["complete"] is False


def test_mapped_receiver_revocation_is_excluded_before_discovery(query_state):
    _, (first, _) = query_state
    identity = _canonical_first(first)
    _complete_flow(first)
    with closing(get_connection()) as db, db:
        db.execute("UPDATE flow_roster_entries SET status='revoked' WHERE receiver_user_id=?", (identity["userId"],))
    run = backfill.start_user_backfill(identity["userId"], identity["userGeneration"], CUTOFF)
    assert backfill.discover_user_backfill_page(identity["userId"], identity["userGeneration"], run["runId"])["items"] == []


def test_group_generation_migration_supports_both_anchors_and_is_idempotent(query_state):
    from app.core.flow_actor_migration import (
        GROUP_OWNER_GENERATION_MIGRATION,
        migrate_flow_group_owner_generation,
    )
    _, (first, _) = query_state
    identity = _canonical_first(first)
    with closing(get_connection()) as db, db:
        db.execute("DELETE FROM schema_migrations WHERE id=?", (GROUP_OWNER_GENERATION_MIGRATION,))
        db.execute("INSERT INTO flow_groups(name,owner_user_id,created_at,updated_at) VALUES ('group',?,?,?)",
                   (identity["userId"], "2026-01-01", "2026-01-01"))
    migrate_flow_group_owner_generation()
    migrate_flow_group_owner_generation()
    with closing(get_connection()) as db:
        assert db.execute("SELECT owner_user_generation FROM flow_groups WHERE name='group'").fetchone()[0] == identity["userGeneration"]


def test_legacy_preview_does_not_block_later_canonical_apply(query_state):
    _, (first, _) = query_state
    _complete_flow(first)
    legacy = backfill.start_backfill(1, CUTOFF)
    identity = _canonical_first(first)
    canonical = backfill.start_user_backfill(identity["userId"], identity["userGeneration"], CUTOFF, dry_run=False)
    assert canonical["runId"] != legacy["runId"]
    assert backfill.enqueue_user_backfill_extraction(
        identity["userId"], identity["userGeneration"], canonical["runId"],
    )["queued"] == 1


def test_transient_source_read_failure_remains_retryable(query_state, monkeypatch):
    tx, (first, _) = query_state
    _apply_first(first)
    original_load = queries.load_session
    def unavailable(*args, **kwargs):
        raise queries.MemoryAccessError("unavailable")
    monkeypatch.setattr(queries, "load_session", unavailable)
    assert jobs.claim_next_memory_agent_job("history-worker") is None
    receipt = _receipt(tx, first)
    assert receipt["status"] == "deferred"
    key = jobs._job_key(first["subject"], receipt["jobId"])
    job = tx.get(key)
    assert job["status"] == "queued" and job["attempts"] == 0
    job["nextAttemptAt"] = "2000-01-01T00:00:00Z"
    tx.put(key, job)
    monkeypatch.setattr(queries, "load_session", original_load)
    assert jobs.claim_next_memory_agent_job("history-worker")["jobId"] == receipt["jobId"]


def test_revoked_legacy_assignment_without_id_cannot_be_read_by_canonical_user(query_state):
    _, (first, _) = query_state
    identity = users.ensure_mapping("student", 1, first["subject"])
    _complete_flow(first)
    with closing(get_connection()) as db, db:
        db.execute("UPDATE student_accounts SET user_id=?,user_generation=? WHERE id=1",
                   (identity["userId"], identity["userGeneration"]))
        db.execute("UPDATE flow_roster_entries SET status='revoked' WHERE student_no='1'")
    run = backfill.start_user_backfill(identity["userId"], identity["userGeneration"], CUTOFF)
    assert backfill.discover_user_backfill_page(identity["userId"], identity["userGeneration"], run["runId"])["items"] == []
    with closing(get_connection()) as db:
        assert sessions._session_scope(db, None, "instance-1", user_id=identity["userId"],
                                       user_generation=identity["userGeneration"]) is None
