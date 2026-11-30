import copy
import hashlib
import json

from app.repositories import memory_agent_jobs as jobs
from app.repositories.memory_agent_queries import dispatch_query
from test_memory_agent_gateway import query_state  # noqa: F401


def test_idle_flow_session_creates_one_durable_scoped_job(query_state, monkeypatch):
    tx, (first, second) = query_state
    monkeypatch.setattr(jobs.settings, "assistant_chat_enabled", True)
    monkeypatch.setattr(jobs.settings, "assistant_chat_api_key", "test-key")
    monkeypatch.setattr(jobs.settings, "assistant_chat_model", "deepseek-flash")
    monkeypatch.setattr(jobs, "_now", lambda: "2026-11-30T00:00:00+00:00")
    def age(path):
        records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        for row in records[1:]:
            row["recordedAt"] = "2026-11-29T22:00:00+00:00"
        path.write_text("\n".join(json.dumps(row) for row in records) + "\n", encoding="utf-8")
    age(first["path"])
    age(second["path"])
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


def test_non_idle_session_is_not_enqueued(query_state, monkeypatch):
    tx, (first, _) = query_state
    monkeypatch.setattr(jobs.settings, "assistant_chat_enabled", True)
    monkeypatch.setattr(jobs.settings, "assistant_chat_api_key", "test-key")
    monkeypatch.setattr(jobs.settings, "assistant_chat_model", "deepseek-flash")
    monkeypatch.setattr(jobs, "_now", lambda: "2026-11-30T00:00:00+00:00")
    response = jobs.discover_memory_agent_jobs()
    assert response["queued"] == 0
    assert tx.scan("subjects/" + first["subject"] + "/memoryAgent/jobs/") == []


def test_chat_jobs_are_pinned_to_current_binding_and_directory(query_state, tmp_path, monkeypatch):
    tx, (first, second) = query_state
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
            "boundary": "idle", "startedAt": "2026-11-29T00:00:00Z"}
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
             "recordedAt": "2026-11-29T22:00:00+00:00", "allowedUses": ["memory_extraction"],
             "quality": {"sourceConfirmed": True, "time": "source"},
             "sourceRef": {"system": "astrbot", **{field: chat[field] for field in
                 ("bindingId", "bindingGeneration", "platformId", "messageType", "peerKey")}, "messageId": "message-1"}}
    event["recordedAt"] = "2026-11-29T22:00:00+00:00"
    path.write_text(json.dumps(meta) + "\n" + json.dumps(event) + "\n", encoding="utf-8")
    records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    tx.put("bindings/" + chat["bindingId"], {
        "subjectKey": first["subject"], "status": "active", "generation": chat["bindingGeneration"],
        "platform": "wecom_ai_bot", "externalUserId": "peer", "channelId": "corp",
        "boundAt": "2026-11-29T00:00:00Z",
    })
    result = jobs.discover_memory_agent_jobs()
    assert result["queued"] == 1
    queued = tx.scan("subjects/" + first["subject"] + "/memoryAgent/jobs/")
    assert len(queued) == 1
    job = queued[0][1]
    assert job["scope"]["bindingRef"] == {"bindingId": chat["bindingId"], "bindingGeneration": chat["bindingGeneration"]}
    assert sid in job["scope"]["authorizedSessionRefs"]
    assert second["sid"] not in job["scope"]["authorizedSessionRefs"]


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


def test_owner_persists_exact_commit_handle_with_job(query_state):
    tx, (first, _) = query_state
    scope = {**copy.deepcopy(first["scope"]), "taskId": "job-recovery", "operationId": "operation-recovery"}
    key = jobs._job_key(first["subject"], scope["taskId"])
    tx.put(key, {"subjectKey": first["subject"], "jobId": scope["taskId"], "scope": scope,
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
