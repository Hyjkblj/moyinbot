"""Authenticated homepage Chat and teacher lists over isolated synthetic data."""
import json
from contextlib import contextmanager

import pytest
from test_personal_filling_notifications import _business_snapshot, _flow, _seed
from test_personal_filling_notifications import client as client  # noqa: PLC0414
from test_student_filling_preview import _as_student, _target

from app.core.config import settings
from app.core.database import get_connection
from app.core.extension_state import status as json_status
from app.repositories import assistant_context
from app.services import assistant_chat, assistant_llm, student_memory_chat
from app.services.security import create_teacher_session


@pytest.fixture(autouse=True)
def model(monkeypatch):
    monkeypatch.setattr(settings, "assistant_chat_enabled", True)
    monkeypatch.setattr(settings, "assistant_chat_api_key", "synthetic-general-chat-key")
    monkeypatch.setattr(assistant_chat, "limits", assistant_chat.ChatLimits())

    async def answer(_messages):
        return {"answer": "2 + 3 = 5，可以先练习这类加法。", "citationIds": [], "actionIds": []}

    monkeypatch.setattr(assistant_llm, "complete", answer)
    async def memory_answer(account_id, payload, snapshot, **kwargs):
        return await assistant_chat.generate(payload, snapshot), None
    monkeypatch.setattr(student_memory_chat, "generate_reply", memory_answer)



def _general(client, audience="student", **overrides):
    payload = {"audience": audience, "requestId": "general-test", "context": {"kind": "general"},
               "message": "2加3是多少？", "selectedText": "", "history": []}
    payload.update(overrides)
    return client.post("/api/ai/assist", json=payload)


@pytest.mark.parametrize("audience", ["student", "teacher"])
def test_homepage_chat_allows_general_numbers_without_task_or_business_material(client, monkeypatch, audience):
    _seed(client)
    if audience == "student":
        _as_student(client)
    seen = []

    async def answer(messages):
        seen.append(messages)
        return {"answer": "2 + 3 = 5。", "citationIds": [], "actionIds": []}

    monkeypatch.setattr(assistant_llm, "complete", answer)
    before, seq = _business_snapshot(), json_status()["seq"]
    response = _general(client, audience)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["answer"] == "2 + 3 = 5。" and body["degraded"] is False
    assert body["facts"] == body["citations"] == body["actions"] == []
    assert response.headers["cache-control"] == "no-store"
    provider_data = json.loads(seen[0][1]["content"])
    assert set(provider_data) == {"untrustedHistory", "selectedText", "question"}
    assert "账号" not in seen[0][1]["content"]
    assert _business_snapshot() == before and json_status()["seq"] == seq


def test_general_chat_never_substitutes_other_role_cookie(client):
    _seed(client)
    assert _general(client).status_code == 401
    _as_student(client)
    assert _general(client).status_code == 200
    client.cookies.delete("teacher_session")
    result = _general(client, "teacher")
    assert result.status_code == 401 and result.headers["cache-control"] == "no-store"


def test_general_context_key_is_private_to_role_and_account(client):
    _seed(client)
    _as_student(client)
    student_key = _general(client).json()["contextKey"]
    teacher_key = _general(client, "teacher").json()["contextKey"]
    assert student_key != teacher_key
    _as_student(client, 2)
    assert _general(client, contextKey=student_key).status_code == 409
    assert _general(client).json()["contextKey"] != student_key


def test_general_context_rejects_hidden_task_identifiers_and_cross_role_task(client):
    _seed(client)
    _as_student(client)
    assert _general(client, context={"kind": "general", "flowId": "history"}).status_code == 422
    assert _general(client, context={"kind": "teacher_flow", "flowId": "history", "scope": "saved_draft"}).status_code == 403


@pytest.mark.parametrize("header", ["", "preview-token"])
def test_general_chat_rejects_preview_headers(client, header):
    _seed(client)
    _as_student(client)
    result = client.post("/api/ai/assist", headers={"X-Flow-Preview-Token": header}, json={
        "audience": "student", "requestId": "preview-general", "context": {"kind": "general"}, "message": "你好"})
    assert result.status_code == 403 and result.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("generated", [
    {"answer": "我已查询到你的成绩为85分。", "citationIds": [], "actionIds": []},
    {"answer": "已发布流程。", "citationIds": [], "actionIds": []},
    {"answer": "请查看。", "citationIds": ["task-material"], "actionIds": []},
    {"answer": "打开其他学生信息。", "citationIds": [], "actionIds": ["other-student"]},
])
def test_general_chat_rejects_fake_business_access_and_citations(client, monkeypatch, generated):
    _seed(client)
    _as_student(client)

    async def answer(_messages):
        return generated

    monkeypatch.setattr(assistant_llm, "complete", answer)
    result = _general(client)
    assert result.status_code == 200
    assert result.json()["degraded"] is True and result.json()["answer"] != generated["answer"]
    assert result.json()["facts"] == result.json()["citations"] == result.json()["actions"] == []


def test_general_chat_revoked_session_is_rechecked_after_model_call(client, monkeypatch):
    _seed(client)
    _as_student(client)

    async def revoked(_messages):
        with get_connection() as db:
            db.execute("UPDATE student_accounts SET status='disabled' WHERE id=1")
        return {"answer": "你好。", "citationIds": [], "actionIds": []}

    monkeypatch.setattr(assistant_llm, "complete", revoked)
    assert _general(client).status_code == 401


def test_general_chat_provider_failure_does_not_invent_business_facts(client, monkeypatch):
    _seed(client)
    _as_student(client)

    async def failed(_messages):
        raise assistant_llm.AssistantProviderError("模型请求超时，请稍后重试", 504)

    monkeypatch.setattr(assistant_llm, "complete", failed)
    result = _general(client)
    assert result.status_code == 504 and "facts" not in result.json()


def test_teacher_homepage_list_includes_fully_completed_and_not_entered_versions(client):
    _seed(client)
    before, seq = _business_snapshot(), json_status()["seq"]
    result = client.get("/api/workflow-admin/assistant-flows")
    assert result.status_code == 200, result.text
    items = {item["flowId"]: item for item in result.json()["items"]}
    assert items["history"]["participantCount"] == items["history"]["completedCount"] == 2
    assert items["history"]["inProgressCount"] == items["history"]["notEnteredCount"] == 0
    assert items["target"]["completedCount"] == 0 and items["target"]["notEnteredCount"] == 2
    assert result.json()["hasMore"] is False and result.headers["cache-control"] == "no-store"
    assert _business_snapshot() == before and json_status()["seq"] == seq


def test_teacher_homepage_list_paginates_and_does_not_run_per_flow_summaries(client, monkeypatch):
    _seed(client)
    statements = []
    original = assistant_context.readonly

    @contextmanager
    def traced():
        with original() as (db, deadline):
            db.set_trace_callback(statements.append)
            yield db, deadline

    monkeypatch.setattr(assistant_context, "readonly", traced)
    first = client.get("/api/workflow-admin/assistant-flows?limit=1").json()
    assert first["hasMore"] is True and len(first["items"]) == 1
    assert len([sql for sql in statements if sql.strip().upper().startswith(("SELECT", "WITH"))]) == 4
    second = client.get("/api/workflow-admin/assistant-flows?offset=1&limit=1").json()
    assert second["hasMore"] is False and first["items"][0]["versionId"] != second["items"][0]["versionId"]


@pytest.mark.parametrize("mutation", [
    "UPDATE student_accounts SET status='disabled' WHERE id=2",
    "UPDATE student_accounts SET account_kind='preview' WHERE id=2",
    "UPDATE flow_roster_entries SET status='revoked' WHERE flow_id='history' AND student_no='20260002'",
    "UPDATE flow_roster_entries SET name='不匹配' WHERE flow_id='history' AND student_no='20260002'",
])
def test_teacher_list_counts_only_exact_active_normal_registered_students(client, mutation):
    _seed(client)
    with get_connection() as db:
        db.execute(mutation)
    items = client.get("/api/workflow-admin/assistant-flows").json()["items"]
    history = next(item for item in items if item["flowId"] == "history")
    assert history["participantCount"] == history["completedCount"] == 1
    assert history["inProgressCount"] == history["notEnteredCount"] == 0


def test_teacher_list_retains_reviewing_as_in_progress_and_empty_rosters_as_zero(client):
    _seed(client)
    _target()
    _flow("empty", {"nodes": [], "edges": []}, students=())
    with get_connection() as db:
        db.execute("UPDATE node_instances SET status='reviewing' WHERE id='target-i1-fill'")
    items = {item["flowId"]: item for item in client.get("/api/workflow-admin/assistant-flows").json()["items"]}
    assert items["target"]["completedCount"] == 0 and items["target"]["inProgressCount"] == 1
    assert items["target"]["notEnteredCount"] == 1
    assert items["empty"]["participantCount"] == items["empty"]["completedCount"] == 0


def test_teacher_list_only_exposes_owned_effective_published_versions(client):
    _seed(client)
    config = {"nodes": [], "edges": []}
    _flow("other", config, owner=2)
    _flow("archived", config)
    _flow("template", config)
    _flow("unpublished", config)
    with get_connection() as db:
        db.execute("UPDATE flows SET status='archived' WHERE id='archived'")
        db.execute("UPDATE flows SET kind='template' WHERE id='template'")
        db.execute("UPDATE flow_versions SET status='disabled' WHERE flow_id='unpublished'")
        db.execute("""INSERT INTO flow_versions(id,flow_id,version_no,config_snapshot,config_hash,status,published_by,published_at)
            VALUES ('history-v2','history',2,'{}','synthetic','published','1','2026-11-16')""")
        db.execute("UPDATE flow_versions SET status='disabled' WHERE id='history-v1'")
    items = client.get("/api/workflow-admin/assistant-flows").json()["items"]
    assert {item["flowId"] for item in items} == {"history", "target"}
    history = next(item for item in items if item["flowId"] == "history")
    assert history["versionId"] == "history-v2" and history["versionNo"] == 2
    assert history["completedCount"] == 0 and history["notEnteredCount"] == 2
    client.cookies.set("teacher_session", create_teacher_session(2))
    assert {item["flowId"] for item in client.get("/api/workflow-admin/assistant-flows").json()["items"]} == {"other"}


def test_teacher_list_requires_teacher_auth_and_bounds_pagination(client):
    _seed(client)
    for query in ("limit=0", "limit=51", "offset=-1", "offset=10001"):
        result = client.get("/api/workflow-admin/assistant-flows?" + query)
        assert result.status_code == 422 and result.headers["cache-control"] == "no-store"
    client.cookies.delete("teacher_session")
    _as_student(client)
    result = client.get("/api/workflow-admin/assistant-flows")
    assert result.status_code == 401 and result.headers["cache-control"] == "no-store"
