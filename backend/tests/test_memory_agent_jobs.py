import copy
import hashlib
import json
from contextlib import closing
from datetime import UTC, datetime, timedelta

from app.core.database import get_connection
from app.repositories import memory_agent_jobs as jobs
from app.repositories import memory_flow_sessions
from app.repositories.memory_agent_queries import dispatch_query

pytest_plugins = ("test_memory_agent_gateway",)


def _seed_discovery_boundary(tx, value="2026-11-28T00:00:00+00:00"):
    tx.put("control/memoryAgentStartAt", value)


def _record_flow_time(session, recorded_at):
    records = [json.loads(line) for line in session["path"].read_text(encoding="utf-8").splitlines()]
    for event in records[1:]:
        event["recordedAt"] = recorded_at
    session["path"].write_text("\n".join(json.dumps(row) for row in records) + "\n", encoding="utf-8")


def _archive_completion(session, completed_at):
    memory_flow_sessions._record_flow_completion(
        session["path"], session["meta"], session["flow"],
        {"status": "completed", "completed_at": completed_at},
    )


def _complete_flow(session, *, archive=True):
    completed_at = datetime.now(UTC).isoformat()
    with closing(get_connection()) as connection, connection:
        connection.execute(
            "UPDATE flow_instances SET status='completed', completed_at=? WHERE id=?",
            (completed_at, session["flow"]["flowInstanceId"]),
        )
    if archive:
        _archive_completion(session, completed_at)
    return completed_at


def test_completed_flow_session_creates_one_durable_scoped_job_immediately(query_state, monkeypatch):
    tx, (first, second) = query_state
    _seed_discovery_boundary(tx)
    monkeypatch.setattr(jobs.settings, "assistant_chat_enabled", True)
    monkeypatch.setattr(jobs.settings, "assistant_chat_api_key", "test-key")
    monkeypatch.setattr(jobs.settings, "assistant_chat_model", "deepseek-flash")
    _complete_flow(first)
    _complete_flow(second)
    queued = jobs.discover_memory_agent_jobs()
    assert queued["queued"] == 2
    rows = [row for _, row in tx.scan("subjects/" + first["subject"] + "/memoryAgent/jobs/")]
    assert len(rows) == 1
    job = rows[0]
    assert job["status"] == "queued"
    assert first["sid"] in job["scope"]["authorizedSessionRefs"]
    assert second["sid"] not in job["scope"]["authorizedSessionRefs"]
    assert "text" not in json.dumps(job)
    assert jobs.discover_memory_agent_jobs()["queued"] == 0


def test_form_hint_is_scoped_and_read_labels_are_bound_to_the_approved_snapshot(query_state, monkeypatch):
    from app.repositories import memory_agent_queries as queries
    from app.services.memory_agent_worker import _request

    tx, (first, _) = query_state
    _seed_discovery_boundary(tx)
    monkeypatch.setattr(jobs.settings, "assistant_chat_enabled", True)
    monkeypatch.setattr(jobs.settings, "assistant_chat_api_key", "test-key")
    monkeypatch.setattr(jobs.settings, "assistant_chat_model", "deepseek-flash")
    path = first["path"]
    path.write_text(path.read_text(encoding="utf-8").splitlines()[0] + "\n", encoding="utf-8")
    now = datetime.now(UTC).isoformat()
    answers = {"field-1": "24软件工程3班"}
    config = {"nodes": [{"id": "form", "kind": "form", "title": "学籍登记",
                          "infoFields": [{"id": "field-1", "type": "text", "label": "班级名"}]}]}
    with closing(get_connection()) as conn, conn:
        conn.execute("UPDATE flow_versions SET config_snapshot=?", (json.dumps(config),))
        conn.execute("""INSERT INTO node_instances(id,flow_instance_id,node_key,status,attempt_no)
                        VALUES ('node','instance-1','form','approved',1)""")
        conn.execute("""INSERT INTO node_submissions
                        (id,node_instance_id,attempt_no,idempotency_key,payload_snapshot,status,submitted_at)
                        VALUES ('sub','node',1,'submit',?,'approved',?)""", (json.dumps(answers), now))
    event = memory_flow_sessions._append_flow_event(
        path, first["meta"], first["flow"], event_type="flow.node_submitted", key="submit",
        actor="student", occurred_at=now, payload={"payloadSnapshot": answers},
        source={"entityType": "node_submission", "nodeKey": "form", "nodeInstanceId": "node",
                "submissionId": "sub", "attemptNo": 1, "sourceRevision": 1})
    _complete_flow(first)
    assert jobs.discover_memory_agent_jobs()["queued"] == 1
    job = tx.scan("subjects/" + first["subject"] + "/memoryAgent/jobs/")[0][1]
    assert _request(job)["sourceSessionRef"] == first["sid"]
    assert "软件工程" not in json.dumps(job, ensure_ascii=False)
    assert "sourceSessionRef" not in _request({**job, "sourceSessionRef": "foreign"})
    assert "sourceSessionRef" not in _request({**job, "pendingCommit": {}})

    def read(**filters):
        return dispatch_query("get_session_events", {"sessionRef": first["sid"], **filters}, job["scope"])

    page = read()
    assert page["data"]["structuredForm"] == {
        "title": "学籍登记", "eventId": event["eventId"],
        "fields": [{"label": "班级名", "key": "field-1", "predicate": "class_name"}],
    }
    assert page["data"]["events"][0] == event and event["eventId"] in page["evidenceRefs"]
    assert "structuredForm" not in read(throughSeq=1)["data"]
    assert queries.simple_form_submission(
        [*page["data"]["events"], {"eventType": "flow.node_approved", "actor": "system"}]
    ) == event
    assert queries._structured_form(event, 2) is None
    for change in ({"actor": "teacher"}, {"contentOmitted": True},
                   {"payload": {**event["payload"], "memoryDerivedFields": ["field-1"]}}):
        assert not queries.simple_form_submission([{**event, **change}, page["data"]["events"][-1]])
    assert not queries.simple_form_submission([event, {"eventType": "attachment.registered"},
                                               page["data"]["events"][-1]])
    with closing(get_connection()) as conn, conn:
        conn.execute("UPDATE node_submissions SET payload_snapshot='{}'")
    assert "structuredForm" not in read()["data"]
    config["nodes"][0]["infoFields"][0]["label"] = "同学的班级"
    with closing(get_connection()) as conn, conn:
        conn.execute("UPDATE node_submissions SET payload_snapshot=?", (json.dumps(answers),))
        conn.execute("UPDATE flow_versions SET config_snapshot=?", (json.dumps(config),))
    assert "structuredForm" not in read()["data"]


def test_legacy_flow_completion_is_adapted_to_task_completion_without_rewriting_source(query_state):
    tx, (first, _) = query_state
    completed_at = _complete_flow(first)
    records = [json.loads(line) for line in first["path"].read_text(encoding="utf-8").splitlines()]
    completion = records[-1]
    completion["eventType"] = "flow.completed"
    completion["idempotencyKey"] = completion["idempotencyKey"].replace("task-completed:", "flow-completed:")
    completion["sourceRef"] = {"entityType": "flow_instance", "flowVersionId": first["flow"]["flowVersionId"]}
    first["path"].write_text("\n".join(json.dumps(row) for row in [records[0], *records[1:-1], completion]) + "\n", encoding="utf-8")

    with closing(get_connection()) as connection:
        events = [json.loads(line) for line in first["path"].read_text(encoding="utf-8").splitlines()][1:]
        adapted = jobs._completed_flow_events(connection, first["meta"], events)

    assert adapted[-1]["eventType"] == "task.completed"
    assert adapted[-1]["legacyEventType"] == "flow.completed"
    assert adapted[-1]["legacyIdempotencyKey"].startswith("flow-completed:")
    assert adapted[-1]["sourceRef"]["entityType"] == "flow_instance"
    assert adapted[-1]["sourceRef"]["legacyEventType"] == "flow.completed"
    assert json.loads(first["path"].read_text(encoding="utf-8").splitlines()[-1])["eventType"] == "flow.completed"

def test_missing_chat_directory_does_not_block_flow_jobs(query_state, monkeypatch):
    tx, (first, _) = query_state
    _seed_discovery_boundary(tx)
    monkeypatch.setattr(jobs.settings, "assistant_chat_enabled", True)
    monkeypatch.setattr(jobs.settings, "assistant_chat_api_key", "test-key")
    monkeypatch.setattr(jobs.settings, "assistant_chat_model", "deepseek-flash")
    monkeypatch.setenv("MOYIN_MEMORY_CHAT_ROOT", str(first["path"].parent / "missing-chat-root"))
    _complete_flow(first)
    discovered = jobs.discover_memory_agent_jobs()
    assert discovered["queued"] == 1
    rows = tx.scan("subjects/" + first["subject"] + "/memoryAgent/jobs/")
    assert len(rows) == 1 and rows[0][1]["scope"].get("bindingRef") is None


def test_unfinished_flow_session_is_not_enqueued_after_idle(query_state, monkeypatch):
    tx, (first, second) = query_state
    _seed_discovery_boundary(tx)
    monkeypatch.setattr(jobs.settings, "assistant_chat_enabled", True)
    monkeypatch.setattr(jobs.settings, "assistant_chat_api_key", "test-key")
    monkeypatch.setattr(jobs.settings, "assistant_chat_model", "deepseek-flash")
    idle_since = (datetime.now(UTC) - timedelta(hours=1)).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    _record_flow_time(first, idle_since)
    _record_flow_time(second, idle_since)
    response = jobs.discover_memory_agent_jobs()
    assert response["queued"] == 0
    assert tx.scan("subjects/" + first["subject"] + "/memoryAgent/jobs/") == []


def test_completed_flow_retries_follow_the_same_session_at_the_new_completion(query_state, monkeypatch):
    tx, (first, _) = query_state
    _seed_discovery_boundary(tx)
    monkeypatch.setattr(jobs.settings, "assistant_chat_enabled", True)
    monkeypatch.setattr(jobs.settings, "assistant_chat_api_key", "test-key")
    monkeypatch.setattr(jobs.settings, "assistant_chat_model", "deepseek-flash")
    _complete_flow(first)
    assert jobs.discover_memory_agent_jobs()["queued"] == 1
    original = jobs.claim_next_memory_agent_job("worker-test")
    original_watermark = original["scope"]["sourceWatermarks"][first["sid"]]
    memory_flow_sessions._append_flow_event(
        first["path"], first["meta"], first["flow"], event_type="flow.node_draft_saved",
        key="amended-draft", actor="student", occurred_at=datetime.now(UTC).isoformat(),
        source={"entityType": "node_draft", "nodeKey": "form", "nodeInstanceId": "node-1"},
        payload={"snapshot": {"topic": "新主题"}},
    )
    jobs.finish_memory_agent_job(original["jobId"], original["leaseToken"], "no_change")
    assert jobs.discover_memory_agent_jobs()["queued"] == 0

    completed_at = _complete_flow(first, archive=False)
    assert jobs.discover_memory_agent_jobs()["queued"] == 0
    memory_flow_sessions._append_flow_event(
        first["path"], first["meta"], first["flow"], event_type="flow.node_submitted",
        key="amended-submission", actor="student", occurred_at=completed_at,
        source={"entityType": "node_submission", "nodeKey": "form", "nodeInstanceId": "node-1",
                "submissionId": "submission-2", "attemptNo": 2},
        payload={"payloadSnapshot": {"topic": "新主题"}},
    )
    _archive_completion(first, completed_at)
    assert jobs.discover_memory_agent_jobs()["queued"] == 1
    updated = jobs.claim_next_memory_agent_job("worker-test")
    assert updated["sourceSessionRef"] == original["sourceSessionRef"] == first["sid"]
    assert updated["scope"]["sourceWatermarks"][first["sid"]] == original_watermark + 3
    assert jobs.discover_memory_agent_jobs()["queued"] == 0


def test_chat_jobs_are_pinned_to_current_binding_and_directory(query_state, tmp_path, monkeypatch):
    tx, (first, second) = query_state
    _seed_discovery_boundary(tx)
    monkeypatch.setattr(jobs.settings, "assistant_chat_enabled", True)
    monkeypatch.setattr(jobs.settings, "assistant_chat_api_key", "test-key")
    monkeypatch.setattr(jobs.settings, "assistant_chat_model", "deepseek-flash")
    root = tmp_path / "astrbot-data" / "memory-sessions"
    monkeypatch.setenv("MOYIN_MEMORY_CHAT_ROOT", str(root))
    monkeypatch.setattr(jobs, "_now", lambda: "2026-11-30T00:00:00+00:00")
    sid = hashlib.sha256(b"chat-session").hexdigest()
    peer = "adapter-id:FriendMessage:wecom_ai_bot_wecomai_peer"
    chat = {"bindingId": "binding", "bindingGeneration": "generation", "platformId": "adapter-id",
            "messageType": "FriendMessage", "peerKey": peer, "conversationEpisodeId": sid,
            "boundary": "initial", "startedAt": "2026-11-29T00:00:00Z"}
    identity = hashlib.sha256(json.dumps(["1", first["scope"]["subject"]["accountGeneration"],
        "binding", "generation", "adapter-id", "FriendMessage", peer], ensure_ascii=False,
        separators=(",", ":")).encode()).hexdigest()
    path = root / "chat" / identity / (sid + ".jsonl")
    path.parent.mkdir(parents=True)
    meta = {**first["meta"], "sessionId": sid, "sessionType": "astrbot_chat", "chat": chat}
    meta.pop("flow")
    idempotency_key = hashlib.sha256(json.dumps(["chat.message", "message-1"], ensure_ascii=False,
        separators=(",", ":")).encode()).hexdigest()
    event_id = hashlib.sha256(json.dumps([sid, idempotency_key], ensure_ascii=False,
        separators=(",", ":")).encode()).hexdigest()
    event = {**first["events"][0], "recordType": "session_event", "schemaVersion": 1, "payloadVersion": 1,
             "sessionId": sid, "sessionType": "astrbot_chat", "sessionSeq": 1, "eventId": event_id,
             "idempotencyKey": idempotency_key,
             "eventType": "chat.user_message", "actor": "student", "occurredAt": "2026-11-29T22:00:00Z",
        "recordedAt": "2026-11-29T22:00:00.000Z", "allowedUses": ["memory_extraction"],
             "quality": {"sourceConfirmed": True, "time": "source"},
             "sourceRef": {"system": "astrbot", **{field: chat[field] for field in
                 ("bindingId", "bindingGeneration", "platformId", "messageType", "peerKey")}, "messageId": "message-1"}}
    event["recordedAt"] = datetime.now(UTC).isoformat()
    path.write_text(json.dumps(meta) + "\n" + json.dumps(event) + "\n", encoding="utf-8")
    tx.put("bindings/" + chat["bindingId"], {
        "subjectKey": first["subject"], "status": "active", "generation": chat["bindingGeneration"],
        "platform": "wecom_ai_bot", "externalUserId": "peer", "channelId": "corp",
        "boundAt": "2026-11-29T00:00:00Z",
    })
    assert jobs.discover_memory_agent_jobs()["queued"] == 0
    event["recordedAt"] = (datetime.now(UTC) - timedelta(hours=1)).isoformat()
    path.write_text(json.dumps(meta) + "\n" + json.dumps(event) + "\n", encoding="utf-8")
    result = jobs.discover_memory_agent_jobs()
    assert result["queued"] == 1
    queued = tx.scan("subjects/" + first["subject"] + "/memoryAgent/jobs/")
    assert len(queued) == 1
    job = queued[0][1]
    assert job["scope"]["bindingRef"] == {"bindingId": chat["bindingId"], "bindingGeneration": chat["bindingGeneration"]}
    assert sid in job["scope"]["authorizedSessionRefs"]
    assert second["sid"] not in job["scope"]["authorizedSessionRefs"]
    binding = tx.get("bindings/" + chat["bindingId"])
    binding["generation"] = "replacement-generation"
    tx.put("bindings/" + chat["bindingId"], binding)
    assert dispatch_query("get_session_events", {"sessionRef": sid}, job["scope"])["status"] == "forbidden"


def test_claim_lease_and_retry_are_durable_and_bounded(query_state):
    tx, (first, _) = query_state
    scope = {**copy.deepcopy(first["scope"]), "taskId": "job-lease", "operationId": "operation-lease"}
    key = jobs._job_key(first["subject"], "job-lease")
    tx.put(key, {"subjectKey": first["subject"], "jobId": "job-lease", "sourceVersion": "source-v1",
                 "scope": scope, "status": "queued", "attempts": 0, "createdAt": "2026-11-29T20:00:00Z",
                 "nextAttemptAt": "2026-11-29T20:00:00Z"})
    claim = jobs.claim_next_memory_agent_job(worker_id="worker-test")
    assert claim["jobId"] == "job-lease"
    assert claim["status"] == "leased"
    assert claim["attempts"] == 1
    assert jobs.fail_memory_agent_job("job-lease", claim["leaseToken"], "provider_unavailable")["status"] == "queued"
    current = tx.get(key)
    assert current["attempts"] == 1
    assert current["lastErrorCode"] == "provider_unavailable"
    assert current["nextAttemptAt"] > "2026-11-29T20:00:00Z"


def test_global_queue_capacity_stops_new_discovery(query_state, monkeypatch):
    tx, (first, _) = query_state
    _seed_discovery_boundary(tx)
    monkeypatch.setattr(jobs.settings, "assistant_chat_enabled", True)
    monkeypatch.setattr(jobs.settings, "assistant_chat_api_key", "test-key")
    monkeypatch.setattr(jobs.settings, "assistant_chat_model", "deepseek-flash")
    for index in range(jobs.MAX_QUEUED_GLOBAL):
        key = f"subjects/student:99:generation/memoryAgent/jobs/capacity-{index:04d}"
        tx.put(key, {"subjectKey": "student:99:generation", "jobId": f"capacity-{index:04d}", "status": "queued"})
    result = jobs.discover_memory_agent_jobs()
    assert result["capacity"] is True
    assert result["queued"] == 0
    assert tx.scan("subjects/" + first["subject"] + "/memoryAgent/jobs/") == []


def test_retry_limit_moves_job_to_terminal_failure(query_state, monkeypatch):
    tx, (first, _) = query_state
    monkeypatch.setattr(jobs, "_now", lambda: "2099-01-01T00:00:00+00:00")
    scope = {**copy.deepcopy(first["scope"]), "taskId": "job-retry-limit", "operationId": "operation-retry-limit"}
    key = jobs._job_key(first["subject"], scope["taskId"])
    tx.put(key, {"subjectKey": first["subject"], "jobId": scope["taskId"], "operationId": scope["operationId"], "scope": scope,
                 "status": "queued", "attempts": 0, "createdAt": "2026-11-29T20:00:00Z",
                 "nextAttemptAt": "2026-11-29T20:00:00Z"})
    outcomes = []
    for _ in range(jobs.MAX_ATTEMPTS):
        claim = jobs.claim_next_memory_agent_job(worker_id="worker-retry")
        assert claim["jobId"] == scope["taskId"]
        outcomes.append(jobs.fail_memory_agent_job(scope["taskId"], claim["leaseToken"], "runner_unavailable"))
    assert [item["status"] for item in outcomes] == ["queued", "queued", "failed"]
    assert tx.get(key)["attempts"] == jobs.MAX_ATTEMPTS


def test_repeated_worker_crash_does_not_exceed_attempt_limit(query_state, monkeypatch):
    tx, (first, _) = query_state
    monkeypatch.setattr(jobs, "_now", lambda: "2026-11-30T00:00:00+00:00")
    scope = {**copy.deepcopy(first["scope"]), "taskId": "job-crash-limit", "operationId": "operation-crash-limit"}
    key = jobs._job_key(first["subject"], scope["taskId"])
    tx.put(key, {"subjectKey": first["subject"], "jobId": scope["taskId"], "operationId": scope["operationId"],
                 "scope": scope, "status": "leased", "attempts": jobs.MAX_ATTEMPTS,
                 "workerId": "lost-worker", "leaseToken": "lost-lease",
                 "leaseUntil": "2026-11-29T23:59:59+00:00", "pendingCommit": {
                     "input": {"operationId": scope["operationId"], "validationHash": "a" * 64},
                 }})
    assert jobs.claim_next_memory_agent_job("recovery-worker") is None
    current = tx.get(key)
    assert current["status"] == "failed"
    assert current["attempts"] == jobs.MAX_ATTEMPTS
    assert current["lastErrorCode"] == "attempt_limit"
    assert current["pendingCommit"]["input"]["operationId"] == scope["operationId"]


def test_pending_commit_has_priority_over_new_jobs(query_state, monkeypatch):
    tx, (first, _) = query_state
    monkeypatch.setattr(jobs, "_now", lambda: "2026-11-30T00:00:00+00:00")
    scope = {**copy.deepcopy(first["scope"]), "taskId": "job-pending-first", "operationId": "operation-pending-first"}
    prefix = jobs._job_key(first["subject"], "")
    pending_key = prefix + "pending"
    new_key = prefix + "new"
    tx.put(pending_key, {"subjectKey": first["subject"], "jobId": "job-pending-first",
        "operationId": scope["operationId"], "scope": scope, "status": "queued", "attempts": 1,
        "nextAttemptAt": "2026-11-29T23:59:00+00:00", "pendingCommit": {
            "input": {"operationId": scope["operationId"], "validationHash": "a" * 64}, "scope": scope}})
    tx.put(new_key, {"subjectKey": first["subject"], "jobId": "job-new", "operationId": "operation-new",
        "scope": scope, "status": "queued", "attempts": 1, "nextAttemptAt": "2026-11-29T23:59:00+00:00"})
    claimed = jobs.claim_next_memory_agent_job("recovery-worker")
    assert claimed["jobId"] == "job-pending-first"


def test_owner_persists_exact_commit_handle_with_job(query_state):
    tx, (first, _) = query_state
    scope = {**copy.deepcopy(first["scope"]), "taskId": "job-recovery", "operationId": "operation-recovery"}
    key = jobs._job_key(first["subject"], scope["taskId"])
    tx.put(key, {"subjectKey": first["subject"], "jobId": scope["taskId"], "operationId": scope["operationId"], "scope": scope,
                 "status": "leased", "leaseToken": "lease-token", "attempts": 1,
                 "createdAt": "2026-11-29T20:00:00Z", "nextAttemptAt": "2026-11-29T20:00:00Z"})
    validation = dispatch_query("get_session_events", {"sessionRef": first["sid"]}, scope)
    assert validation["status"] == "ok"
    jobs.persist_pending_commit(scope, {
        "validatedPatchRef": "validated-handle", "validationHash": hashlib.sha256(b"patch").hexdigest(),
        "operationId": scope["operationId"],
    })
    saved = tx.get(key)["pendingCommit"]
    assert saved["input"]["validatedPatchRef"] == "validated-handle"
    assert saved["scope"]["taskId"] == "job-recovery"
    assert "text" not in json.dumps(saved)


def test_private_chat_erasure_cancels_chat_jobs_without_cancelling_flow_jobs(query_state):
    tx, (first, _) = query_state
    prefix = f"subjects/{first['subject']}/memoryAgent/jobs/"
    tx.owner.data[prefix + "chat-job"] = {"subjectKey": first["subject"], "status": "leased",
        "chatSessionRefs": ["chat-session"], "leaseToken": "lease", "pendingCommit": {"input": {"content": "no-body"}}}
    tx.owner.data[prefix + "flow-job"] = {"subjectKey": first["subject"], "status": "queued",
        "chatSessionRefs": [], "scope": {"authorizedSessionRefs": [first["sid"]]}}
    tx.owner.data[f"subjects/{first['subject']}/memoryAgent/sessionCursors/chat"] = {
        "sessionRef": "chat-session", "sessionType": "astrbot_chat"}
    tx.owner.data[f"subjects/{first['subject']}/memoryAgent/sessionCursors/flow"] = {
        "sessionRef": first["sid"], "sessionType": "moyin_flow_task"}
    assert jobs.cancel_erased_chat_jobs(first["subject"]) == 1
    chat = tx.get(prefix + "chat-job")
    assert chat["status"] == "cancelled"
    assert "pendingCommit" not in chat
    assert tx.get(prefix + "flow-job")["status"] == "queued"
    assert tx.get(f"subjects/{first['subject']}/memoryAgent/sessionCursors/chat") is None
    assert tx.get(f"subjects/{first['subject']}/memoryAgent/sessionCursors/flow") is not None


def test_first_discovery_persists_rollout_boundary_without_importing_old_sessions(query_state, monkeypatch):
    tx, (first, second) = query_state
    monkeypatch.setattr(jobs.settings, "assistant_chat_enabled", True)
    monkeypatch.setattr(jobs.settings, "assistant_chat_api_key", "test-key")
    monkeypatch.setattr(jobs.settings, "assistant_chat_model", "deepseek-flash")
    _complete_flow(first)
    _complete_flow(second)
    cutoff = (datetime.now(UTC) + timedelta(seconds=1)).isoformat()
    monkeypatch.setattr(jobs, "_now", lambda: cutoff)
    result = jobs.discover_memory_agent_jobs()
    assert result == {"queued": 0, "disabled": False, "initialized": True}
    assert tx.get("control/memoryAgentStartAt") == cutoff
    assert tx.scan("subjects/") == []
    assert jobs.discover_memory_agent_jobs()["queued"] == 0
    assert tx.scan("subjects/") == []
