"""Focused regressions for private graph snapshots and revision fences."""
import copy
import json
import sqlite3
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.core import database
from app.core.extension_state import Transaction
from app.repositories import memory_agent_queries as queries
from app.repositories import memory_graph_projection as graph
from app.repositories import student_memory_graph_cache as cache


def _revision(source=1, fence=0):
    return {"ownerSourceRevision": source, "ownerPrivacyFenceRevision": fence,
            "sqlSourceRevision": 1, "sqlPrivacyFenceRevision": 0,
            "privacyFenceRevision": f"{fence}:0"}


@pytest.fixture
def snapshot_env(tmp_path, monkeypatch):
    identity = "student:42:generation-one"
    monkeypatch.setattr(cache.settings, "database_path", str(tmp_path / "app.db"))
    monkeypatch.setattr(graph, "get_connection", lambda: nullcontext(None))
    monkeypatch.setattr(graph, "subject_key", lambda *args, **kwargs: identity)
    monkeypatch.setattr(graph, "_snapshot_token", lambda *args: "snapshot-one")
    revision = _revision()
    monkeypatch.setattr(graph, "_graph_revision_stamp", lambda *args: copy.deepcopy(revision))
    builds = []

    def build(*args):
        builds.append(True)
        return {"snapshotId": "snapshot-one", "asOf": datetime.now(UTC).isoformat(),
                "sourceStateHash": "a" * 64, "taxonomyHash": graph.taxonomy_snapshot()["taxonomyHash"],
                "coverage": {"status": "complete"}, "stats": graph._empty_stats(),
                "memories": {}, "sessionGraphs": {}, "sessions": {}, "sessionRelations": {},
                "nodes": {"entity-one": {"kind": "entity", "entityRef": "entity-one"}},
                "relations": {}, "events": {}}

    monkeypatch.setattr(graph, "_build_projection", build)
    return identity, revision, builds


def test_cold_then_ready_uses_one_build(snapshot_env):
    identity, _, builds = snapshot_env
    first = graph.read_graph_bootstrap.__wrapped__(42)
    second = graph.read_graph_bootstrap.__wrapped__(42)
    assert first["status"] == second["status"] == "ready"
    assert first["data"] == second["data"]
    assert len(builds) == 1
    assert cache.read_snapshot(identity)["data"] == first["data"]
    assert cache.read_snapshot("student:42:generation-two") is None


def test_additive_revision_returns_stale_but_fence_forces_rebuild(snapshot_env):
    _, revision, builds = snapshot_env
    graph.read_graph_bootstrap.__wrapped__(42)
    revision.update(_revision(source=2))
    assert graph.read_graph_bootstrap.__wrapped__(42)["status"] == "stale"
    assert len(builds) == 1
    revision.update(_revision(source=3, fence=1))
    result = graph.read_graph_bootstrap.__wrapped__(42)
    assert result["status"] == "ready"
    assert result["privacyFenceRevision"] == "1:0"
    assert len(builds) == 2


@pytest.mark.parametrize("corruption", ["json", "structure", "policy", "expiry"])
def test_invalid_snapshot_rebuilds(snapshot_env, corruption):
    identity, _, builds = snapshot_env
    graph.read_graph_bootstrap.__wrapped__(42)
    path = cache._path(identity, create=False)
    value = json.loads(path.read_text(encoding="utf-8"))
    if corruption == "json":
        path.write_text("{", encoding="utf-8")
    else:
        if corruption == "structure":
            value["manifest"].pop("stats")
        elif corruption == "policy":
            value["manifest"]["policyVersion"] = "obsolete"
        else:
            value["manifest"]["refreshAfter"] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        path.write_text(json.dumps(value), encoding="utf-8")
    assert graph.read_graph_bootstrap.__wrapped__(42)["status"] == "ready"
    assert len(builds) == 2


def test_failed_atomic_replace_keeps_previous_snapshot(snapshot_env, monkeypatch):
    identity, _, _ = snapshot_env
    graph.read_graph_bootstrap.__wrapped__(42)
    previous = cache.read_snapshot(identity)

    def fail(*args):
        raise OSError("replace failed")

    monkeypatch.setattr(cache.os, "replace", fail)
    with pytest.raises(OSError):
        cache.publish_snapshot(identity, previous["manifest"], previous["data"])
    assert cache.read_snapshot(identity) == previous
    assert not list(cache._root(create=False).glob(".*.tmp"))


def test_concurrent_privacy_change_never_publishes(snapshot_env, monkeypatch):
    identity, _, _ = snapshot_env
    stamps = iter([_revision(), _revision(), _revision(2, 1), _revision(2, 1), _revision(3, 2)])
    monkeypatch.setattr(graph, "_graph_revision_stamp", lambda *args: next(stamps))
    with pytest.raises(graph.GraphProjectionError, match="snapshot_refresh_required"):
        graph.read_graph_bootstrap.__wrapped__(42)
    assert cache.read_snapshot(identity) is None


def test_owner_revision_is_subject_scoped_and_noop_does_not_change_it():
    tx = Transaction(SimpleNamespace(data={}, key_index=[]))
    key = "subjects/student:42:generation-one/memoryAgent/relations/relation-one"
    tx.put(key, {"status": "active"})
    source = "subjects/student:42:generation-one/contentRendering/graphSourceRevision"
    fence = "subjects/student:42:generation-one/contentRendering/privacyFenceRevision"
    assert tx.get(source) == 1
    assert tx.get(fence, 0) == 0
    tx.put(key, {"status": "active"})
    assert tx.get(source) == 1
    tx.delete(key)
    assert tx.get(source) == 2
    assert tx.get(fence) == 1
    assert tx.get(source.replace("42", "43")) is None


def test_sql_account_name_and_status_raise_fence():
    connection = sqlite3.connect(":memory:")
    connection.executescript(database.SCHEMA)
    connection.execute("""INSERT INTO student_accounts(id,student_no,name,password_hash,created_at,updated_at)
                          VALUES(42,'fixture-42','Fixture','unused','now','now')""")
    connection.execute("UPDATE student_accounts SET name='Changed' WHERE id=42")
    revision = connection.execute("SELECT graph_revision,privacy_fence_revision FROM student_memory_graph_revisions").fetchone()
    assert revision[0] > 0 and revision[1] == 1
    connection.execute("UPDATE student_accounts SET status='disabled' WHERE id=42")
    assert connection.execute("SELECT privacy_fence_revision FROM student_memory_graph_revisions").fetchone()[0] == 2
    connection.close()


def test_evidence_reuses_authorized_session_reads(monkeypatch):
    monkeypatch.setattr(queries, "authorize_scope", lambda *args, **kwargs: "student:42:generation-one")
    calls = []
    event = {"eventId": "event-one", "eventType": "chat.user_message", "actor": "student",
             "quality": {"sourceConfirmed": True, "time": "source"}}

    def load(*args, **kwargs):
        calls.append(True)
        return {"events": [event], "sessionHash": "hash", "sourceVersion": "version", "asOfSessionSeq": 1}

    monkeypatch.setattr(queries, "load_session", load)
    scope = {"subject": {"userId": "42", "accountGeneration": "generation-one"},
             "purpose": "memory_extraction", "authorizedSessionRefs": ["session-one"],
             "sourceWatermarks": {"session-one": 1}}
    read_cache = {}
    for _ in range(3):
        assert "event-one" in queries.collect_evidence(scope, ["event-one"], read_cache=read_cache)
    assert len(calls) == 1


def test_external_ledger_requires_live_source_validation(snapshot_env):
    identity, _, builds = snapshot_env
    graph.read_graph_bootstrap.__wrapped__(42)
    previous = cache.read_snapshot(identity)
    previous["manifest"]["requiresLiveSourceValidation"] = True
    cache.publish_snapshot(identity, previous["manifest"], previous["data"])
    graph.read_graph_bootstrap.__wrapped__(42)
    assert len(builds) == 2


def test_worker_backoff_preserves_newer_dirty_updates(monkeypatch):
    tx = Transaction(SimpleNamespace(data={}, key_index=[]))
    monkeypatch.setattr(graph, "current_state", lambda: tx)
    subject = "student:42:generation-one"
    graph._queue_graph_projection_dirty(tx, subject, _revision())
    assert len(graph.list_graph_projection_dirty.__wrapped__()) == 1


def test_teacher_graph_dirty_marker_can_be_acknowledged(monkeypatch):
    tx = Transaction(SimpleNamespace(data={}, key_index=[]))
    monkeypatch.setattr(graph, "current_state", lambda: tx)
    subject = "teacher:7:generation-one"
    graph._queue_graph_projection_dirty(tx, subject, _revision())

    assert graph.acknowledge_graph_projection_dirty.__wrapped__(subject, 1, 0) is True
    graph.defer_graph_projection_dirty.__wrapped__(subject)
    assert graph.list_graph_projection_dirty.__wrapped__() == []
    graph._queue_graph_projection_dirty(tx, subject, _revision(2))
    assert graph.acknowledge_graph_projection_dirty.__wrapped__(subject, 1, 0) is False
    assert len(graph.list_graph_projection_dirty.__wrapped__()) == 1


def test_windows_sharing_violation_retries_file_update(monkeypatch):
    monkeypatch.setattr(cache.os, "name", "nt")
    monkeypatch.setattr(cache.time, "sleep", lambda *args: None)
    calls = []

    def update():
        calls.append(True)
        if len(calls) == 1:
            error = PermissionError("sharing violation")
            error.winerror = 32
            raise error
        return "updated"

    assert cache._update_file(update) == "updated"
    assert len(calls) == 2
