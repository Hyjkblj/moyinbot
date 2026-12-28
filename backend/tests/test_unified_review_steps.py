"""Unified file and confirmation review steps, resubmission and completion events."""

import base64
import json
import logging
import sqlite3
import uuid
from collections.abc import Iterator
from io import BytesIO
from pathlib import Path

import pymupdf as fitz
import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook, load_workbook

from app.api.routes import manual_reviews, student_flows, workflows
from app.core.config import settings
from app.core.database import get_connection
from app.core.extension_state import shutdown_existing
from app.main import app
from app.services.security import create_student_session, utc_now_iso
from tests.teacher_auth_helpers import login_teacher, provision_teacher

ONE_PIXEL_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


class FakeObjectStorage:
    def __init__(self):
        self.objects: dict[str, bytes] = {}

    def put_object(self, key, fileobj, content_type):
        self.objects[key] = fileobj.read()
        return type("Upload", (), {"etag": "fake-etag"})()

    def delete_object(self, key):
        self.objects.pop(key, None)

    def read_object_bounded(self, key, size):
        data = self.objects[key]
        if len(data) > size:
            raise ValueError("object exceeds expected size")
        return data

    def download_to_file(self, key, path):
        path.write_bytes(self.objects[key])

    def signed_inline_url(self, key):
        return f"https://inline.invalid/{key}"

    def signed_download_url(self, key, filename):
        return f"https://download.invalid/{key}?name={filename}"


@pytest.fixture
def env(tmp_path: Path, monkeypatch) -> Iterator[tuple[TestClient, TestClient, FakeObjectStorage]]:
    settings.database_path = str(tmp_path / "test.db")
    monkeypatch.setattr(settings, "unified_identity_read", True)
    monkeypatch.setattr(settings, "unified_identity_write", True)
    monkeypatch.setattr(settings, "unified_task_private", True)
    monkeypatch.setattr(settings, "unified_task_visibility", True)
    storage = FakeObjectStorage()
    monkeypatch.setattr(student_flows, "get_object_storage", lambda: storage, raising=False)
    monkeypatch.setattr(workflows, "get_object_storage", lambda: storage, raising=False)
    monkeypatch.setattr(manual_reviews, "get_object_storage", lambda: storage, raising=False)

    from app.services import audit_job_worker

    async def no_worker_loop(stop_event):
        return None

    monkeypatch.setattr(audit_job_worker, "_worker_loop", no_worker_loop)
    with TestClient(app) as teacher:
        provision_teacher(employee_no="14001", name="测试教师")
        login_teacher(teacher, employee_no="14001", name="测试教师")
        student_id = seed_student("20260091", "审核学生")
        student = unified_student_client(student_id)
        try:
            yield teacher, student, storage
        finally:
            student.close()
            shutdown_existing()


def seed_student(student_no: str, name: str) -> int:
    now = utc_now_iso()
    with get_connection() as connection:
        cursor = connection.execute(
            """INSERT INTO student_accounts
               (student_no, name, password_hash, phone, status, account_kind, created_at, updated_at)
               VALUES (?, ?, 'fixture', '18800000000', 'active', 'normal', ?, ?)""",
            (student_no, name, now, now),
        )
        return int(cursor.lastrowid)


def unified_student_client(student_id: int) -> TestClient:
    client = TestClient(app, base_url="https://testserver")
    with get_connection() as connection:
        token = create_student_session(connection, student_id)
    client.cookies.set("oa_session", token)
    response = client.post("/api/auth/user-session", json={"credentialChoice": "student"})
    assert response.status_code == 200, response.text
    return client


def add_receiver_teacher(owner: TestClient, flow_id: str, employee_no: str = "14002", name: str = "接收教师") -> TestClient:
    provision_teacher(employee_no=employee_no, name=name)
    client = TestClient(app, base_url="https://testserver")
    login_teacher(client, employee_no=employee_no, name=name)
    with get_connection() as connection:
        teacher_id = connection.execute(
            "SELECT id FROM teacher_accounts WHERE employee_no=?", (employee_no,)
        ).fetchone()["id"]
    response = owner.post(
        f"/api/workflows/{flow_id}/roster/teachers",
        json={"teacherIds": [teacher_id]},
    )
    assert response.status_code == 200, response.text
    return client


def teacher_id() -> int:
    with get_connection() as connection:
        return int(connection.execute(
            "SELECT id FROM teacher_accounts WHERE employee_no='14001'"
        ).fetchone()["id"])


def seed_model_card() -> None:
    with get_connection() as connection:
        connection.execute(
            """INSERT INTO audit_model_cards
               (id, vendor, name, api_url, encrypted_api_key, model, updated_at, owner_teacher_id)
               VALUES ('card-1', 'custom', '测试视觉模型', 'https://example.invalid/v1',
                       'fixture-key', 'vision-fixture', ?, ?)""",
            (utc_now_iso(), teacher_id()),
        )


def publish_flow(
    teacher: TestClient,
    config: dict,
    *,
    name: str,
    template: tuple[str, str] | None = None,
    reference: tuple[str, str] | None = None,
) -> dict:
    flow = teacher.post("/api/workflows", json={"name": name}).json()
    draft = teacher.put(f"/api/workflows/{flow['id']}/draft", json={"config": config})
    assert draft.status_code == 200, draft.text
    if template is not None:
        node_id, original_name = template
        uploaded = teacher.post(
            f"/api/workflows/{flow['id']}/nodes/{node_id}/template",
            files={"file": (original_name, b"template-content",
                            "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
        )
        assert uploaded.status_code == 200, uploaded.text
    if reference is not None:
        node_id, original_name = reference
        uploaded = teacher.post(
            f"/api/workflows/{flow['id']}/nodes/{node_id}/reference",
            files={"file": (original_name, b"%PDF-1.4\nreference-content", "application/pdf")},
        )
        assert uploaded.status_code == 200, uploaded.text
    roster = teacher.post(
        f"/api/workflows/{flow['id']}/roster/import",
        json={"entries": [{"studentNo": "20260091", "name": "审核学生"}], "sourceFileName": "名单.xlsx"},
    )
    assert roster.status_code == 200, roster.text
    published = teacher.post(f"/api/workflows/{flow['id']}/publish")
    assert published.status_code == 201, published.text
    return published.json()


def publish_excel_flow(teacher: TestClient, *, name: str) -> dict:
    flow = teacher.post("/api/workflows", json={"name": name}).json()
    config = {
        "nodes": [{
            "id": "file-node", "kind": "file", "title": "记忆填写",
            "requirement": "下载模板并填写", "infoFields": [], "fileExtensions": "xlsx",
        }],
        "edges": [],
    }
    draft = teacher.put(f"/api/workflows/{flow['id']}/draft", json={"config": config})
    assert draft.status_code == 200, draft.text
    workbook = Workbook()
    workbook.active["A1"] = "姓名"
    workbook.active["B1"] = ""
    output = BytesIO()
    workbook.save(output)
    uploaded = teacher.post(
        f"/api/workflows/{flow['id']}/nodes/file-node/template",
        files={"file": ("记忆填写模板.xlsx", output.getvalue(),
                        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert uploaded.status_code == 200, uploaded.text
    roster = teacher.post(
        f"/api/workflows/{flow['id']}/roster/import",
        json={"entries": [{"studentNo": "20260091", "name": "审核学生"}], "sourceFileName": "名单.xlsx"},
    )
    assert roster.status_code == 200, roster.text
    published = teacher.post(f"/api/workflows/{flow['id']}/publish")
    assert published.status_code == 201, published.text
    return published.json()


def enter(student: TestClient, flow_id: str) -> tuple[str, str]:
    response = student.post(f"/api/student/flows/{flow_id}/enter")
    assert response.status_code == 200, response.text
    instance = response.json()
    return instance["id"], instance["nodeInstances"][0]["id"]


def upload_file(student: TestClient, node_id: str, name: str = "材料.pdf", content: bytes = b"pdf-content") -> dict:
    response = student.post(
        f"/api/student/node-instances/{node_id}/file",
        files={"file": (name, content, "application/pdf")},
    )
    assert response.status_code == 200, response.text
    return response.json()


def submit(student: TestClient, node_id: str, payload: dict, key: str) -> dict:
    response = student.post(
        f"/api/student/node-instances/{node_id}/submit",
        json={"payload": payload, "idempotencyKey": key},
    )
    assert response.status_code == 200, response.text
    return response.json()


def manual_review_detail(teacher: TestClient, node_id: str) -> dict:
    response = teacher.get(f"/api/workflow-admin/node-instances/{node_id}/manual-review")
    assert response.status_code == 200, response.text
    return response.json()


def approve(teacher: TestClient, node_id: str, detail: dict, operation: str) -> None:
    response = teacher.post(
        f"/api/workflow-admin/node-instances/{node_id}/manual-review/approve",
        json={
            "evidenceHash": detail["evidenceHash"],
            "remark": "通过",
            "feedbackRevision": detail["feedbackDraft"]["revision"],
            "operationId": operation,
        },
    )
    assert response.status_code == 200, response.text


def reject(teacher: TestClient, node_id: str, detail: dict, operation: str) -> None:
    response = teacher.post(
        f"/api/workflow-admin/node-instances/{node_id}/manual-review/reject",
        json={
            "evidenceHash": detail["evidenceHash"],
            "remark": "请重新提交",
            "feedbackRevision": detail["feedbackDraft"]["revision"],
            "operationId": operation,
        },
    )
    assert response.status_code == 200, response.text


def manual_review_flow_config() -> dict:
    return {
        "nodes": [{
            "id": "file-node",
            "kind": "file",
            "title": "材料审核",
            "requirement": "上传材料",
            "infoFields": [],
            "fileExtensions": "pdf",
            "autoApprove": False,
            "fileReviewSteps": [{"id": "manual-1", "kind": "manual"}],
        }],
        "edges": [],
    }


def legacy_manual_review_flow_config() -> dict:
    return {
        "nodes": [{
            "id": "file-node",
            "kind": "file",
            "title": "旧式材料审核",
            "requirement": "上传材料",
            "infoFields": [],
            "fileExtensions": "pdf",
            "autoApprove": False,
        }],
        "edges": [],
    }


def test_unified_legacy_manual_review_steps_are_synthesized(env) -> None:
    teacher, student, _ = env
    published = publish_flow(teacher, legacy_manual_review_flow_config(), name="旧式人工审核流程")
    instance_id, node_id = enter(student, published["flowId"])

    uploaded = upload_file(student, node_id)
    submit(student, node_id, {"file": {"fileId": uploaded["fileId"]}}, "legacy-submit-1")
    with get_connection() as connection:
        submission = connection.execute(
            "SELECT id, status FROM node_submissions WHERE node_instance_id=? ORDER BY attempt_no DESC LIMIT 1",
            (node_id,),
        ).fetchone()
        assert submission["status"] == "reviewing"
        run = connection.execute(
            "SELECT steps_json FROM audit_runs WHERE submission_id=?", (submission["id"],)
        ).fetchone()
        assert json.loads(run["steps_json"]) == [
            {"id": "legacy-manual-file-node", "kind": "manual"}
        ]
        assert connection.execute(
            "SELECT COUNT(*) FROM audit_jobs WHERE node_instance_id=?", (node_id,)
        ).fetchone()[0] == 0

    detail = manual_review_detail(teacher, node_id)
    approve(teacher, node_id, detail, "legacy-approve-1")
    with get_connection() as connection:
        assert connection.execute(
            "SELECT status FROM node_instances WHERE id=?", (node_id,)
        ).fetchone()["status"] == "approved"
        assert connection.execute(
            "SELECT status FROM flow_instances WHERE id=?", (instance_id,)
        ).fetchone()["status"] == "completed"


def test_unified_legacy_audit_script_submission_and_completion(env) -> None:
    teacher, student, _ = env
    config = {
        "nodes": [{
            "id": "file-node", "kind": "file", "title": "旧式 AI 审核",
            "requirement": "上传材料", "infoFields": [],
            "auditScriptId": "material-basic-check",
        }],
        "edges": [],
    }
    published = publish_flow(teacher, config, name="旧式 AI 审核流程")
    instance_id, node_id = enter(student, published["flowId"])

    uploaded = upload_file(student, node_id)
    submit(student, node_id, {"file": {"fileId": uploaded["fileId"]}}, "legacy-ai-submit-1")
    with get_connection() as connection:
        submission = connection.execute(
            "SELECT id, status FROM node_submissions WHERE node_instance_id=? ORDER BY attempt_no DESC LIMIT 1",
            (node_id,),
        ).fetchone()
        assert submission["status"] == "reviewing"
        run = connection.execute(
            "SELECT steps_json FROM audit_runs WHERE submission_id=?", (submission["id"],)
        ).fetchone()
        assert json.loads(run["steps_json"]) == ["ai"]
        job = connection.execute(
            "SELECT id, status FROM audit_jobs WHERE node_instance_id=? AND step_index IS NULL",
            (node_id,),
        ).fetchone()
        assert job is not None
        assert job["status"] == "pending"
        connection.execute(
            "UPDATE audit_jobs SET status='running', claimed_at=?, attempt_count=1 WHERE id=?",
            (utc_now_iso(), job["id"]),
        )
    from app.repositories.audit_jobs import complete_audit_job
    complete_audit_job(job["id"], {"passed": True, "reason": "基础校验通过", "details": {}})
    with get_connection() as connection:
        assert connection.execute(
            "SELECT status FROM node_instances WHERE id=?", (node_id,)
        ).fetchone()["status"] == "approved"
        assert connection.execute(
            "SELECT status FROM flow_instances WHERE id=?", (instance_id,)
        ).fetchone()["status"] == "completed"


def test_unified_manual_review_reject_resubmit_and_complete(env) -> None:
    teacher, student, _ = env
    published = publish_flow(teacher, manual_review_flow_config(), name="人工审核流程")
    instance_id, node_id = enter(student, published["flowId"])

    first = upload_file(student, node_id)
    submit(student, node_id, {"file": {"fileId": first["fileId"]}}, "submit-1")
    with get_connection() as connection:
        submission = connection.execute(
            "SELECT id, status, attempt_no FROM node_submissions WHERE node_instance_id=? ORDER BY attempt_no DESC LIMIT 1",
            (node_id,),
        ).fetchone()
        assert submission["status"] == "reviewing"
        assert submission["attempt_no"] == 1
        assert connection.execute(
            "SELECT COUNT(*) FROM audit_runs WHERE submission_id=?", (submission["id"],)
        ).fetchone()[0] == 1
        assert connection.execute(
            "SELECT COUNT(*) FROM audit_jobs WHERE node_instance_id=?", (node_id,)
        ).fetchone()[0] == 0

    detail = manual_review_detail(teacher, node_id)
    reject(teacher, node_id, detail, "reject-1")
    with get_connection() as connection:
        assert connection.execute(
            "SELECT status FROM node_instances WHERE id=?", (node_id,)
        ).fetchone()["status"] == "rejected"
        assert connection.execute(
            "SELECT status FROM flow_instances WHERE id=?", (instance_id,)
        ).fetchone()["status"] == "in_progress"

    second = upload_file(student, node_id, content=b"pdf-content-v2")
    submit(student, node_id, {"file": {"fileId": second["fileId"]}}, "submit-2")
    with get_connection() as connection:
        latest = connection.execute(
            "SELECT id, status, attempt_no FROM node_submissions WHERE node_instance_id=? ORDER BY attempt_no DESC LIMIT 1",
            (node_id,),
        ).fetchone()
        assert latest["status"] == "reviewing"
        assert latest["attempt_no"] == 2
        assert connection.execute(
            "SELECT COUNT(*) FROM audit_runs WHERE submission_id=?", (latest["id"],)
        ).fetchone()[0] == 1

    detail = manual_review_detail(teacher, node_id)
    approve(teacher, node_id, detail, "approve-1")
    with get_connection() as connection:
        assert connection.execute(
            "SELECT status FROM node_instances WHERE id=?", (node_id,)
        ).fetchone()["status"] == "approved"
        assert connection.execute(
            "SELECT status FROM flow_instances WHERE id=?", (instance_id,)
        ).fetchone()["status"] == "completed"
        event = connection.execute(
            """SELECT after_data FROM audit_logs
               WHERE action='task.completed' AND entity_type='unified_task_event'"""
        ).fetchone()
        assert event is not None
        import json
        payload = json.loads(event["after_data"])
        assert payload["eventType"] == "task.completed"
        assert payload["taskRelation"] == "receiver"
        assert payload["instanceId"] == instance_id
        assert connection.execute(
            """SELECT COUNT(*) FROM audit_logs
               WHERE action='task.completed' AND entity_type='unified_task_event'"""
        ).fetchone()[0] == 1


def test_unified_review_revocation_invalidates_instance_file_and_review(env) -> None:
    teacher, student, _ = env
    published = publish_flow(teacher, manual_review_flow_config(), name="撤权审核流程")
    instance_id, node_id = enter(student, published["flowId"])
    uploaded = upload_file(student, node_id)
    submit(student, node_id, {"file": {"fileId": uploaded["fileId"]}}, "revoke-submit-1")
    detail = manual_review_detail(teacher, node_id)
    approve(teacher, node_id, detail, "revoke-approve-1")

    with get_connection() as connection:
        entry = connection.execute(
            "SELECT id FROM flow_roster_entries WHERE flow_id=? AND status='active'",
            (published["flowId"],),
        ).fetchone()
        assert entry is not None
        assert connection.execute(
            "SELECT COUNT(*) FROM audit_logs WHERE action='task.access_revoked' AND entity_type='unified_task_event'"
        ).fetchone()[0] == 0

    revoked = teacher.post(
        f"/api/workflows/{published['flowId']}/roster/revoke",
        json={"entryIds": [entry["id"]]},
    )
    assert revoked.status_code == 200, revoked.text

    instance = student.get(f"/api/student/flow-instances/{instance_id}")
    assert instance.status_code == 404, instance.text
    download = student.get(f"/api/student/files/{uploaded['fileId']}/download")
    assert download.status_code == 404, download.text
    review = teacher.get(f"/api/workflow-admin/node-instances/{node_id}/manual-review")
    assert review.status_code in {403, 404}, review.text
    with get_connection() as connection:
        assert connection.execute(
            "SELECT COUNT(*) FROM audit_logs WHERE action='task.access_revoked' AND entity_type='unified_task_event'"
        ).fetchone()[0] == 1


def memory_fill_form_config() -> dict:
    return {
        "nodes": [{
            "id": "form-node", "kind": "form", "title": "记忆填写表单",
            "infoFields": [{"id": "code", "label": "登记码", "type": "text", "required": True}],
            "memoryFill": {"fields": [{"fieldId": "code", "predicate": "registration_code"}]},
        }],
        "edges": [],
    }


def test_unified_student_can_submit_memory_fill_form(env) -> None:
    teacher, student, _ = env
    published = publish_flow(teacher, memory_fill_form_config(), name="学生记忆填写流程")
    instance_id, node_id = enter(student, published["flowId"])
    prefill = student.post(f"/api/student/node-instances/{node_id}/memory-fill/prefill")
    assert prefill.status_code == 200, prefill.text
    submit(student, node_id, {"code": "A-1"}, "memory-fill-form-1")
    with get_connection() as connection:
        assert connection.execute(
            "SELECT status FROM node_instances WHERE id=?", (node_id,)
        ).fetchone()["status"] == "approved"
        assert connection.execute(
            "SELECT status FROM flow_instances WHERE id=?", (instance_id,)
        ).fetchone()["status"] == "completed"


def test_unified_teacher_receiver_can_manually_submit_memory_fill_form(env) -> None:
    teacher, _, _ = env
    published = publish_flow(teacher, memory_fill_form_config(), name="教师记忆填写流程")
    receiver = add_receiver_teacher(teacher, published["flowId"])
    try:
        instance_id, node_id = enter(receiver, published["flowId"])
        prefill = receiver.post(
            f"/api/student/node-instances/{node_id}/memory-fill/prefill"
        )
        assert prefill.status_code == 403, prefill.text
        submit(receiver, node_id, {"code": "B-1"}, "memory-fill-teacher-1")
        with get_connection() as connection:
            assert connection.execute(
                "SELECT status FROM node_instances WHERE id=?", (node_id,)
            ).fetchone()["status"] == "approved"
            assert connection.execute(
                "SELECT status FROM flow_instances WHERE id=?", (instance_id,)
            ).fetchone()["status"] == "completed"
    finally:
        receiver.close()


def dynamic_content_flow_config() -> dict:
    return {
        "nodes": [{
            "id": "notice", "kind": "announcement", "title": "动态公告",
            "requirement": "你好，{{学生姓名 | default(\"同学\")}}。",
        }],
        "edges": [],
    }


def test_unified_student_can_read_dynamic_content(env) -> None:
    teacher, student, _ = env
    published = publish_flow(teacher, dynamic_content_flow_config(), name="学生动态正文流程")
    instance_id, _ = enter(student, published["flowId"])
    response = student.get(f"/api/student/flow-instances/{instance_id}/content?target=notice")
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["status"] in {"queued", "ready", "partial"}
    assert data.get("personalization") != "unavailable"


def test_unified_receiver_without_legacy_student_fk_queues_own_dynamic_content(env) -> None:
    teacher, _, _ = env
    published = publish_flow(teacher, dynamic_content_flow_config(), name="教师动态正文流程")
    receiver = add_receiver_teacher(teacher, published["flowId"])
    try:
        instance_id, _ = enter(receiver, published["flowId"])
        response = receiver.get(f"/api/student/flow-instances/{instance_id}/content?target=notice")
        assert response.status_code == 200, response.text
        data = response.json()
        assert data["status"] in {"queued", "ready", "partial"}
        assert data.get("personalization") != "unavailable"
        rendered = "".join(node["text"] for node in data["content"]["nodes"])
        assert "同学" in rendered

        with get_connection() as connection:
            receiver_user_id = connection.execute(
                "SELECT user_id FROM teacher_accounts WHERE employee_no='14002'"
            ).fetchone()["user_id"]
            entry = connection.execute(
                "SELECT id FROM flow_roster_entries WHERE flow_id=? AND receiver_user_id=?",
                (published["flowId"], receiver_user_id),
            ).fetchone()
        revoked = teacher.post(
            f"/api/workflows/{published['flowId']}/roster/revoke",
            json={"entryIds": [entry["id"]]},
        )
        assert revoked.status_code == 200, revoked.text
        denied = receiver.get(f"/api/student/flow-instances/{instance_id}/content?target=notice")
        assert denied.status_code == 404, denied.text
    finally:
        receiver.close()


def test_unified_flow_progresses_form_to_file_review_and_completes_once(env) -> None:
    teacher, student, _ = env
    config = {
        "nodes": [
            {
                "id": "form-node", "kind": "form", "title": "基本信息",
                "infoFields": [{"id": "name", "label": "姓名", "type": "text", "required": True}],
            },
            {
                "id": "file-node", "kind": "file", "title": "材料审核",
                "requirement": "上传材料", "infoFields": [], "fileExtensions": "pdf",
                "autoApprove": False,
                "fileReviewSteps": [{"id": "manual-1", "kind": "manual"}],
            },
        ],
        "edges": [{"source": "form-node", "target": "file-node"}],
    }
    published = publish_flow(teacher, config, name="多节点审核流程")
    instance_id, _ = enter(student, published["flowId"])
    response = student.get(f"/api/student/flow-instances/{instance_id}")
    assert response.status_code == 200, response.text
    nodes = {item["nodeKey"]: item for item in response.json()["nodeInstances"]}
    form_id = nodes["form-node"]["id"]
    file_id = nodes["file-node"]["id"]
    assert nodes["form-node"]["status"] == "available"
    assert nodes["file-node"]["status"] == "locked"

    submit(student, form_id, {"name": "审核学生"}, "multi-form-1")
    with get_connection() as connection:
        assert connection.execute(
            "SELECT status FROM node_instances WHERE id=?", (file_id,)
        ).fetchone()["status"] == "available"
        assert connection.execute(
            """SELECT COUNT(*) FROM audit_logs
               WHERE action='task.completed' AND entity_type='unified_task_event'"""
        ).fetchone()[0] == 0

    uploaded = upload_file(student, file_id)
    submit(student, file_id, {"file": {"fileId": uploaded["fileId"]}}, "multi-file-1")
    detail = manual_review_detail(teacher, file_id)
    approve(teacher, file_id, detail, "multi-approve-1")
    with get_connection() as connection:
        assert connection.execute(
            "SELECT status FROM flow_instances WHERE id=?", (instance_id,)
        ).fetchone()["status"] == "completed"
        assert connection.execute(
            """SELECT COUNT(*) FROM audit_logs
               WHERE action='task.completed' AND entity_type='unified_task_event'"""
        ).fetchone()[0] == 1


def test_organization_member_can_review_organization_visible_flow(env) -> None:
    teacher, student, _ = env
    admin = TestClient(app, base_url="https://testserver")
    member = TestClient(app, base_url="https://testserver")
    try:
        provision_teacher(employee_no="90001", name="组织管理员", role="super_admin")
        provision_teacher(employee_no="14002", name="组织成员教师")
        login_teacher(admin, employee_no="90001", name="组织管理员")
        login_teacher(member, employee_no="14002", name="组织成员教师")
        org_id = str(uuid.uuid4())
        created = admin.put(
            f"/api/organizations/{org_id}",
            json={"name": "审核组织", "type": "organization", "parentId": None, "expectedRevision": 0},
            headers={"Idempotency-Key": str(uuid.uuid4())},
        )
        assert created.status_code == 200, created.text
        member_me = member.get("/api/me")
        assert member_me.status_code == 200, member_me.text
        member_identity = member_me.json()
        revision = admin.get("/api/organizations").json()["organizationRevision"]
        added = admin.put(
            f"/api/organizations/{org_id}/members/{member_identity['userId']}",
            json={
                "userGeneration": member_identity["userGeneration"],
                "active": True,
                "expectedOrganizationRevision": revision,
            },
            headers={"Idempotency-Key": str(uuid.uuid4())},
        )
        assert added.status_code == 200, added.text

        published = publish_flow(teacher, manual_review_flow_config(), name="组织可见审核流程")
        with get_connection() as connection:
            connection.execute(
                """UPDATE flows SET visibility='organization', visibility_org_ids_json=?,
                   include_descendants=0, acl_revision=acl_revision+1 WHERE id=?""",
                (json.dumps([org_id]), published["flowId"]),
            )
        _, node_id = enter(student, published["flowId"])
        uploaded = upload_file(student, node_id)
        submit(student, node_id, {"file": {"fileId": uploaded["fileId"]}}, "org-review-submit-1")

        denied = admin.get(f"/api/workflow-admin/node-instances/{node_id}/manual-review")
        assert denied.status_code in {403, 404}, denied.text
        detail = manual_review_detail(member, node_id)
        assert detail["canReview"] is True
        approve(member, node_id, detail, "org-review-approve-1")
        with get_connection() as connection:
            assert connection.execute(
                "SELECT status FROM node_instances WHERE id=?", (node_id,)
            ).fetchone()["status"] == "approved"
    finally:
        admin.close()
        member.close()


def test_unified_student_excel_memory_entry_uses_unified_session(env) -> None:
    teacher, student, _ = env
    published = publish_excel_flow(teacher, name="统一 Excel 记忆填写流程")
    _, node_id = enter(student, published["flowId"])
    state = student.get(f"/api/student/node-instances/{node_id}/excel-memory")
    assert state.status_code == 200, state.text
    assert state.json()["status"] in {"queued", "running", "empty", "ready"}
    download = student.get(
        f"/api/student/node-instances/{node_id}/excel-memory/original/file"
    )
    assert download.status_code == 200, download.text
    token = download.headers["X-Excel-Download-Receipt"]
    receipt = student.post(
        f"/api/student/node-instances/{node_id}/excel-memory/original/receipt",
        json={"token": token},
    )
    assert receipt.status_code == 200, receipt.text
    assert receipt.json()["originalDownloaded"] is True


def test_unified_student_template_download_does_not_raise_archive_identity_warning(env, caplog) -> None:
    teacher, student, _ = env
    config = {
        "nodes": [{
            "id": "file-node", "kind": "file", "title": "材料填写",
            "requirement": "下载模板并填写", "infoFields": [], "fileExtensions": "docx",
        }],
        "edges": [],
    }
    published = publish_flow(
        teacher, config, name="统一归档身份流程", template=("file-node", "材料模板.docx"),
    )
    _, node_id = enter(student, published["flowId"])

    with caplog.at_level(logging.WARNING, logger="app.services.task_sequence_capture"):
        downloaded = student.post(f"/api/student/node-instances/{node_id}/template/download")

    assert downloaded.status_code == 200, downloaded.text
    assert "Task archive request unavailable" not in caplog.text


def test_unified_student_presence_progress_and_filling_preview_are_available(env) -> None:
    teacher, student, _ = env
    config = {
        "nodes": [{
            "id": "form-node", "kind": "form", "title": "基本信息",
            "requirement": "填写基本信息",
            "infoFields": [{"id": "name", "label": "姓名", "type": "text", "required": True}],
        }],
        "edges": [],
    }
    published = publish_flow(teacher, config, name="统一学生进度流程")
    _, node_id = enter(student, published["flowId"])
    heartbeat = student.post("/api/student/presence/heartbeat")
    assert heartbeat.status_code == 200, heartbeat.text
    assert heartbeat.json()["status"] == "ok"
    progress = student.get("/api/student/progress-summary")
    assert progress.status_code == 200, progress.text
    assert progress.json()["snapshots"]
    preview = student.get(f"/api/student/node-instances/{node_id}/filling-preview")
    assert preview.status_code != 422, preview.text


def test_unified_teacher_receiver_can_complete_excel_node_manually(env) -> None:
    teacher, _, _ = env
    published = publish_excel_flow(teacher, name="教师接收 Excel 流程")
    receiver = add_receiver_teacher(teacher, published["flowId"], employee_no="14006", name="Excel 接收教师")
    try:
        instance_id, node_id = enter(receiver, published["flowId"])
        downloaded = receiver.post(f"/api/student/node-instances/{node_id}/template/download")
        assert downloaded.status_code == 200, downloaded.text
        workbook = Workbook()
        workbook.active["A1"] = "姓名"
        workbook.active["B1"] = "接收教师"
        output = BytesIO()
        workbook.save(output)
        uploaded = receiver.post(
            f"/api/student/node-instances/{node_id}/file",
            files={"file": ("记忆填写模板-填写.xlsx", output.getvalue(),
                            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        )
        assert uploaded.status_code == 200, uploaded.text
        submit(receiver, node_id, {"file": {"fileId": uploaded.json()["fileId"]}}, "teacher-excel-submit-1")
        with get_connection() as connection:
            assert connection.execute(
                "SELECT status FROM node_instances WHERE id=?", (node_id,)
            ).fetchone()["status"] == "approved"
            assert connection.execute(
                "SELECT status FROM flow_instances WHERE id=?", (instance_id,)
            ).fetchone()["status"] == "completed"
    finally:
        receiver.close()


def test_unified_teacher_receiver_can_download_template_upload_and_submit(env) -> None:
    teacher, _, _ = env
    config = {
        "nodes": [{
            "id": "file-node", "kind": "file", "title": "材料提交",
            "requirement": "上传材料", "infoFields": [], "fileExtensions": "docx",
        }],
        "edges": [],
    }
    published = publish_flow(
        teacher, config, name="教师接收文件流程", template=("file-node", "材料模板.docx"),
    )
    receiver = add_receiver_teacher(teacher, published["flowId"])
    try:
        instance_id, node_id = enter(receiver, published["flowId"])
        downloaded = receiver.post(f"/api/student/node-instances/{node_id}/template/download")
        assert downloaded.status_code == 200, downloaded.text
        browser_template = receiver.get(f"/api/student/downloads/template/{node_id}")
        assert browser_template.status_code == 200, browser_template.text
        uploaded = receiver.post(
            f"/api/student/node-instances/{node_id}/file",
            files={"file": ("材料模板-填写.docx", b"docx-content",
                            "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
        )
        assert uploaded.status_code == 200, uploaded.text
        file_id = uploaded.json()["fileId"]
        submit(receiver, node_id, {"file": {"fileId": file_id}}, "teacher-file-submit-1")
        with get_connection() as connection:
            assert connection.execute(
                "SELECT status FROM node_instances WHERE id=?", (node_id,)
            ).fetchone()["status"] == "approved"
            assert connection.execute(
                "SELECT status FROM flow_instances WHERE id=?", (instance_id,)
            ).fetchone()["status"] == "completed"
            assert connection.execute(
                "SELECT submission_id FROM receiver_uploaded_files WHERE id=?", (file_id,)
            ).fetchone()["submission_id"] is not None
            assert connection.execute(
                """SELECT COUNT(*) FROM audit_logs
                   WHERE action='task.completed' AND entity_type='unified_task_event'"""
            ).fetchone()[0] == 1
        download = receiver.get(f"/api/student/files/{file_id}/download")
        assert download.status_code == 200, download.text
        browser_file = receiver.get(f"/api/student/downloads/file/{file_id}")
        assert browser_file.status_code == 200, browser_file.text
        assert browser_file.content == b"docx-content"
        progress = teacher.get(
            f"/api/workflow-admin/versions/{published['flowVersionId']}/progress"
        )
        assert progress.status_code == 200, progress.text
        assert any(item["name"] == "接收教师" for item in progress.json()["students"])
    finally:
        receiver.close()


def test_unified_receiver_can_download_reference_asset(env) -> None:
    teacher, student, _ = env
    config = {
        "nodes": [{
            "id": "file-node", "kind": "file", "title": "参考材料",
            "requirement": "查看参考后上传", "infoFields": [], "fileExtensions": "pdf",
        }],
        "edges": [],
    }
    published = publish_flow(
        teacher, config, name="教师参考文件流程", reference=("file-node", "填写参考.pdf"),
    )
    receiver = add_receiver_teacher(teacher, published["flowId"])
    try:
        _, receiver_node = enter(receiver, published["flowId"])
        downloaded = receiver.get(f"/api/student/node-instances/{receiver_node}/reference/download")
        assert downloaded.status_code == 200, downloaded.text
        assert downloaded.json()["originalName"] == "填写参考.pdf"
        browser = receiver.get(f"/api/student/downloads/reference/{receiver_node}")
        assert browser.status_code == 200, browser.text
        assert browser.content == b"%PDF-1.4\nreference-content"

        _, student_node = enter(student, published["flowId"])
        student_download = student.get(f"/api/student/node-instances/{student_node}/reference/download")
        assert student_download.status_code == 200, student_download.text
        assert student_download.json()["originalName"] == "填写参考.pdf"
    finally:
        receiver.close()


def publish_announcement_asset_flow(teacher: TestClient, name: str) -> dict:
    flow = teacher.post("/api/workflows", json={"name": name}).json()
    config = {
        "nodes": [{"id": "notice", "kind": "announcement", "title": "公告", "requirement": "请阅读"}],
        "edges": [],
    }
    draft = teacher.put(f"/api/workflows/{flow['id']}/draft", json={"config": config})
    assert draft.status_code == 200, draft.text
    document = fitz.open()
    document.new_page()
    pdf = document.tobytes()
    document.close()
    uploaded_file = teacher.post(
        f"/api/workflows/{flow['id']}/nodes/notice/announcement-files",
        files={"file": ("通知.pdf", pdf, "application/pdf")},
    )
    assert uploaded_file.status_code == 200, uploaded_file.text
    uploaded_image = teacher.post(
        f"/api/workflows/{flow['id']}/nodes/notice/announcement-assets",
        files={"file": ("公告图.png", ONE_PIXEL_PNG, "image/png")},
    )
    assert uploaded_image.status_code == 200, uploaded_image.text
    file_id = uploaded_file.json()["assetId"]
    image_id = uploaded_image.json()["assetId"]
    config["nodes"][0]["requirement"] = f"![公告图](asset://{image_id})\n[通知](asset://{file_id})"
    draft = teacher.put(f"/api/workflows/{flow['id']}/draft", json={"config": config})
    assert draft.status_code == 200, draft.text
    roster = teacher.post(
        f"/api/workflows/{flow['id']}/roster/import",
        json={"entries": [{"studentNo": "20260091", "name": "审核学生"}], "sourceFileName": "名单.xlsx"},
    )
    assert roster.status_code == 200, roster.text
    published = teacher.post(f"/api/workflows/{flow['id']}/publish")
    assert published.status_code == 201, published.text
    return {"flowId": flow["id"], "fileId": file_id, "imageId": image_id}


def test_unified_teacher_receiver_can_read_announcement_assets(env) -> None:
    teacher, _, _ = env
    flow = publish_announcement_asset_flow(teacher, "教师公告资源流程")
    receiver = add_receiver_teacher(teacher, flow["flowId"])
    try:
        instance_id, _ = enter(receiver, flow["flowId"])
        metadata = receiver.get(
            f"/api/student/flow-instances/{instance_id}/nodes/notice/announcement-files/{flow['fileId']}"
        )
        assert metadata.status_code == 200, metadata.text
        assert metadata.json()["originalName"] == "通知.pdf"
        download = receiver.get(
            f"/api/student/flow-instances/{instance_id}/nodes/notice/announcement-files/{flow['fileId']}/download"
        )
        assert download.status_code == 200, download.text
        assert download.json()["originalName"] == "通知.pdf"
        image = receiver.get(f"/api/student/flow-instances/{instance_id}/content-assets/{flow['imageId']}")
        assert image.status_code == 200, image.text
        assert image.json()["contentType"] == "image/png"
        assert image.json()["url"].startswith("https://inline.invalid/")
    finally:
        receiver.close()


def test_unified_teacher_receiver_asset_scope_is_enforced(env) -> None:
    teacher, _, _ = env
    flow = publish_announcement_asset_flow(teacher, "教师公告资源授权流程")
    receiver = add_receiver_teacher(teacher, flow["flowId"])
    try:
        instance_id, _ = enter(receiver, flow["flowId"])
        metadata_path = (
            f"/api/student/flow-instances/{instance_id}/nodes/notice/"
            f"announcement-files/{flow['fileId']}"
        )
        assert receiver.get(metadata_path).status_code == 200

        provision_teacher(employee_no="14003", name="非接收教师")
        outsider = TestClient(app, base_url="https://testserver")
        login_teacher(outsider, employee_no="14003", name="非接收教师")
        try:
            assert outsider.get(metadata_path).status_code == 404
        finally:
            outsider.close()

        with get_connection() as connection:
            original_assignment = connection.execute(
                "SELECT assignment_id FROM flow_instances WHERE id=?", (instance_id,)
            ).fetchone()["assignment_id"]
            receiver_user_id = connection.execute(
                "SELECT user_id FROM teacher_accounts WHERE employee_no='14002'"
            ).fetchone()["user_id"]
        assert original_assignment is not None

        other_config = {
            "nodes": [{"id": "notice", "kind": "announcement", "title": "公告", "requirement": "请阅读"}],
            "edges": [],
        }
        other_published = publish_flow(teacher, other_config, name="跨流程名单")
        other_flow_id = other_published["flowId"]
        with get_connection() as connection:
            receiver_teacher_id = connection.execute(
                "SELECT id FROM teacher_accounts WHERE employee_no='14002'"
            ).fetchone()["id"]
        response = teacher.post(
            f"/api/workflows/{other_flow_id}/roster/teachers",
            json={"teacherIds": [receiver_teacher_id]},
        )
        assert response.status_code == 200, response.text
        with get_connection() as connection:
            cross_entry = connection.execute(
                "SELECT id FROM flow_roster_entries WHERE flow_id=? AND receiver_user_id=?",
                (other_flow_id, receiver_user_id),
            ).fetchone()["id"]
            connection.execute(
                "UPDATE flow_instances SET assignment_id=? WHERE id=?", (cross_entry, instance_id)
            )
        assert receiver.get(metadata_path).status_code == 404
        with get_connection() as connection:
            connection.execute(
                "UPDATE flow_instances SET assignment_id=? WHERE id=?",
                (original_assignment, instance_id),
            )

        with get_connection() as connection:
            entry = connection.execute(
                "SELECT id FROM flow_roster_entries WHERE flow_id=? AND receiver_user_id=?",
                (flow["flowId"], receiver_user_id),
            ).fetchone()
        revoked = teacher.post(
            f"/api/workflows/{flow['flowId']}/roster/revoke",
            json={"entryIds": [entry["id"]]},
        )
        assert revoked.status_code == 200, revoked.text
        assert receiver.get(metadata_path).status_code == 404
    finally:
        receiver.close()


def publish_auto_excel_flow(teacher: TestClient, *, name: str) -> dict:
    flow = teacher.post("/api/workflows", json={"name": name}).json()
    config = {
        "nodes": [{
            "id": "excel-node", "kind": "file", "title": "记忆填写",
            "requirement": "下载模板并填写", "infoFields": [], "fileExtensions": "xlsx",
        }],
        "edges": [],
    }
    draft = teacher.put(f"/api/workflows/{flow['id']}/draft", json={"config": config})
    assert draft.status_code == 200, draft.text
    workbook = Workbook()
    workbook.active["A1"] = "姓名"
    workbook.active["B1"] = ""
    output = BytesIO()
    workbook.save(output)
    uploaded = teacher.post(
        f"/api/workflows/{flow['id']}/nodes/excel-node/template",
        files={"file": ("记忆填写模板.xlsx", output.getvalue(),
                        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert uploaded.status_code == 200, uploaded.text
    roster = teacher.post(
        f"/api/workflows/{flow['id']}/roster/import",
        json={"entries": [{"studentNo": "20260091", "name": "审核学生"}], "sourceFileName": "名单.xlsx"},
    )
    assert roster.status_code == 200, roster.text
    published = teacher.post(f"/api/workflows/{flow['id']}/publish")
    assert published.status_code == 201, published.text
    return published.json()


def test_unified_teacher_receiver_excel_memory_state(env) -> None:
    teacher, _, _ = env
    published = publish_auto_excel_flow(teacher, name="教师自动Excel流程")
    receiver = add_receiver_teacher(teacher, published["flowId"])
    try:
        _, node_id = enter(receiver, published["flowId"])
        state = receiver.get(f"/api/student/node-instances/{node_id}/excel-memory")
        assert state.status_code == 200, state.text
        assert state.json()["status"] == "queued"
        downloaded = receiver.get(f"/api/student/node-instances/{node_id}/excel-memory/original/file")
        assert downloaded.status_code == 200, downloaded.text
        ticket = downloaded.headers["X-Excel-Download-Receipt"]
        receipt = receiver.post(
            f"/api/student/node-instances/{node_id}/excel-memory/original/receipt",
            json={"token": ticket},
        )
        assert receipt.status_code == 200, receipt.text
        assert receipt.json()["originalDownloaded"] is True
        with get_connection() as connection:
            assert connection.execute(
                """SELECT 1 FROM receiver_template_download_events WHERE node_instance_id=?""",
                (node_id,),
            ).fetchone() is not None
    finally:
        receiver.close()


def test_unified_student_can_create_and_publish_task(env) -> None:
    _, student, _ = env
    flow = student.post("/api/workflows", json={"name": "学生发布流程"})
    assert flow.status_code == 201, flow.text
    flow_id = flow.json()["id"]
    config = {
        "nodes": [{
            "id": "form-node", "kind": "form", "title": "填写信息",
            "requirement": "填写基本信息", "infoFields": ["姓名"],
        }],
        "edges": [],
    }
    draft = student.put(f"/api/workflows/{flow_id}/draft", json={"config": config})
    assert draft.status_code == 200, draft.text
    roster = student.post(
        f"/api/workflows/{flow_id}/roster/import",
        json={"entries": [{"studentNo": "20260091", "name": "审核学生"}], "sourceFileName": "名单.xlsx"},
    )
    assert roster.status_code == 200, roster.text
    published = student.post(f"/api/workflows/{flow_id}/publish")
    assert published.status_code == 201, published.text
    assert published.json()["versionNo"] == 1


@pytest.mark.parametrize("legacy", [False, True])
def test_unified_teacher_receiver_can_complete_manual_review(env, legacy: bool) -> None:
    teacher, _, _ = env
    config = {
        "nodes": [{
            "id": "file-node", "kind": "file", "title": "材料审核",
            "requirement": "上传材料", "infoFields": [], "fileExtensions": "pdf",
            "autoApprove": False,
            "fileReviewSteps": [{"id": "manual-1", "kind": "manual"}],
        }],
        "edges": [],
    }
    if legacy:
        config["nodes"][0].pop("fileReviewSteps")
    published = publish_flow(teacher, config, name="教师接收人工审核流程")
    receiver = add_receiver_teacher(teacher, published["flowId"])
    try:
        instance_id, node_id = enter(receiver, published["flowId"])
        uploaded = receiver.post(
            f"/api/student/node-instances/{node_id}/file",
            files={"file": ("材料.pdf", b"pdf-content", "application/pdf")},
        )
        assert uploaded.status_code == 200, uploaded.text
        submit(receiver, node_id, {"file": {"fileId": uploaded.json()["fileId"]}}, "teacher-review-submit-1")
        detail = manual_review_detail(teacher, node_id)
        assert detail["canReview"] is True
        approve(teacher, node_id, detail, "teacher-review-approve-1")
        with get_connection() as connection:
            assert connection.execute(
                "SELECT status FROM node_instances WHERE id=?", (node_id,)
            ).fetchone()["status"] == "approved"
            assert connection.execute(
                "SELECT status FROM flow_instances WHERE id=?", (instance_id,)
            ).fetchone()["status"] == "completed"
            assert connection.execute(
                """SELECT COUNT(*) FROM audit_logs
                   WHERE action='task.completed' AND entity_type='unified_task_event'"""
            ).fetchone()[0] == 1
    finally:
        receiver.close()


def test_unified_teacher_receiver_scan_audit_worker_completes(env) -> None:
    teacher, _, _ = env
    seed_model_card()
    config = {
        "nodes": [{
            "id": "confirmation-node", "kind": "confirmation",
            "title": "签署安全责任书", "requirement": "下载、签署并上传扫描件",
            "infoFields": [],
            "scanAuditEnabled": True, "scanAuditMode": "pass_fail",
            "scanAuditPrompt": "检查签名和日期是否完整",
            "auditModelCardId": "card-1",
        }],
        "edges": [],
    }
    published = publish_flow(
        teacher, config, name="教师接收扫描审核流程", template=("confirmation-node", "安全责任书.docx"),
    )
    receiver = add_receiver_teacher(teacher, published["flowId"], employee_no="14004", name="扫描审核接收教师")
    try:
        instance_id, node_id = enter(receiver, published["flowId"])
        assert receiver.post(f"/api/student/node-instances/{node_id}/template/download").status_code == 200
        scan = receiver.post(
            f"/api/student/node-instances/{node_id}/scans",
            files={"file": ("安全责任书第1页.png", ONE_PIXEL_PNG, "image/png")},
        )
        assert scan.status_code == 200, scan.text
        submit(receiver, node_id, {"confirmed": True}, "teacher-scan-audit-submit-1")
        with get_connection() as connection:
            job = connection.execute(
                "SELECT id FROM audit_jobs WHERE node_instance_id=?", (node_id,)
            ).fetchone()
            assert job is not None
            connection.execute(
                "UPDATE audit_jobs SET status='running', claimed_at=?, attempt_count=1 WHERE id=?",
                (utc_now_iso(), job["id"]),
            )
        from app.repositories.audit_jobs import complete_audit_job
        complete_audit_job(job["id"], {"passed": True, "reason": "签名完整", "details": {}})
        with get_connection() as connection:
            assert connection.execute(
                "SELECT status FROM node_instances WHERE id=?", (node_id,)
            ).fetchone()["status"] == "approved"
            assert connection.execute(
                "SELECT status FROM flow_instances WHERE id=?", (instance_id,)
            ).fetchone()["status"] == "completed"
            assert connection.execute(
                """SELECT COUNT(*) FROM audit_logs
                   WHERE action='task.completed' AND entity_type='unified_task_event'"""
            ).fetchone()[0] == 1
    finally:
        receiver.close()


def test_unified_teacher_receiver_visual_audit_retries_then_errors(env) -> None:
    teacher, _, _ = env
    seed_model_card()
    config = {
        "nodes": [{
            "id": "confirmation-node", "kind": "confirmation",
            "title": "签署安全责任书", "requirement": "下载、签署并上传扫描件",
            "infoFields": [],
            "scanAuditEnabled": True, "scanAuditMode": "pass_fail",
            "scanAuditPrompt": "检查签名和日期是否完整",
            "auditModelCardId": "card-1",
        }],
        "edges": [],
    }
    published = publish_flow(
        teacher, config, name="教师接收扫描重试流程", template=("confirmation-node", "安全责任书.docx"),
    )
    receiver = add_receiver_teacher(teacher, published["flowId"], employee_no="14005", name="重试接收教师")
    try:
        instance_id, node_id = enter(receiver, published["flowId"])
        assert receiver.post(f"/api/student/node-instances/{node_id}/template/download").status_code == 200
        scan = receiver.post(
            f"/api/student/node-instances/{node_id}/scans",
            files={"file": ("安全责任书第1页.png", ONE_PIXEL_PNG, "image/png")},
        )
        assert scan.status_code == 200, scan.text
        submit(receiver, node_id, {"confirmed": True}, "teacher-scan-retry-submit-1")
        with get_connection() as connection:
            job = connection.execute(
                "SELECT id, max_retries FROM audit_jobs WHERE node_instance_id=?", (node_id,)
            ).fetchone()
            assert job["max_retries"] == 3
            job_id = job["id"]
        from app.repositories.audit_jobs import fail_audit_job
        for attempt in (1, 2, 3):
            with get_connection() as connection:
                connection.execute(
                    "UPDATE audit_jobs SET status='running', claimed_at=?, attempt_count=? WHERE id=?",
                    (utc_now_iso(), attempt, job_id),
                )
            fail_audit_job(job_id, "视觉模型超时", retry=True)
            with get_connection() as connection:
                row = connection.execute(
                    "SELECT status, next_attempt_at FROM audit_jobs WHERE id=?", (job_id,)
                ).fetchone()
                assert row["status"] == "pending"
                assert row["next_attempt_at"] > utc_now_iso()
                assert connection.execute(
                    "SELECT status FROM node_instances WHERE id=?", (node_id,)
                ).fetchone()["status"] == "reviewing"
        with get_connection() as connection:
            connection.execute(
                "UPDATE audit_jobs SET status='running', claimed_at=?, attempt_count=4 WHERE id=?",
                (utc_now_iso(), job_id),
            )
        fail_audit_job(job_id, "视觉模型超时", retry=True)
        with get_connection() as connection:
            assert connection.execute(
                "SELECT status FROM audit_jobs WHERE id=?", (job_id,)
            ).fetchone()["status"] == "failed"
            assert connection.execute(
                "SELECT status FROM node_instances WHERE id=?", (node_id,)
            ).fetchone()["status"] == "audit_error"
            assert connection.execute(
                "SELECT status FROM node_submissions WHERE node_instance_id=? ORDER BY attempt_no DESC LIMIT 1",
                (node_id,),
            ).fetchone()["status"] == "audit_error"
        retried = receiver.post(f"/api/student/node-instances/{node_id}/audit/retry")
        assert retried.status_code == 200, retried.text
        with get_connection() as connection:
            assert connection.execute(
                "SELECT status FROM audit_jobs WHERE id=?", (job_id,)
            ).fetchone()["status"] == "pending"
            assert connection.execute(
                "SELECT status FROM node_instances WHERE id=?", (node_id,)
            ).fetchone()["status"] == "reviewing"
            connection.execute(
                "UPDATE audit_jobs SET status='running', claimed_at=?, attempt_count=1 WHERE id=?",
                (utc_now_iso(), job_id),
            )
        from app.repositories.audit_jobs import complete_audit_job
        complete_audit_job(job_id, {"passed": True, "reason": "重试通过", "details": {}})
        with get_connection() as connection:
            assert connection.execute(
                "SELECT status FROM node_instances WHERE id=?", (node_id,)
            ).fetchone()["status"] == "approved"
            assert connection.execute(
                "SELECT status FROM flow_instances WHERE id=?", (instance_id,)
            ).fetchone()["status"] == "completed"
    finally:
        receiver.close()


def test_unified_teacher_receiver_can_upload_scans_and_submit(env) -> None:
    teacher, _, _ = env
    config = {
        "nodes": [{
            "id": "confirmation-node", "kind": "confirmation",
            "title": "签署安全责任书", "requirement": "下载、签署并上传扫描件",
            "infoFields": [],
        }],
        "edges": [],
    }
    published = publish_flow(
        teacher, config, name="教师接收扫描流程", template=("confirmation-node", "安全责任书.docx"),
    )
    receiver = add_receiver_teacher(teacher, published["flowId"], employee_no="14003", name="扫描接收教师")
    try:
        instance_id, node_id = enter(receiver, published["flowId"])
        assert receiver.post(f"/api/student/node-instances/{node_id}/template/download").status_code == 200
        scan = receiver.post(
            f"/api/student/node-instances/{node_id}/scans",
            files={"file": ("安全责任书第1页.png", ONE_PIXEL_PNG, "image/png")},
        )
        assert scan.status_code == 200, scan.text
        submit(receiver, node_id, {"confirmed": True}, "teacher-scan-submit-1")
        with get_connection() as connection:
            assert connection.execute(
                "SELECT status FROM node_instances WHERE id=?", (node_id,)
            ).fetchone()["status"] == "approved"
            assert connection.execute(
                "SELECT status FROM flow_instances WHERE id=?", (instance_id,)
            ).fetchone()["status"] == "completed"
            assert connection.execute(
                "SELECT submission_id FROM receiver_uploaded_files WHERE id=?", (scan.json()["fileId"],)
            ).fetchone()["submission_id"] is not None
        export = teacher.get(
            f"/api/workflow-admin/versions/{published['flowVersionId']}/nodes/confirmation-node/submissions/export"
        )
        assert export.status_code == 200, export.text
        sheet = load_workbook(BytesIO(export.content)).active
        values = [cell.value for row in sheet.iter_rows() for cell in row]
        assert "扫描接收教师" in values
        assert "安全责任书第1页.jpg" in values
    finally:
        receiver.close()


def test_unified_scan_audit_submission_creates_review_job(env) -> None:
    teacher, student, _ = env
    seed_model_card()
    config = {
        "nodes": [{
            "id": "confirmation-node",
            "kind": "confirmation",
            "title": "签署安全责任书",
            "requirement": "下载、签署并上传扫描件",
            "infoFields": [],
            "scanAuditEnabled": True,
            "scanAuditMode": "pass_fail",
            "scanAuditPrompt": "检查签名和日期是否完整",
            "auditModelCardId": "card-1",
        }],
        "edges": [],
    }
    published = publish_flow(
        teacher, config, name="扫描审核流程", template=("confirmation-node", "安全责任书.docx"),
    )
    _, node_id = enter(student, published["flowId"])
    downloaded = student.post(f"/api/student/node-instances/{node_id}/template/download")
    assert downloaded.status_code == 200, downloaded.text
    scan = student.post(
        f"/api/student/node-instances/{node_id}/scans",
        files={"file": ("安全责任书第1页.png", ONE_PIXEL_PNG, "image/png")},
    )
    assert scan.status_code == 200, scan.text

    submit(student, node_id, {"confirmed": True}, "scan-submit-1")
    with get_connection() as connection:
        submission = connection.execute(
            "SELECT id, status, payload_snapshot FROM node_submissions WHERE node_instance_id=?",
            (node_id,),
        ).fetchone()
        assert submission["status"] == "reviewing"
        assert connection.execute(
            "SELECT status FROM node_instances WHERE id=?", (node_id,)
        ).fetchone()["status"] == "reviewing"
        job = connection.execute(
            "SELECT script_id, step_index, status FROM audit_jobs WHERE node_instance_id=?",
            (node_id,),
        ).fetchone()
        assert job is not None
        assert job["script_id"] == "image-visual-audit"
        assert job["step_index"] == 0
        assert job["status"] == "pending"
        assert connection.execute(
            "SELECT submission_id FROM student_uploaded_files WHERE id=?", (scan.json()["fileId"],)
        ).fetchone()["submission_id"] == submission["id"]
        import json
        assert json.loads(submission["payload_snapshot"])["scans"][0]["fileId"] == scan.json()["fileId"]


def test_unified_scan_audit_worker_completion_emits_task_completed(env) -> None:
    teacher, student, _ = env
    seed_model_card()
    config = {
        "nodes": [{
            "id": "confirmation-node",
            "kind": "confirmation",
            "title": "签署安全责任书",
            "requirement": "下载、签署并上传扫描件",
            "infoFields": [],
            "scanAuditEnabled": True,
            "scanAuditMode": "pass_fail",
            "scanAuditPrompt": "检查签名和日期是否完整",
            "auditModelCardId": "card-1",
        }],
        "edges": [],
    }
    published = publish_flow(
        teacher, config, name="扫描审核完成流程", template=("confirmation-node", "安全责任书.docx"),
    )
    instance_id, node_id = enter(student, published["flowId"])
    assert student.post(f"/api/student/node-instances/{node_id}/template/download").status_code == 200
    scan = student.post(
        f"/api/student/node-instances/{node_id}/scans",
        files={"file": ("安全责任书第1页.png", ONE_PIXEL_PNG, "image/png")},
    )
    assert scan.status_code == 200, scan.text
    submit(student, node_id, {"confirmed": True}, "scan-worker-submit-1")

    with get_connection() as connection:
        job = connection.execute(
            "SELECT id FROM audit_jobs WHERE node_instance_id=?", (node_id,)
        ).fetchone()
        assert job is not None
        connection.execute(
            "UPDATE audit_jobs SET status='running', claimed_at=?, attempt_count=1 WHERE id=?",
            (utc_now_iso(), job["id"]),
        )

    from app.repositories.audit_jobs import complete_audit_job
    complete_audit_job(job["id"], {"passed": True, "reason": "签名完整", "details": {}})

    with get_connection() as connection:
        assert connection.execute(
            "SELECT status FROM node_instances WHERE id=?", (node_id,)
        ).fetchone()["status"] == "approved"
        assert connection.execute(
            "SELECT status FROM flow_instances WHERE id=?", (instance_id,)
        ).fetchone()["status"] == "completed"
        assert connection.execute(
            """SELECT COUNT(*) FROM audit_logs
               WHERE action='task.completed' AND entity_type='unified_task_event'"""
        ).fetchone()[0] == 1


def test_unified_scan_filename_mismatch_is_rejected_before_submission(env) -> None:
    teacher, student, _ = env
    seed_model_card()
    config = {
        "nodes": [{
            "id": "confirmation-node",
            "kind": "confirmation",
            "title": "签署安全责任书",
            "requirement": "下载、签署并上传扫描件",
            "infoFields": [],
            "scanAuditEnabled": True,
            "scanAuditMode": "pass_fail",
            "scanAuditPrompt": "检查签名和日期是否完整",
            "auditModelCardId": "card-1",
        }],
        "edges": [],
    }
    published = publish_flow(
        teacher, config, name="扫描命名流程", template=("confirmation-node", "安全责任书.docx"),
    )
    _, node_id = enter(student, published["flowId"])
    assert student.post(f"/api/student/node-instances/{node_id}/template/download").status_code == 200
    scan = student.post(
        f"/api/student/node-instances/{node_id}/scans",
        files={"file": ("安全责任书第1页.png", ONE_PIXEL_PNG, "image/png")},
    )
    assert scan.status_code == 200, scan.text
    with sqlite3.connect(settings.database_path) as connection:
        connection.execute(
            "UPDATE student_uploaded_files SET original_name='错误名称.png' WHERE id=?",
            (scan.json()["fileId"],),
        )
        connection.commit()

    response = student.post(
        f"/api/student/node-instances/{node_id}/submit",
        json={"payload": {"confirmed": True}, "idempotencyKey": "bad-scan-name"},
    )
    assert response.status_code == 409, response.text
    with get_connection() as connection:
        assert connection.execute(
            "SELECT COUNT(*) FROM node_submissions WHERE node_instance_id=?", (node_id,)
        ).fetchone()[0] == 0
        assert connection.execute(
            "SELECT COUNT(*) FROM audit_jobs WHERE node_instance_id=?", (node_id,)
        ).fetchone()[0] == 0
