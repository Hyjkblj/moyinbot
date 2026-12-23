"""Historical backfill range discovery against an isolated database."""
import os
from contextlib import closing
from types import SimpleNamespace

import pytest

from app.core import extension_state, unified_memory_migration
from app.core.config import settings
from app.core.database import SCHEMA, get_connection
from app.repositories import memory_history_backfill as backfill
from test_memory_agent_integration import IsolatedOwner

DATE = "2026-01-01T00:00:00Z"


@pytest.fixture
def backfill_environment(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "database_path", str(tmp_path / "backfill.db"))
    monkeypatch.setenv("DATABASE_PATH", settings.database_path)
    with closing(get_connection()) as db, db:
        db.executescript(SCHEMA)
    unified_memory_migration.migrate_unified_memory()
    with closing(get_connection()) as db, db:
        config = '{"nodes":[],"edges":[]}'
        db.execute("INSERT INTO flows(id,name,status,owner_id,created_at,updated_at) "
                   "VALUES ('flow','history','published','1',?,?)", (DATE, DATE))
        db.execute("INSERT INTO flow_versions(id,flow_id,version_no,config_snapshot,config_hash,"
                   "status,published_by,published_at) VALUES ('version','flow',1,?,'h','published','1',?)",
                   (config, DATE))
        db.execute("INSERT INTO student_accounts(id,student_no,name,password_hash,created_at,updated_at) "
                   "VALUES (1,'1','student','-',?,?)", (DATE, DATE))
        db.execute("INSERT INTO flow_roster_entries(flow_id,student_no,name,created_at,updated_at,updated_by) "
                   "VALUES ('flow','1','student',?,?,'1')", (DATE, DATE))
        for number in (2, 3):
            db.execute(
                "INSERT INTO flow_versions(id,flow_id,version_no,config_snapshot,config_hash,"
                "status,published_by,published_at) VALUES (?,?,?,?,?,?,?,?)",
                (f"version-{number}", "flow", number, config, f"h{number}", "published", "1", DATE))
        for instance, status, completed in (("completed-flow", "completed", "2026-11-30T00:00:00Z"),
                                            ("running-flow", "in_progress", None),
                                            ("future-flow", "completed", "2026-12-20T00:00:00Z")):
            db.execute("INSERT INTO flow_instances(id,flow_version_id,student_account_id,status,started_at,"
                       "completed_at,last_active_at) VALUES (?,?,1,?,?,?,?)",
                       (instance, {"completed-flow": "version", "running-flow": "version-2",
                                  "future-flow": "version-3"}[instance], status, DATE, completed, DATE))
    owner = IsolatedOwner(extension_state.state_root(), os.environ.copy())
    owner.start()
    try:
        yield SimpleNamespace(
            start=lambda cutoff, dry_run=True: backfill.start_backfill(1, cutoff, dry_run=dry_run),
            discover=lambda run_id: backfill.discover_backfill_page(1, run_id),
            coverage=lambda: backfill.coverage(1),
            enqueue=lambda run_id: backfill.enqueue_backfill_extraction(1, run_id),
            unified_preview=lambda cutoff: backfill.preview_unified_task_backfill(cutoff=cutoff),
        )
    finally:
        owner.stop()


def test_backfill_plan_is_stable(backfill_environment):
    assert backfill_environment.start("2026-12-02T00:00:00Z")["runId"] == backfill_environment.start("2026-12-02T00:00:00Z")["runId"]


def test_backfill_lists_only_finished_flows_within_cutoff(backfill_environment):
    run = backfill_environment.start("2026-12-02T00:00:00Z")
    page = backfill_environment.discover(run["runId"])
    assert [item["flowInstanceId"] for item in page["items"]] == ["completed-flow"]
    assert page["coverage"] == "complete"


def test_backfill_coverage_is_incomplete_until_enumeration_finishes(backfill_environment):
    run = backfill_environment.start("2026-12-02T00:00:00Z")
    assert backfill_environment.coverage()["complete"] is False
    backfill_environment.discover(run["runId"])
    assert backfill_environment.coverage()["complete"] is False
    apply_run = backfill_environment.start("2026-12-02T00:00:00Z", dry_run=False)
    backfill_environment.enqueue(apply_run["runId"])
    assert backfill_environment.coverage()["complete"] is True

def test_preview_cannot_enqueue_and_apply_is_idempotent(backfill_environment):
    run = backfill_environment.start("2026-12-02T00:00:00Z")
    with pytest.raises(ValueError, match="dry-run"):
        backfill_environment.enqueue(run["runId"])
    run = backfill_environment.start("2026-12-02T00:00:00Z", dry_run=False)
    first = backfill_environment.enqueue(run["runId"])
    second = backfill_environment.enqueue(run["runId"])
    assert first["queued"] == 1
    assert second["queued"] == 0
    assert first["items"] == ["completed-flow"]


def test_periodic_discovery_keeps_preview_read_only(backfill_environment, monkeypatch):
    monkeypatch.setattr(settings, "memory_history_backfill_enabled", True)
    first = backfill.discover_backfill_subjects()
    second = backfill.discover_backfill_subjects()
    assert first["started"] == second["started"] == 1
    coverage = backfill_environment.coverage()
    assert len(coverage["runs"]) == 1
    assert coverage["runs"][0]["status"] == "preview"
    assert coverage["runs"][0]["processed"] == 0


def test_unified_preview_excludes_undelivered_events(backfill_environment):
    with closing(get_connection()) as db, db:
        db.execute(
            "INSERT INTO audit_logs(actor_id,action,entity_type,entity_id,after_data,created_at) "
            "VALUES ('u','task.completed','unified_task_event','delivered','{}',?)", (DATE,),
        )
        delivered_audit = db.execute("SELECT last_insert_rowid()").fetchone()[0]
        db.execute(
            "INSERT INTO unified_memory_event_delivery(audit_id,user_id,user_generation,session_ref) "
            "VALUES (?,?,?,?)", (delivered_audit, "u_1", "g1", "unified-task-delivered"),
        )
        db.execute(
            "INSERT INTO audit_logs(actor_id,action,entity_type,entity_id,after_data,created_at) "
            "VALUES ('u','task.completed','unified_task_event','pending','{}',?)", (DATE,),
        )
        pending_audit = db.execute("SELECT last_insert_rowid()").fetchone()[0]
        db.execute(
            "INSERT INTO unified_memory_event_delivery(audit_id,user_id,user_generation) "
            "VALUES (?,?,?)", (pending_audit, "u_1", "g1"),
        )
    plan = backfill_environment.unified_preview("2026-12-02T00:00:00Z")
    assert [item["eventId"] for item in plan["items"]] == ["delivered"]
