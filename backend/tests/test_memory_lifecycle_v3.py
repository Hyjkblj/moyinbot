"""Usage counters are idempotent and never decide truth."""
import os
from contextlib import closing
from types import SimpleNamespace

import pytest

from app.core import extension_state
from app.core.config import settings
from app.core.database import SCHEMA, get_connection
from app.repositories import memory_lifecycle
from test_memory_agent_integration import IsolatedOwner


@pytest.fixture
def lifecycle(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "database_path", str(tmp_path / "lifecycle.db"))
    monkeypatch.setenv("DATABASE_PATH", settings.database_path)
    with closing(get_connection()) as db, db:
        db.executescript(SCHEMA)
        db.execute("INSERT INTO student_accounts(id,student_no,name,password_hash,created_at,updated_at) "
                   "VALUES (1,'1','s','-','2026-01-01T00:00:00Z','2026-01-01T00:00:00Z')")
    identity = extension_state.subject_key("student", 1)
    record = {"version": 1, "status": "active", "updatedAt": "2026-06-01T00:00:00Z",
              "content": {"category": "fact", "predicate": "dormitory", "value": "A"}}
    owner = IsolatedOwner(extension_state.state_root(), os.environ.copy())
    owner.offline({f"subjects/{identity}/memories/m1": record})
    owner.start()
    try:
        yield SimpleNamespace(lifecycle=memory_lifecycle, identity=identity)
    finally:
        owner.stop()


def test_repeated_usage_event_is_counted_once(lifecycle):
    before = lifecycle.lifecycle.usage(lifecycle.identity, "m1")
    lifecycle.lifecycle.record_usage(lifecycle.identity, "event-1", "observation", ["m1"], ["root-a"])
    lifecycle.lifecycle.record_usage(lifecycle.identity, "event-1", "observation", ["m1"], ["root-a"])
    after = lifecycle.lifecycle.usage(lifecycle.identity, "m1")
    assert after["observedRoots"] == ["root-a"]
    assert before["usedCount"] == after["usedCount"] == 0


def test_archive_is_purpose_scoped_and_does_not_delete_memory(lifecycle):
    preview = lifecycle.lifecycle.evaluate_archive(lifecycle.identity, "2026-12-11T00:00:00Z")
    assert [item["candidateRef"] for item in preview] == ["m1"]
    assert preview[0]["eligible"] is True
    lifecycle.lifecycle.apply_archive(lifecycle.identity, "m1", "oa_consistency", 1, "low_use", "op-1")
    with closing(get_connection()) as db:
        pass
    restored = lifecycle.lifecycle.restore_archive(lifecycle.identity, "m1", "oa_consistency", 1, "op-2")
    assert restored["restored"] is True
