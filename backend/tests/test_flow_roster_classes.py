"""Class roster contracts on isolated SQLite, without workers or external delivery."""
import hashlib
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.routes.flow_roster import router
from app.core.config import settings
from app.core.database import SCHEMA, _apply_unified_identity_anchors, get_connection
from app.core.private_task_migration import migrate_private_tasks
from app.repositories import flow_roster
from app.repositories.flow_instances import list_student_flows

NOW = "2026-11-13T00:00:00+00:00"
BASE = "/api/workflows/owned/roster"


@pytest.fixture
def roster_client(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "database_path", str(tmp_path / "roster.db"))
    with get_connection() as db:
        db.executescript(SCHEMA)
        _apply_unified_identity_anchors(db)
        db.execute("ALTER TABLE teacher_accounts ADD COLUMN must_change_password INTEGER NOT NULL DEFAULT 0")
        for teacher_id in (1, 2):
            db.execute("""INSERT INTO teacher_accounts
                (id,employee_no,name,password_hash,created_at,updated_at)
                VALUES (?, ?, '测试教师', 'unused', ?, ?)""", (teacher_id, f"1300{teacher_id}", NOW, NOW))
        db.execute("""INSERT INTO teacher_sessions(teacher_account_id,token_hash,expires_at,created_at)
            VALUES (1, ?, '2099-01-01T00:00:00+00:00', ?)""",
            (hashlib.sha256(b"roster-teacher").hexdigest(), NOW))
        for flow_id, owner, kind in (("owned", "1", "normal"), ("other", "2", "normal"), ("template", "1", "template")):
            db.execute("INSERT INTO flows(id,name,owner_id,kind,created_at,updated_at) VALUES (?, ?, ?, ?, ?, ?)",
                       (flow_id, flow_id, owner, kind, NOW, NOW))
    migrate_private_tasks()
    captured = []

    def capture(flow_id, teacher_id, operation_id, changes):
        # The existing archive hook must still run after the SQL write lock is released.
        with get_connection() as db:
            db.execute("BEGIN IMMEDIATE")
        captured.append((flow_id, teacher_id, operation_id, changes))

    monkeypatch.setattr(flow_roster, "capture_roster_changes", capture)
    app = FastAPI()
    app.include_router(router, prefix="/api/workflows")
    with TestClient(app) as client:
        client.cookies.set("teacher_session", "roster-teacher")
        yield client, captured


def student(number, class_name="软件一班", *, status="active", kind="normal", registered=True, matched=True):
    with get_connection() as db:
        db.execute("INSERT INTO registration_allowlist(class_name,student_no,name,created_at) VALUES (?, ?, ?, ?)",
                   (class_name, number, "学生" + number, NOW))
        if registered:
            return db.execute("""INSERT INTO student_accounts
                (student_no,name,password_hash,status,account_kind,created_at,updated_at)
                VALUES (?, ?, 'unused', ?, ?, ?, ?)""",
                (number, "学生" + number if matched else "其他姓名", status, kind, NOW, NOW)).lastrowid


def add_classes(client, names):
    return client.post(BASE + "/import-classes", json={"classNames": names})


def test_class_counts_only_include_matching_active_normal_registered_students(roster_client):
    client, _ = roster_client
    student("01", " 软件一班 ")
    student("02", status="disabled")
    student("03", kind="preview")
    student("04", registered=False)
    student("05", matched=False)
    student("06", "")
    student("07", "二班")
    student("08", "仅停用班", status="disabled")
    response = client.get(BASE + "/classes")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert {item["className"]: item["studentCount"] for item in response.json()["classes"]} == {
        "软件一班": 1, "二班": 1,
    }
    result = add_classes(client, ["软件一班"]).json()
    assert [(entry["studentNo"], entry["name"]) for entry in result["entries"]] == [("01", "学生01")]


def test_multiple_classes_append_deduplicate_restore_and_keep_excel_members(roster_client):
    client, captured = roster_client
    student("01")
    student("02", "二班")
    excel = client.post(BASE + "/import", json={"entries": [{"studentNo": "excel", "name": "表格学生"}],
                                              "sourceFileName": "名单.xlsx"})
    assert excel.status_code == 200
    first = add_classes(client, ["软件一班", "二班", "软件一班"])
    assert first.status_code == 200
    assert first.json()["summary"] == {"added": 2, "restored": 0, "updated": 0}
    assert first.json()["activeCount"] == 3
    repeated = add_classes(client, ["软件一班", "二班"]).json()
    assert repeated["summary"] == {"added": 0, "restored": 0, "updated": 0}
    assert repeated["activeCount"] == 3
    entry_id = next(entry["id"] for entry in repeated["entries"] if entry["studentNo"] == "01")
    assert client.delete(BASE + f"/{entry_id}").status_code == 200
    restored = add_classes(client, ["软件一班"]).json()
    assert restored["summary"] == {"added": 0, "restored": 1, "updated": 0}
    assert restored["activeCount"] == 3
    with get_connection() as db:
        audit = json.loads(db.execute("SELECT after_data FROM audit_logs ORDER BY id DESC LIMIT 1").fetchone()[0])
    assert audit["sourceClasses"] == ["软件一班"]
    assert audit["sourceFileName"] == "系统班级选择"
    assert len(captured) == 5 and captured[-1][0:2] == ("owned", 1)


def test_save_rechecks_student_status_and_rejects_missing_class_without_partial_write(roster_client):
    client, captured = roster_client
    student("01", "一班")
    student("02", "二班")
    assert len(client.get(BASE + "/classes").json()["classes"]) == 2
    with get_connection() as db:
        db.execute("UPDATE student_accounts SET status='disabled' WHERE student_no='02'")
    response = add_classes(client, ["一班", "二班"])
    assert response.status_code == 422
    assert client.get(BASE).json()["activeCount"] == 0
    with get_connection() as db:
        assert db.execute("SELECT count(*) FROM audit_logs").fetchone()[0] == 0
    assert captured == []
    assert add_classes(client, ["一班"]).json()["activeCount"] == 1


def test_save_uses_current_members_of_selected_class(roster_client):
    client, _ = roster_client
    student("01")
    student("02")
    assert client.get(BASE + "/classes").json()["classes"][0]["studentCount"] == 2
    with get_connection() as db:
        db.execute("UPDATE student_accounts SET status='disabled' WHERE student_no='02'")
    student("03")
    response = add_classes(client, ["软件一班"])
    assert response.status_code == 200
    assert {entry["studentNo"] for entry in response.json()["entries"]} == {"01", "03"}


@pytest.mark.parametrize("flow_id", ["other", "template", "missing"])
def test_only_owner_of_normal_flow_can_list_or_import_classes(roster_client, flow_id):
    client, captured = roster_client
    student("01")
    path = f"/api/workflows/{flow_id}/roster"
    assert client.get(path + "/classes").status_code == 404
    assert client.post(path + "/import-classes", json={"classNames": ["软件一班"]}).status_code == 404
    assert captured == []


def test_anonymous_or_inactive_teacher_cannot_access_class_operations(roster_client):
    client, _ = roster_client
    client.cookies.clear()
    assert client.get(BASE + "/classes").status_code == 401
    assert add_classes(client, ["软件一班"]).status_code == 401
    client.cookies.set("teacher_session", "roster-teacher")
    with get_connection() as db:
        db.execute("UPDATE teacher_accounts SET status='disabled' WHERE id=1")
    assert client.get(BASE + "/classes").status_code == 401
    assert add_classes(client, ["软件一班"]).status_code == 401


@pytest.mark.parametrize("names", [[], [" "], ["x" * 129], ["unknown"], ["x"] * 101])
def test_invalid_class_selection_does_not_change_roster(roster_client, names):
    client, captured = roster_client
    assert add_classes(client, names).status_code == 422
    assert client.get(BASE).json()["activeCount"] == 0
    assert captured == []


def test_more_than_5000_students_is_rejected_atomically(roster_client):
    client, captured = roster_client
    with get_connection() as db:
        db.executemany("INSERT INTO registration_allowlist(class_name,student_no,name,created_at) VALUES ('大班', ?, ?, ?)",
                       [(str(i), "学生" + str(i), NOW) for i in range(5001)])
        db.executemany("INSERT INTO student_accounts(student_no,name,password_hash,created_at,updated_at) VALUES (?, ?, 'unused', ?, ?)",
                       [(str(i), "学生" + str(i), NOW, NOW) for i in range(5001)])
    assert add_classes(client, ["大班"]).status_code == 422
    assert client.get(BASE).json()["activeCount"] == 0
    assert captured == []


@pytest.mark.parametrize(
    ("instance_status", "node_status", "submission_status", "submission_attempt", "expected"),
    [
        ("in_progress", "rejected", "rejected", 2, "rejected"),
        ("in_progress", "draft", "rejected", 2, "rejected"),
        ("in_progress", "reviewing", "reviewing", 2, "in_progress"),
        ("in_progress", "approved", "approved", 2, "in_progress"),
        ("in_progress", "draft", "rejected", 1, "in_progress"),
        ("in_progress", "skipped", "rejected", 2, "in_progress"),
        ("in_progress", "locked", "rejected", 2, "in_progress"),
        ("completed", "rejected", "rejected", 2, "completed"),
    ],
)
def test_student_flow_summary_tracks_current_rejection(
    roster_client, instance_status, node_status, submission_status, submission_attempt, expected,
):
    client, _ = roster_client
    account_id = student("01")
    assert add_classes(client, ["软件一班"]).status_code == 200
    with get_connection() as db:
        db.execute("UPDATE flows SET status='published' WHERE id='owned'")
        db.execute("""INSERT INTO flow_versions
            (id,flow_id,version_no,config_snapshot,config_hash,published_by,published_at)
            VALUES ('version','owned',1,'{}','hash','1',?)""", (NOW,))
        db.execute("""INSERT INTO flow_instances
            (id,flow_version_id,student_account_id,status,started_at,last_active_at)
            VALUES ('instance','version',?,?,?,?)""", (account_id, instance_status, NOW, NOW))
        db.execute("""INSERT INTO node_instances
            (id,flow_instance_id,node_key,status,attempt_no) VALUES ('node','instance','form',?,2)""",
            (node_status,))
        db.execute("""INSERT INTO node_submissions
            (id,node_instance_id,attempt_no,idempotency_key,payload_snapshot,status,submitted_at)
            VALUES ('submission','node',?,'key','{}',?,?)""",
            (submission_attempt, submission_status, NOW))
    assert list_student_flows(account_id)[0]["status"] == expected
    # The summary is a read projection, not a change to the execution state.
    with get_connection() as db:
        assert db.execute("SELECT status FROM flow_instances WHERE id='instance'").fetchone()["status"] == instance_status


def test_class_append_makes_published_flow_visible_without_changing_existing_progress(roster_client):
    client, _ = roster_client
    existing = student("01", "原班级")
    incoming = student("02", "新班级")
    assert add_classes(client, ["原班级"]).status_code == 200
    with get_connection() as db:
        db.execute("UPDATE flows SET status='published' WHERE id='owned'")
        db.execute("""INSERT INTO flow_versions
            (id,flow_id,version_no,config_snapshot,config_hash,published_by,published_at)
            VALUES ('version','owned',1,'{}','hash','1',?)""", (NOW,))
        db.execute("""INSERT INTO flow_instances
            (id,flow_version_id,student_account_id,status,started_at,last_active_at)
            VALUES ('existing','version',?,'completed',?,?)""", (existing, NOW, NOW))
        before = dict(db.execute("SELECT * FROM flow_instances WHERE id='existing'").fetchone())
    assert list_student_flows(incoming) == []
    assert add_classes(client, ["新班级"]).status_code == 200
    assert list_student_flows(incoming)[0]["flowId"] == "owned"
    assert list_student_flows(incoming)[0]["status"] == "not_started"
    assert list_student_flows(existing)[0]["status"] == "completed"
    with get_connection() as db:
        assert dict(db.execute("SELECT * FROM flow_instances WHERE id='existing'").fetchone()) == before
