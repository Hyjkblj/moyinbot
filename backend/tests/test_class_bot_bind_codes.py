from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Event
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from test_bot_integration import _login, _request
from test_bot_integration import bot_client as bot_client  # noqa: PLC0414 -- shared pytest fixture

from app.core.database import get_connection
from app.services import bot_class_codes, bot_integration
from app.services.bot_integration import (
    BotBindingError,
    consume_bind_code,
    create_bind_code,
)

CLASS_NAME = "2024软件工程1班"
PREVIEW = "/api/bot/bind-codes/class-preview"
ISSUE = "/api/bot/bind-codes/class-issue"
REVOKE = "/api/bot/bind-codes/revoke-unused"


@pytest.fixture
def class_client(bot_client: TestClient):
    with get_connection() as db:
        password_hash = db.execute("SELECT password_hash FROM student_accounts WHERE id = 1").fetchone()[0]
        for number in range(1, 38):
            name = "学生" if number == 1 else f"学生{number}"
            student_no = f"2026{number:04}"
            if number > 1:
                db.execute(
                    "INSERT INTO student_accounts (student_no,name,password_hash,status,account_kind,created_at,updated_at) "
                    "VALUES (?,?,?,?,?,'2026-01-01','2026-01-01')",
                    (student_no, name, password_hash, "inactive" if number == 35 else "active",
                     "preview" if number == 36 else "normal"),
                )
            db.execute(
                "INSERT INTO registration_allowlist (class_name,student_no,name,created_at) "
                "VALUES (?,?,?,'2026-01-01')",
                ("其他班" if number == 37 else CLASS_NAME,
                 student_no, "姓名已改变" if number == 34 else name),
            )
        db.executemany(
            "INSERT INTO registration_allowlist (class_name,student_no,name,created_at) VALUES (?,?,?,'2026-01-01')",
            [(CLASS_NAME, "", "资料不全"), (CLASS_NAME, "20269990", "未注册")],
        )
    _login(bot_client)
    return bot_client


def preview(client):
    response = client.post(PREVIEW, json={"className": CLASS_NAME})
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    return response.json()


def issue(client, data=None, request_id=None):
    return client.post(ISSUE, json={
        "className": CLASS_NAME, "digest": (data or preview(client))["digest"],
        "requestId": request_id or str(uuid4()),
    })


def test_preview_covers_whole_class_and_explains_skips_without_writing(class_client):
    data = preview(class_client)
    assert (data["total"], data["eligibleCount"], data["skippedCount"]) == (38, 33, 5)
    assert {item["reason"] for item in data["items"] if not item["eligible"]} == {
        "名单缺少学号或姓名", "学生尚未注册", "名单姓名与注册账号不一致",
        "学生账号已停用", "预览账号不能绑定",
    }
    with get_connection() as db:
        assert db.execute("SELECT count(*) FROM bot_bind_codes").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM audit_logs WHERE action LIKE 'bot.bind%'").fetchone()[0] == 0


@pytest.mark.parametrize("path,body", [
    (PREVIEW, {"className": CLASS_NAME}),
    (ISSUE, {"className": CLASS_NAME, "digest": "a" * 64, "requestId": str(uuid4())}),
    (REVOKE, {"codeIds": [str(uuid4())]}),
])
def test_batch_endpoints_require_super_admin(bot_client, path, body):
    assert bot_client.post(path, json=body).status_code == 401
    _login(bot_client, ordinary=True)
    assert bot_client.post(path, json=body).status_code == 403


def test_issue_preserves_schema_and_stores_only_hashes(class_client):
    with get_connection() as db:
        schema = db.execute("SELECT name,sql FROM sqlite_master ORDER BY name").fetchall()
    response = issue(class_client)
    assert response.status_code == 200, response.text
    data = response.json()
    assert (data["issuedCount"], data["skippedCount"]) == (33, 5)
    assert len({item["code"] for item in data["items"]}) == 33
    assert all(item["expiresAt"] is None for item in data["items"])
    with get_connection() as db:
        assert db.execute("SELECT name,sql FROM sqlite_master ORDER BY name").fetchall() == schema
        codes = [dict(row) for row in db.execute("SELECT * FROM bot_bind_codes")]
        audit = str([dict(row) for row in db.execute("SELECT * FROM audit_logs")])
    assert len(codes) == 33
    assert all(row["expires_at"] == "never" for row in codes)
    for item in data["items"]:
        assert item["command"] == f"/moyin bind {item['code']}"
        assert item["code"] not in str(codes)
        assert item["code"] not in audit


def test_long_lived_code_still_has_exactly_one_winner(class_client):
    item = issue(class_client).json()["items"][0]

    def consume(user):
        try:
            consume_bind_code(code=item["code"], corp_id="test", platform="wecom_ai_bot", wecom_user_id=user)
            return True
        except BotBindingError:
            return False

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(consume, ["a", "b"])) == [False, True]


def test_long_lived_and_legacy_expiry_are_checked_separately(class_client):
    code, expires = create_bind_code(account_role="student", account_id=1, created_by_teacher_id=1)
    assert expires is None
    with get_connection() as db:
        db.execute("UPDATE bot_bind_codes SET created_at = '2000-01-01T00:00:00+00:00'")
    assert _request(class_client, "POST", "/api/bot/bind/consume", payload={"code": code}).status_code == 200
    legacy, expiry = create_bind_code(account_role="student", account_id=1, created_by_teacher_id=1, ttl_seconds=900)
    assert datetime.fromisoformat(expiry) > datetime.now(UTC)
    with get_connection() as db:
        db.execute("UPDATE bot_bind_codes SET expires_at = '2000-01-01T00:00:00+00:00' WHERE used_at IS NULL")
    assert _request(class_client, "POST", "/api/bot/bind/consume", payload={"code": legacy}).status_code == 409


@pytest.mark.parametrize("expiry", ["invalid", "", "2099-01-01T00:00:00"])
def test_malformed_legacy_expiry_fails_closed(class_client, expiry):
    code, _ = create_bind_code(account_role="student", account_id=1, created_by_teacher_id=1)
    with get_connection() as db:
        db.execute("UPDATE bot_bind_codes SET expires_at = ?", (expiry,))
    assert _request(class_client, "POST", "/api/bot/bind/consume", payload={"code": code}).status_code == 409


def test_reissue_expires_old_unused_codes_without_unbinding(class_client):
    first = issue(class_client).json()["items"][0]
    assert _request(class_client, "POST", "/api/bot/bind/consume", payload={"code": first["code"]}).status_code == 200
    old = issue(class_client).json()["items"][0]
    new = issue(class_client).json()["items"][0]
    assert _request(class_client, "POST", "/api/bot/bind/consume", payload={"code": old["code"]}, user_id="other").status_code == 409
    assert _request(class_client, "POST", "/api/bot/bind/consume", payload={"code": new["code"]}).status_code == 200
    with get_connection() as db:
        assert db.execute("SELECT count(*) FROM wecom_identity_bindings WHERE status='active'").fetchone()[0] == 1


def test_revoke_only_affects_selected_unused_codes(class_client):
    items = issue(class_client).json()["items"]
    assert _request(class_client, "POST", "/api/bot/bind/consume", payload={"code": items[0]["code"]}).status_code == 200
    response = class_client.post(REVOKE, json={"codeIds": [items[0]["codeId"], items[1]["codeId"]]})
    assert response.json() == {"revokedCount": 1}
    assert class_client.post(REVOKE, json={"codeIds": [items[1]["codeId"]]}).json() == {"revokedCount": 0}
    assert _request(class_client, "POST", "/api/bot/bind/consume", payload={"code": items[1]["code"]}, user_id="second").status_code == 409
    assert _request(class_client, "POST", "/api/bot/bind/consume", payload={"code": items[2]["code"]}, user_id="third").status_code == 200
    with get_connection() as db:
        assert db.execute("SELECT count(*) FROM wecom_identity_bindings WHERE status='active'").fetchone()[0] == 2


@pytest.mark.parametrize("change", ["roster", "account", "code", "binding"])
def test_stale_preview_is_rejected_before_rotation(class_client, change):
    data = preview(class_client)
    with get_connection() as db:
        if change == "roster":
            db.execute("UPDATE registration_allowlist SET name='姓名变化' WHERE student_no='20260001'")
        elif change == "account":
            db.execute("UPDATE student_accounts SET status='inactive' WHERE id=1")
        elif change == "binding":
            db.execute("INSERT INTO wecom_identity_bindings VALUES ('new-binding','test','wecom_ai_bot','user','student',1,'active','2026-01-01','2026-01-01')")
    if change == "code":
        create_bind_code(account_role="student", account_id=1, created_by_teacher_id=1)
    assert issue(class_client, data).status_code == 409


def test_duplicate_request_does_not_rotate_codes(class_client):
    data, request_id = preview(class_client), str(uuid4())
    first = issue(class_client, data, request_id)
    assert first.status_code == 200
    assert issue(class_client, preview(class_client), request_id).status_code == 409
    assert _request(class_client, "POST", "/api/bot/bind/consume", payload={"code": first.json()["items"][0]["code"]}).status_code == 200


def test_issuance_failure_rolls_back_rotations_codes_and_audit(class_client, monkeypatch):
    old_code, _ = create_bind_code(account_role="student", account_id=1, created_by_teacher_id=1)
    data = preview(class_client)
    original = bot_class_codes.issue_bind_code_in_connection
    calls = 0

    def fail_after_first(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("simulated storage failure")
        return original(*args, **kwargs)

    monkeypatch.setattr(bot_class_codes, "issue_bind_code_in_connection", fail_after_first)
    with pytest.raises(RuntimeError, match="simulated"):
        issue(class_client, data)
    with get_connection() as db:
        assert db.execute("SELECT count(*) FROM bot_bind_codes").fetchone()[0] == 1
        assert db.execute("SELECT expires_at FROM bot_bind_codes").fetchone()[0] == "never"
        assert db.execute("SELECT count(*) FROM audit_logs WHERE action='bot.bind_code.created'").fetchone()[0] == 1
    assert _request(class_client, "POST", "/api/bot/bind/consume", payload={"code": old_code}).status_code == 200


def test_unknown_and_empty_eligible_classes_have_clear_errors(class_client):
    assert class_client.post(PREVIEW, json={"className": "不存在"}).status_code == 404
    with get_connection() as db:
        db.execute("UPDATE student_accounts SET status='inactive'")
    assert issue(class_client).status_code == 409


def test_oversized_class_is_rejected_before_any_code_is_issued(class_client):
    with get_connection() as db:
        db.executemany(
            "INSERT INTO registration_allowlist (class_name,name,created_at) VALUES ('大班',?,'2026-01-01')",
            [(f"学生{number}",) for number in range(1001)],
        )
    response = class_client.post(PREVIEW, json={"className": "大班"})
    assert response.status_code == 422
    assert "1000" in response.json()["detail"]
    with get_connection() as db:
        assert db.execute("SELECT count(*) FROM bot_bind_codes").fetchone()[0] == 0


def test_unassigned_class_and_new_single_code_contract(class_client):
    with get_connection() as db:
        db.execute("UPDATE registration_allowlist SET class_name = '' WHERE student_no='20260001'")
    data = class_client.post(PREVIEW, json={"className": ""}).json()
    assert data["eligibleCount"] == 1
    response = class_client.post("/api/bot/bind-codes", json={
        "role": "student", "account": "20260001", "name": "学生",
    })
    assert response.status_code == 200
    assert response.json()["expiresAt"] is None
    assert len(response.json()["code"]) == 16


def test_legacy_future_code_remains_valid_without_rewrite(class_client):
    code, _ = create_bind_code(account_role="student", account_id=1, created_by_teacher_id=1)
    expiry = (datetime.now(UTC) + timedelta(days=1)).isoformat()
    with get_connection() as db:
        db.execute("UPDATE bot_bind_codes SET expires_at = ?", (expiry,))
    assert _request(class_client, "POST", "/api/bot/bind/consume", payload={"code": code}).status_code == 200


def test_waiting_consumer_cannot_use_code_revoked_while_waiting(class_client, monkeypatch):
    code, _ = create_bind_code(account_role="student", account_id=1, created_by_teacher_id=1)
    initial = datetime.now(UTC)
    clock = [initial]
    waiting = Event()

    class ObserveWriteLock:
        def __init__(self):
            self.connection = get_connection()

        def __enter__(self):
            self.connection.__enter__()
            return self

        def __exit__(self, *args):
            return self.connection.__exit__(*args)

        def execute(self, sql, *args):
            if sql == "BEGIN IMMEDIATE":
                waiting.set()
            return self.connection.execute(sql, *args)

    monkeypatch.setattr(bot_integration, "get_connection", ObserveWriteLock)
    monkeypatch.setattr(bot_integration, "_now", lambda: clock[0])
    with ThreadPoolExecutor(max_workers=1) as pool:
        with get_connection() as db:
            db.execute("BEGIN IMMEDIATE")
            consumer = pool.submit(
                consume_bind_code, code=code, corp_id="test", platform="wecom_ai_bot", wecom_user_id="waiting",
            )
            assert waiting.wait(timeout=5)
            db.execute("UPDATE bot_bind_codes SET expires_at = ?", ((initial + timedelta(seconds=1)).isoformat(),))
            clock[0] = initial + timedelta(seconds=2)
        with pytest.raises(BotBindingError, match="过期或失效"):
            consumer.result(timeout=5)
    with get_connection() as db:
        assert db.execute("SELECT used_at FROM bot_bind_codes").fetchone()[0] is None
