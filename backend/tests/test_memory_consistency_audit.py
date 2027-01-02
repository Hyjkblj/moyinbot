import asyncio
import hashlib
import json
import os
from contextlib import closing
from io import BytesIO
from types import SimpleNamespace

import pytest
from fastapi import UploadFile
from openpyxl import Workbook
from test_memory_agent_integration import IsolatedOwner

from app.api.routes import student_flows
from app.core import extension_state
from app.core.config import settings
from app.core.database import SCHEMA, get_connection
from app.domain.memory_consistency import compile_consistency, private_submission
from app.repositories import memory_consistency, memory_flow_sessions
from app.repositories.audit_jobs import claim_next_audit_job, recover_audit_jobs, retry_audit_job
from app.repositories.flow_instances import get_instance, get_teacher_submission_detail, submit_node
from app.repositories.flow_templates import record_template_download, remove_template_asset, save_template_asset
from app.repositories.manual_reviews import get_manual_review
from app.repositories.memory_agent_queries import digest
from app.repositories.memory_consistency import evaluate
from app.repositories.memory_consistency_sources import MAX_CANDIDATES
from app.repositories.flow_runtime_state import advance_downstream
from app.repositories.student_companion import set_memory_status, update_memory
from app.repositories.workflows import create_flow, get_flow, save_draft
from app.services import memory_consistency_runner, object_storage
from tests.teacher_auth_helpers import provision_teacher


def test_generic_rule_compiles_each_occurrence():
    policy = compile_consistency({"kind": "form", "consistencyReview": {
        "mode": "enforce", "ruleText": "核对 {{本学期课号}} 和 {{实习日期}}",
    }})
    assert [item["expression"] for item in policy["variables"]] == ["本学期课号", "实习日期"]


@pytest.mark.parametrize("mode", ["observe", "enforce", None])
def test_memory_audit_has_one_enforced_mode(mode):
    rule = {"ruleText": "核对 {{专业}}"}
    if mode is not None:
        rule["mode"] = mode
    node = {"kind": "form", "consistencyReview": rule}

    assert compile_consistency(node)["mode"] == "enforce"
    assert private_submission(node)
    assert private_submission({"kind": "form"})


@pytest.mark.parametrize("rule", ["核对 {{ }}", "核对 {{日期", "核对 {{math()}}"])
def test_invalid_placeholders_are_rejected(rule):
    with pytest.raises(ValueError):
        compile_consistency({"kind": "form", "consistencyReview": {
            "mode": "observe", "ruleText": rule, "modelCardId": "card",
        }})


@pytest.mark.parametrize(("status", "complete", "outcome"), [
    ("consistent", True, "step_passed"),
    ("conflict", True, "conflict"),
    ("unresolved", True, "inconclusive"),
    ("conflict", False, "inconclusive"),
])
def test_audit_uses_model_comparison_with_complete_coverage(status, complete, outcome):
    task = {"variables": [{"ref": "v1", "expression": "项目简称"}], "memories": [{"ref": "m1"}]}
    fields = {"f1": {"id": "title", "label": "课题名称", "value": "课题甲"}}
    decision = {"variableRef": "v1", "fieldRef": "f1", "memoryRefs": ["m1"], "status": status}

    result = evaluate(task, fields, [decision], complete=complete)
    assert result["outcome"] == outcome
    assert "memoryRefs" not in result["items"][0]


def test_invented_memory_reference_cannot_reject_student():
    task = {"variables": [{"ref": "v1", "expression": "项目简称"}], "memories": [{"ref": "m1"}]}
    fields = {"f1": {"id": "title", "label": "课题名称", "value": "课题甲"}}
    decision = {"variableRef": "v1", "fieldRef": "f1", "memoryRefs": ["other"], "status": "conflict"}

    with pytest.raises(ValueError):
        evaluate(task, fields, [decision], complete=True)


def test_registered_workbook_cell_preserves_display_identifier_and_rejects_formula(monkeypatch):
    def read(value):
        workbook = Workbook()
        workbook.active["B2"] = value
        workbook.active["B2"].number_format = "00000"
        destination = BytesIO()
        workbook.save(destination)
        workbook.close()
        data = destination.getvalue()

        class LocalStorage:
            def read_object_bounded(self, key, limit):
                assert key == "evidence"
                assert limit == len(data)
                return data

        monkeypatch.setattr(object_storage, "get_object_storage", LocalStorage)
        return memory_consistency._workbook_values([{
            "storage_key": "evidence", "original_name": "登记.xlsx",
            "sha256": hashlib.sha256(data).hexdigest(), "size_bytes": len(data),
        }], [{"sheet": "Sheet", "cell": "B2", "label": "登记编号"}])

    assert read(123) == [("Sheet!B2", "登记编号", "00123")]
    assert read("=123") is None


@pytest.mark.parametrize("replacement", ["新模板.XLSX", "新模板.docx", None])
def test_draft_workbook_review_tracks_template_changes(tmp_path, monkeypatch, replacement):
    monkeypatch.setattr(settings, "database_path", str(tmp_path / "templates.db"))
    with closing(get_connection()) as db, db:
        db.executescript(SCHEMA)
    from app.core.private_task_migration import migrate_private_tasks
    from app.core.flow_actor_migration import migrate_flow_actors, migrate_flow_group_owners, migrate_assignment_compatibility
    migrate_private_tasks()
    migrate_flow_actors()
    migrate_flow_group_owners()
    migrate_assignment_compatibility()
    provision_teacher(employee_no="teacher-1")

    flow_id = create_flow("项目确认", "", 1)["id"]
    node = {"id": "file", "kind": "file", "title": "登记", "infoFields": []}
    save_draft(flow_id, {"nodes": [node], "edges": []}, 1)

    def attach_template(name):
        template, _, _ = save_template_asset(
            flow_id=flow_id, node_key="file", teacher_id=1, storage_key=f"templates/{name}",
            original_name=name, content_type="application/octet-stream", size_bytes=1,
            sha256=hashlib.sha256(name.encode()).hexdigest(), etag="test",
        )
        return template

    template = attach_template("原模板.xlsx")
    review = {
        "mode": "enforce", "ruleText": "核对 {{项目名}}",
        "cells": [{"sheet": "Sheet1", "cell": "B2", "label": "项目名称"}],
    }
    save_draft(flow_id, {"nodes": [{
        **node, "fileExtensions": "xlsx", "templateAsset": template, "consistencyReview": review,
    }], "edges": []}, 1)

    if replacement is None:
        remove_template_asset(flow_id, "file", 1)
        expected_template = None
    else:
        expected_template = attach_template(replacement)

    draft = get_flow(flow_id, 1)["draftConfig"]
    assert draft["nodes"][0]["templateAsset"] == expected_template
    expected_review = review if replacement == "新模板.XLSX" else None
    assert draft["nodes"][0].get("consistencyReview") == expected_review
    assert save_draft(flow_id, draft, 1)["draftConfig"] == draft


def _schema(db):
    return db.execute("SELECT type, name, sql FROM sqlite_master ORDER BY type, name").fetchall()


@pytest.fixture
def audit_flows(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "database_path", str(tmp_path / "audit.db"))
    monkeypatch.setenv("DATABASE_PATH", settings.database_path)
    monkeypatch.setattr(settings, "assistant_chat_base_url", "https://model.invalid")
    monkeypatch.setattr(settings, "assistant_chat_api_key", "local-test-key")
    monkeypatch.setattr(settings, "assistant_chat_model", "local-test")
    date = "2026-01-02T00:00:00Z"
    history = {"id": "history", "title": "项目登记", "kind": "form",
               "infoFields": [{"id": "project", "type": "text", "label": "项目全称", "required": True}]}
    target = {"id": "target", "title": "项目评审", "kind": "form", "infoFields": ["本次课题"],
              "consistencyReview": {"mode": "enforce", "ruleText": "核对本次课题与 {{项目名}} 一致"}}
    memory_values = {1: "海岬科技研发项目", 2: "松林数据分析项目"}
    records = {}
    with closing(get_connection()) as db, db:
        db.executescript(SCHEMA)
        from app.core.database import _apply_unified_identity_anchors
        from app.core.private_task_migration import migrate_private_tasks
        from app.core.flow_actor_migration import migrate_flow_actors, migrate_flow_group_owners, migrate_assignment_compatibility
        _apply_unified_identity_anchors(db)
        migrate_private_tasks()
        migrate_flow_actors()
        migrate_flow_group_owners()
        migrate_assignment_compatibility()
        from app.core.task_visibility_migration import migrate_task_visibility
        migrate_task_visibility()
        # Keep this fixture aligned with production startup migrations. The
        # audit view reads the confirmation receipt table even when a scenario
        # has not created a receipt yet.
        from app.core.memory_consistency_migration import ensure_confirmations
        db.commit()
        ensure_confirmations()
        original_schema = _schema(db)
        for node in (history, target):
            key = node["id"]
            config = json.dumps({"nodes": [node], "edges": []}, ensure_ascii=False)
            db.execute("""INSERT INTO flows(id,name,status,owner_id,created_at,updated_at)
                          VALUES (?,?,'published','1',?,?)""", (key, node["title"], date, date))
            db.execute("""INSERT INTO flow_versions
                          (id,flow_id,version_no,config_snapshot,config_hash,published_by,published_at)
                          VALUES (?,?,1,?,'hash','1',?)""", (key, key, config, date))
        for student, memory_value in memory_values.items():
            db.execute("""INSERT INTO student_accounts
                          (id,student_no,name,password_hash,created_at,updated_at) VALUES (?,?,?,'-',?,?)""",
                       (student, str(student), str(student), date, date))
            for key, node_status in (("history", "approved"), ("target", "available")):
                instance, node_instance = f"{key}-instance-{student}", f"{key}-{student}"
                db.execute("""INSERT INTO flow_roster_entries
                              (flow_id,student_no,name,created_at,updated_at,updated_by) VALUES (?,?,?,?,?,'1')""",
                           (key, str(student), str(student), date, date))
                db.execute("""INSERT INTO flow_instances
                              (id,flow_version_id,student_account_id,status,started_at,last_active_at)
                              VALUES (?,?,?,?,?,?)""",
                           (instance, key, student, "completed" if key == "history" else "in_progress", date, date))
                db.execute("""INSERT INTO node_instances (id,flow_instance_id,node_key,status,attempt_no)
                              VALUES (?,?,?,?,?)""", (node_instance, instance, key, node_status, int(key == "history")))
                if key != "history":
                    continue
                # The SQLite marker deliberately differs from the extracted value.
                # The audit obtains the comparison value from the Memory owner.
                db.execute("""INSERT INTO node_submissions
                              (id,node_instance_id,attempt_no,idempotency_key,payload_snapshot,status,submitted_at)
                              VALUES (?,?,1,?,?,'approved',?)""",
                           (node_instance, node_instance, node_instance, '{"project":"SQL-only marker"}', date))
                subject, flow, identity = memory_flow_sessions._session_scope(db, student, instance)
                session, path = memory_flow_sessions._session_path(flow, subject)
                event = memory_flow_sessions._append_flow_event(
                    path, memory_flow_sessions._meta(session, subject, flow), flow,
                    event_type="flow.node_submitted", key=node_instance, actor="student", occurred_at=date,
                    source={"entityType": "node_submission", "nodeKey": key, "nodeInstanceId": node_instance,
                            "submissionId": node_instance, "attemptNo": 1},
                    payload={"payloadSnapshot": {"project": memory_value}},
                )
                content = {"category": "fact", "predicate": "project", "value": memory_value,
                           "qualifiers": {"role": "课题"}}
                record = {"memoryType": "fact", "sourceType": "business_event", "status": "proposed", "version": 1,
                          "content": content,
                          "sourceSessionRefs": [session], "sourceWatermarks": {session: 1},
                          "evidenceRefs": [event["eventId"]], "evidenceDigests": {event["eventId"]: digest(event)}}
                records[f"subjects/{identity}/memories/typed-memory"] = record
                records[f"subjects/{identity}/memories/private"] = {
                    **record, "sourceType": "chat_extraction",
                    "content": {"category": "fact", "predicate": "project", "value": "private chat marker"},
                }

    owner = IsolatedOwner(extension_state.state_root(), os.environ.copy())
    owner.offline(records)
    owner.start()
    try:
        yield SimpleNamespace(schema=original_schema, values=memory_values, policy=target["consistencyReview"],
                              owner=owner)
    finally:
        owner.stop()


def _status(student):
    return get_instance(f"target-instance-{student}", student)["nodeInstances"][0]


def _claim(student):
    job = claim_next_audit_job()
    assert job.context["nodeInstanceId"] == f"target-{student}"
    return job


def _decision(status):
    return [{"variableRef": "v1", "fieldRef": "f1", "memoryRefs": ["m1"], "status": status}]


def test_worker_compares_per_student_and_returns_only_the_conflicting_submission(audit_flows, monkeypatch):
    calls = []

    async def model(task, config, cancelled):
        student = len(calls) + 1
        assert config["baseUrl"] == "https://model.invalid"
        assert task["ruleText"] == audit_flows.policy["ruleText"]
        assert [item["value"] for item in task["memories"]] == [audit_flows.values[student]]
        assert task["memories"][0]["fieldLabel"] == "项目全称"
        assert "SQL-only marker" not in json.dumps(task)
        assert "private chat marker" not in json.dumps(task)
        assert task["fields"][0]["value"] == "海岬项目"
        calls.append(task)
        return _decision("consistent" if student == 1 else "conflict")

    monkeypatch.setattr(memory_consistency_runner, "_compare", model)
    for student in (1, 2):
        submit_node(f"target-{student}", student, {"本次课题": "海岬项目"}, f"submit-{student}")
        assert _status(student)["status"] == "reviewing"
        job = _claim(student)
        asyncio.run(memory_consistency_runner.run(job, lambda: False))
        with pytest.raises(KeyError):
            get_teacher_submission_detail(f"target-{student}", 1)
        outcome = "step_passed" if student == 1 else "conflict"
        with closing(get_connection()) as db:
            receipt = db.execute("SELECT result_json FROM audit_jobs WHERE id=?", (job.id,)).fetchone()["result_json"]
            assert json.loads(receipt)["consistency"]["outcome"] == outcome
            assert audit_flows.values[student] not in receipt
            assert "typed-memory" not in receipt
            assert "history-1" not in receipt
            assert "memoryRefs" not in receipt
            assert _schema(db) == audit_flows.schema
    assert _status(1)["status"] == "approved"
    assert _status(2)["status"] == "rejected"
    assert "本次课题" in _status(2)["audit"]["reason"]
    submit_node("target-2", 2, {"本次课题": "松林项目"}, "student-corrected")
    assert _status(2)["status"] == "reviewing"
    assert _claim(2).context["attemptNo"] == 2


@pytest.mark.parametrize("change", ["memory", "source"])
def test_invalidated_memory_snapshot_requeues_and_allows_student_retry(audit_flows, monkeypatch, change):
    submit_node("target-1", 1, {"本次课题": "海岬项目"}, "submit")

    async def model(task, config, cancelled):
        if change == "memory":
            set_memory_status(1, "typed-memory", "deleted")
        else:
            with closing(get_connection()) as db, db:
                db.execute("UPDATE node_submissions SET status='rejected' WHERE id='history-1'")
        return _decision("conflict")

    monkeypatch.setattr(memory_consistency_runner, "_compare", model)
    job = _claim(1)
    asyncio.run(memory_consistency_runner.run(job, lambda: False))
    assert _status(1)["status"] == "reviewing"

    async def unexpected_model(*args):
        pytest.fail("No eligible memories should reach the model")

    monkeypatch.setattr(memory_consistency_runner, "_compare", unexpected_model)
    retry = _claim(1)
    assert retry.id == job.id
    assert retry.context["claimAttempt"] == job.context["claimAttempt"] + 1
    asyncio.run(memory_consistency_runner.run(retry, lambda: False))
    runtime = _status(1)
    assert runtime["status"] == "audit_error"
    assert runtime["audit"]["canRetry"]
    assert runtime["audit"]["consistencyOutcome"] == "inconclusive"
    retry_audit_job("target-1", 1)
    assert _status(1)["status"] == "reviewing"


def test_legacy_job_waiting_for_teacher_confirmation_resumes_automatically(audit_flows):
    submit_node("target-1", 1, {"本次课题": "海岬项目"}, "submit")
    job = _claim(1)
    legacy = {"schemaVersion": 1, "mode": "enforce", "modelCardId": "old-teacher-card", "cells": [],
              "variables": [{"ref": "v1", "expression": "项目名", "rule": "核对 {{项目名}}"}]}
    with closing(get_connection()) as db, db:
        db.execute("UPDATE audit_jobs SET status='succeeded', snapshot_json=?, result_json=? WHERE id=?",
                   (json.dumps({"policy": legacy, "hasReview": False, "manualRequired": True}),
                    '{"consistency":{"schemaVersion":1,"outcome":"needs_review"}}', job.id))
    recover_audit_jobs()
    rerun = _claim(1)
    assert rerun.id == job.id
    data = memory_consistency.read_audit_input(rerun.id, rerun.context["claimAttempt"])
    task, _, complete = memory_consistency.project(data)
    assert complete
    assert task["ruleText"] == "核对 {{项目名}}"


def test_approved_node_queues_memory_prefill_for_newly_unlocked_form(audit_flows):
    next_node = {"id": "next", "title": "补充信息", "kind": "form",
                 "infoFields": [{"id": "major", "label": "专业", "type": "text", "required": False}]}
    with closing(get_connection()) as db, db:
        source_config = json.loads(
            db.execute("SELECT config_snapshot FROM flow_versions WHERE id='target'").fetchone()["config_snapshot"]
        )
        config = {"nodes": [*source_config["nodes"], next_node],
                  "edges": [{"source": "target", "target": "next"}]}
        db.execute("UPDATE flow_versions SET config_snapshot=? WHERE id='target'",
                   (json.dumps(config, ensure_ascii=False),))
        db.execute("UPDATE node_instances SET status='approved' WHERE id='target-1'")
        db.execute("""INSERT INTO node_instances
            (id,flow_instance_id,node_key,status,attempt_no)
            VALUES ('next-1','target-instance-1','next','locked',0)""")
        advance_downstream(db, "target-instance-1", "target", config)
        job = db.execute("""SELECT status FROM memory_prefill_jobs
            WHERE node_instance_id='next-1' AND student_account_id=1""").fetchone()
        assert job["status"] == "queued"


def test_facts_link_only_to_authorized_entities_within_the_same_task(audit_flows):
    owner = audit_flows.owner
    prefix = f"subjects/{extension_state.subject_key('student', 1)}/memories/"
    fact = owner.offline()[prefix + "typed-memory"]
    owner.offline({
        prefix + "typed-memory": {**fact, "content": {**fact["content"], "subjectMemoryRef": "project-entity"}},
        prefix + "project-entity": {**fact, "content": {"category": "entity", "entityType": "project",
                                                         "name": "归档课题", "qualifiers": {"role": "实习项目"}}},
        prefix + "fact-linked-to-private": {
            **fact, "content": {**fact["content"], "predicate": "privateEntityRole", "subjectMemoryRef": "private"},
        },
    })
    owner.start()
    submit_node("target-1", 1, {"本次课题": "海岬项目"}, "submit")
    job = _claim(1)
    task, _, complete = memory_consistency.project(memory_consistency.read_audit_input(job.id, job.context["claimAttempt"]))
    assert complete
    items = {item["label"]: item for item in task["memories"]}
    entity = next(item for item in task["memories"] if item.get("entityType") == "project")
    assert items["project"]["subjectRef"] == entity["ref"]
    assert "subjectRef" not in items["privateEntityRole"]
    assert "project-entity" not in json.dumps(task)
    assert "private chat marker" not in json.dumps(task)


def test_private_memory_does_not_reduce_oa_audit_coverage(audit_flows):
    subject = extension_state.subject_key("student", 1)
    audit_flows.owner.offline({
        f"subjects/{subject}/memories/{index:04}": {
            "sourceType": "chat_extraction", "status": "active",
            "content": {"category": "fact", "predicate": "private", "value": index},
        }
        for index in range(260)
    })
    audit_flows.owner.start()
    submit_node("target-1", 1, {"本次课题": "海岬项目"}, "submit")
    job = _claim(1)
    data = memory_consistency.read_audit_input(job.id, job.context["claimAttempt"])
    assert data["memory"]["complete"]
    assert [item["value"] for item in data["memory"]["items"]] == [audit_flows.values[1]]


def test_audit_reads_one_versioned_student_memory_collection(audit_flows):
    submit_node("target-1", 1, {"本次课题": "海岬科技研发项目"}, "submit")
    job = _claim(1)
    data = memory_consistency.read_audit_input(job.id, job.context["claimAttempt"])
    collection = data["memory"]

    assert collection["collectionType"] == "student_global_variables"
    assert collection["schemaVersion"] == 1
    assert collection["purpose"] == "audit"
    assert collection["coverage"] == "complete"
    assert collection["complete"] is True
    assert collection["snapshotFingerprint"] == collection["fingerprint"]
    assert len(collection["snapshotFingerprint"]) == 64

    item = collection["items"][0]
    assert item["ref"] == "m1"
    assert item["memoryRef"] == "typed-memory"
    assert item["revision"] == 1
    assert item["memoryType"] == "fact"
    assert item["memoryKind"] == "fact"
    assert item["valueType"] == "text"
    assert item["sourceRefs"]
    assert item["evidenceRefs"]
    assert item["sourceVersions"]

    task, _, complete = memory_consistency.project(data)
    task_json = json.dumps(task)
    assert complete
    assert "typed-memory" not in task_json
    assert item["sourceRefs"][0] not in task_json
    assert item["evidenceRefs"][0] not in task_json


def test_audit_marks_incomplete_variable_collection_when_candidate_limit_is_exceeded(audit_flows):
    subject = extension_state.subject_key("student", 1)
    prefix = f"subjects/{subject}/memories/"
    record = audit_flows.owner.offline()[prefix + "typed-memory"]
    audit_flows.owner.offline({prefix + f"copy-{index}": record for index in range(MAX_CANDIDATES)})
    audit_flows.owner.start()
    submit_node("target-1", 1, {"本次课题": audit_flows.values[1]}, "submit")
    job = _claim(1)
    data = memory_consistency.read_audit_input(job.id, job.context["claimAttempt"])

    assert len(data["memory"]["items"]) == MAX_CANDIDATES
    assert data["memory"]["coverage"] == "partial"
    assert data["memory"]["complete"] is False
    assert memory_consistency.project(data)[2] is False


def test_ordinary_memory_edits_do_not_reuse_oa_approval(audit_flows):
    edited = update_memory(1, "typed-memory", content={
        "category": "fact", "predicate": "project", "value": "本人新填的独立值",
    })
    assert edited["content"]["value"] == "本人新填的独立值"
    submit_node("target-1", 1, {"本次课题": "海岬项目"}, "submit")
    job = _claim(1)
    data = memory_consistency.read_audit_input(job.id, job.context["claimAttempt"])
    assert data["memory"]["items"] == []


def test_republish_keeps_approved_memory_and_extends_the_same_session(audit_flows):
    with closing(get_connection()) as db, db:
        db.execute("""INSERT INTO flow_versions(id,flow_id,version_no,config_snapshot,config_hash,published_by,published_at)
                      SELECT 'history-v2',flow_id,2,config_snapshot,config_hash,published_by,published_at
                      FROM flow_versions WHERE id='history'""")
        db.execute("UPDATE flow_instances SET flow_version_id='history-v2' WHERE id='history-instance-1'")
        db.execute("UPDATE flow_versions SET status='disabled' WHERE id='history'")
    submit_node("target-1", 1, {"本次课题": "海岬项目"}, "submit")
    job = _claim(1)
    initial = memory_consistency.read_audit_input(job.id, job.context["claimAttempt"])
    assert [item["value"] for item in initial["memory"]["items"]] == [audit_flows.values[1]]
    with closing(get_connection()) as db:
        subject, flow, _ = memory_flow_sessions._session_scope(db, 1, "history-instance-1")
        session, path = memory_flow_sessions._session_path(flow, subject)
        event = memory_flow_sessions._append_flow_event(
            path, memory_flow_sessions._meta(session, subject, flow), flow, event_type="flow.completed",
            key="completion-after-republish", actor="system", occurred_at="2026-02-01T00:00:00Z",
            source={"entityType": "flow_instance"}, payload={"status": "completed"},
        )
    assert event["sessionSeq"] == 2
    assert event["sourceRef"]["flowVersionId"] == "history"
    assert event["sourceRef"]["publishedFlowVersionId"] == "history-v2"
    reread = memory_consistency.read_audit_input(job.id, job.context["claimAttempt"])
    assert initial["memory"] == reread["memory"]


@pytest.mark.parametrize(("mode", "judgment"), [
    ("enforce", "conflict"), ("enforce", "consistent"), ("observe", "conflict"),
])
def test_workbook_consistency_hides_submission_and_runs_only_the_unified_check(audit_flows, monkeypatch, mode, judgment):
    provision_teacher(employee_no="14001", name="测试教师")
    from app.services.user_identity import ensure_account_mapping
    reviewer = ensure_account_mapping("teacher", 1, extension_state.subject_key("teacher", 1))
    with closing(get_connection()) as db, db:
        # These fixtures explicitly belong to this publisher. A numeric owner
        # alone is no longer authorization to inspect private submissions.
        db.execute("UPDATE flows SET publisher_user_id=?,publisher_user_generation=? WHERE id IN ('history','target')",
                   (reviewer["userId"], reviewer["userGeneration"]))
    workbook = Workbook()
    workbook.active["B2"] = "本次填写值"
    stream = BytesIO()
    workbook.save(stream)
    workbook.close()
    data = stream.getvalue()
    mime = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    node = {"id": "target", "kind": "file", "title": "项目表格", "fileExtensions": ".xlsx",
            "fileReviewSteps": ["manual"], "templateAsset": {"assetId": "template", "originalName": "登记.xlsx"},
            "consistencyReview": {**audit_flows.policy, "mode": mode,
                                  "cells": [{"sheet": "Sheet", "cell": "B2", "label": "本次课题"}]}}
    with closing(get_connection()) as db, db:
        db.execute("UPDATE flow_versions SET config_snapshot=? WHERE id='target'",
                   (json.dumps({"nodes": [node], "edges": []}, ensure_ascii=False),))
        db.execute("""INSERT INTO flow_assets(id,asset_kind,flow_id,node_key,storage_key,original_name,
                      content_type,size_bytes,sha256,etag,created_by,created_at)
                      VALUES ('template','template','target','target','test-template','登记.xlsx',?,?,?,?,1,?)""",
                   (mime, len(data), hashlib.sha256(data).hexdigest(), "template-etag", "2026-01-02T00:00:00Z"))
    record_template_download("target-1", "template", 1)

    class LocalStorage:
        def __init__(self):
            self.objects = {}

        def put_object(self, key, file, content_type):
            self.objects[key] = file.read()
            return SimpleNamespace(etag="upload-etag")

        def read_object_bounded(self, key, limit):
            assert limit == len(data)
            return self.objects[key]

    storage = LocalStorage()
    monkeypatch.setattr(student_flows, "get_object_storage", lambda: storage, raising=False)
    monkeypatch.setattr(object_storage, "get_object_storage", lambda: storage)
    upload = student_flows.upload_node_file("target-1", UploadFile(BytesIO(data), filename="登记-学生.xlsx"), {"id": 1})
    submit_node("target-1", 1, {"file": {"fileId": upload["fileId"]}}, "xlsx-submission")
    assert _status(1)["status"] == "reviewing"
    assert get_manual_review("target-1", 1) is not None
    with closing(get_connection()) as db:
        assert db.execute("SELECT COUNT(*) FROM audit_runs").fetchone()[0] == 0

    async def model(task, config, cancelled):
        assert task["fields"] == [{"ref": "f1", "label": "本次课题", "value": "本次填写值"}]
        assert [item["value"] for item in task["memories"]] == [audit_flows.values[1]]
        return _decision(judgment)

    monkeypatch.setattr(memory_consistency_runner, "_compare", model)
    job = _claim(1)
    asyncio.run(memory_consistency_runner.run(job, lambda: False))
    with pytest.raises(KeyError):
        get_teacher_submission_detail("target-1", 1)
    assert _status(1)["status"] == ("rejected" if judgment == "conflict" else "approved")
