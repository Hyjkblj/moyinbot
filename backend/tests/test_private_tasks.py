"""Private task HTTP, authorization and SQLite compatibility regressions."""

from contextlib import closing, contextmanager
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.router import api_router
from app.core import private_task_migration, task_visibility_migration
from app.core.config import SuperAdminConfig, settings
from app.core.database import get_connection, initialize_database
from app.core.extension_state import shutdown_existing
from app.repositories import database_admin, user_deletion
from app.repositories.workflows import canonical_json
from app.services.security import create_student_session, create_teacher_session, utc_now_iso


@pytest.fixture
def storage(monkeypatch, tmp_path):
    path = str(tmp_path / "private-test.db")
    monkeypatch.setenv("DATABASE_PATH", path)
    monkeypatch.setattr(settings, "database_path", path)
    monkeypatch.setattr(settings, "super_admins", [
        SuperAdminConfig(name="测试管理员", account="91000", password="Isolated-fixture-password"),
    ])
    monkeypatch.setattr(settings, "unified_identity_read", True)
    monkeypatch.setattr(settings, "unified_identity_write", True)
    monkeypatch.setattr(settings, "unified_task_private", True)
    yield
    shutdown_existing()


def _seed_user(kind, account_id, name):
    now = utc_now_iso()
    with closing(get_connection()) as connection, connection:
        if kind == "student":
            connection.execute(
                """INSERT INTO student_accounts(id,student_no,name,password_hash,phone,created_at,updated_at)
                   VALUES (?,?,?,'fixture',?,?,?)""",
                (account_id, f"202600{account_id}", name, f"1880000{account_id:04}", now, now),
            )
            return create_student_session(connection, account_id)
        connection.execute(
            """INSERT INTO teacher_accounts(id,employee_no,name,password_hash,phone,created_at,updated_at)
               VALUES (?,?,?,'fixture',?,?,?)""",
            (account_id, f"9{account_id:04}", name, f"1881000{account_id:04}", now, now),
        )
    return create_teacher_session(account_id)


def _client(kind, token):
    app = FastAPI()
    app.include_router(api_router, prefix="/api")
    client = TestClient(app, base_url="https://testserver")
    client.cookies.set("oa_session" if kind == "student" else "teacher_session", token)
    response = client.post("/api/auth/user-session", json={"credentialChoice": kind})
    assert response.status_code == 200, response.text
    return client, response.json()


def _write(client, method, path, body=None, *, key=None, status=200):
    response = client.request(method, "/api" + path, json=body, headers={"Idempotency-Key": key or str(uuid4())})
    assert response.status_code == status, response.text
    assert response.headers["Cache-Control"] == "no-store"
    return response.json()


def _detail(client, task_id):
    response = client.get("/api/tasks/" + task_id)
    assert response.status_code == 200, response.text
    return response.json()


def _publish(sender, task_id, user_ids, *, hidden=False, step_kind="form"):
    path = "/tasks/" + task_id
    draft = _detail(sender, task_id)
    _write(sender, "PUT", path + "/draft", {
        "name": draft["name"], "description": draft["description"], "expectedDraftRevision": draft["draftRevision"],
        "stepKind": step_kind, "resultVisibility": "receiver_only" if hidden else "publisher_and_receiver",
    })
    _write(sender, "PUT", path + "/recipients", {
        "userIds": user_ids, "expectedRecipientRevision": draft["recipientRevision"],
        "expectedAclRevision": draft["aclRevision"],
    })
    current = _detail(sender, task_id)
    publish = {f"expected{field[0].upper()}{field[1:]}": current[field] for field in (
        "draftRevision", "draftConfigHash", "aclRevision", "recipientRevision",
    )}
    key = str(uuid4())
    result = _write(sender, "POST", path + "/publish", publish, key=key, status=201)
    assert _write(sender, "POST", path + "/publish", publish, key=key, status=201) == result


@contextmanager
def _sample_users():
    users = {kind: [_client(kind, _seed_user(kind, number, f"示例{kind}{number}"))
                    for number in (11, 12)] for kind in ("student", "teacher")}
    try:
        yield users
    finally:
        for group in users.values():
            for client, _ in group:
                client.close()


def _new_task(sender, name):
    result = _write(sender, "POST", "/tasks", {"name": name, "description": "请按要求完成"}, status=201)
    return result["taskId"]


def _enter(client, task_id):
    path = "/tasks/" + task_id + "/enter"
    instance = _write(client, "POST", path)
    assert _write(client, "POST", path) == instance
    response = client.get("/api/task-instances/" + instance["instanceId"])
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.parametrize("disabled", [
    "unified_workspace", "unified_identity_read", "unified_identity_write", "unified_task_private", None,
])
def test_login_landing_availability_requires_workspace_and_credential_exchange(monkeypatch, disabled):
    flags = ("unified_workspace", "unified_identity_read", "unified_identity_write", "unified_task_private")
    for flag in flags:
        monkeypatch.setattr(settings, flag, flag != disabled)
    app = FastAPI()
    app.include_router(api_router, prefix="/api")

    with TestClient(app) as client:
        response = client.get("/api/tasks/availability")

    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json()["workspaceEnabled"] == (disabled is None)
    assert response.json()["enabled"] == (disabled not in {"unified_identity_read", "unified_task_private"})


def test_all_account_pairs_share_runtime_and_result_permissions(storage):
    initialize_database()
    with _sample_users() as users:
        for sender_kind in users:
            for receiver_kind in users:
                sender, sender_user = users[sender_kind][0]
                receiver, receiver_user = users[receiver_kind][1]
                outsider, _ = users[receiver_kind][0] if sender_kind != receiver_kind else users[
                    "student" if sender_kind == "teacher" else "teacher"][0]
                assert sender_user["userId"] != receiver_user["userId"]
                hidden = sender_kind == receiver_kind
                stage = "confirmation" if hidden else "form"
                task_id = _new_task(sender, sender_kind + " → " + receiver_kind)
                url = "/tasks/" + task_id
                assert receiver.get("/api" + url).status_code == 404
                _publish(sender, task_id, [receiver_user["userId"], receiver_user["userId"]], hidden=hidden, step_kind=stage)
                assert outsider.get("/api" + url).status_code == 404
                assert _detail(receiver, task_id)["assignment"]["instanceId"] is None
                assert _detail(receiver, task_id)["publisherName"] == sender_user["displayName"]
                inbox = receiver.get("/api/tasks").json()["items"]
                assert next(row for row in inbox if row["taskId"] == task_id)["executionStatus"] == "not_entered"
                assert receiver.get("/api" + url + "/recipients").status_code == 403
                assert sender.get("/api/tasks", headers={"X-Moyin-User-Generation": receiver_user["userGeneration"]}).status_code == 409
                instance = _enter(receiver, task_id)
                instance_url = "/api/task-instances/" + instance["instanceId"]
                assert sender.get(instance_url).status_code == 404
                node = "/task-nodes/" + instance["nodeInstanceId"]
                body = {
                    "payload": {"confirmed": True} if hidden else {"response": "示例回复"},
                    "expectedDraftRevision": 0, "expectedAssignmentRevision": instance["assignmentRevision"],
                }
                _write(outsider, "POST", node + "/submit", body, status=404)
                draft = _write(receiver, "PUT", node + "/draft", body)
                _write(receiver, "POST", node + "/submit", body, status=409)
                body["expectedDraftRevision"] = draft["draftRevision"]
                key = str(uuid4())
                result = _write(receiver, "POST", node + "/submit", body, key=key, status=201)
                assert _write(receiver, "POST", node + "/submit", body, key=key, status=201) == result
                assert receiver.get(instance_url).json()["instanceStatus"] == "completed"
                inbox = receiver.get("/api/tasks").json()["items"]
                assert next(row for row in inbox if row["taskId"] == task_id)["executionStatus"] == "completed"
                person, = sender.get("/api" + url + "/recipients").json()["items"]
                assert person["executionStatus"] == "completed"
                assert person.get("submission") == (None if hidden else body["payload"])
                with closing(get_connection()) as connection:
                    receipt = connection.execute(
                        "SELECT acceptance_kind FROM node_submissions WHERE id=?", (result["submissionId"],),
                    ).fetchone()
                    assert receipt["acceptance_kind"] == "self_submitted"
                    assert connection.execute(
                        "SELECT COUNT(*) FROM flow_instances WHERE id=? AND student_account_id IS NULL",
                        (instance["instanceId"],),
                    ).fetchone()[0] == 1
                    assert connection.execute(
                        """SELECT COUNT(*) FROM audit_logs WHERE entity_type='unified_task_event'
                           AND action='task.submitted' AND json_extract(after_data,'$.instanceId')=?""",
                        (instance["instanceId"],),
                    ).fetchone()[0] == 1


def test_revoke_restore_withdraw_and_delete_scope(storage):
    initialize_database()
    with _sample_users() as users:
        sender, _ = users["student"][0]
        receiver, receiver_user = users["teacher"][1]
        task_id = _new_task(sender, "撤销与恢复")
        _publish(sender, task_id, [receiver_user["userId"]])
        instance = _enter(receiver, task_id)
        path = "/tasks/" + task_id
        assignment = _detail(receiver, task_id)["assignment"]
        managed = _detail(sender, task_id)
        _write(sender, "DELETE", path + "/recipients/" + str(assignment["id"]), {
            "expectedRecipientRevision": managed["recipientRevision"], "expectedAssignmentRevision": assignment["revision"],
        })
        initial_body = {
            "payload": {"response": "迟到的提交"}, "expectedDraftRevision": 0,
            "expectedAssignmentRevision": instance["assignmentRevision"],
        }
        submit_path = "/task-nodes/" + instance["nodeInstanceId"] + "/submit"
        _write(receiver, "POST", submit_path, initial_body, status=404)
        assert receiver.get("/api" + path).status_code == 404
        managed = _detail(sender, task_id)
        _write(sender, "PUT", path + "/recipients", {
            "userIds": [receiver_user["userId"]], "expectedRecipientRevision": managed["recipientRevision"],
            "expectedAclRevision": managed["aclRevision"],
        })
        restored = _enter(receiver, task_id)
        assert restored["instanceId"] == instance["instanceId"]
        _write(receiver, "POST", submit_path, initial_body, status=409)
        _write(receiver, "POST", submit_path, {
            **initial_body, "expectedAssignmentRevision": restored["assignmentRevision"],
        }, status=201)
        _write(sender, "POST", path + "/withdraw", {"expectedAclRevision": _detail(sender, task_id)["aclRevision"]})
        assert receiver.get("/api" + path).status_code == 404
        with closing(get_connection()) as connection:
            _, scope = user_deletion.scope(connection, "teacher", 12)
            assert len(scope["flow_roster_entries"]) == 1
            assert len(scope["flow_instances"]) == 1
            assert len(scope["node_submissions"]) == 1
            assert task_id not in {row["id"] for row in scope.get("flows", {}).values()}
            _, owner_scope = user_deletion.scope(connection, "student", 11)
            assert task_id in {row["id"] for row in owner_scope["flows"].values()}


def test_recipients_and_database_admin_cannot_read_private_task_content(storage, monkeypatch):
    initialize_database()
    with _sample_users() as users:
        sender, _ = users["student"][0]
        first, first_user = users["student"][1]
        second, second_user = users["teacher"][1]
        task_id = _new_task(sender, "多人任务")
        _publish(sender, task_id, [first_user["userId"], second_user["userId"]], hidden=True)
        first_instance = _enter(first, task_id)
        second_instance = _enter(second, task_id)
        assert first_instance["instanceId"] != second_instance["instanceId"]
        result = _write(first, "POST", "/task-nodes/" + first_instance["nodeInstanceId"] + "/submit", {
            "payload": {"response": "仅本人可见的回复"}, "expectedDraftRevision": 0,
            "expectedAssignmentRevision": first_instance["assignmentRevision"],
        }, status=201)
        assert second.get("/api/task-instances/" + first_instance["instanceId"]).status_code == 404
        assert second.get("/api/task-instances/" + second_instance["instanceId"]).json()["submission"] is None
        publisher_view = sender.get(f"/api/tasks/{task_id}/recipients").json()["items"]
        assert sorted(item["executionStatus"] for item in publisher_view) == ["completed", "in_progress"]
        assert all("submission" not in item for item in publisher_view)
        with TestClient(sender.app, base_url="https://testserver") as admin:
            with closing(get_connection()) as connection:
                admin_id = connection.execute("SELECT id FROM teacher_accounts WHERE role='super_admin'").fetchone()[0]
                receipt_id = connection.execute(
                    "SELECT id FROM audit_logs WHERE entity_type='user_operation' ORDER BY id LIMIT 1",
                ).fetchone()[0]
            admin.cookies.set("teacher_session", create_teacher_session(admin_id, auth_method="password"))
            selected = admin.post("/api/auth/user-session", json={"credentialChoice": "teacher"})
            assert selected.status_code == 200, selected.text
            endpoint = "/api/admin/database/tables/"
            for table in ("flows", "flow_roster_entries", "flow_instances", "node_instances", "node_submissions"):
                rows = admin.get(endpoint + table + "/rows")
                assert rows.status_code == 200, rows.text
                assert rows.json()["total"] == 0
            logs = admin.get(endpoint + "audit_logs/rows")
            assert logs.status_code == 200, logs.text
            assert all(row["entity_type"] not in {"unified_task_event", "user_operation"} for row in logs.json()["rows"])
            monkeypatch.setattr(database_admin, "_backup_database", lambda: None)
            update = admin.patch(endpoint + "node_submissions/rows", json={
                "key": {"id": result["submissionId"]}, "changes": {"status": "rejected"}, "reason": "隔离验证",
            })
            assert update.status_code == 404
            remove = admin.request("DELETE", endpoint + "audit_logs/rows", json={
                "key": {"id": receipt_id}, "reason": "隔离验证",
            })
            assert remove.status_code == 404


def test_migration_preserves_live_legacy_rows_indexes_and_sequence(storage, monkeypatch):
    with monkeypatch.context() as scoped:
        scoped.setattr(private_task_migration, "migrate_private_tasks", lambda: None)
        scoped.setattr(task_visibility_migration, "migrate_task_visibility", lambda: None)
        initialize_database()
    _seed_user("student", 11, "旧接收人")
    teacher = _seed_user("teacher", 11, "旧发布者")
    now = utc_now_iso()
    with closing(get_connection()) as connection, connection:
        connection.execute(
            "INSERT INTO flows(id,name,owner_id,created_at,updated_at) VALUES ('old','旧流程','11',?,?)", (now, now),
        )
        connection.execute(
            """INSERT INTO flow_roster_entries(id,flow_id,student_no,name,created_at,updated_at,updated_by)
               VALUES (18,'old','20260011','旧接收人',?,?,'11')""", (now, now),
        )
        config = {"nodes": [{"id": "node", "kind": "form", "title": "保护的表单", "infoFields": ["回复"]}], "edges": []}
        connection.execute(
            """INSERT INTO flow_versions(id,flow_id,version_no,config_snapshot,config_hash,published_by,published_at)
               VALUES ('old-version','old',1,?,'old-hash','11',?)""", (canonical_json(config), now),
        )
        connection.execute(
            """INSERT INTO flow_instances(id,flow_version_id,student_account_id,started_at,last_active_at)
               VALUES ('old-instance','old-version',11,?,?)""", (now, now),
        )
        connection.execute(
            """INSERT INTO node_instances(id,flow_instance_id,node_key,status,attempt_no)
               VALUES ('old-node','old-instance','node','approved',1)""",
        )
        connection.execute(
            """INSERT INTO node_submissions(id,node_instance_id,attempt_no,idempotency_key,payload_snapshot,status,submitted_at)
               VALUES ('old-submission','old-node',1,'old-receipt',?,'approved',?)""",
            (canonical_json({"回复": "旧表单隐私值"}), now),
        )
        connection.execute("UPDATE sqlite_sequence SET seq=27 WHERE name='flow_roster_entries'")
        connection.execute("CREATE INDEX fixture_instance_status ON flow_instances(status)")
    private_task_migration.migrate_private_tasks()
    private_task_migration.migrate_private_tasks()
    task_visibility_migration.migrate_task_visibility()
    task_visibility_migration.migrate_task_visibility()
    with closing(get_connection()) as connection:
        assert tuple(connection.execute(
            "SELECT visibility,visibility_org_ids_json,include_descendants FROM flows WHERE id='old'",
        ).fetchone()) == ("private", "[]", 0)
        assert connection.execute("SELECT student_account_id FROM flow_instances WHERE id='old-instance'").fetchone()[0] == 11
        assert connection.execute("SELECT flow_instance_id FROM node_instances WHERE id='old-node'").fetchone()[0] == "old-instance"
        assert connection.execute("SELECT seq FROM sqlite_sequence WHERE name='flow_roster_entries'").fetchone()[0] == 27
        assert connection.execute("SELECT 1 FROM sqlite_schema WHERE name='fixture_instance_status'").fetchone()
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
    client, _ = _client("teacher", teacher)
    with client:
        result = client.get("/api/workflow-admin/node-instances/old-node/submission-detail")
        assert result.status_code == 404
        assert "旧表单隐私值" not in result.text
