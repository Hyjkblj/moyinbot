"""U5 dual-account acceptance for unified workflow handling.

The suite runs against an isolated temporary SQLite database with synthetic
accounts and flows. It never reads real student data. The optional real-model
probe is disabled unless MOYIN_ACCEPTANCE_REAL_MODEL=1 is set.
"""

import asyncio
import os

import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.core.database import get_connection
from app.main import app
from app.services import assistant_llm
from app.services.security import create_student_session
from tests.test_unified_review_steps import (
    add_receiver_teacher,
    approve,
    enter,
    env,  # noqa: F401 - pytest fixture imported from the shared test module
    manual_review_detail,
    publish_flow,
    reject,
    submit,
    upload_file,
)


def instance_nodes(client: TestClient, instance_id: str) -> dict[str, dict]:
    response = client.get(f"/api/student/flow-instances/{instance_id}")
    assert response.status_code == 200, response.text
    return {node["nodeKey"]: node for node in response.json()["nodeInstances"]}


def withdraw(client: TestClient, node_id: str, key: str) -> None:
    response = client.post(
        f"/api/student/node-instances/{node_id}/withdraw",
        headers={"Idempotency-Key": key},
    )
    assert response.status_code == 200, response.text


def u5_flow_config() -> dict:
    return {
        "nodes": [
            {
                "id": "form-node", "kind": "form", "title": "基本信息",
                "infoFields": [{"id": "name", "label": "姓名", "type": "text", "required": True}],
            },
            {
                "id": "branch-node", "kind": "branch", "title": "选择方向",
                "branches": [{"id": "a", "label": "方向 A"}, {"id": "b", "label": "方向 B"}],
            },
            {
                "id": "file-node", "kind": "file", "title": "材料审核",
                "requirement": "上传材料", "infoFields": [], "fileExtensions": "pdf",
                "autoApprove": False,
                "fileReviewSteps": [{"id": "manual-1", "kind": "manual"}],
            },
            {
                "id": "confirm-node", "kind": "confirmation", "title": "确认完成",
                "requirement": "请确认材料无误", "infoFields": [],
            },
        ],
        "edges": [
            {"source": "form-node", "targetPort": "top", "target": "branch-node"},
            {"source": "branch-node", "sourcePort": "branch:a", "targetPort": "top", "target": "file-node"},
            {"source": "branch-node", "sourcePort": "branch:b", "targetPort": "top", "target": "file-node"},
            {"source": "file-node", "target": "confirm-node"},
        ],
    }


def student_account_id(student_no: str = "20260091") -> int:
    with get_connection() as connection:
        return int(connection.execute(
            "SELECT id FROM student_accounts WHERE student_no=?", (student_no,)
        ).fetchone()["id"])


def legacy_student_client(account_id: int) -> TestClient:
    client = TestClient(app, base_url="https://testserver")
    with get_connection() as connection:
        token = create_student_session(connection, account_id)
    client.cookies.set("oa_session", token)
    return client


def test_u5_dual_account_chain_withdrawal_legacy_and_revocation(env) -> None:  # noqa: F811
    teacher, student, _ = env
    published = publish_flow(teacher, u5_flow_config(), name="U5 双账号验收流程")
    flow_id = published["flowId"]

    # Student: form -> branch -> file review, with a rejected attempt and a withdraw.
    student_instance, _ = enter(student, flow_id)
    nodes = instance_nodes(student, student_instance)
    submit(student, nodes["form-node"]["id"], {"name": "审核学生"}, "u5-form-1")
    submit(student, nodes["branch-node"]["id"], {"branchId": "a"}, "u5-branch-1")
    first = upload_file(student, nodes["file-node"]["id"])
    submit(student, nodes["file-node"]["id"], {"file": {"fileId": first["fileId"]}}, "u5-file-1")
    detail = manual_review_detail(teacher, nodes["file-node"]["id"])
    reject(teacher, nodes["file-node"]["id"], detail, "u5-reject-1")

    second = upload_file(student, nodes["file-node"]["id"], content=b"pdf-content-v2")
    submit(student, nodes["file-node"]["id"], {"file": {"fileId": second["fileId"]}}, "u5-file-2")
    detail = manual_review_detail(teacher, nodes["file-node"]["id"])
    approve(teacher, nodes["file-node"]["id"], detail, "u5-approve-1")
    nodes = instance_nodes(student, student_instance)
    assert nodes["file-node"]["status"] == "approved"
    assert nodes["confirm-node"]["status"] == "available"

    withdraw(student, nodes["file-node"]["id"], "u5-withdraw-1")
    nodes = instance_nodes(student, student_instance)
    assert nodes["file-node"]["status"] == "available"
    old_download = student.get(f"/api/student/files/{second['fileId']}/download")
    assert old_download.status_code == 404, old_download.text

    third = upload_file(student, nodes["file-node"]["id"], content=b"pdf-content-v3")
    submit(student, nodes["file-node"]["id"], {"file": {"fileId": third["fileId"]}}, "u5-file-3")
    detail = manual_review_detail(teacher, nodes["file-node"]["id"])
    approve(teacher, nodes["file-node"]["id"], detail, "u5-approve-2")
    nodes = instance_nodes(student, student_instance)
    submit(student, nodes["confirm-node"]["id"], {"confirmed": True}, "u5-confirm-1")
    assert instance_nodes(student, student_instance)["confirm-node"]["status"] == "approved"
    assert student.get(f"/api/student/flow-instances/{student_instance}").json()["status"] == "completed"

    # Teacher receiver: the same flow through a unified teacher account.
    receiver = add_receiver_teacher(teacher, flow_id)
    try:
        receiver_instance, _ = enter(receiver, flow_id)
        receiver_nodes = instance_nodes(receiver, receiver_instance)
        submit(receiver, receiver_nodes["form-node"]["id"], {"name": "接收教师"}, "u5-teacher-form-1")
        submit(receiver, receiver_nodes["branch-node"]["id"], {"branchId": "a"}, "u5-teacher-branch-1")
        receiver_file = upload_file(receiver, receiver_nodes["file-node"]["id"])
        submit(
            receiver, receiver_nodes["file-node"]["id"],
            {"file": {"fileId": receiver_file["fileId"]}}, "u5-teacher-file-1",
        )
        receiver_detail = manual_review_detail(teacher, receiver_nodes["file-node"]["id"])
        approve(teacher, receiver_nodes["file-node"]["id"], receiver_detail, "u5-teacher-approve-1")
        receiver_nodes = instance_nodes(receiver, receiver_instance)
        submit(
            receiver, receiver_nodes["confirm-node"]["id"],
            {"confirmed": True}, "u5-teacher-confirm-1",
        )
        assert receiver.get(
            f"/api/student/flow-instances/{receiver_instance}"
        ).json()["status"] == "completed"
    finally:
        receiver.close()

    # Legacy student entry observes the same completed instance.
    legacy = legacy_student_client(student_account_id())
    try:
        legacy_instance = legacy.get(f"/api/student/flow-instances/{student_instance}")
        assert legacy_instance.status_code == 200, legacy_instance.text
        assert legacy_instance.json()["status"] == "completed"
    finally:
        legacy.close()

    with get_connection() as connection:
        completed = connection.execute(
            """SELECT COUNT(*) FROM audit_logs
               WHERE action='task.completed' AND entity_type='unified_task_event'"""
        ).fetchone()[0]
        assert completed >= 2
        student_user_id = connection.execute(
            "SELECT user_id FROM student_accounts WHERE student_no=?",
            ("20260091",),
        ).fetchone()["user_id"]
        entry = connection.execute(
            """SELECT id FROM flow_roster_entries
               WHERE flow_id=? AND receiver_user_id=? AND status='active'""",
            (flow_id, student_user_id),
        ).fetchone()
        assert entry is not None
    revoked = teacher.post(
        f"/api/workflows/{flow_id}/roster/revoke",
        json={"entryIds": [entry["id"]]},
    )
    assert revoked.status_code == 200, revoked.text

    assert student.get(f"/api/student/flow-instances/{student_instance}").status_code == 404
    assert student.get(f"/api/student/files/{third['fileId']}/download").status_code == 404
    review = teacher.get(f"/api/workflow-admin/node-instances/{nodes['file-node']['id']}/manual-review")
    assert review.status_code in {403, 404}, review.text
    legacy = legacy_student_client(student_account_id())
    try:
        denied = legacy.get(f"/api/student/flow-instances/{student_instance}")
        assert denied.status_code in {403, 404}, denied.text
    finally:
        legacy.close()
    with get_connection() as connection:
        assert connection.execute(
            """SELECT COUNT(*) FROM audit_logs
               WHERE action='task.access_revoked' AND entity_type='unified_task_event'"""
        ).fetchone()[0] >= 1


def test_u5_deadline_boundary_blocks_submission(env) -> None:  # noqa: F811
    teacher, student, _ = env
    config = {
        "nodes": [{
            "id": "form-node", "kind": "form", "title": "截止测试",
            "infoFields": [{"id": "name", "label": "姓名", "type": "text", "required": True}],
            "deadlineAt": "2020-01-01T00:00:00+00:00",
        }],
        "edges": [],
    }
    published = publish_flow(teacher, config, name="U5 截止边界流程")
    instance_id, _ = enter(student, published["flowId"])
    nodes = instance_nodes(student, instance_id)
    response = student.post(
        f"/api/student/node-instances/{nodes['form-node']['id']}/submit",
        json={"payload": {"name": "审核学生"}, "idempotencyKey": "u5-deadline-1"},
    )
    assert response.status_code in {409, 422}, response.text


@pytest.mark.skipif(
    os.environ.get("MOYIN_ACCEPTANCE_REAL_MODEL") != "1",
    reason="set MOYIN_ACCEPTANCE_REAL_MODEL=1 to call the configured model",
)
def test_u5_configured_model_is_reachable(monkeypatch) -> None:
    if not (settings.assistant_chat_api_key and settings.assistant_chat_model):
        pytest.skip("assistant chat model is not configured")
    monkeypatch.setattr(settings, "assistant_chat_enabled", True)
    result = asyncio.run(assistant_llm.complete([
        {"role": "system", "content": "只返回 JSON，不要输出其他内容。"},
        {"role": "user", "content": "请返回 {\"answer\":\"ok\",\"citationIds\":[],\"actionIds\":[]}"},
    ]))
    assert result["answer"].strip()
