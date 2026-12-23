"""Acceptance scenarios for task discovery and organization recipients."""

import json
from contextlib import closing, contextmanager
from uuid import uuid4

import pytest
from test_private_tasks import _client, _detail, _enter, _new_task, _publish, _sample_users, _write
from test_private_tasks import storage as storage  # noqa: PLC0414
from test_unified_drive import _attach, _download, _revoke, _upload
from test_unified_drive import drive as drive  # noqa: PLC0414

from app.core.config import settings
from app.core.database import get_connection, initialize_database
from app.repositories import organizations
from app.services.security import create_teacher_session, utc_now_iso


@pytest.fixture
def visibility(drive, monkeypatch):
    monkeypatch.setattr(settings, "unified_task_visibility", True)
    initialize_database()
    return drive


@contextmanager
def _admin():
    with closing(get_connection()) as db:
        account = db.execute("SELECT id FROM teacher_accounts WHERE role='super_admin'").fetchone()
    client, _ = _client("teacher", create_teacher_session(account["id"], auth_method="password"))
    with client:
        yield client


def _organizations(client):
    response = client.get("/api/organizations")
    assert response.status_code == 200, response.text
    return response.json()


def _create_org(client, name, parent=None):
    org_id = str(uuid4())
    key = str(uuid4())
    body = {"name": name, "type": "class" if parent else "organization", "parentId": parent, "expectedRevision": 0}
    created = _write(client, "PUT", "/organizations/" + org_id, body, key=key)
    assert created["organization"]["orgId"] == org_id
    assert _write(client, "PUT", "/organizations/" + org_id, body, key=key) == created
    return org_id


def _member(client, org_id, user, *, active=True):
    return _write(client, "PUT", f"/organizations/{org_id}/members/{user['userId']}", {
        "userGeneration": user["userGeneration"], "active": active,
        "expectedOrganizationRevision": _organizations(client)["organizationRevision"],
    })


def _set_access(client, task_id, visibility, org_ids=(), *, descendants=False, status=200):
    return _write(client, "PUT", f"/tasks/{task_id}/access", {
        "visibility": visibility, "organizationIds": list(org_ids), "includeDescendants": descendants,
        "expectedAclRevision": _detail(client, task_id)["aclRevision"],
    }, status=status)


def _discover(client, *, cursor=None, query="", limit=100, status=200):
    params = {"box": "visible", "query": query, "limit": limit}
    if cursor:
        params["cursor"] = cursor
    response = client.get("/api/tasks", params=params)
    assert response.status_code == status, response.text
    assert response.headers["Cache-Control"] == "no-store"
    return response.json()


def _preview(client, task_id, org_ids, *, user_ids=(), descendants=False):
    return _write(client, "POST", f"/tasks/{task_id}/recipient-preview", {
        "orgIds": org_ids, "userIds": list(user_ids), "includeDescendants": descendants,
    })


def _snapshot_request(client, task_id, preview):
    task = _detail(client, task_id)
    return {"previewRef": preview["previewRef"], "digest": preview["digest"],
            "expectedAclRevision": task["aclRevision"], "expectedRecipientRevision": task["recipientRevision"]}


def test_authenticated_discovery_only_projects_published_material(visibility, monkeypatch):
    with _sample_users() as users:
        sender, _ = users["student"][0]
        receiver, receiver_user = users["teacher"][0]
        viewer, _ = users["teacher"][1]
        task_id = _new_task(sender, "公告任务")
        _set_access(sender, task_id, "authenticated")
        other_task = _new_task(sender, "私有任务")
        private_file = _upload(sender, "task.txt", b"published instructions")["file"]
        asset = _attach(sender, task_id, private_file)["file"]
        path = f"/api/tasks/{task_id}"
        assert viewer.get(path).status_code == 404
        _download(viewer, asset, status=404)
        _publish(sender, other_task, [receiver_user["userId"]])
        _publish(sender, task_id, [receiver_user["userId"]])

        result = _discover(viewer, query="任务")
        assert result["total"] == 1
        item, = result["items"]
        assert item["taskId"] == task_id and item["relation"] == "viewer"
        assert _discover(viewer, query="私有")["total"] == 0
        detail = _detail(viewer, task_id)
        assert detail["attachments"] == [asset] and detail["allowedActions"] == ["task.read"]
        assert {"node", "aclRevision", "draftRevision", "assignment", "organizationIds", "updatedAt"}.isdisjoint(detail)
        assert _download(viewer, asset).content == b"published instructions"
        assert viewer.get(path + "/recipients").status_code == 403
        _write(viewer, "POST", f"/tasks/{task_id}/enter", status=403)
        instance = _enter(receiver, task_id)
        node = "/api/task-nodes/" + instance["nodeInstanceId"]
        upload = receiver.post(node + "/files", headers={"Idempotency-Key": str(uuid4())},
                               files={"file": ("reply.txt", b"private reply")}, data={
                                   "expectedDraftRevision": 0, "expectedAssignmentRevision": instance["assignmentRevision"],
                               })
        assert upload.status_code == 202, upload.text
        reply = upload.json()["file"]
        _write(receiver, "POST", f"/task-nodes/{instance['nodeInstanceId']}/submit", {
            "payload": {"response": "已完成"}, "expectedDraftRevision": 1,
            "expectedAssignmentRevision": instance["assignmentRevision"],
        }, status=201)
        _download(viewer, reply, status=404)
        assert viewer.get("/api/task-instances/" + instance["instanceId"]).status_code == 404

        _revoke(sender, receiver, task_id)
        assert _detail(receiver, task_id)["relation"] == "viewer"
        _download(receiver, reply, status=404)
        monkeypatch.setattr(settings, "unified_task_visibility", False)
        assert _detail(viewer, task_id)["relation"] == "viewer"
        _set_access(sender, other_task, "authenticated", status=422)
        _set_access(sender, task_id, "private")
        assert viewer.get(path).status_code == 404
        _download(viewer, asset, status=404)


def test_organization_tree_revocation_closes_cursor_and_inflight_download(visibility):
    with _sample_users() as users, _admin() as admin:
        sender, sender_user = users["student"][0]
        receiver, receiver_user = users["teacher"][0]
        viewer, viewer_user = users["teacher"][1]
        outsider, _ = users["student"][1]
        parent = _create_org(admin, "教务")
        child = _create_org(admin, "教务班", parent)
        _member(admin, parent, sender_user)
        _member(admin, child, viewer_user)
        task_id = _new_task(sender, "组织文件")
        _set_access(sender, task_id, "organization", [child], status=403)
        _set_access(sender, task_id, "organization", [parent])
        asset = _attach(sender, task_id, _upload(sender, "shared.txt", b"org file")["file"])["file"]
        _publish(sender, task_id, [receiver_user["userId"]])
        assert viewer.get("/api/tasks/" + task_id).status_code == 404
        assert _detail(receiver, task_id)["relation"] == "receiver"
        _set_access(sender, task_id, "organization", [parent], descendants=True)
        assert _detail(viewer, task_id)["relation"] == "viewer"
        assert outsider.get("/api/tasks/" + task_id).status_code == 404
        assert _download(viewer, asset).content == b"org file"

        second = _new_task(sender, "组织文件补充")
        _set_access(sender, second, "organization", [parent], descendants=True)
        _publish(sender, second, [receiver_user["userId"]])
        listing = _discover(viewer, query="组织文件", limit=1)
        assert listing["total"] == 2 and len(listing["items"]) == 1
        cursor = listing["nextCursor"]
        assert _discover(viewer, query="组织文件", cursor=cursor)["total"] == 2

        # A change during object open is seen before any bytes are returned.
        visibility.on_open = lambda: _member(admin, child, viewer_user, active=False)
        assert b"org file" not in _download(viewer, asset, status=404).content
        visibility.on_open = None
        assert _discover(viewer, query="组织文件", cursor=cursor, status=409)["detail"]["code"] == "AUTHORIZATION_CHANGED"
        assert _discover(viewer)["total"] == 0
        assert _download(receiver, asset).content == b"org file"
        _member(admin, child, viewer_user)

        refreshed = _discover(viewer, query="组织文件", limit=1)
        _set_access(sender, second, "private")
        assert _discover(viewer, query="组织文件", cursor=refreshed["nextCursor"], status=409)["detail"]["code"] == "AUTHORIZATION_CHANGED"
        assert _discover(viewer)["total"] == 1

        current = next(org for org in _organizations(admin)["items"] if org["orgId"] == parent)
        _write(admin, "PUT", f"/organizations/{parent}", {
            "name": current["name"], "type": current["type"], "parentId": child, "expectedRevision": current["revision"],
        }, status=422)


def test_recipient_snapshot_rechecks_before_freeze_and_deduplicates_after_freeze(visibility, monkeypatch):
    with _sample_users() as users, _admin() as admin:
        publisher, publisher_user = users["student"][0]
        receiver, receiver_user = users["teacher"][0]
        later, later_user = users["teacher"][1]
        parent = _create_org(admin, "项目组")
        child = _create_org(admin, "项目分组", parent)
        _member(admin, parent, publisher_user)
        _member(admin, parent, receiver_user)
        _member(admin, child, receiver_user)

        task_id = _new_task(publisher, "按组织追加接收人")
        _publish(publisher, task_id, [publisher_user["userId"]])
        path = f"/tasks/{task_id}/recipients"
        stale = _preview(publisher, task_id, [parent], user_ids=[receiver_user["userId"]], descendants=True)
        assert stale["count"] == 2
        _member(admin, child, later_user)
        assert _write(publisher, "PUT", path, _snapshot_request(publisher, task_id, stale), status=409)["detail"]["code"] == "AUTHORIZATION_CHANGED"
        _member(admin, child, later_user, active=False)
        preview = _preview(publisher, task_id, [parent], user_ids=[receiver_user["userId"]], descendants=True)
        assert preview["count"] == 2
        freeze = organizations.freeze_recipients

        def freeze_then_change(*args):
            frozen = freeze(*args)
            _member(admin, parent, receiver_user, active=False)
            _member(admin, child, receiver_user, active=False)
            _member(admin, child, later_user)
            return frozen

        monkeypatch.setattr(organizations, "freeze_recipients", freeze_then_change)
        key = str(uuid4())
        body = _snapshot_request(publisher, task_id, preview)
        result = _write(publisher, "PUT", path, body, key=key)
        assert result["changedCount"] == 1 and result["digest"] == preview["digest"]
        assert _write(publisher, "PUT", path, body, key=key) == result
        assert later.get("/api/tasks/" + task_id).status_code == 404
        instance = _enter(receiver, task_id)
        assert _enter(receiver, task_id)["instanceId"] == instance["instanceId"]
        with closing(get_connection()) as db:
            rows = db.execute(
                "SELECT * FROM flow_roster_entries WHERE flow_id=? AND receiver_user_id=?",
                (task_id, receiver_user["userId"]),
            ).fetchall()
            assert len(rows) == 1
            source = json.loads(rows[0]["source_json"])
            assert source["organizationIds"] == sorted([parent, child]) and source["explicit"]
            assert source["snapshotId"] == result["recipientSnapshotRef"] and source["frozenAt"] == result["frozenAt"]


@pytest.mark.parametrize("change", ["deactivate", "generation", "expire"])
def test_frozen_recipient_selection_rolls_back_as_a_batch(visibility, monkeypatch, change):
    with _sample_users() as users, _admin() as admin:
        sender, sender_user = users["student"][0]
        _, candidate = users["teacher"][0]
        org_id = _create_org(admin, "测试组织")
        _member(admin, org_id, sender_user)
        _member(admin, org_id, candidate)
        task_id = _new_task(sender, "冻结接收人验证")
        body = _snapshot_request(sender, task_id, _preview(sender, task_id, [org_id]))
        freeze = organizations.freeze_recipients

        def freeze_then_change(*args):
            frozen = freeze(*args)
            if change == "expire":
                return {**frozen, "expiresAt": "2000-01-01T00:00:00+00:00"}
            with closing(get_connection()) as db, db:
                if change == "deactivate":
                    db.execute("UPDATE teacher_accounts SET status='disabled' WHERE user_id=?", (candidate["userId"],))
                else:
                    db.execute("UPDATE teacher_accounts SET user_generation=? WHERE user_id=?",
                               ("g_" + uuid4().hex, candidate["userId"]))
            return frozen

        monkeypatch.setattr(organizations, "freeze_recipients", freeze_then_change)
        response = _write(sender, "PUT", f"/tasks/{task_id}/recipients", body, status=409)
        assert response["detail"]["code"] == ("RECIPIENT_SNAPSHOT_EXPIRED" if change == "expire" else "AUTHORIZATION_CHANGED")
        assert _detail(sender, task_id)["recipientRevision"] == 0
        assert sender.get(f"/api/tasks/{task_id}/recipients").json()["items"] == []


def test_class_import_checks_manifest_and_leaves_teacher_membership_explicit(visibility):
    with _sample_users() as users, _admin() as admin:
        student, student_user = users["student"][0]
        teacher, teacher_user = users["teacher"][0]
        now = utc_now_iso()
        with closing(get_connection()) as db, db:
            db.execute(
                """INSERT INTO registration_allowlist(class_name,student_no,name,created_at)
                   SELECT '现有班级',student_no,name,? FROM student_accounts WHERE user_id=?""",
                (now, student_user["userId"]),
            )
        assert teacher.get("/api/organizations/import-preview").status_code == 403
        report_response = admin.get("/api/organizations/import-preview")
        assert report_response.status_code == 200, report_response.text
        report = report_response.json()
        assert report["items"] == [{"name": "现有班级", "matchedCount": 1, "unmatchedCount": 0}]
        body = {"digest": report["digest"], "expectedOrganizationRevision": report["organizationRevision"]}
        key = str(uuid4())
        result = _write(admin, "POST", "/organizations/import", body, key=key)
        assert result["createdOrganizations"] == result["addedMembers"] == 1
        assert _write(admin, "POST", "/organizations/import", body, key=key) == result
        org, = _organizations(student)["items"]
        assert _organizations(teacher)["items"] == []
        path = f"/api/organizations/{org['orgId']}/members"
        assert teacher.get(path).status_code == 404
        assert [row["userId"] for row in student.get(path).json()["items"]] == [student_user["userId"]]
        _member(admin, org["orgId"], teacher_user)
        first = student.get(path, params={"limit": 1}).json()
        assert first["nextAfterUserId"]
        _member(admin, org["orgId"], teacher_user, active=False)
        assert student.get(path, params={"afterUserId": first["nextAfterUserId"],
                                         "organizationRevision": first["organizationRevision"]}).status_code == 409
        initialize_database()
        with closing(get_connection()) as db:
            assert db.execute("PRAGMA foreign_key_check").fetchall() == []
