"""Targeted read-projection invariants for the student memory graph."""
import json
import sqlite3
from datetime import UTC, datetime, timedelta

import pytest

from app.repositories import memory_graph_projection as graph
from app.repositories.flow_instances import _draft_value_hash


def test_snapshot_and_cursor_tokens_bind_identity_query_and_page_size(monkeypatch):
    monkeypatch.setattr(graph, "_token_key", lambda identity, purpose: (identity + purpose).encode())
    identity = "student:42:generation-1"
    now = datetime.now(UTC).isoformat()
    token = graph._snapshot_token("a" * 64, identity, now)

    assert graph._snapshot_claims(token, identity)["stateHash"] == "a" * 64
    with pytest.raises(graph.GraphProjectionError, match="snapshot_refresh_required"):
        graph._snapshot_claims(token, "student:43:generation-1")

    page = graph._cursor("snapshot-one", identity, "activity", 2, {"sessionRef": None, "limit": 2})
    assert graph._offset(page, "snapshot-one", identity, "activity", {"sessionRef": None, "limit": 2}) == 2
    with pytest.raises(graph.GraphProjectionError, match="stale_cursor"):
        graph._offset(page, "snapshot-one", identity, "activity", {"sessionRef": None, "limit": 3})


def test_evidence_detail_returns_exact_unicode_codepoint_span():
    event = {"event": {"payload": {"payloadSnapshot": {"class": "📘24软件工程3班"}}},
             "sessionRef": "source-session"}
    span = {"sourceEventRef": "event-one", "sessionRef": "source-session",
            "sourceRevisionHash": "revision-hash", "locator": {"path": ["payload", "payloadSnapshot", "class"]},
            "span": [3, 7], "unit": "unicode_codepoint"}

    detail = graph._evidence_detail(span, {"event-one": event})

    assert detail["excerpt"] == "软件工程"
    assert detail["span"] == [3, 7]
    assert detail["sourceRevision"] == "revision-hash"


def test_session_context_reuses_source_node_without_creating_local_occurrence():
    source_ref = "source-session"
    target_ref = "target-session"
    event = {"eventId": "prefill-event", "eventType": "memory.prefill_applied", "sessionSeq": 1,
             "payload": {"memoryRefs": ["memory-one"], "sourceSessionRefs": [source_ref],
                         "fields": [{"fieldId": "major", "memoryRef": "memory-one", "memoryRevision": 1,
                                     "sourceSessionRef": source_ref}], "relationRefs": []}}
    sessions = {target_ref: {"events": [event]}}
    memories = {"memory-one": {"sourceSessionRefs": [source_ref]}}
    nodes = {"memory-one": {"kind": "candidateEntity", "candidateRef": "candidate-one"}}

    contexts, accepted = graph._context_refs(sessions, memories, nodes, {}, {"prefill-event": {"event": event}})

    context = contexts[target_ref][0]
    assert context["nodeRefs"] == [{"kind": "candidateEntity", "candidateRef": "candidate-one"}]
    assert context["sourceSessionRef"] == source_ref
    assert context["countsAsEntityOccurrence"] is False
    assert context["countsAsEntityEvidence"] is False
    assert accepted == []


def test_accepted_use_requires_current_submission_attempt_hash_and_memory_revision():
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    connection.executescript("""
        CREATE TABLE node_submissions (
            id TEXT, node_instance_id TEXT, status TEXT, payload_snapshot TEXT,
            memory_fill_json TEXT, attempt_no INTEGER
        );
        CREATE TABLE node_instances (
            id TEXT, attempt_no INTEGER, attempt_reset_no INTEGER, flow_instance_id TEXT
        );
        CREATE TABLE flow_instances (id TEXT, student_account_id INTEGER);
    """)
    memory = {"memory-one": {"version": 3, "status": "active"}}
    value_hash = _draft_value_hash("软件工程")
    fill = {"major": {"memoryRef": "memory-one", "memoryRevision": 3,
                      "valueHash": value_hash, "sourceRefs": ["source-session"],
                      "answerKey": "major"}}
    connection.execute("INSERT INTO flow_instances VALUES ('flow-instance', 42)")
    connection.execute("INSERT INTO node_instances VALUES ('node-instance', 2, 1, 'flow-instance')")
    connection.execute("""INSERT INTO node_submissions VALUES
        ('submission', 'node-instance', 'approved', ?, ?, 2)""",
                       (json.dumps({"major": "软件工程"}), json.dumps(fill)))
    item = {"event": {"payload": {"target": {"submissionId": "submission",
                                               "nodeInstanceId": "node-instance",
                                               "flowInstanceId": "flow-instance", "attemptNo": 2},
                               "fields": [{"fieldId": "major", "memoryRef": "memory-one",
                                           "memoryRevision": 3, "valueHash": value_hash,
                                           "sourceSessionRef": "source-session"}]}},
            "memoryRefs": ["memory-one"], "sourceSessionRefs": ["source-session"], "fields": [
                {"fieldId": "major", "memoryRef": "memory-one", "memoryRevision": 3,
                 "valueHash": value_hash, "sourceSessionRef": "source-session"}]}

    assert graph._accepted_is_valid(item, memory, connection, account_id=42)
    memory["memory-one"]["version"] = 4
    assert not graph._accepted_is_valid(item, memory, connection, account_id=42)
    connection.close()


def test_accepted_use_validates_canonical_receiver_submission_without_student_fk():
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    connection.executescript("""
        CREATE TABLE node_submissions (
            id TEXT, node_instance_id TEXT, status TEXT, payload_snapshot TEXT,
            memory_fill_json TEXT, attempt_no INTEGER
        );
        CREATE TABLE node_instances (
            id TEXT, attempt_no INTEGER, attempt_reset_no INTEGER, flow_instance_id TEXT
        );
        CREATE TABLE flow_instances (
            id TEXT, student_account_id INTEGER, receiver_user_id TEXT,
            receiver_user_generation TEXT
        );
    """)
    memory = {"memory-one": {"version": 3, "status": "active"}}
    value_hash = _draft_value_hash("软件工程")
    fill = {"major": {"memoryRef": "memory-one", "memoryRevision": 3,
                      "valueHash": value_hash, "sourceRefs": ["source-session"],
                      "answerKey": "major"}}
    connection.execute("INSERT INTO flow_instances VALUES ('flow-instance', NULL, 'u_receiver', 'g-receiver')")
    connection.execute("INSERT INTO node_instances VALUES ('node-instance', 2, 1, 'flow-instance')")
    connection.execute("""INSERT INTO node_submissions VALUES
        ('submission', 'node-instance', 'approved', ?, ?, 2)""",
                       (json.dumps({"major": "软件工程"}), json.dumps(fill)))
    item = {"event": {"payload": {"target": {"submissionId": "submission",
                                               "nodeInstanceId": "node-instance",
                                               "flowInstanceId": "flow-instance", "attemptNo": 2},
                               "fields": [{"fieldId": "major", "memoryRef": "memory-one",
                                           "memoryRevision": 3, "valueHash": value_hash,
                                           "sourceSessionRef": "source-session"}]}},
            "memoryRefs": ["memory-one"], "sourceSessionRefs": ["source-session"], "fields": [
                {"fieldId": "major", "memoryRef": "memory-one", "memoryRevision": 3,
                 "valueHash": value_hash, "sourceSessionRef": "source-session"}]}

    assert graph._accepted_is_valid(
        item, memory, connection, account_id=None,
        user_id="u_receiver", user_generation="g-receiver",
    )
    connection.close()


def test_layout_replay_is_deterministic_and_uses_recent_distinct_days():
    now = datetime(2026, 12, 16, tzinfo=UTC)
    event = lambda day, ref: {"recordedAt": (now - timedelta(days=day)).isoformat(),
                              "eventRef": ref, "occurredAt": (now - timedelta(days=day)).isoformat()}
    one_group = [{"event": event(0, "one"), "eventRef": "one", "weight": 1.0}]
    repeated = [{"event": event(0, "one"), "eventRef": "one", "weight": 1.0}]
    repeated_groups = [
        {"event": event(day, str(day)), "eventRef": str(day), "weight": 1.0} for day in (0, 1, 4)
    ]

    assert graph._replay_layout(one_group, now, "complete") == "approaching"
    assert graph._replay_layout(repeated, now, "complete") == "approaching"
    assert graph._replay_layout(repeated_groups, now, "complete") == "colliding"
    assert graph._replay_layout(repeated_groups, now, "partial") == "unknown"


def test_load_sessions_discovers_canonical_receiver_without_student_fk(monkeypatch):
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    connection.executescript("""
        CREATE TABLE flow_instances (
            id TEXT, flow_version_id TEXT, student_account_id INTEGER,
            assignment_id INTEGER, receiver_user_id TEXT, receiver_user_generation TEXT,
            started_at TEXT
        );
        CREATE TABLE flow_versions (id TEXT, flow_id TEXT);
        CREATE TABLE flows (id TEXT, name TEXT);
        CREATE TABLE flow_roster_entries (
            id INTEGER, flow_id TEXT, status TEXT, binding_state TEXT,
            receiver_user_id TEXT, receiver_user_generation TEXT
        );
        INSERT INTO flow_versions VALUES ('version', 'flow');
        INSERT INTO flows VALUES ('flow', 'Canonical flow');
        INSERT INTO flow_instances VALUES
            ('instance', 'version', NULL, 11, 'u_receiver', 'g-receiver', '2026-12-29T00:00:00Z');
        INSERT INTO flow_roster_entries VALUES
            (11, 'flow', 'active', 'bound', 'u_receiver', 'g-receiver');
    """)
    monkeypatch.setattr(
        graph, "_session_meta",
        lambda *_args, **kwargs: {"sessionRef": "session-ref", "status": "active",
                                  "coverage": "complete", "watermark": 1,
                                  "events": [], "flow": {}, "meta": {},
                                  "identity": "teacher:1:g", "flowName": _args[3]},
    )

    sessions = graph._load_sessions(
        None, "teacher:1:g", [], connection,
        user_id="u_receiver", user_generation="g-receiver",
    )

    assert sessions["session-ref"]["flowName"] == "Canonical flow"
    connection.execute("UPDATE flow_roster_entries SET status='revoked' WHERE id=11")
    assert graph._load_sessions(
        None, "teacher:1:g", [], connection,
        user_id="u_receiver", user_generation="g-receiver",
    ) == {}
