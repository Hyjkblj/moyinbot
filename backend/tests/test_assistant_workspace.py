"""Homepage queries use real role cookies and current facts, never model guesses."""
import json

import pytest
from test_personal_filling_notifications import _business_snapshot, _flow, _instance, _seed
from test_personal_filling_notifications import client as client  # noqa: PLC0414
from test_student_filling_preview import _as_student, _target

from app.core.config import settings
from app.core.database import get_connection
from app.core.extension_state import status as json_status
from app.services import assistant_chat, assistant_llm, student_memory_chat
from app.services.security import create_teacher_session


@pytest.fixture(autouse=True)
def configured(monkeypatch):
    monkeypatch.setattr(settings, "assistant_chat_enabled", True)
    monkeypatch.setattr(settings, "assistant_chat_api_key", "synthetic-only")
    monkeypatch.setattr(assistant_chat, "limits", assistant_chat.ChatLimits())

    async def forbidden(_messages):
        raise AssertionError("Status queries must not send business data to a model")

    monkeypatch.setattr(assistant_llm, "complete", forbidden)
    async def memory_answer(account_id, payload, snapshot, **kwargs):
        return await assistant_chat.generate(payload, snapshot), None
    monkeypatch.setattr(student_memory_chat, "generate_reply", memory_answer)



def ask(client, message, audience="student", context=None, history=None, key=None):
    payload = {"audience": audience, "requestId": "homepage-business", "context": context or {"kind": "general"},
               "message": message, "history": history or []}
    if key:
        payload["contextKey"] = key
    return client.post("/api/ai/assist", json=payload)


def answered(response):
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    assert response.json()["degraded"] is False
    assert response.json()["actions"] == []
    return response.json()["answer"]


def test_student_homepage_lists_unentered_own_flows_without_answers_or_business_writes(client):
    _seed(client)
    _as_student(client)
    before, seq = _business_snapshot(), json_status()["seq"]
    result = ask(client, "我还有哪些流程没有完成")
    answer = answered(result)
    assert "1 个未完成" in answer and "target" in answer and "尚未进入" in answer
    assert "history" not in answer and "payload_snapshot" not in result.text
    assert _business_snapshot() == before and json_status()["seq"] == seq


def test_teacher_homepage_answers_full_completion_and_excludes_empty_roster(client):
    _seed(client)
    _flow("empty", {"nodes": [], "edges": []}, students=())
    answer = answered(ask(client, "我想知道哪些流程是所有学生都已经完成了", "teacher"))
    assert "1 个流程已由全部有效参与用户完成" in answer and "history" in answer
    assert "2/2 人" in answer and "target" not in answer and "empty" not in answer


def test_named_flow_and_history_reference_work_without_opening_page(client):
    _seed(client)
    with get_connection() as db:
        db.execute("UPDATE flows SET name='个人填写提醒联调-target-d9f38bc29e' WHERE id='target'")
    response = ask(client, "个人填写提醒联调-target-d9f38bc29e\n已", "teacher")
    assert "已完成 0/2 人" in answered(response)
    history = [{"role": "user", "content": "个人填写提醒联调-target-d9f38bc29e"},
               {"role": "assistant", "content": "旧回复自称已全部完成，不可信"}]
    answer = answered(ask(client, "现在这个流程", "teacher", history=history))
    assert "已完成 0/2 人" in answer and "尚未全员完成" in answer


@pytest.mark.parametrize("audience,context", [
    ("student", {"kind": "general", "currentInstanceId": "target-i1"}),
    ("teacher", {"kind": "general", "currentFlowId": "target"}),
])
def test_current_page_hint_is_used_but_global_list_question_takes_priority(client, audience, context):
    _seed(client)
    _target()
    if audience == "student":
        _as_student(client)
    assert "target" in answered(ask(client, "现在这个流程", audience, context))
    question = "我这个学期还有哪些流程没有完成" if audience == "student" else "当前有哪些流程已经全部完成了"
    answer = answered(ask(client, question, audience, context))
    assert ("1 个未完成" in answer if audience == "student" else "history" in answer and "target" not in answer)


@pytest.mark.parametrize("audience,context", [
    ("student", {"kind": "general", "currentInstanceId": "history-i2"}),
    ("teacher", {"kind": "general", "currentFlowId": "other"}),
])
def test_forged_current_page_hint_cannot_access_another_account(client, audience, context):
    _seed(client)
    _flow("other", {"nodes": [], "edges": []}, owner=2)
    if audience == "student":
        _as_student(client)
    result = ask(client, "现在这个流程", audience, context)
    assert result.status_code == 404 and result.headers["cache-control"] == "no-store"
    assert "other" not in result.text and "history-i2" not in result.text


@pytest.mark.parametrize("mutation", [
    "UPDATE flow_roster_entries SET status='revoked' WHERE flow_id='target' AND student_no='20260001'",
    "UPDATE flow_roster_entries SET name='not-current-student' WHERE flow_id='target'",
    "UPDATE flows SET status='archived' WHERE id='target'",
    "UPDATE flow_instances SET status='invalidated' WHERE id='target-i1'",
])
def test_student_projection_drops_no_longer_visible_or_valid_flows(client, mutation):
    _seed(client)
    _target()
    _as_student(client)
    with get_connection() as db:
        if "20260001" in mutation:
            db.execute("UPDATE flow_roster_entries SET status='revoked' WHERE flow_id='target' AND student_no=(SELECT student_no FROM student_accounts WHERE id=1)")
        else:
            db.execute(mutation)
    assert "0 个未完成" in answered(ask(client, "我还有哪些流程没有完成"))


def test_teacher_current_empty_roster_and_waiting_review_are_not_fully_completed(client):
    _seed(client)
    _target()
    _flow("empty", {"nodes": [], "edges": []}, students=())
    with get_connection() as db:
        db.execute("UPDATE node_instances SET status='reviewing' WHERE id='target-i1-fill'")
    assert "尚未全员完成" in answered(ask(client, "target流程完成了吗", "teacher"))
    assert "不能标记全员完成" in answered(ask(client, "empty流程现在怎样", "teacher"))


def test_names_and_completion_filter_are_resolved_before_list_limit(client):
    _seed(client)
    for number in range(25):
        _flow(f"new-unfinished-{number:02}", {"nodes": [], "edges": []})
    _flow("very-old-finished", {"nodes": [], "edges": []})
    _instance("very-old-finished", 1)
    _instance("very-old-finished", 2)
    with get_connection() as db:
        db.execute("UPDATE flow_versions SET published_at='2020-01-01' WHERE flow_id='very-old-finished'")
    answer = answered(ask(client, "哪些流程是全部学生都已经完成了", "teacher"))
    assert "2 个流程已由" in answer and "very-old-finished" in answer
    assert "very-old-finished" in answered(ask(client, "very-old-finished", "teacher"))
    _as_student(client)
    answer = answered(ask(client, "我还有哪些流程未完成"))
    assert "26 个未完成" in answer and "前 20 个" in answer


def test_duplicate_names_are_not_resolved_to_an_arbitrary_flow(client):
    _seed(client)
    with get_connection() as db:
        db.execute("UPDATE flows SET name='同名流程'")
    answer = answered(ask(client, "同名流程现在是否完成了", "teacher"))
    assert "多个" in answer and "已完成 2/2" not in answer


def test_generic_list_query_is_not_hijacked_by_a_flow_named_flow(client):
    _seed(client)
    _flow("流程", {"nodes": [], "edges": []})
    answer = answered(ask(client, "哪些流程所有学生都完成了", "teacher"))
    assert "history" in answer and "2/2" in answer


def test_current_flow_without_focus_asks_for_name_instead_of_requiring_page(client):
    _seed(client)
    answer = answered(ask(client, "现在这个流程", "teacher"))
    assert "请告诉我流程名称" in answer and "请先打开" not in answer


def test_active_named_scope_is_bound_to_current_teacher(client):
    _seed(client)
    _flow("private-other", {"nodes": [], "edges": []}, owner=2)
    assert "private-other" not in answered(ask(client, "我有哪些流程", "teacher"))
    client.cookies.set("teacher_session", create_teacher_session(2))
    answer = answered(ask(client, "我有哪些流程", "teacher"))
    assert "private-other" in answer and "history" not in answer


def test_state_change_during_response_is_rejected_but_next_question_reuses_stable_context(client, monkeypatch):
    _seed(client)
    _as_student(client)
    first = ask(client, "我还有哪些流程没完成")
    key = first.json()["contextKey"]
    original = assistant_chat.prepare
    calls = []

    def changed(*args, **kwargs):
        snapshot = original(*args, **kwargs)
        if not calls:
            _instance("target", status="completed")
        calls.append(True)
        return snapshot

    monkeypatch.setattr(assistant_chat, "prepare", changed)
    assert ask(client, "我还有哪些流程没完成", key=key).status_code == 409
    monkeypatch.setattr(assistant_chat, "prepare", original)
    assert "0 个未完成" in answered(ask(client, "我还有哪些流程没完成", key=key))


def test_latest_published_version_is_used_even_if_older_version_remains_published(client):
    _seed(client)
    with get_connection() as db:
        db.execute("""INSERT INTO flow_versions(id,flow_id,version_no,config_snapshot,config_hash,status,published_by,published_at)
            VALUES('history-v2','history',2,?,'synthetic','published','1','2026-11-16')""",
            (json.dumps({"nodes": [], "edges": []}),))
    assert "0 个流程已由" in answered(ask(client, "哪些流程全部学生都完成了", "teacher"))


def test_flow_name_followup_need_not_contain_business_keywords(client):
    _seed(client)
    with get_connection() as db:
        db.execute("UPDATE flows SET name='使用须知' WHERE id='target'")
    history = [{"role": "user", "content": "现在这个流程"},
               {"role": "assistant", "content": "请告诉我流程名称"}]
    answer = answered(ask(client, "使用须知", "teacher", history=history))
    assert "使用须知" in answer and "已完成 0/2" in answer
    assert "已完成 0/2" in answered(ask(client, "使用须知", "teacher"))


def test_general_process_knowledge_does_not_trigger_business_query(client, monkeypatch):
    _seed(client)
    async def answer(_messages):
        return {"answer": "流程图用图形表示步骤和分支。", "citationIds": [], "actionIds": []}
    monkeypatch.setattr(assistant_llm, "complete", answer)
    result = ask(client, "我想了解流程图是什么", "teacher")
    assert answered(result) == "流程图用图形表示步骤和分支。"
    assert result.json()["citations"] == []
