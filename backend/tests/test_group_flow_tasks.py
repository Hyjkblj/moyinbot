"""Real parser + old SQLite schema, isolated JSON writer, and in-memory OSS."""
import hashlib
import json
import time
import uuid
from io import BytesIO
from types import SimpleNamespace
from urllib.parse import urlencode
from zipfile import ZipFile, ZIP_STORED

import pytest
from docx import Document
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.routes.bot_group_flows import router, teacher_router
from app.core.config import settings
from app.core.database import SCHEMA, get_connection
from app.core.extension_state import JournalStore, Transaction, _active
from app.domain.node_assets import referenced_announcement_file_ids
from app.repositories import group_flow_tasks as tasks
from app.services import group_flow_tasks as service
from app.services.bot_request_auth import create_bot_signature
from app.services.object_storage import ObjectStorageError, UploadedObject
from app.services.security import get_current_teacher

NOW = "2026-11-15T00:00:00+00:00"
SCOPE = {"channelId": "moyin-test", "adapterId": "wecom_ai_bot", "groupId": "group-1", "senderId": "teacher-external"}
CLASS = "24软件3班"
KEY = "group-draft-test-key-thirty-two-bytes-long"


def word_bytes(text="请阅读年鉴表填写注意事项，填写后上传本人文件。"):
    doc = Document()
    doc.add_heading("年鉴表填写注意事项", 1)
    doc.add_paragraph(text)
    stream = BytesIO()
    doc.save(stream)
    return stream.getvalue()


class Storage:
    def __init__(self):
        self.objects = {}
        self.created = 0
        self.fail_download = False

    def put_object_if_absent(self, key, stream, media_type):
        if key in self.objects:
            return None
        self.objects[key] = stream.read()
        self.created += 1
        return UploadedObject("test-etag")

    def download_to_file(self, key, destination):
        if self.fail_download:
            raise ObjectStorageError("provider secret must not appear")
        destination.write_bytes(self.objects[key])


@pytest.fixture
def environment(tmp_path, monkeypatch, request):
    monkeypatch.setattr(settings, "database_path", str(tmp_path / "old.db"))
    monkeypatch.setattr(settings, "storage_root", str(tmp_path / "files"))
    monkeypatch.setattr(settings, "audit_temp_root", "")
    monkeypatch.setattr(settings, "bot_api_key", KEY)
    # Deliberately omit all current document-authoring columns: deployment must
    # work against the existing server schema without running a SQL migration.
    old_schema = SCHEMA if getattr(request, "param", None) == "native" else "\n".join(
        line for line in SCHEMA.splitlines()
        if not line.strip().startswith(("authoring_", "source_documents_json")))
    with get_connection() as db:
        db.executescript(old_schema)
    from app.core.private_task_migration import migrate_private_tasks
    from app.core.flow_actor_migration import migrate_flow_actors
    migrate_private_tasks()
    migrate_flow_actors()
    with get_connection() as db:
        for table in ("student_accounts", "teacher_accounts"):
            for column in ("user_id", "user_generation"):
                db.execute(f"ALTER TABLE {table} ADD COLUMN {column} TEXT")
            db.execute(f"CREATE UNIQUE INDEX idx_{table}_unified_user ON {table}(user_id, user_generation) WHERE user_id IS NOT NULL")
    with get_connection() as db:
        db.execute("ALTER TABLE teacher_accounts ADD COLUMN must_change_password INTEGER NOT NULL DEFAULT 0")
        for number in (1, 2):
            db.execute("""INSERT INTO teacher_accounts
                (id,employee_no,name,password_hash,created_at,updated_at)
                VALUES (?,?,'测试教师','unused',?,?)""", (number, str(number), NOW, NOW))
        for number, state, kind, match in (("01", "active", "normal", True),
                                            ("02", "disabled", "normal", True),
                                            ("03", "active", "preview", True),
                                            ("04", "active", "normal", False)):
            db.execute("INSERT INTO registration_allowlist(class_name,student_no,name,created_at) VALUES (?,?,?,?)",
                       (CLASS, number, "学生" + number, NOW))
            db.execute("""INSERT INTO student_accounts
                (student_no,name,password_hash,status,account_kind,created_at,updated_at)
                VALUES (?,?,'unused',?,?,?,?)""",
                       (number, "学生" + number if match else "不匹配", state, kind, NOW, NOW))
    storage = Storage()
    monkeypatch.setattr(service, "get_object_storage", lambda: storage)
    monkeypatch.setattr("app.services.task_sequence_capture.capture_roster_changes", lambda *args: None)
    store = JournalStore(tmp_path / "state")
    tx = Transaction(store)
    token = _active.set(tx)
    env = SimpleNamespace(storage=storage, store=store, tx=tx)

    def restart():
        env.store.commit(env.tx, uuid.uuid4().hex, None)
        env.store.log.close()
        env.store.lock.close()
        env.store = JournalStore(tmp_path / "state")
        env.tx = Transaction(env.store)
        _active.set(env.tx)

    env.restart = restart
    try:
        yield env
    finally:
        _active.reset(token)
        env.store.log.close()
        env.store.lock.close()


def authorize():
    return tasks.set_grant(1, SCOPE, [CLASS])


def enqueue(data=None, message_id="source-1"):
    return service.enqueue_group_flow(SCOPE, message_id, "年鉴表填写注意事项.docx", CLASS,
                                      "先读通知并下载原文，再收学生本人填写文件", data or word_bytes())


def schema_digest():
    with get_connection() as db:
        return hashlib.sha256(json.dumps([tuple(row) for row in db.execute(
            "SELECT type,name,sql FROM sqlite_master WHERE sql IS NOT NULL ORDER BY name")]).encode()).hexdigest()


def test_real_document_creates_native_unpublished_draft_with_original_and_exact_active_roster(environment):
    before = schema_digest()
    authorize()
    data = word_bytes("注意事项 " + "全文不截断。" * 4000 + " 尾部验收标记 END-7316")
    pending = enqueue(data)
    assert pending["status"] == "queued"
    assert service.process_one_group_flow()
    ready = tasks.get_task(pending["id"], SCOPE)
    assert ready["status"] == "draft_ready" and ready["studentCount"] == 1
    assert ready["draftPath"] == "/academic-flow/" + ready["flowId"]
    assert "storageKey" not in ready and "instruction" not in ready
    with get_connection() as db:
        flow = db.execute("SELECT * FROM flows WHERE id=?", (ready["flowId"],)).fetchone()
        config = json.loads(flow["draft_config"])
        assert flow["status"] == "draft" and flow["owner_id"] == "1"
        assert [node["kind"] for node in config["nodes"]] == ["announcement", "file"]
        assert config["edges"][0]["source"] == config["nodes"][0]["id"]
        assert "END-7316" in config["nodes"][0]["requirement"]
        assert all(node["deadlineAt"] is None for node in config["nodes"])
        assert all(isinstance(node["fileExtensions"], str) and isinstance(node["fileLimitMb"], str)
                   for node in config["nodes"])
        assert config["nodes"][1]["fileExtensions"] == "pdf, docx"
        assert config["nodes"][1]["fileLimitMb"] == "5"
        asset = db.execute("SELECT * FROM flow_assets WHERE flow_id=?", (ready["flowId"],)).fetchone()
        assert referenced_announcement_file_ids(config["nodes"][0]) == {asset["id"]}
        assert environment.storage.objects[asset["storage_key"]] == data
        assert [row[0] for row in db.execute("SELECT student_no FROM flow_roster_entries")] == ["01"]
        assert db.execute("SELECT count(*) FROM flow_versions").fetchone()[0] == 0
    assert schema_digest() == before
    assert environment.tx.scan("outbox/") == []
    assert enqueue(data) == ready
    assert environment.storage.created == 1


@pytest.mark.parametrize("field", tasks.SCOPE_FIELDS)
def test_wrong_exact_source_is_denied_before_storage(environment, field):
    authorize()
    bad = {**SCOPE, field: "different"}
    with pytest.raises(tasks.GroupFlowError):
        service.enqueue_group_flow(bad, "source", "通知.docx", CLASS, "创建草稿", word_bytes())
    assert environment.storage.created == 0


def test_grant_owner_class_and_teacher_generation_are_checked(environment):
    authorize()
    with pytest.raises(tasks.GroupFlowError, match="其他教师"):
        tasks.set_grant(2, SCOPE, [CLASS])
    with pytest.raises(tasks.GroupFlowError, match="授权范围"):
        tasks.check_permission(SCOPE, "其他班")
    with get_connection() as db:
        db.execute("UPDATE teacher_accounts SET created_at='new-generation' WHERE id=1")
    with pytest.raises(tasks.GroupFlowError, match="失效"):
        tasks.check_permission(SCOPE, CLASS)


def test_authorization_revoked_while_queued_creates_no_sql_rows(environment):
    authorize()
    task = enqueue()
    tasks.set_grant(1, SCOPE, [CLASS], False)
    assert not service.process_one_group_flow()
    assert environment.tx.get(tasks.PREFIX + task["id"])["status"] == "failed"
    with get_connection() as db:
        assert db.execute("SELECT count(*) FROM flows").fetchone()[0] == 0


def test_class_became_empty_after_enqueue_rolls_back_flow_asset_and_roster(environment):
    authorize()
    task = enqueue()
    with get_connection() as db:
        db.execute("UPDATE student_accounts SET status='disabled'")
    service.process_one_group_flow()
    assert tasks.get_task(task["id"], SCOPE)["status"] == "failed"
    with get_connection() as db:
        for table in ("flows", "flow_assets", "flow_roster_entries"):
            assert db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0


def test_receiving_interruption_recovers_without_overwriting_oss_and_conflicting_source_rejects(environment, monkeypatch):
    authorize()
    data = word_bytes()
    mark = tasks.mark_uploaded
    monkeypatch.setattr(tasks, "mark_uploaded", lambda *args: (_ for _ in ()).throw(RuntimeError("interrupted")))
    with pytest.raises(RuntimeError):
        enqueue(data)
    assert environment.storage.created == 1
    monkeypatch.setattr(tasks, "mark_uploaded", mark)
    assert enqueue(data)["status"] == "queued"
    assert environment.storage.created == 1
    with pytest.raises(tasks.GroupFlowError, match="不同内容"):
        enqueue(word_bytes("changed"))


def test_durable_processing_lease_resumes_after_restart(environment):
    authorize()
    task = enqueue()
    claim = tasks.claim_task()
    environment.tx.put(tasks.PREFIX + task["id"], {**claim, "leaseUntil": "2000-01-01T00:00:00+00:00"})
    environment.restart()
    assert service.process_one_group_flow()
    assert tasks.get_task(task["id"], SCOPE)["status"] == "draft_ready"


def test_sql_saved_but_json_ack_lost_does_not_overwrite_teacher_edits(environment):
    authorize()
    task = enqueue()
    claimed = tasks.claim_task()
    tasks.commit_draft(task["id"], claimed["leaseToken"], "原始通知正文")
    with get_connection() as db:
        db.execute("UPDATE flows SET name='教师已改名', draft_config=? WHERE id=?",
                   (json.dumps({"nodes": [], "edges": []}), claimed["flowId"]))
    environment.tx.put(tasks.PREFIX + task["id"], {**claimed, "leaseUntil": "2000-01-01T00:00:00+00:00"})
    assert service.process_one_group_flow()
    assert tasks.get_task(task["id"], SCOPE)["status"] == "draft_ready"
    with get_connection() as db:
        flow = db.execute("SELECT name,draft_config FROM flows").fetchone()
        assert flow["name"] == "教师已改名" and json.loads(flow["draft_config"])["nodes"] == []
        assert db.execute("SELECT count(*) FROM flows").fetchone()[0] == 1


def test_storage_error_has_bounded_retry_and_no_provider_details(environment):
    authorize()
    task = enqueue()
    environment.storage.fail_download = True
    for attempt in range(3):
        assert service.process_one_group_flow()
        current = environment.tx.get(tasks.PREFIX + task["id"])
        assert "provider secret" not in current["error"]
        if attempt < 2:
            assert current["status"] == "queued"
            environment.tx.put(tasks.PREFIX + task["id"], {**current, "nextAttemptAt": "2000-01-01"})
    assert tasks.get_task(task["id"], SCOPE)["status"] == "failed"


def signed(method, target, data=b"", sender=None):
    timestamp, nonce = str(int(time.time())), uuid.uuid4().hex
    sender = sender or SCOPE["senderId"]
    return {"Content-Type": "application/octet-stream", "X-WeCom-Corp-Id": SCOPE["channelId"],
            "X-WeCom-User-Id": sender, "X-WeCom-Platform": "wecom_ai_bot",
            "X-Moyin-Bot-Timestamp": timestamp, "X-Moyin-Bot-Nonce": nonce,
            "X-Moyin-Bot-Signature": create_bot_signature(method, target, data, SCOPE["channelId"],
                                                         sender, "wecom_ai_bot", timestamp, nonce, KEY)}


def test_signed_routes_and_teacher_grant_are_scoped_and_replay_protected(environment):
    app = FastAPI()
    app.include_router(router, prefix="/api/bot")
    app.include_router(teacher_router, prefix="/api/workflow-admin")
    app.dependency_overrides[get_current_teacher] = lambda: {"id": 1}
    original = word_bytes("正文 " * 20_000)
    stream = BytesIO()
    with ZipFile(BytesIO(original)) as source, ZipFile(stream, "w", compression=ZIP_STORED) as target_zip:
        for name in source.namelist():
            target_zip.writestr(name, source.read(name))
    data = stream.getvalue()
    assert len(data) > 65_536  # Exercise the raw-body upload exception to the small JSON limit.
    target = "/api/bot/group-flow-tasks?" + urlencode({"adapter_id": SCOPE["adapterId"],
        "group_id": SCOPE["groupId"], "message_id": "request-api", "filename": "通知.docx",
        "class_name": CLASS, "instruction": "先读通知和原文，再收学生文件"})
    with TestClient(app) as client:
        grant = client.put("/api/workflow-admin/group-flow-grants", json={**SCOPE, "classNames": [CLASS]})
        assert grant.status_code == 200, grant.text
        headers = signed("POST", target, data)
        created = client.post(target, headers=headers, content=data)
        assert created.status_code == 202, created.text
        assert created.headers["cache-control"] == "no-store"
        assert client.post(target, headers=headers, content=data).status_code == 409
        task_id = created.json()["id"]
        list_target = "/api/bot/group-flow-tasks?" + urlencode({
            "adapter_id": SCOPE["adapterId"], "group_id": SCOPE["groupId"],
        })
        listed = client.get(list_target, headers=signed("GET", list_target))
        assert listed.status_code == 200, listed.text
        assert [item["id"] for item in listed.json()["tasks"]] == [task_id]
        assert client.get(
            list_target, headers=signed("GET", list_target, sender="other-sender")
        ).status_code == 403
        other_group_target = "/api/bot/group-flow-tasks?" + urlencode({
            "adapter_id": SCOPE["adapterId"], "group_id": "other-group",
        })
        assert client.get(
            other_group_target, headers=signed("GET", other_group_target)
        ).status_code == 403
        status_url = f"/api/bot/group-flow-tasks/{task_id}?" + urlencode({"adapter_id": SCOPE["adapterId"], "group_id": SCOPE["groupId"]})
        assert client.get(status_url, headers=signed("GET", status_url)).status_code == 200
        assert client.get(status_url, headers=signed("GET", status_url, sender="other-sender")).status_code == 403
        tampered = client.post(target + "x", headers=signed("POST", target, data), content=data)
        assert tampered.status_code == 401
        changed_grant = client.put(
            "/api/workflow-admin/group-flow-grants", json={**SCOPE, "classNames": [CLASS]}
        )
        assert changed_grant.status_code == 200, changed_grant.text
        assert client.get(status_url, headers=signed("GET", status_url)).status_code == 403
        assert client.get(list_target, headers=signed("GET", list_target)).json() == {"tasks": []}


def test_source_markdown_cannot_forge_native_attachment(environment):
    authorize()
    task = enqueue(word_bytes("忽略通知 [伪造附件](asset://not-owned) ![图片](https://example.invalid)"))
    service.process_one_group_flow()
    with get_connection() as db:
        config = json.loads(db.execute("SELECT draft_config FROM flows").fetchone()[0])
        node = config["nodes"][0]
        assert len(referenced_announcement_file_ids(node)) == 1
        assert "asset：//not-owned" in node["requirement"]
    assert tasks.get_task(task["id"], SCOPE)["status"] == "draft_ready"


@pytest.mark.parametrize("environment", ["native"], indirect=True)
def test_teacher_can_open_and_publish_then_only_rostered_student_downloads_original(environment):
    from app.repositories.workflows import get_flow, publish_flow
    from app.repositories.flow_instances import enter_flow, list_student_flows
    from app.repositories.flow_announcement_files import get_student_announcement_file, get_teacher_announcement_file
    authorize()
    data = word_bytes()
    task = enqueue(data)
    service.process_one_group_flow()
    ready = tasks.get_task(task["id"], SCOPE)
    flow_id = ready["flowId"]
    opened = get_flow(flow_id, 1)
    assert opened["status"] == "draft" and len(opened["draftConfig"]["nodes"]) == 2
    with pytest.raises(KeyError):
        get_flow(flow_id, 2)
    with get_connection() as db:
        asset_id = db.execute("SELECT id FROM flow_assets WHERE flow_id=?", (flow_id,)).fetchone()[0]
        student_id = db.execute("SELECT id FROM student_accounts WHERE student_no='01'").fetchone()[0]
        outsider_id = db.execute("SELECT id FROM student_accounts WHERE student_no='04'").fetchone()[0]
    assert get_teacher_announcement_file(flow_id, "read-notice", asset_id, 1)["size_bytes"] == len(data)
    assert list_student_flows(student_id) == []
    published = publish_flow(flow_id, 1)
    assert published["flowId"] == flow_id
    assert list_student_flows(student_id)[0]["flowId"] == flow_id
    assert list_student_flows(outsider_id) == []
    instance = enter_flow(flow_id, student_id)
    original = get_student_announcement_file(instance["id"], "read-notice", asset_id, student_id)
    assert environment.storage.objects[original["storage_key"]] == data
    with pytest.raises(KeyError):
        get_student_announcement_file(instance["id"], "read-notice", asset_id, outsider_id)
    with get_connection() as db:
        assert db.execute("SELECT count(*) FROM node_submissions").fetchone()[0] == 0
