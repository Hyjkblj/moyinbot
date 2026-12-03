import hashlib
import json
import sqlite3
from types import SimpleNamespace

import pytest

from app.core.extension_state import Transaction
from app.repositories import memory_flow_sessions


def _event(key, *, snapshot=None):
    return {
        "eventType": "flow.node_draft_saved",
        "idempotencyKey": key,
        "occurredAt": "2026-11-27T10:00:00.000Z",
        "actor": "student",
        "sourceRef": {
            "system": "moyin",
            "entityType": "node_draft",
            "flowId": "flow-1",
            "flowVersionId": "version-1",
            "flowInstanceId": "instance-1",
            "nodeKey": "form-1",
            "nodeInstanceId": "node-instance-1",
        },
        "payload": {"snapshot": snapshot or {"field": "answer"}},
        "allowedUses": ["memory_extraction"],
        "quality": {"sourceConfirmed": True, "time": "source"},
    }


def _scope():
    return (
        {"userId": "42", "accountGeneration": "generation-1"},
        {"flowId": "flow-1", "flowVersionId": "version-1", "flowInstanceId": "instance-1"},
    )


def test_ids_match_utf8_json_stringify_fixture_and_timestamps_are_canonical():
    assert memory_flow_sessions._digest_parts(
        "moyin_flow_task", "\u5b66\u751f42", "generation-1", "instance-1"
    ) == "1c546d2cbfed230fd834eaf839e45d326984e37ec21dbf00fb2df1f217fab789"
    assert memory_flow_sessions._digest_parts("session-1", "draft-\u4e2d\u6587") == (
        "e725624138e64c72b5962573256d1ed9bad33dbbda64e7513416d9477c9381d8"
    )
    assert memory_flow_sessions._source_time("2026-11-27T10:00:00+00:00") == (
        "2026-11-27T10:00:00.000Z"
    )


def test_jsonl_matches_core_ids_and_retries_are_idempotent(tmp_path):
    subject, flow = _scope()
    session_id = memory_flow_sessions._digest_parts(
        "moyin_flow_task", subject["userId"], subject["accountGeneration"], flow["flowInstanceId"]
    )
    meta = memory_flow_sessions._meta(session_id, subject, flow)
    path = tmp_path / "flow" / (session_id + ".jsonl")

    first = memory_flow_sessions._append_event(path, meta, _event("draft-1"))
    retry = memory_flow_sessions._append_event(path, memory_flow_sessions._meta(session_id, subject, flow), _event("draft-1"))

    expected_session_id = hashlib.sha256(
        json.dumps(["moyin_flow_task", "42", "generation-1", "instance-1"], separators=(",", ":")).encode()
    ).hexdigest()
    expected_event_id = hashlib.sha256(
        json.dumps([session_id, "draft-1"], separators=(",", ":")).encode()
    ).hexdigest()
    records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert session_id == expected_session_id
    assert first["eventId"] == expected_event_id
    assert retry == first
    assert [record["recordType"] for record in records] == ["session_meta", "session_event"]
    assert records[0].keys() == {
        "recordType", "schemaVersion", "sessionType", "sessionId", "subject", "flow",
        "purpose", "createdAt", "status",
    }


def test_jsonl_repairs_partial_tail_and_rejects_conflicting_retry(tmp_path):
    subject, flow = _scope()
    session_id = memory_flow_sessions._digest_parts(
        "moyin_flow_task", subject["userId"], subject["accountGeneration"], flow["flowInstanceId"]
    )
    path = tmp_path / "flow" / (session_id + ".jsonl")
    meta = memory_flow_sessions._meta(session_id, subject, flow)
    memory_flow_sessions._append_event(path, meta, _event("draft-1"))
    with path.open("ab") as stream:
        stream.write(b'{"partial":')

    second = memory_flow_sessions._append_event(
        path, memory_flow_sessions._meta(session_id, subject, flow), _event("draft-2")
    )
    assert second["sessionSeq"] == 2
    assert len(path.read_text(encoding="utf-8").splitlines()) == 3
    with pytest.raises(ValueError, match="idempotency"):
        memory_flow_sessions._append_event(
            path, memory_flow_sessions._meta(session_id, subject, flow),
            _event("draft-2", snapshot={"field": "different"}),
        )


def test_jsonl_keeps_unicode_line_separators_inside_payloads(tmp_path):
    subject, flow = _scope()
    session_id = memory_flow_sessions._digest_parts(
        "moyin_flow_task", subject["userId"], subject["accountGeneration"], flow["flowInstanceId"]
    )
    meta = memory_flow_sessions._meta(session_id, subject, flow)
    path = tmp_path / "flow" / (session_id + ".jsonl")
    event = _event("draft-1", snapshot={"field": "a\u2028b\u2029c\u0085d"})

    first = memory_flow_sessions._append_event(path, meta, event)
    assert memory_flow_sessions._append_event(path, meta, event) == first
    assert memory_flow_sessions._append_event(path, meta, _event("draft-2"))["sessionSeq"] == 2


def test_drain_keeps_draft_snapshot_after_submitting_removes_draft(tmp_path, monkeypatch):
    subject, flow = _scope()
    identity = "student:42:generation-1"
    node = {"id": "node-instance-1", "node_key": "form-1"}
    instance = {"status": "in_progress", "completed_at": None}
    with sqlite3.connect(":memory:") as connection:
        connection.row_factory = sqlite3.Row
        connection.executescript("""
            CREATE TABLE node_instances (id TEXT, flow_instance_id TEXT);
            INSERT INTO node_instances VALUES ('node-instance-1', 'instance-1');
            CREATE TABLE node_drafts (
                node_instance_id TEXT, payload TEXT, memory_fill_json TEXT NOT NULL DEFAULT '{}',
                revision INTEGER NOT NULL DEFAULT 0, updated_at TEXT
            );
        """)
        monkeypatch.setattr(memory_flow_sessions, "get_connection", lambda: connection)
        monkeypatch.setattr(memory_flow_sessions, "_flow_rows", lambda *_: (
            subject, flow, identity, instance, [node]
        ))
        monkeypatch.setattr(memory_flow_sessions, "state_root", lambda: tmp_path)
        monkeypatch.setattr(memory_flow_sessions, "_record_node_context", lambda *_: None)
        draft = {"payload": '{"course":"Draft"}', "updated_at": "2026-11-27T10:00:00+00:00"}
        assert memory_flow_sessions._capture_flow_operation(
            "save_node_draft", 42, node["id"], expected_subject_identity=identity, draft_snapshot=draft,
        )

    session_id, path = memory_flow_sessions._session_path(flow, subject)
    records, partial = memory_flow_sessions._read_ledger(
        path, memory_flow_sessions._meta(session_id, subject, flow)
    )
    assert partial is None
    assert records[0]["payload"]["snapshot"] == {"course": "Draft"}


def test_outbox_drains_new_operations_above_previous_capacity(monkeypatch):
    prefix = memory_flow_sessions._OUTBOX_PREFIX
    previous_capacity = 1000
    data = {
        prefix + "operation/queued-" + str(index): {
            "kind": "operation",
            "operationName": "enter_flow",
            "accountId": 42,
            "flowInstanceId": "instance-1",
            "queuedSeq": index + 1,
        }
        for index in range(previous_capacity)
    }
    data["control/sequences/memory_flow_session_outbox"] = previous_capacity
    owner = SimpleNamespace(data=data, key_index=sorted(data))
    transaction = Transaction(owner)
    monkeypatch.setattr(memory_flow_sessions, "current_state", lambda: transaction)
    captured = []
    monkeypatch.setattr(
        memory_flow_sessions,
        "_capture_flow_operation",
        lambda *args, **kwargs: captured.append((args, kwargs)) or True,
    )

    memory_flow_sessions._queue_flow_operation(
        "new-operation", "enter_flow", "student:42:generation-1", 42, flow_instance_id="new-instance"
    )

    queued = transaction.get(prefix + "operation/new-operation")
    assert queued["queuedSeq"] == previous_capacity + 1
    summaries = []
    while transaction.scan(prefix):
        summaries.append(memory_flow_sessions.drain_flow_session_outbox.__wrapped__())

    assert sum(summary["processed"] for summary in summaries) == previous_capacity + 1
    assert all(summary["deferred"] == 0 for summary in summaries)
    assert sum(item[0][3] == "new-instance" for item in captured) == 1
    assert len(transaction.scan(prefix)) == 0


@pytest.mark.parametrize("automatic_approval", [False, True])
def test_submission_retry_after_review_uses_an_immutable_snapshot(tmp_path, monkeypatch, automatic_approval):
    subject, flow = _scope()
    with sqlite3.connect(":memory:") as connection:
        connection.row_factory = sqlite3.Row
        connection.executescript("""
            CREATE TABLE node_instances (id TEXT, flow_instance_id TEXT);
            INSERT INTO node_instances VALUES ('node-instance-1', 'instance-1');
            CREATE TABLE node_submissions (id TEXT, node_instance_id TEXT, attempt_no INTEGER,
                idempotency_key TEXT, payload_snapshot TEXT, submitted_at TEXT, status TEXT,
                memory_fill_json TEXT NOT NULL DEFAULT '{}');
            INSERT INTO node_submissions
                (id, node_instance_id, attempt_no, idempotency_key, payload_snapshot, submitted_at, status)
                VALUES ('sub-1', 'node-instance-1', 1, 'request-1',
                '{"course":"Calculus"}', '2026-11-27T10:00:00+00:00', 'reviewing');
            CREATE TABLE student_uploaded_files (id TEXT, submission_id TEXT, original_name TEXT,
                content_type TEXT, size_bytes INTEGER, sha256 TEXT, created_at TEXT,
                display_order INTEGER);
        """)
        node = {"id": "node-instance-1", "node_key": "form-1", "opened_at": None}
        identity = "student:42:generation-1"
        instance = {
            "status": "in_progress", "completed_at": None,
            "started_at": "2026-11-27T09:00:00+00:00", "config_hash": "config-1",
            "config_snapshot": json.dumps({"nodes": [{"id": "form-1", "kind": "form"}]}),
        }
        monkeypatch.setattr(memory_flow_sessions, "get_connection", lambda: connection)
        monkeypatch.setattr(memory_flow_sessions, "_flow_rows", lambda *_: (
            subject, flow, identity, instance, [node]
        ))
        monkeypatch.setattr(memory_flow_sessions, "state_root", lambda: tmp_path)

        approval_id = "sub-1" if automatic_approval else None
        args = ("submit_node", 42, "node-instance-1", None, "request-1", identity, approval_id)
        assert memory_flow_sessions._capture_flow_operation(*args)
        connection.execute("UPDATE node_submissions SET status = 'approved' WHERE id = 'sub-1'")
        node["opened_at"] = "2026-11-27T09:30:00+00:00"
        assert memory_flow_sessions._capture_flow_operation(*args)

    session_id, path = memory_flow_sessions._session_path(flow, subject)
    records, partial = memory_flow_sessions._read_ledger(
        path, memory_flow_sessions._meta(session_id, subject, flow)
    )
    assert partial is None
    expected_events = ["flow.node_context", "flow.node_submitted"]
    if automatic_approval:
        expected_events.append("flow.node_approved")
        assert records[-1]["payload"] == {"status": "approved", "reviewSource": "automatic"}
        assert records[-1]["occurredAt"] == records[1]["occurredAt"]
    assert [event["eventType"] for event in records] == expected_events
    assert records[1]["payload"] == {"payloadSnapshot": {"course": "Calculus"}}


def test_student_node_context_excludes_private_answer_and_audit_configuration():
    safe = memory_flow_sessions._safe_node_context({
        "id": "answer-1",
        "kind": "answer_sheet",
        "title": "测验",
        "answerSheetKey": {"answers": {"q1": "secret"}},
        "auditScriptParams": {"prompt": "internal"},
        "auditModelCardId": "private-model",
        "answerSheet": {"questions": [{"id": "q1", "content": "2 + 2"}]},
    })

    assert "answerSheetKey" not in safe
    assert "auditScriptParams" not in safe
    assert "auditModelCardId" not in safe
    assert safe["answerSheet"]["questions"] == [{"id": "q1", "content": "2 + 2"}]


def test_account_deletion_removes_only_matching_flow_ledgers(tmp_path):
    subject, flow = _scope()
    removed_meta = memory_flow_sessions._meta("session-removed", subject, flow)
    retained_subject = {"userId": "99", "accountGeneration": "generation-2"}
    retained_flow = {**flow, "flowInstanceId": "instance-2"}
    retained_meta = memory_flow_sessions._meta("session-retained", retained_subject, retained_flow)
    directory = tmp_path / "sessions" / "flow"
    directory.mkdir(parents=True)
    removed = directory / "session-removed.jsonl"
    retained = directory / "session-retained.jsonl"
    removed.write_text(json.dumps(removed_meta) + "\n", encoding="utf-8")
    retained.write_text(json.dumps(retained_meta) + "\n", encoding="utf-8")
    owner = SimpleNamespace(root=tmp_path, data={"deletions/student:42:generation-1": {"status": "purged"}})

    assert memory_flow_sessions.cleanup_deleted_flow_sessions(owner) == 1
    assert not removed.exists()
    assert retained.exists()
