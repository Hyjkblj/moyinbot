from app.repositories import memory_agent_queries as queries
from app.repositories import memory_consistency_sources as sources
from app.repositories import memory_flow_sessions
from app.repositories import memory_source_access as source_access
from app.repositories import memory_variable_projection as projection


def _database():
    import sqlite3

    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    connection.executescript(
        """
        CREATE TABLE flows (
            id TEXT PRIMARY KEY, owner_id TEXT, publisher_user_id TEXT,
            publisher_user_generation TEXT, kind TEXT, status TEXT, name TEXT
        );
        CREATE TABLE student_accounts (
            id INTEGER PRIMARY KEY, user_id TEXT, user_generation TEXT,
            status TEXT, account_kind TEXT
        );
        CREATE TABLE flow_versions (
            id TEXT PRIMARY KEY, flow_id TEXT, version_no INTEGER,
            config_snapshot TEXT, status TEXT
        );
        CREATE TABLE flow_instances (
            id TEXT PRIMARY KEY, flow_version_id TEXT, student_account_id INTEGER,
            receiver_user_id TEXT, receiver_user_generation TEXT,
            status TEXT, completed_at TEXT, assignment_id INTEGER
        );
        CREATE TABLE flow_roster_entries (
            id INTEGER PRIMARY KEY, flow_id TEXT, status TEXT, binding_state TEXT,
            receiver_user_id TEXT, receiver_user_generation TEXT
        );
        CREATE TABLE node_instances (
            id TEXT PRIMARY KEY, flow_instance_id TEXT, node_key TEXT,
            attempt_no INTEGER, attempt_reset_no INTEGER, status TEXT
        );
        CREATE TABLE node_submissions (
            id TEXT PRIMARY KEY, node_instance_id TEXT, attempt_no INTEGER,
            status TEXT, submitted_at TEXT
        );
        INSERT INTO flows VALUES
            ('source-flow', 'legacy-owner', 'u_publisher', 'g-publisher',
             'normal', 'published', 'Source flow');
        INSERT INTO flow_versions VALUES
            ('source-version', 'source-flow', 1, '{"nodes":[{"id":"source-key","kind":"form"}]}', 'published');
        INSERT INTO flow_roster_entries VALUES
            (11, 'source-flow', 'active', 'bound', 'u_receiver', 'g-receiver');
        INSERT INTO flow_instances VALUES
            ('source-instance', 'source-version', NULL, 'u_receiver', 'g-receiver',
             'completed', '2026-12-29T00:00:00Z', 11);
        INSERT INTO node_instances VALUES
            ('source-node', 'source-instance', 'source-key', 1, 0, 'approved');
        INSERT INTO node_submissions VALUES
            ('source-submission', 'source-node', 1, 'approved', '2026-12-29T00:00:00Z');
        """
    )
    return connection


def test_canonical_receiver_can_read_its_approved_historical_source(monkeypatch):
    connection = _database()
    monkeypatch.setattr(sources, "version_config", lambda *_: {"nodes": [{"id": "source-key", "kind": "form"}]})
    monkeypatch.setattr(sources, "resolve_routes", lambda *_: (set(), set(), {"source-key"}))
    target = {
        "submission_id": "target-submission",
        "node_instance_id": "target-node",
        "student_account_id": None,
        "receiver_user_id": "u_receiver",
        "receiver_user_generation": "g-receiver",
        "publisher_user_id": "u_target-publisher",
        "publisher_user_generation": "g-target-publisher",
        "owner_id": "legacy-target-owner",
    }
    source = {
        "submissionId": "source-submission",
        "attemptNo": 1,
        "nodeInstanceId": "source-node",
        "nodeKey": "source-key",
        "flowInstanceId": "source-instance",
        "publishedFlowVersionId": "source-version",
        "flowId": "source-flow",
    }

    assert sources._approved_source(connection, target, source, historical=True, cross_teacher=True) is not None


def test_canonical_receiver_source_is_generation_scoped(monkeypatch):
    connection = _database()
    monkeypatch.setattr(sources, "version_config", lambda *_: {"nodes": [{"id": "source-key", "kind": "form"}]})
    monkeypatch.setattr(sources, "resolve_routes", lambda *_: (set(), set(), {"source-key"}))
    target = {
        "submission_id": "target-submission",
        "node_instance_id": "target-node",
        "student_account_id": None,
        "receiver_user_id": "u_receiver",
        "receiver_user_generation": "g-other",
        "publisher_user_id": "u_target-publisher",
        "publisher_user_generation": "g-target-publisher",
        "owner_id": "legacy-target-owner",
    }
    source = {
        "submissionId": "source-submission",
        "attemptNo": 1,
        "nodeInstanceId": "source-node",
        "nodeKey": "source-key",
        "flowInstanceId": "source-instance",
        "publishedFlowVersionId": "source-version",
        "flowId": "source-flow",
    }

    assert sources._approved_source(connection, target, source, historical=True, cross_teacher=True) is None


def test_historical_versions_accept_a_canonical_receiver_pair(monkeypatch):
    connection = _database()
    monkeypatch.setattr(source_access, "assert_student_roster_access", lambda *_: None)
    flow = {
        "flowId": "source-flow",
        "flowVersionId": "source-version",
        "flowInstanceId": "source-instance",
    }

    assert source_access.historical_version_ids(
        connection, flow, user_id="u_receiver", user_generation="g-receiver",
    ) == {"source-version"}


def test_retained_oa_session_uses_canonical_historical_versions(monkeypatch, tmp_path):
    subject = {"userId": "u_receiver", "accountGeneration": "g-receiver"}
    flow = {"flowId": "source-flow", "flowVersionId": "source-version", "flowInstanceId": "source-instance"}
    meta = {
        "recordType": "session_meta", "schemaVersion": 1, "sessionType": "moyin_flow_task",
        "sessionId": "session-ref", "subject": subject, "purpose": "student_assistant", "status": "active",
        "flow": flow,
    }
    captured = {}
    flow_path = tmp_path / "sessions" / "flow" / "session-ref.jsonl"
    flow_path.parent.mkdir(parents=True)
    flow_path.write_text("session\n", encoding="utf-8")
    monkeypatch.setattr(queries, "state_root", lambda: tmp_path)
    monkeypatch.setattr(queries, "current_state", lambda: type("State", (), {"get": lambda *_: None})())
    monkeypatch.setattr(queries, "authorize_scope", lambda *_args, **_kwargs: "teacher:1:g")
    monkeypatch.setattr(queries, "_read_records", lambda *_args, **_kwargs: (meta, [], False))
    monkeypatch.setattr(queries.memory_flow_sessions, "_session_scope",
                        lambda *_args, **_kwargs: (subject, flow, "teacher:1:g"))
    monkeypatch.setattr(queries.memory_flow_sessions, "_meta", lambda *_args, **_kwargs: meta)
    monkeypatch.setattr(queries.memory_flow_sessions, "_same_scope", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(queries.memory_flow_sessions, "_session_path",
                        lambda *_args: ("session-ref", tmp_path / "session-ref.jsonl"))
    monkeypatch.setattr(queries.memory_flow_sessions, "_valid_event", lambda *_args, **_kwargs: True)

    def historical(_connection, active_flow, **kwargs):
        captured["flow"] = active_flow
        captured.update(kwargs)
        return {"source-version"}

    monkeypatch.setattr(source_access, "historical_version_ids", historical)

    result = queries.load_session(
        {
            "taskKind": "extract", "purpose": "memory_extraction", "taskId": "task",
            "operationId": "operation", "subject": subject,
            "authorizedSessionRefs": ["session-ref"], "sourceWatermarks": {"session-ref": 0},
            "callBudget": {"maxCalls": 1, "maxReferences": 1, "maxResultBytes": 1024},
        },
        "session-ref", retained_oa=True,
    )

    assert result["coverage"] == "complete"
    assert captured == {
        "flow": flow, "user_id": "u_receiver", "user_generation": "g-receiver",
    }


def test_consistency_support_scope_uses_canonical_receiver_pair(monkeypatch):
    captured = {}
    event = {
        "eventId": "event-1", "eventType": "flow.node_submitted",
        "sourceRef": {"submissionId": "source-submission"},
        "payload": {"payloadSnapshot": {"response": "source"}},
    }
    monkeypatch.setattr(projection, "digest", lambda *_args: "event-hash")

    def load(scope, _session, **_kwargs):
        captured.update(scope)
        return {"coverage": "complete", "events": [event]}

    monkeypatch.setattr(queries, "load_session", load)
    monkeypatch.setattr(queries, "_eligible", lambda _event: True)
    monkeypatch.setattr(projection.access, "approved_source",
                        lambda *_args, **_kwargs: ({"kind": "form"}, {"flow_id": "source-flow"}))
    support = {
        "evidence": [{"eventRef": "event-1", "eventHash": "event-hash"}],
        "watermarks": {"session-ref": 1},
    }
    target = {
        "submission_id": "target-submission", "student_account_id": None,
        "receiver_user_id": "u_receiver", "receiver_user_generation": "g-receiver",
    }

    result = projection._support_events(None, "teacher:1:g", target, support, {})

    assert result and captured["subject"] == {
        "userId": "u_receiver", "accountGeneration": "g-receiver",
    }


def _session_database(assignment_status):
    import sqlite3

    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    connection.executescript(
        """
        CREATE TABLE student_accounts (
            id INTEGER PRIMARY KEY, user_id TEXT, user_generation TEXT,
            status TEXT, account_kind TEXT, created_at TEXT
        );
        CREATE TABLE teacher_accounts (
            id INTEGER PRIMARY KEY, user_id TEXT, user_generation TEXT,
            status TEXT, created_at TEXT
        );
        CREATE TABLE flow_versions (
            id TEXT PRIMARY KEY, flow_id TEXT, status TEXT,
            config_snapshot TEXT, config_hash TEXT
        );
        CREATE TABLE flow_instances (
            id TEXT PRIMARY KEY, flow_version_id TEXT, student_account_id INTEGER,
            assignment_id INTEGER, receiver_user_id TEXT, receiver_user_generation TEXT,
            status TEXT, started_at TEXT
        );
        CREATE TABLE flow_roster_entries (
            id INTEGER PRIMARY KEY, flow_id TEXT, status TEXT, binding_state TEXT,
            receiver_user_id TEXT, receiver_user_generation TEXT
        );
        CREATE TABLE flow_preview_sessions (flow_instance_id TEXT);
        INSERT INTO student_accounts VALUES
            (1, 'u_receiver', 'g-receiver', 'active', 'normal', '2026-12-29T00:00:00Z');
        INSERT INTO flow_versions VALUES
            ('version', 'flow', 'published', '{"nodes":[]}', 'hash');
        INSERT INTO flow_instances VALUES
            ('instance', 'version', 1, 11, 'u_receiver', 'g-receiver', 'in_progress',
             '2026-12-29T00:00:00Z');
        """,
    )
    connection.execute(
        "INSERT INTO flow_roster_entries VALUES (11, 'flow', ?, 'bound', 'u_receiver', 'g-receiver')",
        (assignment_status,),
    )
    return connection


def test_canonical_session_scope_rechecks_assignment_revocation(monkeypatch):
    monkeypatch.setattr(memory_flow_sessions, "subject_key", lambda *_args, **_kwargs: "student:1:g1")
    active = memory_flow_sessions._session_scope(
        _session_database("active"), None, "instance",
        user_id="u_receiver", user_generation="g-receiver",
    )
    revoked = memory_flow_sessions._session_scope(
        _session_database("revoked"), None, "instance",
        user_id="u_receiver", user_generation="g-receiver",
    )

    assert active is not None
    assert revoked is None
