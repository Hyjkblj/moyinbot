"""Unified task completion through the actual owner, queue and evidence gateway."""

import copy
from contextlib import closing

import pytest
from test_private_tasks import _enter, _new_task, _publish, _sample_users
from test_unified_drive import _revoke
from test_unified_memory import _submit
from test_unified_memory import memory as memory  # noqa: PLC0414
from test_unified_drive import drive as drive  # noqa: PLC0414
from test_private_tasks import storage as storage  # noqa: PLC0414

from app.core.database import get_connection
from app.core.extension_state import shutdown_existing
from app.repositories import memory_agent_jobs as jobs
from app.services import unified_memory_delivery
from app.services.memory_agent_gateway import execute_request


def call(job, action, value):
    return execute_request({"action": action, "input": value, "scope": job["scope"]})


@pytest.fixture
def extraction(memory, monkeypatch):
    monkeypatch.setenv("ASSISTANT_CHAT_ENABLED", "true")
    monkeypatch.setenv("ASSISTANT_CHAT_API_KEY", "test-key")
    monkeypatch.setenv("ASSISTANT_CHAT_MODEL", "fixture-model")
    monkeypatch.setenv("UNIFIED_MEMORY_EVENTS", "true")
    shutdown_existing()
    assert jobs.discover_memory_agent_jobs().get("initialized") is True


@pytest.mark.parametrize("receiver_kind", ["teacher", "student"])
def test_completed_task_extracts_personal_entities_and_rejects_revoked_sources(extraction, receiver_kind):
    with _sample_users() as people:
        sender, sender_user = people["student" if receiver_kind == "teacher" else "teacher"][0]
        receiver, receiver_user = people[receiver_kind][0]
        task = _new_task(sender, "完成任务后抽取本人记忆")
        _publish(sender, task, [receiver_user["userId"]], hidden=True)
        _submit(receiver, _enter(receiver, task), "24软件工程3班")
        assert unified_memory_delivery.dispatch_unified_memory() > 0
        assert jobs.discover_memory_agent_jobs()["queued"] == 1
        assert jobs.discover_memory_agent_jobs()["queued"] == 0
        job = jobs.claim_next_memory_agent_job("unified-test-worker")
        assert job["subjectKey"].startswith(receiver_kind + ":")
        assert job["scope"]["subject"] == {
            "userId": receiver_user["userId"], "accountGeneration": receiver_user["userGeneration"],
        }
        source = call(job, "get_session_events", {"sessionRef": job["sourceSessionRef"]})
        assert source["status"] == "ok", source
        event = source["data"]["events"][0]
        assert event["sourceRef"]["acceptanceKind"] == "self_submitted"
        assert event["payload"] == {"payloadSnapshot": {"response": "24软件工程3班"}}
        token = source["data"]["sourceEvidence"][0]["sourceEvidenceRef"]
        evidence = {"evidenceRefs": [event["eventId"]], "sourceSessionRefs": [job["sourceSessionRef"]]}
        class_span = {"sourceEvidenceRef": token, "span": [0, 8], "unit": "unicode_codepoint"}
        patch = {"baseRevisions": {}, "continuations": [], "memories": [
            {"localRef": "class", "memoryType": "fact", **evidence,
             "content": {"category": "entity", "entityKind": "group", "entityType": "class_group",
                         "name": "24软件工程3班", "identifiers": {}, "qualifiers": {}},
             "evidenceSpans": [class_span]},
            {"localRef": "program", "memoryType": "fact", **evidence,
             "content": {"category": "entity", "entityKind": "academic_object", "entityType": "academic_program",
                         "name": "软件工程", "identifiers": {}, "qualifiers": {}},
             "evidenceSpans": [{**class_span, "span": [2, 6]}]},
        ], "relations": [
            {"localRef": "class-program", "leftMemoryRef": "class", "rightMemoryRef": "program",
             "predicate": "belongs_to_program", "identityQualifiers": {},
             "evidenceRefs": [event["eventId"]], "evidenceSpans": [class_span],
             "rationale": "提交文本中的专业名称与班级名称存在直接文本依据。"},
        ]}
        validated = call(job, "validate_memory_patch", patch)
        assert validated["status"] == "ok", validated
        handle = {"validatedPatchRef": validated["data"]["validatedPatchRef"],
                  "validationHash": validated["data"]["validationHash"], "operationId": job["operationId"]}
        committed = call(job, "commit_memory_patch", handle)
        assert committed["status"] == "ok", committed
        assert call(job, "commit_memory_patch", handle)["data"] == committed["data"]
        assert jobs.finish_memory_agent_job(job["jobId"], job["leaseToken"], "committed", handle["validationHash"])
        assert jobs.discover_memory_agent_jobs()["queued"] == 0
        graph = receiver.get("/api/workspace/memory/graph/bootstrap")
        assert graph.status_code == 200, graph.text
        assert graph.headers["Cache-Control"] == "no-store"
        assert graph.json()["stats"]["candidateEntityCount"] == 2, graph.text
        assert graph.json()["stats"]["candidateRelationCount"] == 1, graph.text
        assert receiver.get("/api/me/memory/graph").status_code == 200
        memory_ref = committed["data"]["memoryRefs"][0]
        snapshot = graph.json()["snapshotId"]
        detail_url = f"/api/workspace/memory/memories/{memory_ref}"
        assert receiver.get(detail_url, params={"snapshotId": snapshot}).status_code == 200
        assert sender.get(detail_url, params={"snapshotId": snapshot}).status_code == 409
        wrong = {**job, "scope": copy.deepcopy(job["scope"])}
        wrong["scope"]["subject"] = {"userId": sender_user["userId"],
                                      "accountGeneration": sender_user["userGeneration"]}
        assert call(wrong, "get_session_events", {"sessionRef": job["sourceSessionRef"]})["status"] == "forbidden"
        _revoke(sender, receiver, task)
        assert call(job, "get_session_events", {"sessionRef": job["sourceSessionRef"]})["status"] == "forbidden"
        assert receiver.get(detail_url, params={"snapshotId": snapshot}).status_code == 409
        after = receiver.get("/api/workspace/memory/graph/bootstrap")
        assert after.status_code == 200, after.text
        assert after.json()["stats"]["candidateEntityCount"] == 0, after.text


def test_revoked_completion_is_cancelled_before_worker_claim(extraction):
    with _sample_users() as people:
        sender, _ = people["student"][0]
        receiver, person = people["teacher"][0]
        task = _new_task(sender, "撤权来源不得办理抽取")
        _publish(sender, task, [person["userId"]])
        _submit(receiver, _enter(receiver, task), "软件工程")
        unified_memory_delivery.dispatch_unified_memory()
        assert jobs.discover_memory_agent_jobs()["queued"] == 1
        _revoke(sender, receiver, task)
        assert jobs.claim_next_memory_agent_job("revoked-source-worker") is None
        with closing(get_connection()) as db:
            assert db.execute("SELECT count(*) FROM node_submissions").fetchone()[0] == 1
