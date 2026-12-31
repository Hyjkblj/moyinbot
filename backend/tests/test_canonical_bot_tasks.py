"""Bot binding credentials exercise the same canonical receiver runtime as web."""
import asyncio
import json
from contextlib import closing

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from test_bot_integration import _bind, _request
from test_bot_integration import bot_client as signed_client_fixture
from test_canonical_assistant_conversations import people as people_fixture

from app.api.routes import bot
from app.core.database import get_connection
from app.repositories import bound_flow_runtime
from app.repositories.audit_jobs import retry_audit_job_for_user
from app.services.bot_task_identity import receiver_record
from app.services.user_identity import recheck_user_session

people = people_fixture
signed_client = signed_client_fixture
pytest_plugins = ("test_memory_agent_gateway",)
NOW = "2026-12-30T01:00:00+00:00"


@pytest.fixture(autouse=True)
def no_background_models(monkeypatch):
    from app.services import audit_job_worker, extension_worker

    async def idle(stop_event):
        return None

    monkeypatch.setattr(audit_job_worker, "_worker_loop", idle)
    monkeypatch.setattr(extension_worker, "run_extension_worker", idle)


def _binding(tx, person):
    key = "bot-" + person["accountType"]
    tx.put("bindings/" + key, {"subjectKey": person["subjectKey"], "status": "active", "boundAt": NOW,
           "lastSeenAt": NOW, "generation": "b1", "platform": "wecom_ai_bot",
           "channelId": "channel", "externalUserId": key,
           "moyinUserId": person["userId"], "moyinUserGeneration": person["userGeneration"]})
    return {"role": person["accountType"], "accountId": person["accountId"],
            "moyinUserId": person["userId"], "moyinUserGeneration": person["userGeneration"],
            "subjectKey": person["subjectKey"], "bindingId": key, "boundAt": NOW, "bindingGeneration": "b1",
            "platform": "wecom_ai_bot", "corpId": "channel", "wecomUserId": key,
            "phoneBound": True, "mustChangePassword": False}


def _task(person, suffix=None, *, kind="form"):
    flow = "bot-flow-" + (suffix or person["accountType"])
    config = {"nodes": [{"id": "form", "title": "办理表单", "kind": "form", "autoApprove": True,
                         "infoFields": [{"id": "field", "label": "内容", "type": "text", "required": True}]}], "edges": []}
    if kind == "announcement":
        config = {"nodes": [{"id": "notice", "title": "办理须知", "kind": "announcement"}], "edges": []}
    with closing(get_connection()) as db, db:
        db.execute("INSERT INTO flows(id,name,status,draft_config,created_at,updated_at) VALUES (?,?,'published',?,?,?)",
                   (flow, flow, json.dumps(config), NOW, NOW))
        db.execute("INSERT INTO flow_versions(id,flow_id,version_no,config_snapshot,config_hash,published_by,published_at) "
                   "VALUES (?,?,1,?,'bot-config','1',?)", (flow + '-v', flow, json.dumps(config), NOW))
        db.execute("INSERT INTO flow_roster_entries(flow_id,student_no,name,status,created_at,updated_at,updated_by,"
                   "receiver_user_id,receiver_user_generation,binding_state,assignment_revision,received_at) "
                   "VALUES (?,NULL,'receiver','active',?,?,'1',?,?,'bound',1,?)",
                   (flow, NOW, NOW, person["userId"], person["userGeneration"], NOW))
    return flow


def _app(identity):
    app = FastAPI()
    app.include_router(bot.router, prefix="/api/bot")
    app.dependency_overrides[bot._bot_identity] = lambda: identity
    return app


@pytest.mark.parametrize("kind", ["student", "teacher"])
def test_bot_task_lifecycle_is_canonical_and_idempotent(people, kind):
    tx, _, people = people
    person = people[kind]
    identity = _binding(tx, person)
    own, other = _task(person), _task(people["teacher" if kind == "student" else "student"])

    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=_app(identity)), base_url="https://test") as client:
            visible = await client.get("/api/bot/student/flows")
            assert visible.status_code == 200, visible.text
            assert [item["flowId"] for item in visible.json()] == [own]
            assert (await client.post(f"/api/bot/student/flows/{other}/enter")).status_code == 404
            entered = await client.post(f"/api/bot/student/flows/{own}/enter")
            assert entered.status_code == 200, entered.text
            instance = entered.json()
            node = instance["nodeInstances"][0]["id"]
            draft_path, submit_path = f"/api/bot/student/nodes/{node}/draft", f"/api/bot/student/nodes/{node}/submit"
            saved = await client.put(draft_path, json={"payload": {"field": "本人内容"}, "expectedDraftRevision": 0})
            assert saved.status_code == 200, saved.text
            conflict = await client.put(draft_path, json={"payload": {"field": "覆盖"}, "expectedDraftRevision": 0})
            assert conflict.status_code == 409 and conflict.json()["detail"]["code"] == "DRAFT_REVISION_CONFLICT"
            command = {"payload": {"field": "本人内容"}, "expectedDraftRevision": 1, "idempotencyKey": "bot-submit"}
            submitted = await client.post(submit_path, json=command)
            assert submitted.status_code == 200, submitted.text
            assert (await client.post(submit_path, json=command)).status_code == 200
            changed = await client.post(submit_path, json={**command, "payload": {"field": "其他内容"}})
            assert changed.status_code == 409 and changed.json()["detail"]["code"] == "IDEMPOTENCY_CONFLICT"
            instances = await client.get("/api/bot/student/instances")
            assert [item["id"] for item in instances.json()] == [instance["id"]]
            assert submitted.headers["cache-control"] == "no-store"
            with closing(get_connection()) as db:
                row = db.execute("SELECT * FROM flow_instances WHERE id=?", (instance["id"],)).fetchone()
                assert (row["receiver_user_id"], row["receiver_user_generation"]) == (person["userId"], person["userGeneration"])
                assert (row["student_account_id"] is None) == (kind == "teacher")
                assert db.execute("SELECT count(*) FROM node_submissions WHERE node_instance_id=?", (node,)).fetchone()[0] == 1
            with closing(get_connection()) as db, db:
                db.execute("UPDATE flow_roster_entries SET status='revoked' WHERE flow_id=?", (own,))
            assert (await client.get(f"/api/bot/student/instances/{instance['id']}")).status_code == 404
            assert (await client.get("/api/bot/student/flows")).json() == []
            assert (await client.post(submit_path, json=command)).status_code in {404, 422}
    asyncio.run(run())


@pytest.mark.parametrize("condition", ["unbind", "rebind", "generation", "delete", "password", "phone", "alias"])
def test_bot_task_transaction_rechecks_binding_and_canonical_account(people, condition):
    tx, _, people = people
    person = people["teacher"]
    identity = _binding(tx, person)
    _task(person)
    record = receiver_record(identity)
    assert bound_flow_runtime.assignments(record)
    if condition in {"unbind", "rebind"}:
        key = "bindings/" + identity["bindingId"]
        tx.put(key, {**tx.get(key), **({"status": "revoked"} if condition == "unbind" else {"generation": "b2"})})
    elif condition == "delete":
        tx.put("deletions/" + person["subjectKey"], {"status": "deleting"})
    elif condition == "alias":
        tx.delete("userAliases/" + person["subjectKey"].replace(":", "/"))
    else:
        column, value = {"generation": ("user_generation", "new"), "password": ("must_change_password", 1), "phone": ("phone", None)}[condition]
        with closing(get_connection()) as db, db:
            db.execute(f"UPDATE teacher_accounts SET {column}=? WHERE id=1", (value,))
    if condition == "phone":
        # Phone binding is a personal user requirement. Teacher-origin
        # management/runtime records are fenced by password and canonical
        # binding generation instead.
        assert bound_flow_runtime.assignments(record)
        return
    with pytest.raises(HTTPException) as error:
        bound_flow_runtime.assignments(record)
    assert error.value.status_code == 403
    with pytest.raises(HTTPException):
        retry_audit_job_for_user("missing-node", person["userId"], person["userGeneration"], receiver=record)


def test_bot_canonical_progress_is_private_read_only_and_revocable(people):
    tx, _, people = people
    person = people["teacher"]
    identity = _binding(tx, person)
    own = _task(person)
    _task(people["student"])

    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=_app(identity)), base_url="https://test") as client:
            summary = await client.get("/api/bot/student/work-summary")
            assert summary.status_code == 200, summary.text
            assert [item["flowId"] for item in summary.json()["items"]] == [own]
            assert summary.json()["items"][0]["flowInstanceId"] is None
            assert "config_snapshot" not in summary.text and "answers" not in summary.text
            progress = await client.get("/api/bot/student/progress")
            assert progress.status_code == 200, progress.text
            assert [item["flowId"] for item in progress.json()["snapshots"]] == [own]
            with closing(get_connection()) as db:
                assert not db.execute("SELECT 1 FROM flow_instances WHERE flow_version_id=?", (own + '-v',)).fetchone()
            with closing(get_connection()) as db, db:
                db.execute("UPDATE flow_roster_entries SET status='revoked' WHERE flow_id=?", (own,))
            assert (await client.get("/api/bot/student/work-summary")).json()["items"] == []
    asyncio.run(run())


def test_bot_binding_credential_cannot_replace_canonical_pair(people):
    tx, _, people = people
    record = receiver_record(_binding(tx, people["teacher"]))
    record.update(userId=people["student"]["userId"], userGeneration=people["student"]["userGeneration"])
    with closing(get_connection()) as db, pytest.raises(HTTPException):
        recheck_user_session(db, record)


def test_bot_credentials_do_not_grant_password_admin_capabilities(people):
    tx, _, people = people
    identity = _binding(tx, people["teacher"])
    with closing(get_connection()) as db:
        context = recheck_user_session(db, receiver_record(identity))
    assert context["capabilities"] == []


def test_signed_bot_executes_assignment_without_browser_session(signed_client):
    _bind(signed_client)
    identity = _request(signed_client, "GET", "/api/bot/me").json()
    person = {"accountType": identity["role"], "userId": identity["moyinUserId"],
              "userGeneration": identity["moyinUserGeneration"]}
    flow = _task(person, "signed", kind="announcement")
    signed_client.cookies.clear()
    visible = _request(signed_client, "GET", "/api/bot/student/flows")
    assert visible.status_code == 200, visible.text
    assert [item["flowId"] for item in visible.json()] == [flow]
    entered = _request(signed_client, "POST", f"/api/bot/student/flows/{flow}/enter")
    assert entered.status_code == 200, entered.text
    node = entered.json()["nodeInstances"][0]["id"]
    submitted = _request(signed_client, "POST", f"/api/bot/student/nodes/{node}/submit",
                         payload={"payload": {"confirmed": True}, "idempotencyKey": "signed-submit"})
    assert submitted.status_code == 200, submitted.text
    assert submitted.json()["status"] == "completed"
    assert "set-cookie" not in submitted.headers


def test_bot_instances_keep_authorized_older_publications(people):
    tx, _, people = people
    person = people["teacher"]
    identity = _binding(tx, person)
    flow = _task(person)
    receiver = receiver_record(identity)
    instance = bound_flow_runtime.enter(receiver, flow)
    with closing(get_connection()) as db, db:
        config = db.execute("SELECT config_snapshot FROM flow_versions WHERE id=?", (flow + '-v',)).fetchone()[0]
        db.execute("INSERT INTO flow_versions(id,flow_id,version_no,config_snapshot,config_hash,published_by,published_at) "
                   "VALUES (?,?,2,?,'next','1',?)", (flow + '-v2', flow, config, NOW))
    assert bound_flow_runtime.assignments(receiver)[0]["instanceId"] is None
    assert [item["id"] for item in bound_flow_runtime.instances(receiver)] == [instance]
    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=_app(identity)), base_url="https://test") as client:
            response = await client.get("/api/bot/student/instances")
            assert response.status_code == 200, response.text
            assert [item["id"] for item in response.json()] == [instance]
            assert (await client.get(f"/api/bot/student/instances/{instance}")).status_code == 200
    asyncio.run(run())
    with closing(get_connection()) as db, db:
        db.execute("UPDATE flow_versions SET status='archived' WHERE id=?", (flow + '-v',))
    assert bound_flow_runtime.instances(receiver) == []


def test_mapped_bot_reconciles_legacy_student_instances_before_runtime(people):
    tx, _, people = people
    person = people["student"]
    identity = _binding(tx, person)
    with closing(get_connection()) as db:
        assert db.execute("SELECT assignment_id FROM flow_instances WHERE id='instance-1'").fetchone()[0] is None
    resolved = bot._bot_identity({"corpId": "channel", "platform": "wecom_ai_bot", "userId": identity["wecomUserId"]})
    record = receiver_record(resolved)
    instances = bound_flow_runtime.instances(record)
    assert [item["id"] for item in instances] == ["instance-1"]
    with closing(get_connection()) as db, db:
        # The gateway fixture's flow config is empty; provide a supported node
        # without creating a second legacy-backed instance on enter.
        db.execute("UPDATE flow_versions SET config_snapshot=? WHERE id='version'", (json.dumps({
            "nodes": [{"id": "notice", "kind": "announcement", "title": "须知"}], "edges": []}),))
        row = db.execute("SELECT assignment_id,receiver_user_id,receiver_user_generation FROM flow_instances WHERE id='instance-1'").fetchone()
        assert row["assignment_id"] is not None
        assert (row["receiver_user_id"], row["receiver_user_generation"]) == (person["userId"], person["userGeneration"])
    assert bound_flow_runtime.enter(record, "flow") == "instance-1"
