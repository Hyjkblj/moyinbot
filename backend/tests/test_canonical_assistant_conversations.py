"""Unified assistant authority with isolated SQL, owner state and mocked models."""
import asyncio
import json
from contextlib import closing

import httpx
import pytest
from fastapi import FastAPI, HTTPException

from app.api.routes import ai, bot
from app.core import extension_state
from app.core.database import get_connection
from app.repositories import memory_agent_jobs as jobs
from app.repositories import memory_agent_queries as queries
from app.repositories import stubuddy, student_chat_memory, users
from app.repositories.assistant_context import (
    AssistantAccessError,
    task_snapshot,
    teacher_flow_list,
    teacher_summary,
)
from app.repositories.assistant_workspace import workspace_snapshot
from app.services import assistant_chat, assistant_llm, stubuddy_chat, student_memory_chat

pytest_plugins = ("test_memory_agent_gateway",)
DATE = "2026-11-28T10:00:00Z"


@pytest.fixture
def people(query_state):
    tx, sessions = query_state
    with closing(get_connection()) as db, db:
        db.execute("UPDATE student_accounts SET phone='18800000001' WHERE id=1")
        if not db.execute("SELECT 1 FROM teacher_accounts WHERE id=1").fetchone():
            db.execute("INSERT INTO teacher_accounts(id,employee_no,name,password_hash,phone,created_at,updated_at) "
                       "VALUES (1,'T1','same number','-', '18800000002',?,?)", (DATE, DATE))
        db.execute("UPDATE teacher_accounts SET phone='18800000002',must_change_password=0 WHERE id=1")
    result = {}
    for kind in ("student", "teacher"):
        identity = extension_state.subject_key(kind, 1)
        mapping = users.ensure_mapping(kind, 1, identity)
        with closing(get_connection()) as db, db:
            db.execute(f"UPDATE {kind}_accounts SET user_id=?,user_generation=? WHERE id=1",
                       (mapping["userId"], mapping["userGeneration"]))
        result[kind] = {**mapping, "accountId": 1, "accountType": kind}
    yield tx, sessions, result


def _scope(person):
    return {"user_id": person["userId"], "user_generation": person["userGeneration"]}


def _save(person, message="本人会话", context=None):
    scope = _scope(person)
    row = stubuddy.read_conversation(1, **scope)
    started = stubuddy.begin_turn(1, row["conversationId"], row["revision"], "request-1", message,
                                 context or {"kind": "general"}, "", **scope)
    reply = {"requestId": "request-1", "answer": "已收到", "historyMode": "ordinary", "facts": [], "actions": [], "citations": []}
    stubuddy.finish_turn(1, person["subjectKey"], row["conversationId"], row["revision"], started["lease"],
                         reply, "verification", {}, **scope)
    return row


def _assign(person, flow="flow", version="version", instance="canonical-instance"):
    with closing(get_connection()) as db, db:
        row = db.execute("INSERT INTO flow_roster_entries(flow_id,student_no,name,status,created_at,updated_at,updated_by,"
                         "receiver_user_id,receiver_user_generation,binding_state,assignment_revision,received_at) "
                         "VALUES (?,NULL,'receiver','active',?,?,'1',?,?,'bound',1,?)",
                         (flow, DATE, DATE, person["userId"], person["userGeneration"], DATE))
        db.execute("INSERT INTO flow_instances(id,flow_version_id,status,started_at,last_active_at,assignment_id,"
                   "receiver_user_id,receiver_user_generation) VALUES (?,?,'in_progress',?,?,?,?,?)",
                   (instance, version, DATE, DATE, row.lastrowid, person["userId"], person["userGeneration"]))
        db.execute("INSERT INTO node_instances(id,flow_instance_id,node_key,status,attempt_no,opened_at) "
                   "VALUES (?,?, 'form','available',0,?)", (instance + '-node', instance, DATE))
        db.execute("UPDATE flow_versions SET config_snapshot=? WHERE id=?", (json.dumps({"nodes": [
            {"id": "form", "title": "任务表单", "kind": "form", "infoFields": [{"id": "field", "label": "内容", "type": "text"}]}],
            "edges": []}), version))
    return instance + '-node'


def test_same_numeric_accounts_have_separate_conversations_and_clear_only_self(people):
    _, _, people = people
    first = _save(people["student"], "学生来源用户消息")
    second = _save(people["teacher"], "教师来源用户消息")
    assert first["conversationId"] != second["conversationId"]
    assert asyncio.run(stubuddy_chat.read(1, **_scope(people["teacher"])))["turns"][0]["message"] == "教师来源用户消息"
    current = stubuddy.read_conversation(1, **_scope(people["teacher"]))
    stubuddy.reset_conversation(1, current["conversationId"], current["revision"], "clear", **_scope(people["teacher"]))
    assert len(stubuddy.read_conversation(1, **_scope(people["student"]))["turns"]) == 1
    assert stubuddy.read_conversation(1, **_scope(people["teacher"]))["turns"] == []


def test_canonical_chat_capture_is_discovered_and_read_as_current_user(people):
    tx, _, people = people
    person = people["teacher"]
    _save(person)
    current = stubuddy.read_conversation(1, **_scope(person))
    stubuddy.reset_conversation(1, current["conversationId"], current["revision"], "new", **_scope(person))
    sources = stubuddy.source_candidates("2000-01-01T00:00:00Z")
    assert len(sources) == 1 and sources[0]["subjectKey"] == person["subjectKey"]
    source = sources[0]
    scope = jobs._queue_scope(source["subject"], [source["sessionRef"]], {source["sessionRef"]: 2})
    snapshot = queries.load_session(scope, source["sessionRef"])
    assert snapshot["meta"]["subject"] == {"userId": person["userId"], "accountGeneration": person["userGeneration"]}
    assert [event["actor"] for event in snapshot["events"]] == ["user"]
    tx.put("deletions/" + person["subjectKey"], {"status": "deleting"})
    with pytest.raises(queries.MemoryAccessError):
        queries.load_session(scope, source["sessionRef"])


def test_canonical_memory_search_is_scoped_and_revokes_on_generation_or_consent_change(people):
    tx, _, people = people
    for kind, person in people.items():
        tx.put(f"subjects/{person['subjectKey']}/memories/{kind}", {"status": "active", "memoryType": "fact",
               "content": "喜欢数学 " + kind, "sourceType": "manual", "consentScope": "assistant_context"})
    person = people["teacher"]
    found = student_chat_memory.search(1, person["subjectKey"], ["数学"], None, **_scope(person))
    assert [item["ref"] for item in found["items"]] == ["teacher"]
    fingerprints = {item["ref"]: item["fingerprint"] for item in found["items"]}
    assert student_chat_memory.revalidate(1, person["subjectKey"], fingerprints, **_scope(person))
    with pytest.raises(queries.MemoryAccessError):
        student_chat_memory.identity(1, user_id=person["userId"], user_generation="old")
    tx.put(f"subjects/{person['subjectKey']}/profile", {"enabled": False})
    with pytest.raises(queries.MemoryAccessError):
        student_chat_memory.revalidate(1, person["subjectKey"], fingerprints, **_scope(person))


def test_teacher_origin_can_receive_and_student_origin_can_publish(people):
    _, _, people = people
    receiver, publisher = people["teacher"], people["student"]
    node = _assign(receiver)
    with closing(get_connection()) as db, db:
        db.execute("UPDATE flows SET publisher_user_id=?,publisher_user_generation=? WHERE id='flow'",
                   (publisher["userId"], publisher["userGeneration"]))
    received = task_snapshot({"kind": "student_node", "nodeInstanceId": node, "fieldIds": []}, "teacher", 1, **_scope(receiver))
    assert received["material"]["node"]["title"] == "任务表单"
    published = task_snapshot({"kind": "teacher_flow", "flowId": "flow", "scope": "saved_draft"}, "student", 1, **_scope(publisher))
    assert published["actions"][0]["flowId"] == "flow"
    assert teacher_flow_list(publisher)["items"][0]["participantCount"] == 3
    assert teacher_summary("version", publisher)["participantCount"] == 3
    with pytest.raises(AssistantAccessError):
        task_snapshot({"kind": "teacher_flow", "flowId": "flow", "scope": "saved_draft"}, "teacher", 1, **_scope(receiver))
    with closing(get_connection()) as db, db:
        db.execute("UPDATE flow_roster_entries SET status='revoked' WHERE receiver_user_id=?", (receiver["userId"],))
    with pytest.raises(KeyError):
        task_snapshot({"kind": "student_node", "nodeInstanceId": node}, "student", 1, **_scope(receiver))


def test_homepage_lists_receiver_and_publisher_responsibilities(people):
    _, _, people = people
    person = people["teacher"]
    _assign(person)
    with closing(get_connection()) as db, db:
        db.execute("UPDATE flows SET publisher_user_id=?,publisher_user_generation=? WHERE id='flow'",
                   (person["userId"], person["userGeneration"]))
    result = workspace_snapshot({"kind": "general"}, "student", 1, "我有哪些流程", [], **_scope(person))
    assert {item["responsibility"] for item in result["items"]} == {"receiver", "publisher"}
    assert result["total"] == 2


def test_unified_conversation_api_uses_user_identity_independent_of_audience(people, monkeypatch):
    _, _, people = people
    person = people["teacher"]
    monkeypatch.setattr(ai, "_identity", lambda request, audience: person)
    monkeypatch.setattr(assistant_llm, "configured", lambda: True)
    monkeypatch.setattr(assistant_chat, "limits", assistant_chat.ChatLimits())
    async def generate(account, payload, snapshot, **kwargs):
        assert kwargs == _scope(person)
        return {"answer": "统一用户回复", "citationIds": [], "actionIds": []}, None
    monkeypatch.setattr(student_memory_chat, "generate_reply", generate)
    app = FastAPI()
    app.include_router(ai.router, prefix="/api/ai")
    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://test") as client:
            row = (await client.get("/api/ai/assist/conversation")).json()
            response = await client.post("/api/ai/assist", json={"audience": "teacher", "requestId": "one",
                "context": {"kind": "general"}, "message": "你好", "conversationId": row["conversationId"],
                "conversationRevision": row["revision"]})
            assert response.status_code == 200, response.text
            assert response.json()["answer"] == "统一用户回复"
            restored = await client.get("/api/ai/assist/conversation")
            assert restored.json()["turns"][0]["message"] == "你好"
            assert restored.headers["cache-control"] == "no-store"
    asyncio.run(run())
    assert stubuddy.read_conversation(1, **_scope(people["student"]))["turns"] == []


def test_bot_canonical_continuation_requires_current_binding_generation_and_consent(people):
    tx, _, people = people
    person = people["teacher"]
    _save(person)
    binding_id = "canonical-wecom"
    bound = queries.now()
    tx.put("bindings/" + binding_id, {"subjectKey": person["subjectKey"], "status": "active",
           "platform": "wecom_ai_bot", "generation": "binding-g1", "boundAt": bound,
           "channelId": "channel", "externalUserId": "external"})
    identity = {"role": "teacher", "accountId": 1, "moyinUserId": person["userId"],
                "moyinUserGeneration": person["userGeneration"], "phoneBound": True,
                "mustChangePassword": False, "bindingId": binding_id, "bindingGeneration": "binding-g1",
                "boundAt": bound, "platform": "wecom_ai_bot"}
    assert bot.bot_me(identity)["stubuddyContinuationEnabled"] is False
    current = stubuddy.read_conversation(1, **_scope(person))
    stubuddy.reset_conversation(1, current["conversationId"], current["revision"], "continuation",
                               continuation_enabled=True, **_scope(person))
    assert bot.bot_me(identity)["stubuddyContinuationEnabled"] is True
    assert bot.bot_student_stubuddy_context(identity, binding_id, "binding-g1") == []
    changed = tx.get("bindings/" + binding_id)
    tx.put("bindings/" + binding_id, {**changed, "generation": "binding-g2"})
    assert bot.bot_me(identity)["stubuddyContinuationEnabled"] is False
    with pytest.raises(HTTPException) as error:
        bot.bot_student_stubuddy_context(identity, binding_id, "binding-g1")
    assert error.value.status_code == 409


def test_legacy_teacher_cannot_write_to_same_number_student_conversation(people, monkeypatch):
    _, _, people = people
    row = stubuddy.read_conversation(1)
    monkeypatch.setattr(ai, "_identity", lambda request, audience: {"id": 1, "role": "teacher"})
    app = FastAPI()
    app.include_router(ai.router, prefix="/api/ai")
    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://test") as client:
            response = await client.post("/api/ai/assist", json={"audience": "teacher", "requestId": "collision",
                "context": {"kind": "general"}, "message": "不能写入他人的会话", "conversationId": row["conversationId"],
                "conversationRevision": row["revision"]})
            assert response.status_code == 409, response.text
    asyncio.run(run())
    assert stubuddy.read_conversation(1)["turns"] == []
    assert stubuddy.read_conversation(1).get("pending") is None


def test_personalization_disabled_keeps_nonpersonal_chat_available(people, monkeypatch):
    tx, _, people = people
    person = people["teacher"]
    tx.put(f"subjects/{person['subjectKey']}/profile", {"enabled": False})
    monkeypatch.setattr(ai, "_identity", lambda request, audience: person)
    monkeypatch.setattr(assistant_llm, "configured", lambda: True)
    monkeypatch.setattr(assistant_chat, "limits", assistant_chat.ChatLimits())
    async def forbidden(*args, **kwargs):
        raise AssertionError("personal memory access is disabled")
    async def generic(payload, snapshot):
        return {"answer": "普通任务说明", "citationIds": [], "actionIds": []}
    monkeypatch.setattr(student_memory_chat, "generate_reply", forbidden)
    monkeypatch.setattr(assistant_chat, "generate", generic)
    app = FastAPI()
    app.include_router(ai.router, prefix="/api/ai")
    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://test") as client:
            response = await client.post("/api/ai/assist", json={"audience": "student", "requestId": "no-memory",
                "context": {"kind": "general"}, "message": "你好"})
            assert response.status_code == 200, response.text
            assert response.json()["answer"] == "普通任务说明"
    asyncio.run(run())
    assert not tx.scan(f"subjects/{person['subjectKey']}/stubuddy/sessions/")


def test_canonical_receiver_filling_references_keep_assignment_revalidation(people):
    from app.services.personal_filling import student_filling_snapshot
    _, _, people = people
    person = people["teacher"]
    node = _assign(person)
    preview, signature = student_filling_snapshot(node, 1, ["field"], **_scope(person))
    assert preview["nodeInstanceId"] == node and preview["items"][0]["fieldId"] == "field"
    assert signature
    with closing(get_connection()) as db, db:
        db.execute("UPDATE flow_roster_entries SET status='revoked' WHERE receiver_user_id=?", (person["userId"],))
    with pytest.raises(KeyError):
        student_filling_snapshot(node, 1, ["field"], **_scope(person))


def test_canonical_memory_evidence_and_generation_are_verified(people):
    tx, _, people = people
    person = people["teacher"]
    _save(person, "喜欢数学")
    _, source = tx.scan(f"subjects/{person['subjectKey']}/stubuddy/sessions/")[0]
    ref = source["meta"]["sessionId"]
    event = source["events"][0]
    tx.put(f"subjects/{person['subjectKey']}/memories/derived", {"status": "active", "memoryType": "fact",
           "content": "喜欢数学", "sourceType": "chat_extraction", "consentScope": "student_assistant",
           "sourceSessionRefs": [ref], "sourceWatermarks": {ref: 1}, "evidenceRefs": [event["eventId"]],
           "evidenceDigests": {event["eventId"]: queries.digest(event)}})
    found = student_chat_memory.search(1, person["subjectKey"], ["数学"], None, **_scope(person))
    assert [item["ref"] for item in found["items"]] == ["derived"]
    assert found["items"][0]["evidenceVerified"]
    with closing(get_connection()) as db, db:
        db.execute("UPDATE teacher_accounts SET user_generation='changed' WHERE id=1")
    with pytest.raises(extension_state.StateConflict):
        stubuddy.read_conversation(1, **_scope(person))


def test_teacher_wecom_ingestion_continues_in_own_web_conversation(people):
    from datetime import UTC, datetime, timedelta

    from app.repositories import cognitive_sequence
    tx, _, people = people
    person = people["teacher"]
    now = datetime.now(UTC)
    bound = (now - timedelta(seconds=20)).isoformat()
    binding_id = "teacher-wecom"
    tx.put("bindings/" + binding_id, {"subjectKey": person["subjectKey"], "status": "active", "boundAt": bound,
           "generation": "g1", "platform": "wecom_ai_bot", "channelId": "channel", "externalUserId": "peer"})
    row = stubuddy.read_conversation(1, **_scope(person))
    stubuddy.reset_conversation(1, row["conversationId"], row["revision"], "continuation",
                               continuation_enabled=True, **_scope(person))
    occurred = (now + timedelta(seconds=1)).isoformat()
    event = {"eventId": "canonical-wecom", "eventType": "chat.preprocessed", "occurredAt": occurred,
             "source": {"system": "astrbot"}, "actor": {"role": "user"},
             "sourceMetadata": {"platform": "wecom_ai_bot", "channelId": "channel"},
             "context": {"receiptId": "receipt", "messageId": "message", "receivedAt": occurred},
             "payload": {"message_str": "请一起看看实验报告"}}
    # Move only the bounded read's clock; no real waiting or external messages.
    class Later(datetime):
        @classmethod
        def now(cls, tz=None):
            return now + timedelta(seconds=2)
    original_clock = stubuddy.datetime
    try:
        stubuddy.datetime = Later
        result = cognitive_sequence.ingest_chat(None, binding_id, bound, "g1", [event], **_scope(person))
        assert result["accepted"] == ["canonical-wecom"]
        assert cognitive_sequence.ingest_chat(None, binding_id, bound, "g1", [event], **_scope(person))["duplicates"] == ["canonical-wecom"]
        context = stubuddy.continuation_context(1, "web", **_scope(person))
        assert context == [{"id": "message", "text": "请一起看看实验报告"}]
        assert stubuddy.continuation_context(1, "web", **_scope(people["student"])) == []
        changed = tx.get("bindings/" + binding_id)
        tx.put("bindings/" + binding_id, {**changed, "status": "revoked"})
        assert stubuddy.continuation_context(1, "web", **_scope(person)) == []
        with pytest.raises(extension_state.StateConflict):
            cognitive_sequence.ingest_chat(None, binding_id, bound, "g1", [event], **_scope(person))
    finally:
        stubuddy.datetime = original_clock


def test_explicit_capture_opt_out_prevents_new_source_archives(people):
    tx, _, people = people
    person = people["teacher"]
    row = stubuddy.read_conversation(1, **_scope(person))
    stubuddy.reset_conversation(1, row["conversationId"], row["revision"], "capture", capture_enabled=False, **_scope(person))
    assert stubuddy.read_conversation(1, **_scope(person))["captureEnabled"] is False
    _save(person, "此消息不作为抽取来源")
    assert not tx.scan(f"subjects/{person['subjectKey']}/stubuddy/sessions/")
    assert len(stubuddy.read_conversation(1, **_scope(person))["turns"]) == 1


def test_canonical_history_reference_reads_own_assignment_not_same_number_account(people):
    from app.repositories.personal_filling import (
        FillingHistoryUnavailable,
        schema_hash,
        source_record,
    )
    _, _, people = people
    person = people["teacher"]
    node = _assign(person)
    with closing(get_connection()) as db, db:
        db.execute("UPDATE node_instances SET status='approved',attempt_no=1 WHERE id=?", (node,))
        db.execute("INSERT INTO node_submissions(id,node_instance_id,attempt_no,idempotency_key,"
                   "payload_snapshot,status,submitted_at) VALUES ('own-reference',?,1,'reference',"
                   "'{\"field\":\"本人历史值\"}','approved',?)", (node, DATE))
        config = json.loads(db.execute("SELECT config_snapshot FROM flow_versions WHERE id='version'").fetchone()[0])
        source = {"flowVersionId": "version", "nodeKey": "form", "schemaHash": schema_hash(config["nodes"][0])}
        record, _ = source_record(db, 1, source, **_scope(person))
        assert record["submission_id"] == "own-reference"
        other, _ = source_record(db, 1, source, **_scope(people["student"]))
        assert other is None
        db.execute("UPDATE flow_roster_entries SET status='revoked' WHERE receiver_user_id=?", (person["userId"],))
        with pytest.raises(FillingHistoryUnavailable):
            source_record(db, 1, source, **_scope(person))


def test_worker_queues_teacher_origin_chat_under_its_canonical_namespace(people, monkeypatch):
    tx, _, people = people
    person = people["teacher"]
    _save(person)
    row = stubuddy.read_conversation(1, **_scope(person))
    stubuddy.reset_conversation(1, row["conversationId"], row["revision"], "new", **_scope(person))
    monkeypatch.setattr(jobs.settings, "assistant_chat_enabled", True)
    monkeypatch.setattr(jobs.settings, "assistant_chat_api_key", "isolated-only")
    monkeypatch.setattr(jobs.settings, "assistant_chat_model", "isolated-only")
    monkeypatch.setattr(jobs.settings, "unified_memory_events", False)
    tx.put("control/memoryAgentStartAt", "2000-01-01T00:00:00Z")
    assert jobs.discover_memory_agent_jobs()["queued"] == 1
    job = jobs.claim_next_memory_agent_job("canonical-chat-worker")
    assert job["subjectKey"] == person["subjectKey"]
    assert job["scope"]["subject"]["userId"] == person["userId"]
    assert not tx.scan(f"subjects/{people['student']['subjectKey']}/memoryAgent/jobs/")


def test_http_filling_reference_supports_canonical_receiver_and_blocks_other_user(people, monkeypatch):
    from app.api.routes import student_flows
    _, _, people = people
    receiver = people["teacher"]
    node = _assign(receiver)
    selected = [receiver]
    monkeypatch.setattr(student_flows.settings, "unified_identity_read", True)
    monkeypatch.setattr(student_flows, "get_current_user_session", lambda token: selected[0])
    app = FastAPI()
    app.include_router(student_flows.router, prefix="/api/student")
    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://test",
                                     cookies={"moyin_user_session": "selected"}) as client:
            path = f"/api/student/node-instances/{node}/filling-preview"
            response = await client.get(path)
            assert response.status_code == 200, response.text
            assert response.json()["nodeInstanceId"] == node
            assert response.headers["cache-control"] == "no-store"
            assert (await client.get(path, headers={"X-Flow-Preview-Token": "invalid"})).status_code == 403
            selected[0] = people["student"]
            assert (await client.get(path)).status_code == 404
    asyncio.run(run())


@pytest.mark.parametrize("kind", ["student", "teacher"])
def test_legacy_bot_binding_upgrades_only_its_physical_subject(people, kind):
    tx, _, people = people
    person, other = people[kind], people["teacher" if kind == "student" else "student"]
    tx.delete("users/" + person["userId"])
    tx.delete("userAliases/" + person["subjectKey"].replace(":", "/"))
    with closing(get_connection()) as db, db:
        db.execute(f"UPDATE {kind}_accounts SET user_id=NULL,user_generation=NULL WHERE id=1")
    now = queries.now()
    tx.put("bindings/legacy", {"subjectKey": person["subjectKey"], "status": "active", "boundAt": now,
           "lastSeenAt": now, "generation": "binding-g1", "platform": "wecom_ai_bot",
           "channelId": "channel", "externalUserId": "external"})
    service = {"corpId": "channel", "platform": "wecom_ai_bot", "userId": "external"}
    identity = bot._bot_identity(service)
    pair = bot._bot_user_pair(identity)
    assert pair[0].startswith("u_")
    assert users.resolve_user_subject(*pair)["subjectKey"] == person["subjectKey"]
    assert bot._bot_user_pair(bot._bot_identity(service)) == pair
    assert users.resolve_user_subject(other["userId"], other["userGeneration"])["subjectKey"] == other["subjectKey"]
    tx.put("deletions/" + person["subjectKey"], {"status": "deleting"})
    with pytest.raises(HTTPException) as error:
        bot._bot_user_pair(identity)
    assert error.value.status_code == 403


def test_stale_bot_canonical_pair_is_not_silently_upgraded(people, monkeypatch):
    _, _, people = people
    person = people["teacher"]
    identity = {"role": "teacher", "accountId": 1, "moyinUserId": person["userId"],
                "moyinUserGeneration": "obsolete", "subjectKey": person["subjectKey"]}
    monkeypatch.setattr(bot, "resolve_binding", lambda **kwargs: identity)
    resolved = bot._bot_identity({"corpId": "channel", "platform": "wecom_ai_bot", "userId": "external"})
    assert resolved["moyinUserGeneration"] == "obsolete"
    with pytest.raises(HTTPException) as error:
        bot._bot_user_pair(resolved)
    assert error.value.status_code == 403
