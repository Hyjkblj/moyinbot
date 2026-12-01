import json
import os
import hashlib
from contextlib import closing
from io import BytesIO

import pytest
from openpyxl import Workbook
from test_memory_agent_integration import IsolatedOwner

from app.core import extension_state
from app.domain.memory_consistency import compile_consistency
from app.repositories.memory_consistency import evaluate
from app.core.config import settings
from app.core.database import SCHEMA, get_connection
from app.repositories.audit_jobs import claim_next_audit_job, fail_audit_job
from app.repositories import memory_consistency, memory_flow_sessions
from app.repositories.flow_instances import submit_node


def test_generic_rule_compiles_each_occurrence():
    policy = compile_consistency({"kind": "form", "consistencyReview": {
        "mode": "enforce", "ruleText": "核对 {{本学期课号}} 和 {{实习日期}}", "modelCardId": "card",
    }})
    assert [item["expression"] for item in policy["variables"]] == ["本学期课号", "实习日期"]


@pytest.mark.parametrize("rule", ["核对 {{ }}", "核对 {{日期", "核对 {{math()}}"])
def test_invalid_placeholders_are_rejected(rule):
    with pytest.raises(ValueError):
        compile_consistency({"kind": "form", "consistencyReview": {
            "mode": "observe", "ruleText": rule, "modelCardId": "card",
        }})


def test_historical_disagreement_is_not_a_return():
    task = {"variables": [{"ref": "v1", "expression": "公司"}]}
    fields = {"f1": {"label": "实习单位", "value": "甲", "node": "target"}}
    sources = {"h1": {"value": "甲"}, "h2": {"value": "乙"}}
    mappings = [{"variableRef": "v1", "fieldRef": "f1", "candidateRefs": ["h1", "h2"], "coverage": "complete"}]
    assert evaluate(task, fields, sources, mappings, complete=True)["outcome"] == "needs_review"
    assert evaluate(task, fields, sources, mappings, complete=True)["items"][0]["status"] == "conflicted"


def test_exact_comparison_requires_all_independently_matching_history():
    task = {"variables": [{"ref": "v1", "expression": "课号"}]}
    fields = {"f1": {"label": "课号", "value": "001", "node": "target"}}
    sources = {"h1": {"label": "课号", "value": "001"}, "h2": {"label": "课号", "value": "002"}}
    mapping = {"variableRef": "v1", "fieldRef": "f1", "candidateRefs": ["h1"], "coverage": "complete"}
    assert evaluate(task, fields, sources, [mapping], complete=True)["outcome"] == "needs_review"
    del sources["h2"]
    assert evaluate(task, fields, sources, [mapping], complete=True)["outcome"] == "step_passed"
    fields["f1"]["value"] = "1"
    assert evaluate(task, fields, sources, [mapping], complete=True)["outcome"] == "conflict"


def test_evidenced_memory_semantics_join_different_field_labels():
    task = {"variables": [{"ref": "v1", "expression": "公司名"}]}
    fields = {"f1": {"label": "实习单位", "value": "海岬科技"}}
    sources = {"h1": {"label": "接收单位", "value": "海岬科技",
                      "semantics": ["公司名", "实习单位"],
                      "memoryRefs": [{"ref": "record", "revision": 2}]}}
    mapping = {"variableRef": "v1", "fieldRef": "f1", "candidateRefs": ["h1"], "coverage": "complete"}
    assert evaluate(task, fields, sources, [mapping], complete=True)["outcome"] == "step_passed"
    fields["f1"]["value"] = "松林数据"
    assert evaluate(task, fields, sources, [mapping], complete=True)["outcome"] == "conflict"
    sources["h1"]["memoryRefs"] = []
    result = evaluate(task, fields, sources, [mapping], complete=True)
    assert result["outcome"] == "needs_review"
    assert result["items"][0]["suggestedComparison"] == "conflict"


def test_registered_workbook_cell_preserves_display_identifier_and_rejects_formula(monkeypatch):
    from app.services import object_storage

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


def test_runtime_uses_existing_queue_and_checks_student_and_source_versions(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "database_path", str(tmp_path / "audit.db"))
    monkeypatch.setenv("DATABASE_PATH", settings.database_path)
    date = "2026-01-02T00:00:00Z"
    target = {"id": "target", "title": "当前登记", "kind": "form", "infoFields": ["课号"],
              "consistencyReview": {"mode": "enforce", "ruleText": "核对 {{课号}}", "modelCardId": "card"}}
    config = json.dumps({"nodes": [target, {"id": "history", "title": "历史登记", "kind": "form",
                                            "infoFields": ["课号"]}], "edges": []})
    with closing(get_connection()) as db, db:
        db.executescript(SCHEMA)
        db.execute("ALTER TABLE audit_model_cards ADD COLUMN owner_teacher_id INTEGER")
        tables = db.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name").fetchall()
        db.execute("INSERT INTO flows(id,name,status,owner_id,created_at,updated_at) VALUES ('f','Flow','published','1',?,?)",
                   (date, date))
        db.execute("""INSERT INTO flow_versions(id,flow_id,version_no,config_snapshot,config_hash,published_by,published_at)
                      VALUES ('v','f',1,?,'hash','1',?)""", (config, date))
        for student, historical in ((1, "001"), (2, "777")):
            db.execute("""INSERT INTO student_accounts(id,student_no,name,password_hash,created_at,updated_at)
                          VALUES (?,?,?,'-',?,?)""", (student, str(student), str(student), date, date))
            db.execute("""INSERT INTO flow_roster_entries(flow_id,student_no,name,created_at,updated_at,updated_by)
                          VALUES ('f',?,?,?,?,'1')""", (str(student), str(student), date, date))
            db.execute("""INSERT INTO flow_instances(id,flow_version_id,student_account_id,started_at,last_active_at)
                          VALUES (?,'v',?,?,?)""", (f"i{student}", student, date, date))
            for key, status in (("history", "approved"), ("target", "available")):
                ident = f"{key}{student}"
                db.execute("""INSERT INTO node_instances(id,flow_instance_id,node_key,status,attempt_no)
                              VALUES (?,?,?,?,?)""", (ident, f"i{student}", key, status, int(key == "history")))
                if key == "target":
                    continue
                db.execute("""INSERT INTO node_submissions(id,node_instance_id,attempt_no,idempotency_key,
                              payload_snapshot,status,submitted_at) VALUES (?,?,1,?,?,?,?)""",
                           (ident, ident, ident, json.dumps({"课号": historical}), status, date))
        subject, flow, identity = memory_flow_sessions._session_scope(db, 1, "i1")
        session, path = memory_flow_sessions._session_path(flow, subject)
        event = memory_flow_sessions._append_flow_event(
            path, memory_flow_sessions._meta(session, subject, flow), flow,
            event_type="flow.node_submitted", key="history1", actor="student", occurred_at=date,
            source={"entityType": "node_submission", "nodeKey": "history", "nodeInstanceId": "history1",
                    "submissionId": "history1", "attemptNo": 1},
            payload={"payloadSnapshot": {"课号": "001"}},
        )

    from app.repositories.memory_agent_queries import digest
    owner = IsolatedOwner(extension_state.state_root(), os.environ.copy())
    owner.offline({f"subjects/{identity}/memories/typed-memory": {
        "sourceType": "business_event", "status": "proposed", "version": 1,
        "content": {"category": "fact", "predicate": "课程编码", "value": "001"},
        "sourceSessionRefs": [session], "sourceWatermarks": {session: 1},
        "evidenceRefs": [event["eventId"]], "evidenceDigests": {event["eventId"]: digest(event)},
    }})
    owner.start()
    try:
        runtime = submit_node("target1", 1, {"课号": "001"}, "target-submission")
        assert next(node for node in runtime["nodeInstances"] if node["id"] == "target1")["status"] == "reviewing"
        job = claim_next_audit_job()
        assert job.context["claimAttempt"] == 1
        with closing(get_connection()) as db, db:
            before = memory_consistency.snapshot(db, job.id)
            task, fields, sources, complete = memory_consistency.project(before)
            assert list(sources) == ["h1"]
            assert sources["h1"]["submissionId"] == "history1"
            assert sources["h1"]["memoryRefs"] == [{"ref": "typed-memory", "revision": 1}]
            assert "课程编码" in task["candidates"][0]["attributes"]
            assert "001" not in json.dumps(task, ensure_ascii=False)
            result = evaluate(task, fields, sources, [
                {"variableRef": "v1", "fieldRef": "f1", "candidateRefs": ["h1"], "coverage": "complete"},
            ], complete=complete)
            assert result["outcome"] == "step_passed"
            db.execute("UPDATE node_submissions SET status='rejected' WHERE id='history1'")
            assert memory_consistency.complete(db, job.id, 1, before["fingerprint"], result) is None
            assert db.execute("SELECT status FROM audit_jobs WHERE id=?", (job.id,)).fetchone()["status"] == "pending"
            assert db.execute("SELECT status FROM node_instances WHERE id='target1'").fetchone()["status"] == "reviewing"
            assert db.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name").fetchall() == tables

        job = claim_next_audit_job()
        assert job.context["claimAttempt"] == 2
        with closing(get_connection()) as db, db:
            current = memory_consistency.snapshot(db, job.id)
            assert current["history"] == []
            target_id = current["row"]["submission_id"]
            memory_consistency.complete(db, job.id, 2, current["fingerprint"], evaluate(task, fields, {}, [], complete=True))
            with pytest.raises(KeyError):
                memory_consistency.review(db, "target1", target_id, 2, current["fingerprint"], action="confirm", reason="复核")
            db.execute("UPDATE node_submissions SET status='approved' WHERE id='history1'")
            with pytest.raises(ValueError):
                memory_consistency.review(db, "target1", target_id, 1, current["fingerprint"], action="confirm", reason="复核")
            memory_consistency.review(db, "target1", target_id, 1, current["fingerprint"])

        job = claim_next_audit_job()
        with closing(get_connection()) as db, db:
            current = memory_consistency.snapshot(db, job.id)
            memory_consistency.complete(db, job.id, 3, current["fingerprint"], evaluate(task, fields, {}, [], complete=True))
            memory_consistency.review(db, "target1", target_id, 1, current["fingerprint"], action="confirm", reason="已核对原件")
            assert db.execute("SELECT status FROM node_instances WHERE id='target1'").fetchone()["status"] == "approved"
            db.execute("UPDATE node_submissions SET status='rejected' WHERE id='history1'")
            assert not memory_consistency.allow_finalization(db, target_id, amending=True)

        job = claim_next_audit_job()
        assert job.context["claimAttempt"] == 4
        fail_audit_job(job.id, "模拟服务失败", retry=False)
        with closing(get_connection()) as db, db:
            assert db.execute("SELECT status FROM audit_jobs WHERE id=?", (job.id,)).fetchone()["status"] == "failed"
            assert db.execute("SELECT status FROM node_instances WHERE id='target1'").fetchone()["status"] == "approved"
            assert not memory_consistency.allow_finalization(db, target_id, amending=True)
        assert claim_next_audit_job().id == job.id
        with closing(get_connection()) as db, db:
            db.execute("UPDATE node_instances SET status='approved' WHERE id='history1'")
            db.execute("UPDATE flow_instances SET status='completed' WHERE id='i1'")
        runtime = submit_node("target1", 1, {"课号": "002"}, "replacement-submission")
        assert runtime["status"] == "in_progress"
        assert next(node for node in runtime["nodeInstances"] if node["id"] == "target1")["status"] == "reviewing"
    finally:
        owner.stop()
