"""Single administrator authority and private Bot capabilities, isolated state."""
import asyncio
import hashlib
from contextlib import closing
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from test_canonical_assistant_conversations import people as people_fixture
from test_canonical_bot_tasks import _app, _binding, _task

from app.api.routes import bot as bot_routes
from app.api.routes import database_admin, user_admin
from app.core.config import settings
from app.core.database import get_connection
from app.core.extension_state import StateConflict
from app.repositories import (
    administrator_roles,
    bot_outbox,
    bound_flow_runtime,
    group_flow_tasks,
    student_companion,
    users,
)
from app.services import bot_integration, user_identity
from app.services.bot_task_identity import receiver_record
from app.services.security import (
    create_student_session,
    create_teacher_session,
    system_capabilities,
    system_role,
)

people = people_fixture
pytest_plugins = ("test_memory_agent_gateway",)


def personal_app(identity):
    app = _app(identity)
    app.add_exception_handler(StateConflict, lambda request, exc: JSONResponse({"detail": str(exc)}, status_code=409))
    return app


@pytest.fixture
def environment(people, monkeypatch):
    tx, _, persons = people
    monkeypatch.setattr(settings, "unified_identity_read", True)
    monkeypatch.setattr(settings, "unified_identity_write", True)
    result = {}
    for kind in ("teacher", "student"):
        with closing(get_connection()) as db, db:
            token = (create_teacher_session(1, auth_method="password", connection=db) if kind == "teacher"
                     else create_student_session(db, 1, auth_method="password"))
        cookie, _ = user_identity.exchange_session({kind: token}, kind)
        result[kind] = {"cookie": cookie, "record": users.read_session(hashlib.sha256(cookie.encode()).hexdigest()),
                        "person": persons[kind]}
    return tx, result


def test_administrator_role_is_explicit_generation_scoped_and_not_source_inherited(environment):
    _, env = environment
    admin, target = env["teacher"]["record"], env["student"]["person"]
    administrator_roles.set_role(admin, target["userId"], target["userGeneration"], "administrator")
    with closing(get_connection()) as db:
        context = user_identity.recheck_user_session(db, env["student"]["record"])
        assert context["systemRole"] == "system_admin" and "account.manage" in context["capabilities"]
        row = users.account_row(db, "teacher", 1)
        assert system_capabilities("teacher", {**dict(row), "auth_method": "bot_binding"}, db) == []
        assert system_capabilities("teacher", {**dict(row), "auth_method": "legacy_unknown"}, db) == []
        # The canonical administrator grant is authoritative; changing the
        # legacy compatibility role field in a copied row cannot revoke it.
        assert system_role("teacher", {**dict(row), "role": "teacher"}, db) == "system_admin"
    administrator_roles.set_role(admin, target["userId"], target["userGeneration"], "user")
    with closing(get_connection()) as db:
        assert user_identity.recheck_user_session(db, env["student"]["record"])["capabilities"] == []
    with pytest.raises(HTTPException):
        administrator_roles.set_role(env["student"]["record"], target["userId"], target["userGeneration"], "administrator")
    with pytest.raises((StateConflict, HTTPException)):
        administrator_roles.set_role(admin, target["userId"], "old-generation", "administrator")
    with pytest.raises(HTTPException):
        administrator_roles.set_role(admin, admin["userId"], admin["userGeneration"], "user")


@pytest.mark.parametrize("kind", ["teacher", "student"])
@pytest.mark.parametrize("administrator", [True, False])
def test_phone_requirement_depends_on_current_role_not_credential_source(environment, kind, administrator):
    _, env = environment
    person = env[kind]["person"]
    if administrator and kind == "student":
        administrator_roles.set_role(env["teacher"]["record"], person["userId"], person["userGeneration"], "administrator")
    with closing(get_connection()) as db, db:
        db.execute(f"UPDATE {kind}_accounts SET phone=NULL WHERE id=1")
        if not administrator:
            if kind == "teacher":
                db.execute("UPDATE teacher_accounts SET role='teacher' WHERE id=1")
            db.execute("DELETE FROM user_administrator_roles WHERE user_id=? AND user_generation=?",
                       (person["userId"], person["userGeneration"]))
    _, context = user_identity.read_user_session(env[kind]["cookie"])
    assert ("phone_binding_required" in context["restrictedActions"]) is (not administrator)
    with closing(get_connection()) as db:
        if administrator:
            assert user_identity.recheck_user_session(db, env[kind]["record"])["restrictedActions"] == []
        else:
            with pytest.raises(HTTPException) as denied:
                user_identity.recheck_user_session(db, env[kind]["record"])
            assert denied.value.detail["code"] == "ACCOUNT_RESTRICTED"


def test_canonical_management_http_uses_user_targets_and_current_permissions(environment):
    _, env = environment
    target = env["student"]["person"]
    app = FastAPI()
    app.include_router(user_admin.router, prefix="/api/admin")
    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://test",
                                     cookies={"moyin_user_session": env["teacher"]["cookie"]}) as client:
            path = f"/api/admin/users/{target['userId']}"
            bad = await client.post(path + '/reset-password', json={"userGeneration": "obsolete"})
            assert bad.status_code == 409, bad.text
            granted = await client.put(path + '/administrator-role', json={"userGeneration": target["userGeneration"], "role": "administrator"})
            assert granted.status_code == 200, granted.text
            rows = await client.get('/api/admin/users?role=administrator')
            assert target["userId"] in [row["userId"] for row in rows.json()["items"]]
            protected = await client.post(path + '/reset-password', json={"userGeneration": target["userGeneration"]})
            assert protected.status_code == 409
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://test",
                                     cookies={"moyin_user_session": env["student"]["cookie"]}) as client:
            assert (await client.get('/api/admin/users')).status_code == 200
            administrator_roles.set_role(env["teacher"]["record"], target["userId"], target["userGeneration"], "user")
            assert (await client.get('/api/admin/users')).status_code == 403
    asyncio.run(run())


def test_canonical_administrator_capability_opens_sensitive_database_console(environment):
    _, env = environment
    app = FastAPI()
    app.include_router(database_admin.router, prefix="/api/admin/database")

    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://test",
                                     cookies={"moyin_user_session": env["teacher"]["cookie"]}) as client:
            allowed = await client.get("/api/admin/database/tables")
            assert allowed.status_code == 200, allowed.text
            assert isinstance(allowed.json(), list)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://test",
                                     cookies={"moyin_user_session": env["student"]["cookie"]}) as client:
            assert (await client.get("/api/admin/database/tables")).status_code == 403

    asyncio.run(run())


@pytest.mark.parametrize("kind", ["teacher", "student"])
def test_private_bot_memory_reflection_and_notification_preferences_are_canonical(environment, kind):
    tx, env = environment
    person = env[kind]["person"]
    identity = _binding(tx, person)
    other = env["student" if kind == "teacher" else "teacher"]["person"]
    other_scope = {"user_id": other["userId"], "user_generation": other["userGeneration"]}
    student_companion.create_memory(1, content="其他用户私人记忆", status="active", **other_scope)
    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=personal_app(identity)), base_url="https://test") as client:
            created = await client.post('/api/bot/student/memories', json={"content": "喜欢分步解释"})
            assert created.status_code == 200, created.text
            memory_id = created.json()["id"]
            assert (await client.post(f'/api/bot/student/memories/{memory_id}/confirm')).status_code == 200
            own = await client.get('/api/bot/student/memories')
            assert [item["content"] for item in own.json()] == ["喜欢分步解释"]
            guard = {"expectedBindingId": identity["bindingId"], "expectedBoundAt": identity["boundAt"]}
            turn = await client.post('/api/bot/student/companion/turns', json={**guard, "sourceRef": "turn-1", "userText": "喜欢分步解释"})
            assert turn.status_code == 200, turn.text
            data = turn.json()
            reflected = await client.post('/api/bot/student/companion/reflections', json={**guard,
                "sourceTurnIds": data["pendingTurnIds"], "expectedVersion": data["profile"]["version"], "memoryActions": []})
            assert reflected.status_code == 200, reflected.text
            preferences = await client.put('/api/bot/student/notification-preferences', json={"channel": "wecom_ai_bot", "enabled": True,
                "eventTypes": ["published"], "quietStart": "22:00", "quietEnd": "07:00", "timezone": "Asia/Shanghai", "maxPerDay": 4})
            assert preferences.status_code == 200, preferences.text
            disabled = await client.patch('/api/bot/student/notification-preferences/enabled', json={**guard, "enabled": False})
            assert disabled.status_code == 200, disabled.text
            assert disabled.json()["maxPerDay"] == 4 and not disabled.json()["enabled"]
            paused = await client.put('/api/bot/student/companion/preferences', json={**guard, "enabled": False})
            assert paused.status_code == 200, paused.text
            assert paused.json()["turns"] == [] and paused.json()["memories"] == []
            assert (await client.delete(f'/api/bot/student/memories/{memory_id}')).status_code == 200
            tx.put('bindings/' + identity['bindingId'], {**tx.get('bindings/' + identity['bindingId']), 'generation': 'changed'})
            blocked = await client.get('/api/bot/student/memories')
            assert blocked.status_code in {403, 409}
    asyncio.run(run())
    assert [item["content"] for item in student_companion.list_memories(1, **other_scope)] == ["其他用户私人记忆"]


def test_first_binding_freezes_canonical_pair_and_rejects_later_generation_change(environment):
    tx, env = environment
    target = env["student"]["person"]
    code, _ = bot_integration.create_bind_code(account_role="student", account_id=1, created_by_teacher_id=1)
    bound = bot_integration.consume_bind_code(code=code, corp_id="channel", platform="wecom_ai_bot", wecom_user_id="new-peer")
    stored = tx.get('bindings/' + bound['bindingId'])
    assert (stored['moyinUserId'], stored['moyinUserGeneration']) == (target['userId'], target['userGeneration'])
    with closing(get_connection()) as db, db:
        db.execute("UPDATE student_accounts SET user_generation='new-generation' WHERE id=1")
    with pytest.raises(bot_integration.BotBindingError):
        bot_integration.resolve_binding(corp_id="channel", platform="wecom_ai_bot", wecom_user_id="new-peer")


def test_group_grant_requires_current_administrator_binding_and_revokes_on_rebind(environment):
    tx, env = environment
    person = env['student']['person']
    identity = _binding(tx, person)
    scope = {"channelId": "channel", "adapterId": "adapter", "groupId": "group", "senderId": identity["wecomUserId"]}
    with closing(get_connection()) as db, db:
        db.execute("INSERT INTO registration_allowlist(student_no,name,class_name,created_at) VALUES ('1','Alice','scope-class','2026-12-30')")
    with pytest.raises(group_flow_tasks.GroupFlowError):
        group_flow_tasks.set_grant(person["userId"], scope, ["scope-class"])
    administrator_roles.set_role(env['teacher']['record'], person['userId'], person['userGeneration'], 'administrator')
    grant = group_flow_tasks.set_grant(person['userId'], scope, ['scope-class'])
    assert grant['bindingId'] == identity['bindingId']
    assert group_flow_tasks.check_permission(scope, 'scope-class')['allowed'] is True
    tx.put('bindings/' + identity['bindingId'], {**tx.get('bindings/' + identity['bindingId']), 'generation': 'rebinding'})
    with pytest.raises(group_flow_tasks.GroupFlowError):
        group_flow_tasks.check_permission(scope, 'scope-class')


def test_canonical_deadline_reminder_revalidates_receiver_without_student_fk(environment):
    tx, env = environment
    person = env['teacher']['person']
    identity = _binding(tx, person)
    flow = _task(person, 'deadline', kind='announcement')
    instance = bound_flow_runtime.enter(receiver_record(identity), flow)
    due = (datetime.now(UTC) + timedelta(hours=2)).isoformat()
    with closing(get_connection()) as db, db:
        node = db.execute("SELECT id,node_key FROM node_instances WHERE flow_instance_id=?", (instance,)).fetchone()
        db.execute("INSERT INTO node_deadline_overrides(flow_instance_id,node_key,deadline_at,reason,created_by,created_at) VALUES (?,?,?,'test','1',?)",
                   (instance, node['node_key'], due, datetime.now(UTC).isoformat()))
    payload = {'flowId': flow, 'flowVersionId': flow + '-v', 'flowInstanceId': instance,
               'nodeInstanceId': node['id'], 'deadlineAt': due, 'window': 'today'}
    event = bot_outbox.enqueue_json_event('deadline_reminder', 'canonical-deadline', 'teacher', 1, payload)
    value = tx.get('outbox/' + event['id'])
    assert value['canonicalSubject']['userId'] == person['userId']
    assert bot_outbox._reminder_current(value)
    claimed = bot_outbox.claim_events(channel_id='channel', worker_id='test-worker', platform='wecom_ai_bot')
    assert len(claimed) == 1
    assert bot_outbox.validate_delivery(claimed[0]['id'], 'test-worker')['valid']
    with closing(get_connection()) as db, db:
        db.execute("UPDATE flow_roster_entries SET status='revoked' WHERE flow_id=?", (flow,))
    with pytest.raises(bot_outbox.OutboxConflictError):
        bot_outbox.validate_delivery(claimed[0]['id'], 'test-worker')


def test_signed_management_cannot_use_obsolete_role_snapshot(environment):
    _, env = environment
    target = env['student']['person']
    administrator_roles.set_role(env['teacher']['record'], target['userId'], target['userGeneration'], 'administrator')
    administrator_roles.set_role(env['teacher']['record'], target['userId'], target['userGeneration'], 'user')
    with pytest.raises(HTTPException):
        administrator_roles.set_role(env['student']['record'], env['teacher']['person']['userId'], env['teacher']['person']['userGeneration'], 'administrator')


def test_bind_code_audit_attributes_canonical_administrator_not_legacy_teacher_id(environment):
    _, env = environment
    administrator = env['student']['person']
    administrator_roles.set_role(env['teacher']['record'], administrator['userId'], administrator['userGeneration'], 'administrator')

    bot_integration.create_bind_code(
        account_role='teacher', account_id=1, created_by_teacher_id=1,
        issuer_user_id=administrator['userId'], issuer_generation=administrator['userGeneration'],
    )

    with closing(get_connection()) as db:
        audit = db.execute(
            "SELECT actor_id FROM audit_logs WHERE action='bot.bind_code.created' ORDER BY id DESC LIMIT 1"
        ).fetchone()
    assert audit['actor_id'] == f"user:{administrator['userId']}:{administrator['userGeneration']}"


def test_bind_code_http_accepts_canonical_target_and_rejects_stale_generation(environment, monkeypatch):
    _, env = environment
    target = env['student']['person']
    app = FastAPI()
    app.include_router(bot_routes.router, prefix="/api/bot")

    async def run():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="https://test",
            cookies={"moyin_user_session": env["teacher"]["cookie"]},
        ) as client:
            issued = await client.post("/api/bot/bind-codes", json={
                "userId": target["userId"], "userGeneration": target["userGeneration"],
            })
            assert issued.status_code == 200, issued.text
            assert issued.json()["userId"] == target["userId"]
            stale = await client.post("/api/bot/bind-codes", json={
                "userId": target["userId"], "userGeneration": "obsolete-generation",
            })
            assert stale.status_code == 409, stale.text
            monkeypatch.setattr(
                bot_routes, "create_bind_code",
                lambda **kwargs: (_ for _ in ()).throw(bot_integration.BotIntegrationError("target raced")),
            )
            raced = await client.post("/api/bot/bind-codes", json={
                "userId": target["userId"], "userGeneration": target["userGeneration"],
            })
            assert raced.status_code == 409, raced.text

    asyncio.run(run())
    with pytest.raises(bot_integration.BotIntegrationError, match="目标用户代次已变化"):
        bot_integration.create_bind_code(
            account_role="student", account_id=1,
            created_by_teacher_id=env["teacher"]["record"]["accountId"],
            issuer_user_id=env["teacher"]["record"]["userId"],
            issuer_generation=env["teacher"]["record"]["userGeneration"],
            target_user_id=target["userId"], target_user_generation="obsolete-generation",
        )


def test_admin_can_revoke_bindings_by_canonical_user_generation(environment):
    tx, env = environment
    target = env['student']['person']
    identity = _binding(tx, target)
    app = FastAPI()
    app.include_router(bot_routes.router, prefix="/api/bot")

    async def run():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="https://test",
            cookies={"moyin_user_session": env["teacher"]["cookie"]},
        ) as client:
            stale = await client.post(f"/api/bot/users/{target['userId']}/bindings/revoke", json={
                "userGeneration": "obsolete-generation",
            })
            assert stale.status_code == 409, stale.text
            revoked = await client.post(f"/api/bot/users/{target['userId']}/bindings/revoke", json={
                "userGeneration": target["userGeneration"],
            })
            assert revoked.status_code == 200, revoked.text

    asyncio.run(run())
    assert tx.get("bindings/" + identity["bindingId"])["status"] == "revoked"
