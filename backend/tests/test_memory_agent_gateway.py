"""Scoped deterministic MemoryAgent queries against actual Session ledgers."""
import copy
import hashlib
import json
from contextlib import closing
from types import SimpleNamespace

import pytest

from app.core import extension_state
from app.core.config import SuperAdminConfig, settings
from app.core.database import get_connection, initialize_database
from app.repositories import memory_flow_sessions


@pytest.fixture
def query_state(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "database_path", str(tmp_path / "app.db"))
    # The production bootstrap requires an explicit administrator.  Keep this
    # isolated fixture self-contained without depending on a developer .env.
    monkeypatch.setattr(
        settings,
        "super_admins",
        [SuperAdminConfig(name="测试管理员", account="99999", password="test-admin-password")],
    )
    created = "2026-11-28T10:00:00.000Z"
    try:
        initialize_database()
    finally:
        extension_state.shutdown_existing()
    with closing(get_connection()) as conn, conn:
        for number, name in [(1, "Alice"), (2, "Bob")]:
            conn.execute("INSERT INTO student_accounts (id,student_no,name,password_hash,created_at,updated_at) VALUES (?,?,?,'-',?,?)", (number, str(number), name, created, created))
        conn.execute("INSERT INTO flows (id,name,status,created_at,updated_at) VALUES ('flow','Flow','published',?,?)", (created, created))
        conn.execute("INSERT INTO flow_versions (id,flow_id,version_no,config_snapshot,config_hash,published_by,published_at) VALUES ('version','flow',1,'{}','config','1',?)", (created,))
        for number, name in [(1, "Alice"), (2, "Bob")]:
            conn.execute("INSERT INTO flow_roster_entries (flow_id,student_no,name,created_at,updated_at,updated_by) VALUES ('flow',?,?,?,?,'1')", (str(number), name, created, created))
            conn.execute("INSERT INTO flow_instances (id,flow_version_id,student_account_id,started_at,last_active_at) VALUES (?,'version',?,?,?)", ("instance-" + str(number), number, created, created))
    owner = SimpleNamespace(data={}, key_index=None, root=tmp_path / "extensions-json")
    tx = extension_state.Transaction(owner)
    token = extension_state._active.set(tx)
    sessions = []
    for number in [1, 2]:
        with closing(get_connection()) as conn:
            subject, flow, identity = memory_flow_sessions._session_scope(conn, number, "instance-" + str(number))
        sid, path = memory_flow_sessions._session_path(flow, subject)
        meta = memory_flow_sessions._meta(sid, subject, flow)
        events = []
        for i in range(25):
            events.append(memory_flow_sessions._append_flow_event(path, meta, flow, event_type="flow.entered", key="event-" + str(i), actor="student", occurred_at=created, source={"entityType": "flow_instance"}, payload={"text": "喜欢数学 " + str(i)}))
        scope = {"taskId": "task-" + str(number), "operationId": "operation-" + str(number), "taskKind": "extract", "purpose": "memory_extraction", "subject": subject, "authorizedSessionRefs": [sid], "sourceWatermarks": {sid: 25}, "callBudget": {"maxCalls": 32, "maxReferences": 64, "maxResultBytes": 196608}}
        sessions.append({"scope": scope, "sid": sid, "path": path, "meta": meta, "flow": flow, "events": events, "subject": identity})
    yield tx, sessions
    extension_state._active.reset(token)


@pytest.fixture
def environment(query_state):
    tx, (first, second) = query_state
    return SimpleNamespace(scope=first["scope"], subject=first["subject"], session_ref=first["sid"],
                           event_ref=first["events"][0]["eventId"], tx=tx, path=first["path"],
                           events=first["events"], first=first, second=second)


def test_events_are_watermarked_paged_and_isolated(query_state):
    from app.repositories.memory_agent_queries import dispatch_query
    _, (first, second) = query_state
    scope = first["scope"]
    page = dispatch_query("get_session_events", {"sessionRef": first["sid"]}, scope)
    assert page["status"] == "ok"
    assert [e["sessionSeq"] for e in page["data"]["events"]] == list(range(1, 21))
    assert len(page["evidenceRefs"]) == 20
    next_page = dispatch_query("get_session_events", {"sessionRef": first["sid"], "cursor": page["nextCursor"]}, scope)
    assert [e["sessionSeq"] for e in next_page["data"]["events"]] == [21, 22, 23, 24, 25]
    assert dispatch_query("get_session_events", {"sessionRef": second["sid"]}, scope)["status"] == "forbidden"
    tampered = page["nextCursor"][:-3] + "zzz"
    assert dispatch_query("get_session_events", {"sessionRef": first["sid"], "cursor": tampered}, scope)["status"] == "stale_reference"
    changed = {**scope, "taskId": "another-job"}
    assert dispatch_query("get_session_events", {"sessionRef": first["sid"], "cursor": page["nextCursor"]}, changed)["status"] == "stale_reference"


@pytest.mark.parametrize("condition", ["generation", "deleted", "roster", "preview", "version"])
def test_session_authorization_rechecks_current_source(query_state, condition):
    from app.repositories.memory_agent_queries import dispatch_query
    tx, (first, _) = query_state
    scope = copy.deepcopy(first["scope"])
    if condition == "generation":
        scope["subject"]["accountGeneration"] = "old-generation"
    elif condition == "deleted":
        tx.put("deletions/" + first["subject"], {"status": "deleting"})
    else:
        with closing(get_connection()) as conn, conn:
            if condition == "roster":
                conn.execute("UPDATE flow_roster_entries SET status='revoked' WHERE student_no='1'")
            elif condition == "preview":
                conn.execute("UPDATE flow_versions SET status='preview'")
            else:
                conn.execute("UPDATE flow_versions SET status='archived'")
    response = dispatch_query("get_session_events", {"sessionRef": first["sid"]}, scope)
    assert response["status"] == "forbidden"
    assert "data" not in response


def test_deterministic_search_details_and_memory_evidence(query_state):
    from app.repositories.memory_agent_queries import dispatch_query
    tx, (first, second) = query_state
    prefix = "subjects/" + first["subject"] + "/memories/"
    def memory(value):
        return {"memoryType": "preference", "content": {"key": "subject", "value": value}, "status": "proposed", "version": 2, "validFrom": "2026-01-01T00:00:00Z", "validUntil": None, "consentScope": "assistant_context", "sourceSessionRefs": [first["sid"]], "evidenceRefs": [first["events"][0]["eventId"]], "evidenceDigests": {first["events"][0]["eventId"]: hashlib.sha256(json.dumps(first["events"][0], ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()}, "sourceWatermarks": {first["sid"]: 25}}
    # Assign directly to the fixture owner so setup does not create derived events.
    tx.owner.data[prefix + "math"] = memory("数学")
    tx.owner.data[prefix + "physics"] = memory("物理")
    tx.owner.data[prefix + "deleted"] = {**memory("删除"), "status": "deleted"}
    tx.owner.data[prefix + "expired"] = {**memory("过期"), "validUntil": "2020-01-01T00:00:00Z"}
    tx.owner.data[prefix + "legacy"] = {"memoryType": "fact", "content": "old", "status": "active", "version": 1}
    sessions = dispatch_query("search_sessions", {"query": "数学"}, first["scope"])
    assert sessions["status"] == "partial"
    assert [r["sessionRef"] for r in sessions["data"]["sessions"]] == [first["sid"]]
    memories = dispatch_query("search_memories", {"memoryType": "preference"}, first["scope"])
    assert memories["status"] == "ambiguous"
    assert {r["memoryRef"] for r in memories["data"]["memories"]} == {"math", "physics"}
    details = dispatch_query("get_memory_details", {"memoryRefs": ["math"]}, first["scope"])
    assert details["data"]["memories"][0]["revision"] == 2
    assert details["data"]["memories"][0]["content"]["value"] == "数学"
    assert dispatch_query("get_memory_details", {"memoryRefs": ["math"]}, second["scope"])["status"] == "stale_reference"
    assert dispatch_query("get_memory_details", {"memoryRefs": ["legacy"]}, first["scope"])["status"] == "partial"
    memory_flow_sessions._append_flow_event(first["path"], first["meta"], first["flow"], event_type="flow.entered", key="new-after-memory", actor="student", occurred_at="2026-11-29T10:00:00Z", source={"entityType": "flow_instance"}, payload={"text": "new"})
    later_scope = {**first["scope"], "sourceWatermarks": {first["sid"]: 26}}
    assert dispatch_query("get_memory_details", {"memoryRefs": ["math"]}, later_scope)["status"] == "ok"


def test_event_mutation_invalidates_cursor_and_memory(query_state):
    from app.repositories.memory_agent_queries import dispatch_query
    _, (first, _) = query_state
    page = dispatch_query("get_session_events", {"sessionRef": first["sid"]}, first["scope"])
    records = [json.loads(line) for line in first["path"].read_text(encoding="utf-8").splitlines()]
    records[1]["payload"]["text"] = "changed"
    first["path"].write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in records) + "\n", encoding="utf-8")
    assert dispatch_query("get_session_events", {"sessionRef": first["sid"], "cursor": page["nextCursor"]}, first["scope"])["status"] == "stale_reference"


def test_new_events_beyond_pinned_watermark_do_not_invalidate_cursor(query_state):
    from app.repositories.memory_agent_queries import dispatch_query
    _, (first, _) = query_state
    page = dispatch_query("get_session_events", {"sessionRef": first["sid"]}, first["scope"])
    memory_flow_sessions._append_flow_event(first["path"], first["meta"], first["flow"], event_type="flow.entered", key="later", actor="student", occurred_at="2026-11-29T10:00:00Z", source={"entityType": "flow_instance"}, payload={"text": "later"})
    second = dispatch_query("get_session_events", {"sessionRef": first["sid"], "cursor": page["nextCursor"]}, first["scope"])
    assert second["status"] == "ok"
    assert [event["sessionSeq"] for event in second["data"]["events"]] == [21, 22, 23, 24, 25]
    assert second["sourceVersions"] == page["sourceVersions"]


@pytest.mark.parametrize("field,value", [
    ("authorizedSessionRefs", [["unhashable"]]),
    ("callBudget", {"maxCalls": True, "maxReferences": 64, "maxResultBytes": 100}),
    ("callBudget", {"maxCalls": 100, "maxReferences": 64, "maxResultBytes": 100}),
    ("expectedRevisions", {"memory": "2"}),
    ("expectedRevisions", {"memory": -1}),
])
def test_malformed_scope_has_structured_rejection(query_state, field, value):
    from app.repositories.memory_agent_queries import dispatch_query
    _, (first, _) = query_state
    scope = {**first["scope"], field: value}
    assert dispatch_query("get_session_events", {"sessionRef": first["sid"]}, scope)["status"] == "invalid_request"


def test_large_event_has_explicit_omission_and_full_source_hash(query_state):
    from app.repositories.memory_agent_queries import dispatch_query
    _, (first, _) = query_state
    records = [json.loads(line) for line in first["path"].read_text(encoding="utf-8").splitlines()]
    records[1]["payload"]["text"] = "证据" * 20000
    first["path"].write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in records) + "\n", encoding="utf-8")
    response = dispatch_query("get_session_events", {"sessionRef": first["sid"]}, first["scope"])
    assert response["status"] == "partial"
    assert response["data"]["events"][0]["contentOmitted"] is True
    assert len(response["data"]["events"][0]["contentHash"]) == 64
    assert first["events"][0]["eventId"] not in response["evidenceRefs"]
    assert len(json.dumps(response, ensure_ascii=False).encode()) <= 32768


def test_memory_pages_bound_metadata_to_the_returned_page(query_state):
    from app.repositories.memory_agent_queries import dispatch_query
    tx, (first, _) = query_state
    prefix = "subjects/" + first["subject"] + "/memories/"
    for index in range(100):
        tx.owner.data[prefix + "memory" + str(index).zfill(3) + "x" * 190] = {"memoryType": "fact", "content": "sample", "status": "active", "version": 1}
    response = dispatch_query("search_memories", {}, first["scope"])
    assert response["status"] == "partial"
    assert 1 <= len(response["data"]["memories"]) <= 20
    assert len(response["sourceVersions"]) <= 20
    assert response["nextCursor"]
    assert len(json.dumps(response, ensure_ascii=False).encode()) <= 32768


def test_chat_binding_erasure_retractions_and_assistant_evidence(query_state, tmp_path, monkeypatch):
    from app.repositories.memory_agent_queries import (
        MemoryAccessError,
        collect_evidence,
        dispatch_query,
    )
    tx, (first, _) = query_state
    root = tmp_path / "chat-root"
    monkeypatch.setenv("MOYIN_MEMORY_CHAT_ROOT", str(root))
    peer = "adapter-id:FriendMessage:wecom_ai_bot_wecomai_peer"
    chat = {"bindingId": "binding", "bindingGeneration": "generation", "platformId": "adapter-id", "messageType": "FriendMessage", "peerKey": peer, "conversationEpisodeId": "episode", "boundary": "initial", "startedAt": "2026-11-28T11:00:00Z"}
    tx.put("bindings/binding", {"subjectKey": first["subject"], "status": "active", "generation": "generation", "platform": "wecom_ai_bot", "channelId": "corp-id", "externalUserId": "peer", "boundAt": "2026-11-28T00:00:00Z"})
    identity = hashlib.sha256(json.dumps(["1", first["scope"]["subject"]["accountGeneration"], "binding", "generation", "adapter-id", "FriendMessage", peer], ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
    path = root / "chat" / identity / "chat-session.jsonl"
    path.parent.mkdir(parents=True)
    meta = {**first["meta"], "sessionId": "chat-session", "sessionType": "astrbot_chat", "chat": chat}
    meta.pop("flow")
    events = []
    for seq, actor in [(1, "student"), (2, "assistant")]:
        events.append({**first["events"][0], "sessionId": "chat-session", "sessionType": "astrbot_chat", "sessionSeq": seq, "eventId": "event" + str(seq), "eventType": "chat.user_message" if actor == "student" else "chat.assistant_reply", "actor": actor, "sourceRef": {"system": "astrbot", **{k: chat[k] for k in ["bindingId", "bindingGeneration", "platformId", "messageType", "peerKey"]}, "messageId": str(seq)}})
    def write():
        path.write_text("\n".join(json.dumps(r) for r in [meta, *events]) + "\n", encoding="utf-8")
    write()
    scope = {**first["scope"], "authorizedSessionRefs": ["chat-session"], "sourceWatermarks": {"chat-session": 2}, "bindingRef": {"bindingId": "binding", "bindingGeneration": "generation"}}
    page = dispatch_query("get_session_events", {"sessionRef": "chat-session"}, scope)
    assert page["status"] == "ok"
    assert page["evidenceRefs"] == ["event1"]
    with pytest.raises(MemoryAccessError) as error:
        collect_evidence(scope, ["event2"])
    assert error.value.status == "insufficient_evidence"
    events.append({**events[0], "eventId": "edited", "sessionSeq": 3, "eventType": "chat.message_edited", "payload": {"targetEventId": "event1", "text": "new"}})
    write()
    assert dispatch_query("get_session_events", {"sessionRef": "chat-session"}, scope)["evidenceRefs"] == []
    events.append({**events[0], "eventId": "retract", "sessionSeq": 4, "eventType": "chat.message_retracted", "payload": {"targetEventId": "event1"}})
    write()
    assert dispatch_query("get_session_events", {"sessionRef": "chat-session"}, scope)["evidenceRefs"] == []
    tx.put("subjects/" + first["subject"] + "/sequence/privateErasureAt", "2026-11-28T12:00:00Z")
    assert dispatch_query("get_session_events", {"sessionRef": "chat-session"}, scope)["data"]["events"] == []
    tx.put("bindings/binding", {**tx.get("bindings/binding"), "generation": "new"})
    assert dispatch_query("get_session_events", {"sessionRef": "chat-session"}, scope)["status"] == "forbidden"


def test_memory_details_are_complete_or_require_smaller_batch(query_state):
    from app.repositories.memory_agent_queries import dispatch_query
    tx, (first, _) = query_state
    prefix = "subjects/" + first["subject"] + "/memories/"
    for ref in ["large1", "large2"]:
        tx.owner.data[prefix + ref] = {"memoryType": "fact", "content": "x" * 25000,
                                      "status": "active", "version": 1}
    single = dispatch_query("get_memory_details", {"memoryRefs": ["large1"]}, first["scope"])
    assert single["data"]["memories"][0]["content"] == "x" * 25000
    combined = dispatch_query("get_memory_details", {"memoryRefs": ["large1", "large2"]}, first["scope"])
    assert combined["status"] == "limit_exceeded"
    assert "nextCursor" not in combined


def test_historical_tombstones_do_not_disable_live_memory_search(query_state):
    from app.repositories.memory_agent_queries import dispatch_query
    tx, (first, _) = query_state
    prefix = "subjects/" + first["subject"] + "/memories/"
    for index in range(1001):
        tx.owner.data[prefix + "old" + str(index)] = {"status": "deleted"}
    tx.owner.data[prefix + "live"] = {"memoryType": "preference", "content": "math", "status": "active", "version": 1}
    found = dispatch_query("search_memories", {"query": "math"}, first["scope"])
    assert found["status"] == "partial"
    assert [row["memoryRef"] for row in found["data"]["memories"]] == ["live"]
