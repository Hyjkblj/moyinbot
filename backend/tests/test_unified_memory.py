"""Unified timeline, delivery recovery and source permissions."""

import json
from contextlib import closing
from uuid import uuid4

import pytest
from test_private_tasks import _client, _enter, _new_task, _publish, _sample_users, _seed_user, _write
from test_private_tasks import storage as storage  # noqa: PLC0414
from test_unified_drive import _remove, _revoke, _upload
from test_unified_drive import drive as drive  # noqa: PLC0414

from app.core import unified_memory_migration
from app.core.config import settings
from app.core.database import get_connection, initialize_database
from app.core.extension_state import StateUnavailable, shutdown_existing
from app.repositories import flow_roster, memory_document_sources, memory_flow_sessions
from app.services import unified_memory_delivery
from app.services.security import utc_now_iso


@pytest.fixture
def memory(drive, monkeypatch):
    monkeypatch.setattr(settings, "unified_memory_events", True)
    initialize_database()
    return drive


def _timeline(client, *, limit=50, cursor=None, session=None, status=200):
    params = {"limit": limit}
    if cursor:
        params["cursor"] = cursor
    if session:
        params["sessionRef"] = session
    response = client.get("/api/me/memory/timeline", params=params)
    assert response.status_code == status, response.text
    assert response.headers["Cache-Control"] == "no-store"
    return response.json()


def _source(client, event_id, status=200):
    response = client.get(f"/api/me/memory/events/{event_id}/source")
    assert response.status_code == status, response.text
    assert response.headers["Cache-Control"] == "no-store"
    return response.json()


def _submit(receiver, instance, content):
    path = "/task-nodes/" + instance["nodeInstanceId"] + "/submit"
    key = str(uuid4())
    body = {
        "payload": {"response": content}, "expectedDraftRevision": 0,
        "expectedAssignmentRevision": instance["assignmentRevision"],
    }
    result = _write(receiver, "POST", path, body, key=key, status=201)
    assert _write(receiver, "POST", path, body, key=key, status=201) == result
    return result


def _by_type(client, event_type):
    return next(item for item in _timeline(client)["items"] if item["eventType"] == event_type)


def test_same_account_has_distinct_sessions_and_teacher_submission_is_private(memory):
    with _sample_users() as users:
        publisher, publisher_user = users["student"][0]
        receiver, receiver_user = users["teacher"][0]
        outsider, outsider_user = users["teacher"][1]
        task_id = _new_task(publisher, "个人时间线任务")
        _publish(publisher, task_id, [receiver_user["userId"], publisher_user["userId"]], hidden=True)
        mine = _enter(publisher, task_id)
        theirs = _enter(receiver, task_id)
        result = _submit(receiver, theirs, "仅教师本人可读")
        drive_file = _upload(receiver, "个人记录.txt", b"a private file")["file"]
        assert _timeline(receiver)["status"] == "syncing"
        assert unified_memory_delivery.dispatch_unified_memory() == 9
        assert unified_memory_delivery.dispatch_unified_memory() == 0
        assert _timeline(outsider)["items"] == []

        published = _by_type(publisher, "task.published")
        received = _by_type(publisher, "task.received")
        assert published["sessionRef"] != received["sessionRef"]
        self_events = _timeline(publisher, session=received["sessionRef"])["items"]
        assert {event["eventType"] for event in self_events} == {"task.received", "task.entered"}
        assert all(event["relation"] == "receiver" for event in self_events)
        publisher_notice = _by_type(publisher, "task.submission_received")
        assert publisher_notice["sessionRef"] == published["sessionRef"]
        source = _source(publisher, publisher_notice["eventId"])
        assert source["kind"] == "task" and "submission" not in source
        assert "仅教师本人可读" not in json.dumps(_timeline(publisher), ensure_ascii=False)

        submitted = _by_type(receiver, "task.submitted")
        assert _source(receiver, submitted["eventId"])["submission"] == {"response": "仅教师本人可读"}
        assert _source(receiver, submitted["eventId"])["acceptanceKind"] == "self_submitted"
        _source(publisher, submitted["eventId"], 404)
        _source(outsider, submitted["eventId"], 404)
        same_session = _timeline(receiver, session=submitted["sessionRef"])["items"]
        assert {item["eventType"] for item in same_session} == {"task.received", "task.entered", "task.submitted", "task.completed"}

        file_event = _by_type(receiver, "drive.file_registered")
        assert _source(receiver, file_event["eventId"])["file"]["fileId"] == drive_file["fileId"]
        _source(publisher, file_event["eventId"], 404)
        _remove(receiver, drive_file)
        assert not _by_type(receiver, "drive.file_registered")["sourceAvailable"]
        _source(receiver, file_event["eventId"], 404)

        listing = _timeline(receiver, limit=1)
        _timeline(outsider, cursor=listing["nextCursor"], status=422)
        assert receiver.get("/api/me/memory/timeline", headers={
            "X-Moyin-User-Generation": outsider_user["userGeneration"],
        }).status_code == 409
        _revoke(publisher, receiver, task_id)
        assert _timeline(receiver, cursor=listing["nextCursor"], status=409)["detail"]["code"] == "AUTHORIZATION_CHANGED"
        assert not _by_type(receiver, "task.submitted")["sourceAvailable"]
        _source(receiver, submitted["eventId"], 404)
        assert unified_memory_delivery.dispatch_unified_memory() == 1
        assert _by_type(receiver, "task.access_revoked")["sessionRef"] == submitted["sessionRef"]
        with closing(get_connection()) as db:
            audits = [json.loads(row[0]) for row in db.execute(
                "SELECT after_data FROM audit_logs WHERE action='task.submission_received'",
            )]
            assert len(audits) == 1
            notice, = audits
            assert notice["actorUserId"] == receiver_user["userId"]
            assert notice["subjectUserId"] == publisher_user["userId"]
            assert {"submissionId", "instanceId", "nodeInstanceId", "payload"}.isdisjoint(notice)
            assert mine["instanceId"] != theirs["instanceId"]
            node = db.execute("SELECT attempt_no FROM node_instances WHERE id=?", (theirs["nodeInstanceId"],)).fetchone()
            event = {"sessionType": "moyin_flow_task", "eventType": "flow.node_approved", "sourceRef": {
                "flowId": task_id, "flowInstanceId": theirs["instanceId"], "nodeKey": "response",
                "nodeInstanceId": theirs["nodeInstanceId"], "submissionId": result["submissionId"], "attemptNo": node[0],
            }}
            assert not memory_document_sources.approved_event(event, connection=db, completed_only=True)


def test_owner_unavailable_and_sql_ack_interruption_replay_same_events(memory, monkeypatch):
    with _sample_users() as users:
        publisher, publisher_user = users["teacher"][0]
        receiver, receiver_user = users["student"][0]
        task_id = _new_task(publisher, "记忆恢复")
        _publish(publisher, task_id, [receiver_user["userId"]])
        _submit(receiver, _enter(receiver, task_id), "允许发布者查看")

        def unavailable(*_):
            raise StateUnavailable("injected IPC failure")

        with monkeypatch.context() as offline:
            offline.setattr(unified_memory_delivery, "record_events", unavailable)
            assert unified_memory_delivery.dispatch_unified_memory() == 0
        assert _timeline(receiver)["status"] == "syncing"
        with closing(get_connection()) as db:
            assert db.execute("SELECT COUNT(*) FROM node_submissions").fetchone()[0] == 1
            assert db.execute("SELECT COUNT(*) FROM unified_memory_event_delivery WHERE session_ref IS NULL").fetchone()[0] == 6

        receipts = {}

        def sql_interrupted(_, result):
            receipts.update(result)
            raise RuntimeError("injected exit after owner commit")

        with monkeypatch.context() as fault:
            fault.setattr(unified_memory_delivery, "_acknowledge", sql_interrupted)
            with pytest.raises(RuntimeError, match="after owner commit"):
                unified_memory_delivery.dispatch_unified_memory()
        assert len(receipts) == 6 and _timeline(receiver)["items"] == []

        shutdown_existing()
        monkeypatch.setattr(settings, "unified_memory_events", False)
        assert unified_memory_delivery.dispatch_unified_memory() == 0
        assert _timeline(receiver)["status"] == "paused"
        monkeypatch.setattr(settings, "unified_memory_events", True)
        assert unified_memory_delivery.dispatch_unified_memory() == 6
        assert unified_memory_delivery.dispatch_unified_memory() == 0
        for client in (publisher, receiver):
            timeline = _timeline(client)
            assert timeline["status"] == "ready" and timeline["coverage"] == "complete"
            for item in timeline["items"]:
                assert item["sessionRef"] == receipts[item["eventId"]]
        notice = _by_type(publisher, "task.submission_received")
        source = _source(publisher, notice["eventId"])
        assert source["submission"] == {"response": "允许发布者查看"}
        with closing(get_connection()) as db:
            actor, subject = db.execute(
                """SELECT actor_id,json_extract(after_data,'$.subjectUserId')
                   FROM audit_logs WHERE entity_id=?""", (notice["eventId"],),
            ).fetchone()
            assert (actor, subject) == (receiver_user["userId"], publisher_user["userId"])


def test_migration_backfills_existing_audits_and_new_account_cannot_reuse_events(storage, monkeypatch):
    monkeypatch.setattr(settings, "unified_memory_events", True)
    with monkeypatch.context() as old:
        old.setattr(unified_memory_migration, "migrate_unified_memory", lambda: None)
        initialize_database()
    with _sample_users() as users:
        publisher, _ = users["teacher"][0]
        receiver, old_user = users["student"][0]
        task_id = _new_task(publisher, "旧审计事件")
        _publish(publisher, task_id, [old_user["userId"]])
        initialize_database()
        initialize_database()
        assert unified_memory_delivery.dispatch_unified_memory() == 2
        event = _by_type(receiver, "task.received")
        with closing(get_connection()) as db, db:
            db.execute("DELETE FROM student_accounts WHERE id=11")
        replacement, new_user = _client("student", _seed_user("student", 11, "新代次"))
        with replacement:
            assert old_user["userGeneration"] != new_user["userGeneration"]
            assert _timeline(replacement)["items"] == []
            _source(replacement, event["eventId"], 404)
        assert receiver.get("/api/me/memory/timeline").status_code == 401


def test_legacy_session_uses_current_owner_and_roster(memory):
    with _sample_users() as users:
        student, _ = users["student"][0]
        other, _ = users["student"][1]
        teacher, _ = users["teacher"][0]
        now = utc_now_iso()
        with closing(get_connection()) as db, db:
            db.execute("""INSERT INTO flows(id,name,owner_id,status,created_at,updated_at)
                          VALUES ('legacy','旧流程记忆','11','published',?,?)""", (now, now))
            db.execute("""INSERT INTO flow_versions(id,flow_id,version_no,config_snapshot,config_hash,published_by,published_at)
                          VALUES ('legacy-version','legacy',1,'{}','old-hash','11',?)""", (now,))
            db.execute("""INSERT INTO flow_roster_entries(flow_id,student_no,name,created_at,updated_at,updated_by)
                          SELECT 'legacy',student_no,name,?,?,'11' FROM student_accounts WHERE id=11""", (now, now))
            db.execute("""INSERT INTO flow_instances(id,flow_version_id,student_account_id,started_at,last_active_at)
                          VALUES ('legacy-instance','legacy-version',11,?,?)""", (now, now))
            subject, flow, _ = memory_flow_sessions._session_scope(db, 11, "legacy-instance")
        session_ref, path = memory_flow_sessions._session_path(flow, subject)
        event = memory_flow_sessions._append_flow_event(
            path, memory_flow_sessions._meta(session_ref, subject, flow), flow,
            event_type="flow.entered", key="legacy-entry", actor="student", occurred_at=now,
            source={"entityType": "flow_instance"}, payload={"status": "in_progress"},
        )
        list_url = "/api/me/memory/legacy-sessions"
        source_url = list_url + "/legacy-instance"
        assert student.get(list_url).json()["items"][0]["sessionRef"] == session_ref
        response = student.get(source_url)
        assert response.status_code == 200, response.text
        assert response.headers["Cache-Control"] == "no-store"
        assert response.json()["events"][0]["eventRef"] == event["eventId"]
        assert teacher.get(source_url).status_code == 404
        assert other.get(source_url).status_code == 404
        with closing(get_connection()) as db, db:
            account = db.execute("SELECT * FROM student_accounts WHERE id=11").fetchone()
            flow_roster.bind_legacy_student_roster(db, account)
            roster = db.execute("SELECT * FROM flow_roster_entries WHERE flow_id='legacy'").fetchone()
            assert roster["binding_state"] == "bound" and roster["student_no"] is None
        assert student.get(list_url).json()["items"][0]["sessionRef"] == session_ref
        response = student.get(source_url)
        assert response.status_code == 200, response.text
        assert response.json()["events"][0]["eventRef"] == event["eventId"]
        with closing(get_connection()) as db, db:
            db.execute("""UPDATE flow_roster_entries SET receiver_user_generation=?
                          WHERE flow_id='legacy'""", ("wrong-generation",))
        assert student.get(list_url).json()["items"] == []
        assert student.get(source_url).status_code == 404
        with closing(get_connection()) as db, db:
            db.execute("""UPDATE flow_roster_entries SET receiver_user_generation=?
                          WHERE flow_id='legacy'""", (account["user_generation"],))
        assert student.get(list_url).json()["items"][0]["sessionRef"] == session_ref
        with closing(get_connection()) as db, db:
            db.execute("UPDATE flow_roster_entries SET status='revoked' WHERE flow_id='legacy'")
        assert student.get(list_url).json()["items"] == []
        assert student.get(source_url).status_code == 404
