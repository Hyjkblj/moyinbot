"""Focused acceptance checks for the authoring-to-runtime boundary."""

from copy import deepcopy
import json
from pathlib import Path
import sqlite3

import pytest
from fastapi.testclient import TestClient

from app.core.config import SuperAdminConfig, settings
from app.core.database import (
    _apply_answer_sheet_context_migration,
    get_connection,
    initialize_database,
)
from app.domain.answer_sheet import AnswerSheetSubmissionError, normalize_answer_sheet_submission
from app.domain.node_configuration import public_config
from app.main import app
from app.repositories.answer_sheet_migrations import convert
from app.repositories.flow_instances import get_instance
from app.repositories.teacher_node_exports import get_node_submission_export
from app.services.answer_sheet_authoring import compile_manuscript, export_text, simulate
from tests.teacher_auth_helpers import login_teacher, provision_teacher

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = (ROOT / "docs/examples/answer-sheet-v1.txt").read_text(encoding="utf-8")
FORMS = json.loads(
    (Path(__file__).parent / "fixtures/answer_sheet_rules_v1.json").read_text(encoding="utf-8")
)["forms"]


def working_config():
    return {
        "nodes": [
            {**deepcopy(FORMS[0]), "autoApprove": True, "requirement": "填写"},
            {
                "id": "quiz",
                "kind": "answer_sheet",
                "title": "测验",
                "requirement": "作答",
                "answerSheet": {
                    "gradingPolicy": {"maxAttempts": None, "feedback": "question_result"}
                },
            },
        ],
        "edges": [{"id": "e1", "source": "enrol", "target": "quiz"}],
    }


def compiled_flow():
    flow = working_config()
    result = compile_manuscript(flow, "quiz", SCRIPT)
    flow["nodes"][1].update(answerSheet=result["config"], answerSheetAuthoring=result["authoring"])
    return flow, result


def test_compile_export_preserves_stable_ids_private_key_and_rules():
    flow, result = compiled_flow()
    text = export_text(flow, "quiz", result["gradingKey"])["manuscript"]
    again = compile_manuscript(flow, "quiz", text)
    assert again["config"] == result["config"]
    assert again["gradingKey"] == result["gradingKey"]
    assert "answerSheetAuthoring" not in public_config(flow)["nodes"][1]
    # Existing UUID-style IDs and quoted option IDs survive export/recompile.
    flow["nodes"][1]["answerSheet"]["questions"][0]["options"][0]["id"] = "option-stable-42"
    result["gradingKey"]["answers"]["q1"]["correctOptionId"] = "option-stable-42"
    flow["nodes"][1]["answerSheet"]["displayRules"]["visibleWhen"]["q2"]["value"] = (
        "option-stable-42"
    )
    again = compile_manuscript(
        flow, "quiz", export_text(flow, "quiz", result["gradingKey"])["manuscript"]
    )
    assert again["config"] == flow["nodes"][1]["answerSheet"]


def test_simulation_uses_only_samples_and_prunes_hidden_answers():
    flow, _ = compiled_flow()
    answers = {
        "q1": {"selectedOptionId": "B"},
        "q2": {"selectedOptionIds": ["A", "B"]},
        "q3": {"answerMarkdown": "2"},
    }
    result = simulate(flow, "quiz", answers, {})
    assert result["answers"] == {"q1": answers["q1"]}
    assert result["states"]["q3"] == "unknown"
    assert "gradingKey" not in result
    with pytest.raises(AnswerSheetSubmissionError):
        normalize_answer_sheet_submission(
            flow["nodes"][1], {"answers": {"unknown": {}}}, strict=False
        )


def test_schema_upgrade_is_repeatable_and_rolls_back_on_failure():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE node_drafts (id TEXT)")
    with pytest.raises(sqlite3.OperationalError):
        _apply_answer_sheet_context_migration(conn)
    assert [r["name"] for r in conn.execute("PRAGMA table_info(node_drafts)")] == ["id"]
    conn.execute("CREATE TABLE node_submissions (id TEXT)")
    _apply_answer_sheet_context_migration(conn)
    _apply_answer_sheet_context_migration(conn)
    conn.execute("INSERT INTO node_submissions(id) VALUES ('legacy')")
    assert (
        conn.execute("SELECT answer_sheet_context_json FROM node_submissions").fetchone()[0] == "{}"
    )
    conn.close()


@pytest.mark.parametrize("operator", ["not_equals", "not_contains"])
def test_migration_blocks_ambiguous_negative_rules(operator):
    flow, _ = compiled_flow()
    sheet = flow["nodes"][1]["answerSheet"]
    sheet.pop("displayRules")
    sheet.pop("displaySources")
    sheet["questions"][1]["condition"] = {
        "source": "question",
        "questionId": "q1",
        "operator": operator,
        "value": "A",
    }
    _, blockers = convert(flow, "quiz")
    assert blockers and "空值" in blockers[0]


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    root = tmp_path_factory.mktemp("answer-sheet-integration")
    prior = settings.database_path, settings.storage_root, settings.super_admins
    settings.database_path, settings.storage_root, settings.super_admins = (
        str(root / "app.db"),
        str(root / "storage"),
        [SuperAdminConfig(name="隔离管理员", account="88770", password="FixturePass42")],
    )
    initialize_database()
    provision_teacher(employee_no="88771", name="规则教师")
    from app.services import memory_consistency_runner

    patch = pytest.MonkeyPatch()

    async def sample_prefill(instance_id, student_id, instance):
        return instance

    patch.setattr(memory_consistency_runner, "prefill_available_forms", sample_prefill)
    patch.setattr(
        memory_consistency_runner,
        "model_config",
        lambda: {"baseUrl": "https://example.invalid", "apiKey": "fixture", "model": "fixture"},
    )
    test_client = TestClient(app)  # No background workers or real model requests.
    login_teacher(test_client, employee_no="88771", name="规则教师")
    try:
        yield test_client
    finally:
        test_client.close()
        patch.undo()
        from app.core.extension_state import shutdown_existing

        shutdown_existing()
        settings.database_path, settings.storage_root, settings.super_admins = prior


def new_flow(client, name, config, key):
    created = client.post("/api/workflows", json={"name": name})
    assert created.status_code == 201, created.text
    flow_id = created.json()["id"]
    saved = client.put(
        f"/api/workflows/{flow_id}/draft", json={"config": config, "answerSheetKeys": {"quiz": key}}
    )
    assert saved.status_code == 200, saved.text
    return flow_id, saved.json()


def teacher_id():
    with get_connection() as conn:
        return int(
            conn.execute("SELECT id FROM teacher_accounts WHERE employee_no='88771'").fetchone()[0]
        )


def test_teacher_routes_diagnostics_owner_and_model_failures(client, monkeypatch):
    flow, result = compiled_flow()
    flow_id, saved = new_flow(client, "编写接口验收", flow, result["gradingKey"])
    endpoint = f"/api/workflows/{flow_id}/nodes/quiz/answer-sheet/authoring"
    base = {"config": flow, "operation": "compile", "manuscript": SCRIPT}
    response = client.post(endpoint, json=base)
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    assert saved["answerSheetManuscripts"]["quiz"]["manuscript"] == SCRIPT
    assert "answerSheetAuthoring" not in saved["draftConfig"]["nodes"][1]
    assert client.post(endpoint, json={**base, "manuscript": "wrong"}).json()["detail"]["line"] == 1
    assert client.post(endpoint, json={**base, "visibleIds": ["q1"]}).status_code == 422
    simulate_result = client.post(
        endpoint, json={"config": flow, "operation": "preview", "answers": {}, "forms": {}}
    )
    assert simulate_result.status_code == 200
    assert "gradingKey" not in simulate_result.json()
    from app.services import answer_sheet_authoring as service

    monkeypatch.setattr(
        service,
        "owned_model_config",
        lambda card, owner: {
            "baseUrl": "https://example.invalid",
            "apiKey": "fixture",
            "model": "fixture",
        },
    )
    sent = []

    def model_json(self, **kwargs):
        sent.append(kwargs)
        return {"manuscript": SCRIPT}

    monkeypatch.setattr(service.AuditLLMClient, "request_json", model_json)
    generate = {
        "config": flow,
        "operation": "generate",
        "description": "三道数据结构题",
        "modelCardId": "sample",
    }
    response = client.post(endpoint, json=generate)
    assert response.status_code == 200, response.text
    assert set(response.json()) == {"manuscript", "impact"}
    assert "apiKey" not in json.dumps(sent)
    monkeypatch.setattr(
        service.AuditLLMClient,
        "request_json",
        lambda self, **kw: {"manuscript": SCRIPT, "publish": True},
    )
    assert client.post(endpoint, json=generate).status_code == 422
    monkeypatch.setattr(
        service.AuditLLMClient,
        "request_json",
        lambda self, **kw: {"manuscript": SCRIPT + "\nshow q3 when missing == A"},
    )
    assert client.post(endpoint, json=generate).status_code == 422
    from app.services.audit_llm_client import AuditLLMError

    def timed_out(self, **kwargs):
        raise AuditLLMError("timeout")

    monkeypatch.setattr(service.AuditLLMClient, "request_json", timed_out)
    assert client.post(endpoint, json=generate).status_code == 422
    # Another teacher's identity cannot read or compile the flow.
    other = TestClient(app)
    provision_teacher(employee_no="88772", name="另一教师")
    login_teacher(other, employee_no="88772", name="另一教师")
    assert other.post(endpoint, json=base).status_code == 404
    other.close()


def test_submit_freezes_visibility_denominator_and_export(client):
    flow, result = compiled_flow()
    flow_id, _ = new_flow(client, "提交快照验收", flow, result["gradingKey"])
    roster = client.post(
        f"/api/workflows/{flow_id}/roster/import",
        json={
            "entries": [{"studentNo": "88771001", "name": "验收学生"}],
            "sourceFileName": "验收.xlsx",
        },
    )
    assert roster.status_code == 200, roster.text
    published = client.post(f"/api/workflows/{flow_id}/publish")
    assert published.status_code == 201, published.text
    student = TestClient(app)
    with get_connection() as conn:
        conn.execute(
            "INSERT INTO registration_allowlist(student_no,name,created_at) VALUES(?,?,?)",
            ("88771001", "验收学生", "2026-12-15T00:00:00+00:00"),
        )
    registered = student.post(
        "/api/auth/register",
        json={"studentNo": "88771001", "name": "验收学生", "password": "Pass1234"},
    )
    assert registered.status_code == 201, registered.text
    with get_connection() as conn:
        conn.execute(
            "UPDATE student_accounts SET phone=? WHERE id=?",
            ("13800000042", registered.json()["id"]),
        )
    entered = student.post(f"/api/student/flows/{flow_id}/enter")
    assert entered.status_code == 200, entered.text
    instance = entered.json()
    assert "answerSheetAuthoring" not in json.dumps(instance)
    nodes = {n["nodeKey"]: n for n in instance["nodeInstances"]}
    form_payload = {
        "major": "软件工程",
        "intro": "模拟",
        "track": {"selectedOptionId": "app"},
        "tools": {"selectedOptionIds": ["py"]},
    }
    response = student.post(
        f"/api/student/node-instances/{nodes['enrol']['id']}/submit",
        json={"payload": form_payload, "idempotencyKey": "form"},
    )
    assert response.status_code == 200, response.text
    # Supply the existing memory-review approval boundary without calling MemoryAgent.
    with get_connection() as conn:
        conn.execute(
            "UPDATE node_instances SET status='approved',approved_at=? WHERE id=?",
            ("2026-12-15T00:00:00+00:00", nodes["enrol"]["id"]),
        )
        conn.execute(
            "UPDATE node_submissions SET status='approved' WHERE node_instance_id=?",
            (nodes["enrol"]["id"],),
        )
    refreshed = student.get(f"/api/student/flow-instances/{instance['id']}")
    assert refreshed.status_code == 200, refreshed.text
    nodes = {n["nodeKey"]: n for n in refreshed.json()["nodeInstances"]}
    assert nodes["quiz"]["status"] == "available", nodes
    quiz_id = nodes["quiz"]["id"]
    all_answers = {
        "q1": {"selectedOptionId": "A"},
        "q2": {"selectedOptionIds": ["A", "B"]},
        "q3": {"answerMarkdown": "2"},
    }
    draft = student.put(
        f"/api/student/node-instances/{quiz_id}/draft", json={"payload": {"answers": all_answers}}
    )
    assert draft.status_code == 200, draft.text
    hidden = deepcopy(all_answers)
    hidden["q1"] = {"selectedOptionId": "B"}
    draft = student.put(
        f"/api/student/node-instances/{quiz_id}/draft", json={"payload": {"answers": hidden}}
    )
    assert draft.status_code == 200, draft.text
    assert next(n for n in draft.json()["nodeInstances"] if n["id"] == quiz_id)["draft"][
        "answers"
    ] == {"q1": hidden["q1"]}
    submit = student.post(
        f"/api/student/node-instances/{quiz_id}/submit",
        json={"payload": {"answers": all_answers}, "idempotencyKey": "quiz"},
    )
    assert submit.status_code == 200, submit.text
    instance_id = submit.json()["id"]
    runtime = next(n for n in submit.json()["nodeInstances"] if n["id"] == quiz_id)
    assert runtime["grade"]["score"] == 100 and runtime["answerSheetVisibleIds"] == [
        "q1",
        "q2",
        "q3",
    ]
    duplicate = student.post(
        f"/api/student/node-instances/{quiz_id}/submit",
        json={"payload": {"answers": hidden}, "idempotencyKey": "quiz"},
    )
    assert duplicate.status_code == 200, duplicate.text
    with get_connection() as conn:
        row = conn.execute(
            "SELECT * FROM node_submissions WHERE node_instance_id=?", (quiz_id,)
        ).fetchall()
        assert len(row) == 1
        receipt = json.loads(row[0]["answer_sheet_context_json"])
        assert receipt["visibleIds"] == ["q1", "q2", "q3"] and receipt["sourceHashes"]
        assert "软件工程" not in row[0]["answer_sheet_context_json"]
        # Simulate a subsequent approved form revision, without changing the frozen quiz receipt.
        conn.execute(
            "UPDATE node_submissions SET payload_snapshot=? WHERE node_instance_id=?",
            (json.dumps({**form_payload, "major": "其他专业"}), nodes["enrol"]["id"]),
        )
        student_id = conn.execute(
            "SELECT student_account_id FROM flow_instances WHERE id=?", (instance_id,)
        ).fetchone()[0]
    reread = get_instance(instance_id, int(student_id))
    runtime = next(n for n in reread["nodeInstances"] if n["id"] == quiz_id)
    assert runtime["grade"]["score"] == 100 and len(runtime["grade"]["questionResults"]) == 3
    exported = get_node_submission_export(
        published.json()["flowVersionId"], "quiz", teacher_id(), grade_only=True
    )
    assert exported.students[0].grade["score"] == 100
    assert len(exported.students[0].grade["questionResults"]) == 3
    assert exported.students[0].payload == {} and exported.students[0].audit_result == {}
    assert exported.answer_key is None
    with pytest.raises(KeyError):
        get_node_submission_export(published.json()["flowVersionId"], "quiz", teacher_id())
    grade_endpoint = f"/api/workflows/{flow_id}/nodes/quiz/answer-sheet/grades"
    grades = client.get(grade_endpoint)
    assert grades.status_code == 200 and grades.json()["rows"][0]["score"] == 100
    csv = client.get(grade_endpoint + "?format=csv")
    assert csv.status_code == 200 and csv.headers["content-type"].startswith("text/csv")
    assert "软件工程" not in csv.text and "answerMarkdown" not in grades.text
    with get_connection() as conn:
        conn.execute(
            "UPDATE node_submissions SET answer_sheet_context_json='{}' WHERE node_instance_id=?",
            (quiz_id,),
        )
    runtime = next(
        n for n in get_instance(instance_id, int(student_id))["nodeInstances"] if n["id"] == quiz_id
    )
    assert runtime["grade"] is None and "重新提交" in runtime["gradeUnavailableReason"]
    assert (
        student.post(
            f"/api/workflows/{flow_id}/nodes/quiz/answer-sheet/authoring",
            json={"config": flow, "operation": "compile", "manuscript": SCRIPT},
        ).status_code
        == 404
    )
    student.close()


@pytest.mark.parametrize("published", [False, True])
def test_migration_confirmation_conflict_idempotency_and_old_version(client, published):
    flow, result = compiled_flow()
    sheet = flow["nodes"][1]["answerSheet"]
    sheet.pop("displayRules")
    sheet.pop("displaySources")
    flow["nodes"][1].pop("answerSheetAuthoring")
    sheet["questions"][1]["condition"] = {
        "source": "question",
        "questionId": "q1",
        "operator": "equals",
        "value": "A",
    }
    flow_id, _ = new_flow(client, "迁移验收" + str(published), flow, result["gradingKey"])
    version_id = None
    if published:
        roster = client.post(
            f"/api/workflows/{flow_id}/roster/import",
            json={
                "entries": [{"studentNo": "88771001", "name": "验收学生"}],
                "sourceFileName": "迁移.xlsx",
            },
        )
        assert roster.status_code == 200, roster.text
        response = client.post(f"/api/workflows/{flow_id}/publish")
        assert response.status_code == 201, response.text
        version_id = response.json()["flowVersionId"]
    endpoint = f"/api/workflows/{flow_id}/nodes/quiz/answer-sheet/migration"
    report = client.get(endpoint).json()
    assert report["canApply"] and report["strategy"] == ("copy" if published else "draft")
    if published:
        assert report["publishedScan"]["conditionalIds"] == ["q2"]
        assert not report["publishedScan"]["blockers"]
    assert client.post(endpoint, json={"fingerprint": "0" * 64}).status_code == 409
    request = {"fingerprint": report["fingerprint"], "name": "已确认迁移" + str(published)}
    migrated = client.post(endpoint, json=request)
    assert migrated.status_code == 200, migrated.text
    target = migrated.json()
    assert (target["id"] != flow_id) == published
    assert (
        target["draftConfig"]["nodes"][1]["answerSheet"]["displayRules"]["visibleWhen"]["q2"][
            "value"
        ]
        == "A"
    )
    assert target["answerSheetMigrations"]["quiz"]["confirmedBy"] == teacher_id()
    repeat = client.post(endpoint, json=request)
    assert repeat.status_code == 200 and repeat.json()["id"] == target["id"]
    # An editor opened before migration cannot erase the server-owned migration.
    stale = client.put(
        f"/api/workflows/{target['id']}/draft",
        json={"config": flow, "answerSheetKeys": {"quiz": result["gradingKey"]}},
    )
    assert stale.status_code == 422 and "刷新" in stale.text
    target_endpoint = f"/api/workflows/{target['id']}/nodes/quiz/answer-sheet/migration"
    rollback_report = client.get(target_endpoint).json()
    assert rollback_report["canRollback"]
    assert (
        client.post(target_endpoint + "/rollback", json={"fingerprint": "0" * 64}).status_code
        == 409
    )
    restored = client.post(
        target_endpoint + "/rollback", json={"fingerprint": rollback_report["fingerprint"]}
    )
    assert restored.status_code == 200, restored.text
    assert "displayRules" not in restored.json()["draftConfig"]["nodes"][1]["answerSheet"]
    assert restored.json()["answerSheetMigrations"]["quiz"]["rolledBackAt"]
    repeated_rollback = client.post(
        target_endpoint + "/rollback", json={"fingerprint": rollback_report["fingerprint"]}
    )
    assert repeated_rollback.status_code == 200
    if version_id:
        with get_connection() as conn:
            old = conn.execute(
                "SELECT status,config_snapshot FROM flow_versions WHERE id=?", (version_id,)
            ).fetchone()
        assert old["status"] == "published"
        assert "displayRules" not in json.loads(old["config_snapshot"])["nodes"][1]["answerSheet"]


def test_legacy_multiblank_presence_uses_complete_answer():
    from app.domain.answer_sheet_rules import SourceCatalog, preview_rules

    questions = [
        {"id": "q1", "type": "fill_blank", "blanks": [{"id": "a"}, {"id": "b"}]},
        {"id": "q2", "type": "fill_blank"},
    ]
    rules = {
        "conditionVersion": 1,
        "visibleWhen": {
            "q2": {"source": {"kind": "question", "questionId": "q1"}, "operator": "is_answered"},
        },
    }
    catalog = SourceCatalog(questions, [])
    assert preview_rules(rules, catalog, {"q1": {"blankValues": {"a": "1"}}}, {})["visibleIds"] == [
        "q1"
    ]
    assert preview_rules(rules, catalog, {"q1": {"blankValues": {"a": "1", "b": "2"}}}, {})[
        "visibleIds"
    ] == ["q1", "q2"]


def test_server_submission_projection_and_frozen_points():
    from app.domain.answer_sheet import grade_answer_sheet
    from app.domain.answer_sheet_context import capture_context

    flow, result = compiled_flow()
    node = flow["nodes"][1]
    node["answerSheet"]["gradingPolicy"].pop("scoringMode")
    node["answerSheet"]["questions"][0]["points"] = 3
    answers = {
        "q1": {"selectedOptionId": "B"},
        "q2": {"selectedOptionIds": ["A", "B"]},
        "q3": {"answerMarkdown": "2"},
    }
    normalized = normalize_answer_sheet_submission(node, {"answers": answers}, strict=True)
    assert normalized == {"answers": {"q1": answers["q1"]}}
    receipt = capture_context(node, normalized["answers"], {})
    grade = grade_answer_sheet(node, result["gradingKey"], normalized, context=receipt)
    assert grade["maxScore"] == 3 and len(grade["questionResults"]) == 1


def test_positive_migration_preserves_visibility_and_answer_projection():
    from app.domain.answer_sheet import visible_answer_sheet_questions

    flow, _ = compiled_flow()
    sheet = flow["nodes"][1]["answerSheet"]
    sheet.pop("displayRules")
    sheet.pop("displaySources")
    sheet["questions"][1]["condition"] = {
        "source": "question",
        "questionId": "q1",
        "operator": "equals",
        "value": "A",
    }
    sheet["questions"][2]["condition"] = {
        "source": "question",
        "questionId": "q2",
        "operator": "contains",
        "value": "B",
    }
    converted, blockers = convert(flow, "quiz")
    assert not blockers
    old, new = flow["nodes"][1], converted["nodes"][1]
    for choice in (None, "A", "B"):
        for selections in ([], ["A"], ["B"], ["A", "B"]):
            answers = {"q2": {"selectedOptionIds": selections}, "q3": {"answerMarkdown": "2"}}
            if choice is not None:
                answers["q1"] = {"selectedOptionId": choice}
            old_ids = [q["id"] for q in visible_answer_sheet_questions(old, answers, {})]
            new_ids = [q["id"] for q in visible_answer_sheet_questions(new, answers, {})]
            assert old_ids == new_ids
            payload = {"answers": answers}
            assert normalize_answer_sheet_submission(old, payload, strict=False) == (
                normalize_answer_sheet_submission(new, payload, strict=False)
            )
