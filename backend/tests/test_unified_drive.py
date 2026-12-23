import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from io import BytesIO
from threading import Event
from uuid import uuid4

import pytest
from test_private_tasks import (
    _client,
    _detail,
    _enter,
    _new_task,
    _publish,
    _sample_users,
    _seed_user,
    _write,
)
from test_private_tasks import storage as storage  # noqa: PLC0414

from app.core import drive_migration
from app.core.config import settings
from app.core.database import get_connection, initialize_database
from app.repositories import user_deletion
from app.services import drive_operations
from app.services.object_storage import FileObjectMetadata, ObjectStorageError
from app.services.security import utc_now_iso


class TestStorage:
    __test__ = False

    def __init__(self):
        self.objects = {}
        self.put_calls = 0
        self.on_copy = None
        self.before_put = None
        self.fail_delete = False
        self.on_open = None

    def _store(self, key, data, headers):
        metadata = FileObjectMetadata(
            len(data), "etag:" + key, headers.get("x-oss-meta-moyin-operation", ""),
            headers.get("x-oss-meta-moyin-sha256", ""),
        )
        self.objects[key] = data, metadata

    def put_object_if_absent(self, key, stream, _content_type, *, metadata):
        self.put_calls += 1
        if self.before_put:
            self.before_put()
        if key not in self.objects:
            self._store(key, stream.read(), metadata)

    def copy_object(self, source, target, *, headers):
        data, metadata = self.objects[source]
        assert headers["x-oss-copy-source-if-match"] == '"' + metadata.etag + '"'
        self._store(target, data, headers)
        if self.on_copy:
            self.on_copy(target)

    def file_metadata(self, key):
        record = self.objects.get(key)
        return record[1] if record else None

    def delete_object(self, key):
        if self.fail_delete:
            raise ObjectStorageError("simulated delete failure")
        self.objects.pop(key, None)

    def open_download(self, key):
        data = self.objects[key][0]
        if self.on_open:
            self.on_open()
        return BytesIO(data)


@pytest.fixture
def drive(storage, monkeypatch):
    from app.api.routes import unified_drive

    bucket = TestStorage()
    monkeypatch.setattr(settings, "unified_drive", True)
    monkeypatch.setattr(drive_operations, "get_object_storage", lambda: bucket)
    monkeypatch.setattr(unified_drive, "get_object_storage", lambda: bucket)
    return bucket


def _upload(client, filename, data, *, key=None, status=201):
    response = client.post("/api/me/drive/files", files={"file": (filename, data)}, headers={
        "Idempotency-Key": key or str(uuid4()),
    })
    assert response.status_code == status, response.text
    return response.json()


def _list(client):
    response = client.get("/api/me/drive")
    assert response.status_code == 200, response.text
    return response.json()


def _attach(client, task_id, file):
    return _write(client, "POST", f"/tasks/{task_id}/assets/from-drive", {
        "fileId": file["fileId"], "expectedFileRevision": file["revision"],
        "expectedDraftRevision": _detail(client, task_id)["draftRevision"],
    }, status=202)


def _remove(client, file, *, key=None):
    return _write(client, "DELETE", "/me/drive/files/" + file["fileId"], {
        "expectedRevision": file["revision"],
    }, key=key, status=202)


def _download(client, file, *, source="task", status=200):
    path = "/task-files/" if source == "task" else "/me/drive/files/"
    response = client.get("/api" + path + file["fileId"] + "/content")
    assert response.status_code == status, response.text
    assert response.headers["Cache-Control"] == "no-store"
    return response


def _revoke(sender, receiver, task_id):
    assignment = _detail(receiver, task_id)["assignment"]
    return _write(sender, "DELETE", f"/tasks/{task_id}/recipients/{assignment['id']}", {
        "expectedRecipientRevision": _detail(sender, task_id)["recipientRevision"],
        "expectedAssignmentRevision": assignment["revision"],
    })


def _retry_pending(op_id=None):
    with closing(get_connection()) as db, db:
        db.execute(
            "UPDATE user_file_operations SET available_at='2000-01-01' WHERE (? IS NULL OR id=?)",
            (op_id, op_id),
        )
    assert drive_operations.recover_one()


def test_workspace_drive_operates_with_private_tasks_disabled(drive, monkeypatch):
    initialize_database()
    with _sample_users() as users:
        student, _ = users["student"][0]
        other_student, _ = users["student"][1]
        monkeypatch.setattr(settings, "unified_task_private", False)
        file = _upload(student, "oss.txt", b"workspace")["file"]
        assert _list(student)["items"] == [file]
        assert _list(other_student)["items"] == []
        assert _download(student, file, source="drive").content == b"workspace"
        assert student.get("/api/tasks").status_code == 503
        assert student.get(f"/api/task-files/{uuid4()}/content").status_code == 503


@pytest.mark.parametrize("result_private", [False, True])
def test_drive_and_task_files_follow_their_own_permissions(drive, result_private):
    initialize_database()
    with _sample_users() as users:
        sender, _ = users["student"][0]
        receiver, receiver_user = users["teacher"][0]
        another_receiver, other_user = users["teacher"][1]
        outsider, _ = users["student"][1]
        assert _list(sender)["items"] == _list(receiver)["items"] == []

        source = _upload(sender, "任务材料.txt", b"instructions")["file"]
        assert _list(receiver)["items"] == []  # Same legacy numeric account ID.
        _download(receiver, source, source="drive", status=404)
        renamed = _write(sender, "PATCH", "/me/drive/files/" + source["fileId"], {
            "name": "材料-最终.txt", "expectedRevision": source["revision"],
        })
        assert renamed["revision"] == source["revision"] + 1
        assert sender.get("/api/me/drive", params={"query": "最终"}).json()["items"] == [renamed]

        task_id = _new_task(sender, "发给老师")
        attached = _attach(sender, task_id, renamed)
        assert attached["status"] == "ready"
        assert _remove(sender, renamed)["status"] == "ready"
        assert _list(sender)["usedBytes"] == 0
        _publish(sender, task_id, [receiver_user["userId"], other_user["userId"]], hidden=result_private)
        asset, = _detail(receiver, task_id)["attachments"]
        assert asset["fileId"] != source["fileId"] and asset["originalName"] == renamed["originalName"]
        assert _download(receiver, asset).content == b"instructions"
        _download(outsider, asset, status=404)
        saved = _write(receiver, "POST", "/me/drive/import-task-file", {
            "taskFileId": asset["fileId"], "expectedSourceRevision": asset["revision"],
        }, status=202)["file"]
        assert saved["fileId"] != asset["fileId"]

        instance = _enter(receiver, task_id)
        node = "/task-nodes/" + instance["nodeInstanceId"]
        response = receiver.post("/api" + node + "/files", headers={"Idempotency-Key": str(uuid4())}, files={
            "file": ("reply.txt", b"reply file"),
        }, data={"expectedDraftRevision": 0, "expectedAssignmentRevision": instance["assignmentRevision"]})
        assert response.status_code == 202, response.text
        reply = response.json()["file"]
        _download(sender, reply, status=404)
        _download(another_receiver, reply, status=404)

        instance = receiver.get("/api/task-instances/" + instance["instanceId"]).json()
        assert instance["files"] == [reply] and instance["draftRevision"] == 1
        copy = _write(receiver, "POST", node + "/copy-from-drive", {
            "fileId": saved["fileId"], "expectedFileRevision": saved["revision"], "expectedDraftRevision": 1,
            "expectedAssignmentRevision": instance["assignmentRevision"],
        }, status=202)["file"]
        removed = _write(receiver, "DELETE", node + "/files/" + copy["fileId"], {
            "expectedDraftRevision": 2, "expectedAssignmentRevision": instance["assignmentRevision"],
        }, status=202)
        assert removed["status"] == "ready"
        _download(receiver, copy, status=404)
        receipt = _write(receiver, "POST", node + "/submit", {
            "payload": {"response": "办理完成"}, "expectedDraftRevision": 3,
            "expectedAssignmentRevision": instance["assignmentRevision"],
        }, status=201)
        assert _download(receiver, reply).content == b"reply file"
        _download(another_receiver, reply, status=404)
        _download(sender, reply, status=404 if result_private else 200)
        people = sender.get(f"/api/tasks/{task_id}/recipients").json()["items"]
        result = next(person for person in people if person["userId"] == receiver_user["userId"])
        assert result.get("submissionFiles") == (None if result_private else [reply])

        drive.on_open = lambda: _revoke(sender, receiver, task_id)
        response = _download(receiver, asset, status=404)
        assert b"instructions" not in response.content
        drive.on_open = None
        _download(receiver, reply, status=404)
        assert _download(receiver, saved, source="drive").content == b"instructions"
        with closing(get_connection()) as db:
            assert db.execute("PRAGMA foreign_key_check").fetchall() == []
            assert db.execute("SELECT submission_id FROM task_file_snapshots WHERE id=?", (reply["fileId"],)).fetchone()[0] == receipt["submissionId"]
            _, scope = user_deletion.scope(db, "teacher", 11)
            assert {row["id"] for row in scope["teacher_drive_files"].values()} == {saved["fileId"]}
            assert {row["id"] for row in scope["task_file_snapshots"].values()} == {reply["fileId"]}


def test_concurrent_quota_and_persistent_delete_retries(drive, monkeypatch):
    initialize_database()
    monkeypatch.setattr(settings, "drive_user_quota_bytes", 6)
    entered, release = Event(), Event()

    def hold_upload():
        entered.set()
        assert release.wait(10)

    drive.before_put = hold_upload
    with _sample_users() as users:
        client, _ = users["student"][0]
        with ThreadPoolExecutor(max_workers=1) as executor:
            first = executor.submit(_upload, client, "first.txt", b"1234")
            try:
                assert entered.wait(10)
                assert _list(client)["reservedBytes"] == 4
                error = _upload(client, "second.txt", b"5678", status=422)
                assert error["detail"]["code"] == "QUOTA_EXCEEDED"
            finally:
                release.set()
            file = first.result(timeout=10)["file"]
        assert _list(client)["usedBytes"] == 4 and _list(client)["reservedBytes"] == 0
        drive.fail_delete = True
        key = str(uuid4())
        removal = _remove(client, file, key=key)
        assert removal["status"] == "pending"
        assert _remove(client, file, key=key) == removal
        assert _list(client)["usedBytes"] == 4
        assert _list(client)["items"][0]["state"] == "deleting"
        _download(client, file, source="drive", status=404)
        drive.fail_delete = False
        _retry_pending(removal["operationId"])
        assert _remove(client, file, key=key)["status"] == "ready"
        assert _list(client)["usedBytes"] == 0 and _list(client)["items"] == []


def test_recover_upload_after_storage_write_and_before_sql_commit(drive, monkeypatch):
    initialize_database()
    with _sample_users() as users:
        client, _ = users["teacher"][0]
        key = str(uuid4())
        with monkeypatch.context() as fault:
            def crash(*_):
                raise RuntimeError("simulated process exit before SQL commit")

            fault.setattr(drive_operations, "_finish", crash)
            with pytest.raises(RuntimeError, match="simulated process exit"):
                _upload(client, "recover.txt", b"payload", key=key)
        assert _list(client)["items"] == [] and _list(client)["reservedBytes"] == 7
        _retry_pending()
        with closing(get_connection()) as db:
            registered = db.execute("SELECT file_id, id FROM user_file_operations WHERE kind='upload'").fetchone()
        replay = _upload(client, "recover.txt", b"payload", key=key)
        assert replay["operationId"] == registered["id"]
        assert replay["file"]["fileId"] == registered["file_id"]
        assert drive.put_calls == 1
        assert _upload(client, "recover.txt", b"different", key=key, status=409)["detail"]["code"] == "IDEMPOTENCY_CONFLICT"
        assert _list(client)["reservedBytes"] == 0
        assert _download(client, replay["file"], source="drive").content == b"payload"


@pytest.mark.parametrize("kind", ["asset", "import"])
def test_recover_copy_after_storage_write_and_before_sql_commit(drive, monkeypatch, kind):
    initialize_database()
    payload = b"copy recovery"
    with _sample_users() as users:
        publisher, _ = users["student"][0]
        receiver, receiver_user = users["teacher"][0]
        source = _upload(publisher, "recover-copy.txt", payload)["file"]
        task_id = _new_task(publisher, "复制恢复")
        if kind == "asset":
            actor = publisher
            path = f"/tasks/{task_id}/assets/from-drive"
            draft_revision = _detail(publisher, task_id)["draftRevision"]
            body = {"fileId": source["fileId"], "expectedFileRevision": source["revision"],
                    "expectedDraftRevision": draft_revision}
        else:
            asset = _attach(publisher, task_id, source)["file"]
            _publish(publisher, task_id, [receiver_user["userId"]])
            actor = receiver
            path = "/me/drive/import-task-file"
            body = {"taskFileId": asset["fileId"], "expectedSourceRevision": asset["revision"]}

        targets = []
        drive.on_copy = targets.append
        key = str(uuid4())
        with monkeypatch.context() as fault:
            def crash(*_):
                raise RuntimeError("simulated process exit before SQL commit")

            fault.setattr(drive_operations, "_finish", crash)
            with pytest.raises(RuntimeError, match="simulated process exit"):
                _write(actor, "POST", path, body, key=key, status=202)

        with closing(get_connection()) as db:
            op = db.execute("SELECT * FROM user_file_operations WHERE status='pending'").fetchone()
        assert op["kind"] == kind and targets == [op["storage_key"]]
        assert json.loads(op["command_json"])["file"]["name"] == "recover-copy.txt"
        assert drive.file_metadata(op["storage_key"]).operation_id == op["id"]
        if kind == "asset":
            assert _detail(publisher, task_id)["draftRevision"] == draft_revision
            assert _detail(publisher, task_id)["attachments"] == []
        else:
            assert _list(receiver)["items"] == []
            assert _list(receiver)["reservedBytes"] == len(payload)

        _retry_pending(op["id"])
        replay = _write(actor, "POST", path, body, key=key, status=202)
        assert replay["status"] == "ready" and replay["operationId"] == op["id"]
        file = replay["file"]
        assert file["fileId"] == op["file_id"]
        assert targets == [op["storage_key"]]
        if kind == "asset":
            detail = _detail(publisher, task_id)
            assert detail["draftRevision"] == draft_revision + 1 and detail["attachments"] == [file]
        else:
            assert _list(receiver)["items"] == [file]
            assert _list(receiver)["reservedBytes"] == 0 and _list(receiver)["usedBytes"] == len(payload)
        assert _download(actor, file, source="task" if kind == "asset" else "drive").content == payload


def test_copy_rechecks_source_deletion_and_assignment_changes(drive):
    initialize_database()
    with _sample_users() as users:
        sender, _ = users["teacher"][0]
        receiver, receiver_user = users["student"][0]
        source = _upload(sender, "source.txt", b"source")["file"]
        task_id = _new_task(sender, "并发复制")
        rejected_keys = []

        def delete_source(target):
            rejected_keys.append(target)
            assert _remove(sender, source)["status"] == "ready"

        drive.on_copy = delete_source
        operation = _attach(sender, task_id, source)
        assert operation["status"] == "pending"
        assert _detail(sender, task_id)["attachments"] == []
        _retry_pending(operation["operationId"])
        source_failure = sender.get("/api/file-operations/" + operation["operationId"]).json()
        assert source_failure["errorCode"] == "SOURCE_CHANGED"
        assert not drive.objects

        _publish(sender, task_id, [receiver_user["userId"]])
        instance = _enter(receiver, task_id)
        own = _upload(receiver, "response.txt", b"response")["file"]

        def revoke(target):
            rejected_keys.append(target)
            _revoke(sender, receiver, task_id)

        drive.on_copy = revoke
        operation = _write(receiver, "POST", "/task-nodes/" + instance["nodeInstanceId"] + "/copy-from-drive", {
            "fileId": own["fileId"], "expectedFileRevision": own["revision"],
            "expectedDraftRevision": 0, "expectedAssignmentRevision": instance["assignmentRevision"],
        }, status=202)
        _retry_pending(operation["operationId"])
        assert receiver.get("/api/file-operations/" + operation["operationId"]).json()["status"] == "failed"
        assert all(key not in drive.objects for key in rejected_keys)
        assert _download(receiver, own, source="drive").content == b"response"
        with closing(get_connection()) as db:
            assert db.execute("SELECT COUNT(*) FROM task_file_snapshots").fetchone()[0] == 0


def test_legacy_teacher_files_migrate_without_copy_and_share_capacity(drive, monkeypatch):
    with monkeypatch.context() as old:
        old.setattr(drive_migration, "migrate_drive", lambda: None)
        initialize_database()
    token = _seed_user("teacher", 11, "教师旧文件")
    original_id = str(uuid4())
    with closing(get_connection()) as db, db:
        db.execute(
            """INSERT INTO teacher_drive_files(id,owner_teacher_id,original_name,content_type,size_bytes,storage_key,created_at)
               VALUES (?,11,'历史文件.txt','text/plain',6,'legacy/key',?)""", (original_id, utc_now_iso()),
        )
    drive._store("legacy/key", b"legacy", {})
    initialize_database()
    initialize_database()
    client, user = _client("teacher", token)
    with client:
        file, = _list(client)["items"]
        assert file["fileId"] == original_id
        assert _download(client, file, source="drive").content == b"legacy"
        assert _list(client)["usedBytes"] == 6
        assert client.get("/api/me/drive/files/" + original_id + "/content", params={
            "generation": user["userGeneration"] + "-old",
        }).status_code == 409
        library = client.get("/api/workflow-admin/material-library")
        assert library.status_code == 200, library.text
        assert library.json()["personalFiles"] == [file]
        response = client.post("/api/workflow-admin/personal-files", files={"file": ("legacy-upload.txt", b"legacy upload")})
        assert response.status_code == 201, response.text
        added = response.json()
        assert _download(client, added, source="drive").content == b"legacy upload"
        monkeypatch.setattr(settings, "drive_user_quota_bytes", _list(client)["usedBytes"])
        blocked = client.post("/api/workflow-admin/personal-files", files={"file": ("over.txt", b"1")})
        assert blocked.status_code == 422, blocked.text
        assert blocked.json()["detail"]["code"] == "QUOTA_EXCEEDED"
        monkeypatch.setattr(settings, "unified_drive", False)
        _upload(client, "disabled.txt", b"disabled", status=503)
        assert _download(client, file, source="drive").content == b"legacy"
        compatible = client.post("/api/workflow-admin/personal-files", files={"file": ("compatible.txt", b"1")})
        assert compatible.status_code == 201, compatible.text
        legacy_delete = client.delete("/api/workflow-admin/personal-files/" + original_id)
        assert legacy_delete.status_code == 200, legacy_delete.text
        assert _list(client)["items"] == [compatible.json(), added]
    assert "legacy/key" not in drive.objects
