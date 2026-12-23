from datetime import timedelta
from hashlib import sha256

from fastapi.testclient import TestClient
import pytest

from app.core.config import SuperAdminConfig, settings
from app.api.routes import auth
from app.core.database import get_connection, initialize_database
from app.main import app
from app.repositories import database_admin
from app.services.security import create_session, create_teacher_session, hash_password, utc_now, utc_now_iso
from tests.teacher_auth_helpers import login_teacher, provision_teacher


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(auth, "_login_attempts", {})
    monkeypatch.setattr(settings, "database_path", str(tmp_path / "legacy.db"))
    monkeypatch.setattr(settings, "storage_root", str(tmp_path))
    monkeypatch.setattr(settings, "session_cookie_secure", False)
    monkeypatch.setattr(settings, "unified_identity_read", False)
    monkeypatch.setattr(settings, "unified_identity_write", False)
    monkeypatch.setattr(settings, "super_admins", [
        SuperAdminConfig(name="管理员", account="00100", password="AdminPass1"),
    ])
    # A deployed database already has this table and can have active old sessions.
    with get_connection() as db:
        db.execute("""
            CREATE TABLE teacher_sessions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                teacher_account_id INTEGER NOT NULL REFERENCES teacher_accounts(id) ON DELETE CASCADE,
                token_hash TEXT NOT NULL UNIQUE, expires_at TEXT NOT NULL, created_at TEXT NOT NULL
            )
        """)
    initialize_database()
    provision_teacher(employee_no="00017", name="同名用户", password="TeacherPass1")
    now = utc_now_iso()
    with get_connection() as db:
        db.execute("""
            INSERT INTO student_accounts
                (student_no, name, password_hash, must_change_password, created_at, updated_at)
            VALUES ('00017', '同名用户', ?, 1, ?, ?)
        """, (hash_password("123"), now, now))
    yield TestClient(app)


def login(client, name, identifier, password, **options):
    return client.post("/api/auth/account-login", json={
        "name": name, "identifier": identifier, "password": password, **options,
    })


def test_login_uses_legacy_credentials_and_replaces_previous_browser_session(client):
    admin = login(client, "管理员", "00100", "AdminPass1")
    assert admin.status_code == 200
    assert admin.json()["systemRole"] == "system_admin"
    assert "database.manage" in admin.json()["capabilities"]
    assert client.get("/api/admin/users").status_code == 200
    old_admin_session = client.cookies["teacher_session"]

    student = login(client, " 同名用户 ", " 00017 ", "123")
    assert student.status_code == 200
    assert student.json()["accountType"] == "student"
    assert student.json()["studentNo"] == "00017"
    assert set(student.json()["restrictedActions"]) == {
        "change_password_required", "phone_binding_required",
    }
    assert not client.cookies.get("teacher_session")
    assert client.get("/api/auth/account-session").json() == student.json()
    with TestClient(app) as previous_browser:
        previous_browser.cookies.set("teacher_session", old_admin_session)
        assert previous_browser.get("/api/auth/teacher/me").status_code == 401
    assert client.get("/api/admin/users").status_code in {401, 403}
    assert client.delete("/api/auth/account-session").status_code == 204
    assert client.get("/api/auth/student/me").status_code == 401


def test_login_prompts_only_when_both_credentials_are_verified(client):
    assert login(client, "同名用户", "00017", "TeacherPass1").json()["accountType"] == "teacher"
    with get_connection() as db:
        db.execute("UPDATE student_accounts SET password_hash=?", (hash_password("TeacherPass1"),))
    assert client.delete("/api/auth/account-session").status_code == 204
    ambiguous = login(client, "同名用户", "00017", "TeacherPass1")
    assert ambiguous.status_code == 409
    assert ambiguous.json()["detail"]["code"] == "ACCOUNT_SELECTION_REQUIRED"
    assert {item["choice"] for item in ambiguous.json()["detail"]["candidates"]} == {"student", "teacher"}
    assert "set-cookie" not in ambiguous.headers
    assert login(client, "同名用户", "00017", "bad", credentialChoice="teacher").status_code == 401
    chosen = login(client, "同名用户", "00017", "TeacherPass1", credentialChoice="teacher")
    assert chosen.status_code == 200
    assert chosen.json()["systemRole"] == "user"
    assert client.get("/api/admin/users").status_code == 403


def test_workspace_templates_reuse_the_active_account_without_granting_management(client, monkeypatch):
    from app.api.routes import unified_identity

    monkeypatch.setattr(unified_identity, "list_blueprints", lambda include_inactive: [{"includesInactive": include_inactive}])
    path = "/api/workspace/templates"
    assert client.get(path).status_code == 401
    assert login(client, "管理员", "00100", "AdminPass1").status_code == 200
    assert client.get(path).json() == [{"includesInactive": True}]
    assert login(client, "同名用户", "00017", "123").status_code == 200
    assert client.get(path).status_code == 403

    with get_connection() as db:
        db.execute("UPDATE student_accounts SET must_change_password=0, phone='13800000000'")
    assert client.get("/api/auth/account-session").json()["accountType"] == "student"
    response = client.get(path)
    assert response.json() == [{"includesInactive": False}]
    assert response.headers["Cache-Control"] == "no-store"
    assert client.get("/api/workspace/flows").json() == []
    assert client.get("/api/workflows").status_code == 401


def test_student_unified_account_can_own_academic_flows(client, monkeypatch):
    monkeypatch.setattr(settings, "unified_identity_read", True)
    monkeypatch.setattr(settings, "unified_identity_write", True)
    with get_connection() as db:
        db.execute("UPDATE student_accounts SET must_change_password=0, phone='13800000000'")
    assert login(client, "同名用户", "00017", "123").status_code == 200
    listed = client.get("/api/workflows")
    assert listed.status_code == 200
    created = client.post("/api/workflows", json={"name": "学生自己的流程", "description": "统一工作台"})
    assert created.status_code == 201, created.text
    flow_id = created.json()["id"]
    assert any(item["id"] == flow_id for item in listed.json()) is False
    assert any(item["id"] == flow_id for item in client.get("/api/workflows").json())
    assert client.get("/api/workflow-groups").status_code == 200
    assert client.get(f"/api/flow-imports/by-flow/{flow_id}").status_code == 200
    assert client.get(f"/api/workflows/{flow_id}/roster").status_code == 200
    assert client.get("/api/workflow-admin/export-jobs").json() == []
    group = client.post("/api/workflow-groups", json={"name": "我的分组"})
    assert group.status_code == 201, group.text
    group_id = group.json()["id"]
    assert client.put(f"/api/workflows/{flow_id}/group", json={"groupId": group_id}).json()["groupId"] == group_id
    assert client.get("/api/admin/users").status_code in {401, 403}

    student = client.get("/api/auth/account-session").json()
    assert student["userId"].startswith("u_")
    client.cookies.delete("moyin_user_session")
    restored = client.get("/api/auth/account-session")
    assert restored.json() == student
    assert client.cookies.get("moyin_user_session")
    assert client.get("/api/me").json()["userId"] == student["userId"]

    teachers = client.get(f"/api/workflows/{flow_id}/roster/teachers", params={"query": "00017"})
    roster = client.post(f"/api/workflows/{flow_id}/roster/teachers", json={"teacherIds": [teachers.json()["items"][0]["id"]]})
    assert roster.status_code == 200, roster.text
    config = {
        "nodes": [
            {"id": "notice", "kind": "announcement", "title": "公告", "requirement": "请阅读"},
            {"id": "confirm", "kind": "confirmation", "title": "确认", "requirement": "请确认"},
        ],
        "edges": [{"id": "next", "source": "notice", "target": "confirm"}],
    }
    assert client.put(f"/api/workflows/{flow_id}/draft", json={"config": config}).status_code == 200
    published = client.post(f"/api/workflows/{flow_id}/publish")
    assert published.status_code == 201, published.text
    version_id = published.json()["flowVersionId"]
    progress = client.get(f"/api/workflow-admin/versions/{version_id}/progress")
    assert progress.status_code == 200, progress.text
    assert [(row["studentNo"], row["status"]) for row in progress.json()["students"]] == [("00017", "not_entered")]

    teacher = login(client, "同名用户", "00017", "TeacherPass1")
    assert teacher.status_code == 200, teacher.text
    assert teacher.json()["userId"] != student["userId"]
    assert teacher.json()["systemRole"] == "user"
    assert client.get("/api/auth/account-session").json() == teacher.json()
    assert client.get(f"/api/workflows/{flow_id}/roster").status_code == 404
    assert client.get(f"/api/workflow-admin/versions/{version_id}/progress").status_code == 404
    assert client.get("/api/workflow-groups").json() == []
    assert client.get("/api/workflow-admin/export-jobs").json() == []

    received = client.get("/api/workflow-runtime/flows")
    assert received.status_code == 200, received.text
    assert [item["flowId"] for item in received.json()] == [flow_id]
    entered = client.post(f"/api/workflow-runtime/flows/{flow_id}/enter")
    assert entered.status_code == 200, entered.text
    instance = entered.json()
    instance_id = instance["id"]
    assert client.post(f"/api/workflow-runtime/flows/{flow_id}/enter").json()["id"] == instance_id
    notice, confirm = instance["nodeInstances"]
    node_id = confirm["id"]
    submit_url = f"/api/workflow-runtime/node-instances/{node_id}/submit"
    submit = {"payload": {"confirmed": True}, "idempotencyKey": "bound-confirm-test"}
    assert client.post(submit_url, json=submit).status_code == 409
    notice_result = client.post(f"/api/workflow-runtime/node-instances/{notice['id']}/submit",
                                json={"payload": {}, "idempotencyKey": "bound-notice-test"})
    assert notice_result.status_code == 200, notice_result.text
    assert notice_result.json()["nodeInstances"][1]["status"] == "available"
    result = client.post(submit_url, json=submit)
    assert result.status_code == 200, result.text
    assert result.json()["status"] == "completed"
    assert client.post(submit_url, json=submit).status_code == 200
    with get_connection() as db:
        assert db.execute("SELECT COUNT(*) FROM node_submissions WHERE node_instance_id=?", (node_id,)).fetchone()[0] == 1

    with TestClient(app) as receiver:
        receiver.cookies.set("moyin_user_session", client.cookies["moyin_user_session"])
        client.cookies.clear()
        assert login(client, "同名用户", "00017", "123").status_code == 200
        assert client.get(f"/api/workflow-runtime/flow-instances/{instance_id}").status_code == 404
        progress = client.get(f"/api/workflow-admin/versions/{version_id}/progress").json()
        assert progress["students"][0]["status"] == "completed"
        assert progress["students"][0]["approvedCount"] == 2
        detail = client.get(f"/api/workflow-admin/node-instances/{node_id}/submission-detail")
        assert detail.status_code == 200, detail.text
        assert detail.json()["submission"] == {"confirmed": True}
        entry_id = roster.json()["entries"][0]["id"]
        assert client.delete(f"/api/workflows/{flow_id}/roster/{entry_id}").status_code == 200
        assert receiver.get("/api/workflow-runtime/flows").json() == []
        assert receiver.get(f"/api/workflow-runtime/flow-instances/{instance_id}").status_code == 404
        assert receiver.post(submit_url, json=submit).status_code == 404
        assert client.get(f"/api/workflow-admin/node-instances/{node_id}/submission-detail").status_code == 404


def test_unified_user_context_contains_identity_generation_and_membership(client, monkeypatch):
    from app.repositories import organizations

    monkeypatch.setattr(settings, "unified_identity_read", True)
    monkeypatch.setattr(settings, "unified_identity_write", True)
    monkeypatch.setattr(settings, "unified_task_visibility", True)
    with get_connection() as db:
        db.execute("UPDATE student_accounts SET must_change_password=0, phone='13800000000'")
    login_response = login(client, "同名用户", "00017", "123")
    assert login_response.status_code == 200
    expected_membership = {
        "organizationRevision": 7,
        "directIds": ["org-test"],
        "ancestorIds": ["org-root", "org-test"],
    }
    monkeypatch.setattr(organizations, "scope", lambda user_id, generation: expected_membership)

    response = client.get("/api/me")

    assert response.status_code == 200, response.text
    context = response.json()
    assert context["userId"].startswith("u_")
    assert context["userGeneration"].startswith("g_")
    assert context["accountType"] == "student"
    assert context["accountId"] > 0
    assert len(context["accountGeneration"]) == 24
    assert context["organizationMemberships"] == ["org-test"]
    assert context["organizationRevision"] == 7
    assert isinstance(context["capabilities"], list)


def test_unified_workflow_runtime_runs_a_form_for_a_teacher_receiver(client, monkeypatch):
    monkeypatch.setattr(settings, "unified_identity_read", True)
    monkeypatch.setattr(settings, "unified_identity_write", True)
    login_teacher(client, employee_no="00017", name="同名用户", password="TeacherPass1")

    flow = client.post("/api/workflows", json={"name": "统一表单流程"}).json()
    config = {
        "nodes": [{
            "id": "form-1", "kind": "form", "title": "基本信息",
            "requirement": "请填写姓名", "infoFields": ["姓名"], "autoApprove": True,
        }],
        "edges": [],
    }
    assert client.put(f"/api/workflows/{flow['id']}/draft", json={"config": config}).status_code == 200
    candidates = client.get(f"/api/workflows/{flow['id']}/roster/teachers", params={"query": "00017"})
    assert candidates.status_code == 200, candidates.text
    assigned = client.post(f"/api/workflows/{flow['id']}/roster/teachers", json={
        "teacherIds": [candidates.json()["items"][0]["id"]],
    })
    assert assigned.status_code == 200, assigned.text
    published = client.post(f"/api/workflows/{flow['id']}/publish")
    assert published.status_code == 201, published.text

    entered = client.post(f"/api/workflow-runtime/flows/{flow['id']}/enter")

    assert entered.status_code == 200, entered.text
    node = entered.json()["nodeInstances"][0]
    submitted = client.post(f"/api/workflow-runtime/node-instances/{node['id']}/submit", json={
        "payload": {"姓名": "统一用户"}, "idempotencyKey": "unified-form-submit",
    })
    assert submitted.status_code == 200, submitted.text
    assert submitted.json()["nodeInstances"][0]["submission"] == {"姓名": "统一用户"}
    assert submitted.json()["status"] == "completed"
    with get_connection() as db:
        events = [row[0] for row in db.execute(
            "SELECT action FROM audit_logs WHERE entity_type='unified_task_event' ORDER BY id"
        )]
    assert events[-2:] == ["task.submitted", "task.completed"]


def test_historical_flow_publisher_is_backfilled_without_changing_its_id(client, monkeypatch):
    from app.repositories.workflows import create_flow

    with get_connection() as db:
        teacher_id = db.execute("SELECT id FROM teacher_accounts WHERE employee_no='00017'").fetchone()[0]
        db.execute("UPDATE student_accounts SET must_change_password=0, phone='13800000000'")
    flow = create_flow("历史流程", "", teacher_id)
    with get_connection() as db:
        old = db.execute("SELECT * FROM flows WHERE id=?", (flow["id"],)).fetchone()
        assert old["publisher_user_id"] is None

    monkeypatch.setattr(settings, "unified_identity_read", True)
    monkeypatch.setattr(settings, "unified_identity_write", True)
    teacher = login(client, "同名用户", "00017", "TeacherPass1").json()
    with get_connection() as db:
        mapped = db.execute("SELECT * FROM flows WHERE id=?", (flow["id"],)).fetchone()
        assert (mapped["publisher_user_id"], mapped["publisher_user_generation"]) == (
            teacher["userId"], teacher["userGeneration"],
        )
        assert all(mapped[key] == old[key] for key in ("id", "owner_id", "updated_at", "draft_config"))

    config = {"nodes": [{"id": "confirm", "kind": "confirmation", "title": "确认", "requirement": "请确认"}], "edges": []}
    assert client.put(f"/api/workflows/{flow['id']}/draft", json={"config": config}).status_code == 200
    assert client.post(f"/api/workflows/{flow['id']}/roster/import", json={
        "sourceFileName": "名单.xlsx", "entries": [{"studentNo": "00017", "name": "同名用户"}],
    }).status_code == 200
    assert client.post(f"/api/workflows/{flow['id']}/publish").status_code == 201

    assert login(client, "同名用户", "00017", "123").status_code == 200
    legacy = client.post(f"/api/student/flows/{flow['id']}/enter")
    assert legacy.status_code == 200, legacy.text
    client.cookies.delete("oa_session")
    assert client.get("/api/workflow-runtime/flows").json()[0]["instanceId"] == legacy.json()["id"]
    unified = client.post(f"/api/workflow-runtime/flows/{flow['id']}/enter")
    assert unified.status_code == 200, unified.text
    assert unified.json()["id"] == legacy.json()["id"]


@pytest.mark.parametrize("method", ["legacy_unknown", "bot_sso"])
def test_only_password_sessions_can_manage_system(client, method):
    with get_connection() as db:
        account_id = db.execute("SELECT id FROM teacher_accounts WHERE employee_no='00100'").fetchone()[0]
    if method == "legacy_unknown":
        # This is the insert shape used by the pre-migration backend.
        token = "previous-teacher-session-fixture"
        with get_connection() as db:
            db.execute("""
                INSERT INTO teacher_sessions (teacher_account_id, token_hash, expires_at, created_at)
                VALUES (?, ?, ?, ?)
            """, (account_id, sha256(token.encode()).hexdigest(),
                  (utc_now() + timedelta(hours=1)).isoformat(), utc_now_iso()))
    else:
        token = create_teacher_session(account_id, auth_method=method)
    client.cookies.set("teacher_session", token)
    assert client.get("/api/auth/teacher/me").status_code == 200
    session = client.get("/api/auth/account-session").json()
    assert session["systemRole"] == "system_admin"
    assert session["capabilities"] == []
    assert "admin_password_required" in session["restrictedActions"]
    assert client.get("/api/admin/database/tables").status_code == 403


def test_two_legacy_cookies_need_selection_and_cannot_lend_admin_access(client):
    assert login(client, "管理员", "00100", "AdminPass1").status_code == 200
    with get_connection() as db:
        student_id = db.execute("SELECT id FROM student_accounts WHERE student_no='00017'").fetchone()[0]
    client.cookies.set("oa_session", create_session(student_id))
    assert client.get("/api/auth/account-session").status_code == 409
    assert client.get("/api/admin/database/tables").status_code == 403

    assert login(client, "管理员", "00100", "AdminPass1").status_code == 200
    assert client.get("/api/admin/database/tables").status_code == 200
    assert client.get("/api/auth/student/me").status_code == 401


def test_login_does_not_echo_password_and_requires_same_origin_from_browsers(client):
    password = "SecretFixture" * 20
    malformed = login(client, "管理员", "00100", password)
    assert malformed.status_code == 422
    assert password not in malformed.text
    assert malformed.headers["Cache-Control"] == "no-store"
    response = client.post("/api/auth/account-login", json={
        "name": "管理员", "identifier": "00100", "password": "AdminPass1",
    }, headers={"Origin": "https://external.invalid", "Sec-Fetch-Site": "cross-site"})
    assert response.status_code == 403
    assert "set-cookie" not in response.headers


def test_database_editor_protects_admin_and_private_content(client, monkeypatch):
    admin = login(client, "管理员", "00100", "AdminPass1").json()
    monkeypatch.setattr(database_admin, "_backup_database", lambda: None)
    prefix = "/api/admin/database/tables"
    for changes in [{"status": "disabled"}, {"employee_no": "10999"}, {"role": "teacher"}]:
        response = client.patch(prefix + "/teacher_accounts/rows", json={
            "key": {"id": admin["id"]}, "changes": changes, "reason": "test",
        })
        assert response.status_code == 422
    for table in ("teacher_drive_files", "memory_fill_operations", "audit_manual_feedback_context"):
        assert client.get(f"{prefix}/{table}/rows").status_code == 404
    schema = client.get(prefix + "/node_submissions/schema").json()
    assert next(column for column in schema["columns"] if column["name"] == "payload_snapshot")["sensitive"]
