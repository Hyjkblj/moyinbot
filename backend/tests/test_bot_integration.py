import json
import secrets
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.config import SuperAdminConfig, settings
from app.core.database import get_connection, initialize_database
from app.main import app
from app.services.bot_integration import (
    BotBindingError,
    BotSsoError,
    consume_bind_code,
    consume_sso_token,
    create_bind_code,
    create_sso_token,
    resolve_binding,
    revoke_bindings,
)
from app.services.bot_request_auth import create_bot_signature
from app.services.security import hash_password

TEST_BOT_KEY = "moyin-test-key-with-at-least-32-bytes"


@pytest.fixture
def bot_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.setattr(settings, "database_path", str(tmp_path / "bot.db"))
    monkeypatch.setattr(settings, "bot_api_key", TEST_BOT_KEY)
    monkeypatch.setattr(settings, "bot_public_base_url", "https://moyin.test")
    monkeypatch.setattr(
        settings,
        "super_admins",
        [SuperAdminConfig(name="管理员", account="00001", password="Pass1234")],
    )
    initialize_database()
    with get_connection() as connection:
        now = "2026-01-01T00:00:00+00:00"
        for employee_no, name, role in [("00002", "普通教师", "teacher")]:
            connection.execute(
                """INSERT INTO teacher_accounts
                   (employee_no, name, password_hash, role, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (employee_no, name, hash_password("Pass1234"), role, now, now),
            )
        connection.execute(
            """INSERT INTO student_accounts
               (student_no, name, password_hash, must_change_password, phone, created_at, updated_at)
               VALUES (?, ?, ?, 0, ?, ?, ?)""",
            ("20260001", "学生", hash_password("Pass1234"), "13800138000", now, now),
        )
    with TestClient(app) as client:
        yield client


def _request(
    client: TestClient,
    method: str,
    path: str,
    *,
    payload: object = None,
    user_id: str = "wecom-user-1",
    timestamp: str | None = None,
    nonce: str | None = None,
    signature: str | None = None,
):
    body = b"" if payload is None else json.dumps(payload, separators=(",", ":")).encode()
    timestamp = timestamp or str(int(time.time()))
    nonce = nonce or secrets.token_urlsafe(24)
    headers = {
        "X-WeCom-Corp-Id": "corp-test",
        "X-WeCom-User-Id": user_id,
        "X-WeCom-Platform": "wecom",
        "X-Moyin-Bot-Timestamp": timestamp,
        "X-Moyin-Bot-Nonce": nonce,
        "X-Moyin-Bot-Signature": signature
        or create_bot_signature(
            method, path, body, "corp-test", user_id, "wecom", timestamp, nonce, TEST_BOT_KEY
        ),
    }
    if payload is not None:
        headers["Content-Type"] = "application/json"
    return client.request(method, path, content=body, headers=headers)


def _worker_request(
    client: TestClient,
    method: str,
    path: str,
    *,
    payload: object = None,
    channel_id: str = "wecom-main-01",
    user_id: str = "worker:test",
):
    body = b"" if payload is None else json.dumps(payload, separators=(",", ":")).encode()
    timestamp = str(int(time.time()))
    nonce = secrets.token_urlsafe(24)
    headers = {
        "X-WeCom-Corp-Id": channel_id,
        "X-WeCom-User-Id": user_id,
        "X-WeCom-Platform": "wecom_ai_bot",
        "X-Moyin-Bot-Timestamp": timestamp,
        "X-Moyin-Bot-Nonce": nonce,
        "X-Moyin-Bot-Signature": create_bot_signature(
            method,
            path,
            body,
            channel_id,
            user_id,
            "wecom_ai_bot",
            timestamp,
            nonce,
            TEST_BOT_KEY,
        ),
    }
    if payload is not None:
        headers["Content-Type"] = "application/json"
    return client.request(method, path, content=body, headers=headers)


def _login(client: TestClient, *, ordinary: bool = False) -> None:
    response = client.post(
        "/api/auth/teacher/login",
        json={
            "employeeNo": "00002" if ordinary else "00001",
            "name": "普通教师" if ordinary else "管理员",
            "password": "Pass1234",
        },
    )
    assert response.status_code == 200


def _issue(
    client: TestClient, *, role: str = "student", account: str = "20260001", name: str = "学生"
) -> str:
    response = client.post(
        "/api/bot/bind-codes", json={"role": role, "account": account, "name": name}
    )
    assert response.status_code == 200, response.text
    return response.json()["code"]


def _bind(client: TestClient) -> str:
    _login(client)
    code = _issue(client)
    response = _request(client, "POST", "/api/bot/bind/consume", payload={"code": code})
    assert response.status_code == 200, response.text
    return code


def _sso_url(client: TestClient, path: str = "/student") -> str:
    response = _request(client, "POST", "/api/bot/sso-url", payload={"redirectPath": path})
    assert response.status_code == 200, response.text
    return response.json()["url"].replace("https://moyin.test", "")


def _private_response(response) -> None:
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["referrer-policy"] == "no-referrer"


def test_worker_can_read_minimal_student_display_data(bot_client: TestClient) -> None:
    response = _worker_request(bot_client, "GET", "/api/bot/operator/students/1")
    assert response.status_code == 200, response.text
    assert response.json() == {
        "accountId": 1,
        "studentNo": "20260001",
        "name": "学生",
    }
    assert "phone" not in response.json()

    denied = _worker_request(
        bot_client,
        "GET",
        "/api/bot/operator/students/1",
        user_id="wecom-user-1",
    )
    assert denied.status_code == 403


def _operator_student_binding(
    client: TestClient,
    *,
    user_id: str = "student-wecom-1",
    channel_id: str = "wecom-main-01",
    platform: str = "wecom_ai_bot",
) -> dict[str, object]:
    return consume_bind_code(
        code=_issue(client),
        corp_id=channel_id,
        platform=platform,
        wecom_user_id=user_id,
    )


def test_super_admin_reads_only_current_scoped_student_binding(bot_client: TestClient) -> None:
    _login(bot_client)
    _operator_student_binding(bot_client, channel_id="other-channel")
    _operator_student_binding(bot_client, platform="wecom")
    consume_bind_code(
        code=_issue(bot_client, role="teacher", account="00001", name="管理员"),
        corp_id="wecom-main-01",
        platform="wecom_ai_bot",
        wecom_user_id="teacher-wecom-1",
    )
    binding = _operator_student_binding(bot_client)

    response = bot_client.get(
        "/api/bot/operator/students/1/binding", params={"channel_id": "wecom-main-01"}
    )

    assert response.status_code == 200, response.text
    assert response.json() == {
        "accountId": 1,
        "studentNo": "20260001",
        "name": "学生",
        "platform": "wecom_ai_bot",
        "channelId": "wecom-main-01",
        "userId": "student-wecom-1",
        "moyinUserId": binding["moyinUserId"],
        "moyinUserGeneration": binding["moyinUserGeneration"],
        "bindingId": binding["bindingId"],
        "boundAt": binding["boundAt"],
        "bindingGeneration": binding["bindingGeneration"],
    }
    assert isinstance(response.json()["bindingGeneration"], str)
    _private_response(response)


@pytest.mark.parametrize(
    ("identity", "status_code"),
    [("anonymous", 403), ("worker", 403), ("student", 403), ("teacher", 403)],
)
def test_operator_binding_query_requires_super_admin_session(
    bot_client: TestClient, identity: str, status_code: int
) -> None:
    path = "/api/bot/operator/students/1/binding"
    if identity == "student":
        login = bot_client.post(
            "/api/auth/student/login",
            json={"studentNo": "20260001", "name": "学生", "password": "Pass1234"},
        )
        assert login.status_code == 200
    elif identity == "teacher":
        _login(bot_client, ordinary=True)
    if identity == "worker":
        response = _worker_request(bot_client, "GET", path + "?channel_id=wecom-main-01")
    else:
        response = bot_client.get(path, params={"channel_id": "wecom-main-01"})
    assert response.status_code == status_code
    _private_response(response)


def test_super_admin_cookie_does_not_authorize_worker_student_query(bot_client: TestClient) -> None:
    _login(bot_client)
    response = bot_client.get("/api/bot/operator/students/1")
    assert response.status_code == 401
    _private_response(response)
    assert _worker_request(bot_client, "GET", "/api/bot/operator/students/1").json() == {
        "accountId": 1,
        "studentNo": "20260001",
        "name": "学生",
    }


@pytest.mark.parametrize("state", ["none", "wrong_channel", "wrong_platform", "multiple"])
def test_operator_binding_query_rejects_missing_or_ambiguous_binding(
    bot_client: TestClient, state: str
) -> None:
    _login(bot_client)
    if state == "wrong_channel":
        _operator_student_binding(bot_client, channel_id="other-channel")
    elif state == "wrong_platform":
        _operator_student_binding(bot_client, platform="wecom")
    elif state == "multiple":
        _operator_student_binding(bot_client, user_id="student-wecom-1")
        _operator_student_binding(bot_client, user_id="student-wecom-2")

    response = bot_client.get(
        "/api/bot/operator/students/1/binding", params={"channel_id": "wecom-main-01"}
    )

    assert response.status_code == 409
    assert set(response.json()) == {"detail"}
    _private_response(response)


def test_operator_binding_query_ignores_revoked_bindings(bot_client: TestClient) -> None:
    _login(bot_client)
    old = _operator_student_binding(bot_client, user_id="old-student-wecom")
    current = _operator_student_binding(bot_client)
    revoke_bindings(
        account_role="student",
        account_id=1,
        actor_id="teacher:1",
        binding_id=old["bindingId"],
    )

    response = bot_client.get(
        "/api/bot/operator/students/1/binding", params={"channel_id": "wecom-main-01"}
    )

    assert response.status_code == 200, response.text
    assert response.json()["bindingId"] == current["bindingId"]
    assert response.json()["userId"] == "student-wecom-1"


@pytest.mark.parametrize("state", ["missing", "disabled", "preview"])
def test_operator_binding_query_rejects_unavailable_student(
    bot_client: TestClient, state: str
) -> None:
    _login(bot_client)
    _operator_student_binding(bot_client)
    account_id = 999 if state == "missing" else 1
    with get_connection() as connection:
        if state == "disabled":
            connection.execute("UPDATE student_accounts SET status = 'disabled' WHERE id = 1")
        elif state == "preview":
            connection.execute("UPDATE student_accounts SET account_kind = 'preview' WHERE id = 1")

    response = bot_client.get(
        f"/api/bot/operator/students/{account_id}/binding",
        params={"channel_id": "wecom-main-01"},
    )

    assert response.status_code == 404
    _private_response(response)


def test_operator_binding_query_does_not_reuse_prior_account_generation(
    bot_client: TestClient,
) -> None:
    _login(bot_client)
    _operator_student_binding(bot_client)
    with get_connection() as connection:
        connection.execute(
            "UPDATE student_accounts SET created_at = '2026-02-01T00:00:00+00:00' WHERE id = 1"
        )

    response = bot_client.get(
        "/api/bot/operator/students/1/binding", params={"channel_id": "wecom-main-01"}
    )

    assert response.status_code == 409
    _private_response(response)


@pytest.mark.parametrize("channel_id", [None, "", "  ", "x" * 257])
def test_operator_binding_query_rejects_invalid_channel(
    bot_client: TestClient, channel_id: str | None
) -> None:
    _login(bot_client)
    response = bot_client.get(
        "/api/bot/operator/students/1/binding",
        params={} if channel_id is None else {"channel_id": channel_id},
    )
    assert response.status_code == 422
    _private_response(response)


@pytest.mark.parametrize(
    ("field", "value", "status_code"),
    [("must_change_password", 1, 403), ("status", "disabled", 403)],
)
def test_operator_binding_query_respects_super_admin_account_gates(
    bot_client: TestClient, field: str, value: object, status_code: int
) -> None:
    _login(bot_client)
    with get_connection() as connection:
        connection.execute(
            f"UPDATE teacher_accounts SET {field} = ? WHERE employee_no = '00001'", (value,)
        )
    response = bot_client.get(
        "/api/bot/operator/students/1/binding", params={"channel_id": "wecom-main-01"}
    )
    assert response.status_code == status_code
    _private_response(response)


def _consume_sso(client: TestClient, url: str):
    return client.post(
        "/api/bot/sso/consume",
        data={"token": url.split("token=")[1]},
        headers={"Origin": "https://moyin.test"},
        follow_redirects=False,
    )


def test_bind_and_sso_credentials_are_single_use_and_not_persisted_in_audit(
    bot_client: TestClient,
) -> None:
    code = _bind(bot_client)
    identity = _request(bot_client, "GET", "/api/bot/me")
    assert identity.status_code == 200
    assert identity.json()["accountId"] == 1
    url = _sso_url(bot_client)
    # Repeated GET previews display only a confirmation page and set no cookie.
    for _ in range(2):
        preview = bot_client.get(url, follow_redirects=False)
        assert preview.status_code == 200
        assert "确认登录" in preview.text
        assert "set-cookie" not in preview.headers
        assert "default-src 'none'" in preview.headers["content-security-policy"]
        _private_response(preview)
    response = _consume_sso(bot_client, url)
    assert response.status_code == 303
    assert response.headers["location"] == "/student"
    assert "oa_session=" in response.headers["set-cookie"]
    _private_response(response)
    replay = _consume_sso(bot_client, url)
    assert replay.status_code == 401
    _private_response(replay)
    assert (
        _request(
            bot_client,
            "POST",
            "/api/bot/bind/consume",
            payload={"code": code},
            user_id="another-user",
        ).status_code
        == 409
    )
    with get_connection() as connection:
        rows = connection.execute(
            "SELECT action, after_data FROM audit_logs WHERE entity_type = 'bot_integration'"
        ).fetchall()
    assert {row["action"] for row in rows} >= {
        "bot.bind_code.created",
        "bot.binding.consumed",
        "bot.sso.issued",
        "bot.sso.consumed",
    }
    serialized = str([dict(row) for row in rows])
    assert code not in serialized
    assert url.split("token=")[1] not in serialized


@pytest.mark.parametrize("state", ["disabled", "password", "phone"])
def test_student_bot_respects_browser_security_requirements(
    bot_client: TestClient, state: str
) -> None:
    _bind(bot_client)
    with get_connection() as connection:
        if state == "disabled":
            connection.execute("UPDATE student_accounts SET status = 'disabled' WHERE id = 1")
        elif state == "password":
            connection.execute("UPDATE student_accounts SET must_change_password = 1 WHERE id = 1")
        else:
            connection.execute("UPDATE student_accounts SET phone = NULL WHERE id = 1")
    assert _request(bot_client, "GET", "/api/bot/student/flows").status_code == 403
    if state == "disabled":
        assert _request(bot_client, "GET", "/api/bot/me").status_code == 403
        assert (
            _request(
                bot_client, "POST", "/api/bot/sso-url", payload={"redirectPath": "/student"}
            ).status_code
            == 403
        )
    else:
        response = _consume_sso(bot_client, _sso_url(bot_client))
        assert response.status_code == 303
        assert response.headers["location"] == (
            "/student/change-password" if state == "password" else "/student"
        )
        assert bot_client.get("/api/auth/student/me").status_code == 200
        assert bot_client.get("/api/student/flows").status_code == 403


def test_binding_consumption_rechecks_disabled_account(bot_client: TestClient) -> None:
    _login(bot_client)
    code = _issue(bot_client)
    with get_connection() as connection:
        connection.execute("UPDATE student_accounts SET status = 'disabled' WHERE id = 1")
    response = _request(bot_client, "POST", "/api/bot/bind/consume", payload={"code": code})
    assert response.status_code == 409
    with get_connection() as connection:
        connection.execute("UPDATE student_accounts SET status = 'active' WHERE id = 1")
    # A denied consume did not burn the one-use owner code.
    retried = _request(bot_client, "POST", "/api/bot/bind/consume", payload={"code": code})
    assert retried.status_code == 200, retried.text
    with get_connection() as connection:
        assert connection.execute("SELECT status FROM student_accounts WHERE id=1").fetchone()[0] == "active"


@pytest.mark.parametrize(
    "path",
    [
        "/admin/database",
        "/profile",
        "/student-extra",
        "/student/../admin/database",
        "/student/%2e%2e/admin",
        "/student/flows/%2fadmin",
        "//evil.test/student",
        "/student\\admin",
        "/student?next=/admin",
        "/student#admin",
        "/student/flows/a/extra",
    ],
)
def test_sso_rejects_cross_role_and_normalization_bypasses(
    bot_client: TestClient, path: str
) -> None:
    _bind(bot_client)
    response = _request(bot_client, "POST", "/api/bot/sso-url", payload={"redirectPath": path})
    assert response.status_code == 422
    _private_response(response)


def test_only_administrator_issues_binding_codes_for_explicit_targets(bot_client: TestClient) -> None:
    _login(bot_client, ordinary=True)
    assert (
        bot_client.post(
            "/api/bot/bind-codes", json={"role": "student", "account": "20260001", "name": "学生"}
        ).status_code
        == 403
    )
    assert (
        bot_client.post(
            "/api/bot/bind-codes", json={"role": "teacher", "account": "00001", "name": "管理员"}
        ).status_code
        == 403
    )
    _login(bot_client)
    assert _issue(bot_client, role="student", account="20260001", name="学生")
    assert _issue(bot_client, role="teacher", account="00002", name="普通教师")
    assert bot_client.post("/api/bot/accounts/student/1/revoke").status_code == 200


@pytest.mark.parametrize("admin", [False, True])
def test_revocation_invalidates_outstanding_tokens_and_codes(
    bot_client: TestClient, admin: bool
) -> None:
    _bind(bot_client)
    url = _sso_url(bot_client)
    unused_code = _issue(bot_client)
    if admin:
        response = bot_client.post("/api/bot/accounts/student/1/revoke")
    else:
        response = _request(bot_client, "POST", "/api/bot/unbind")
    assert response.status_code == 200
    assert _request(bot_client, "GET", "/api/bot/me").status_code == 403
    response = _consume_sso(bot_client, url)
    assert response.status_code == 401
    _private_response(response)
    assert (
        _request(
            bot_client, "POST", "/api/bot/bind/consume", payload={"code": unused_code}
        ).status_code
        == 409
    )
    # A newly authorized bind must not revive a link issued before revocation.
    fresh = _issue(bot_client)
    assert (
        _request(bot_client, "POST", "/api/bot/bind/consume", payload={"code": fresh}).status_code
        == 200
    )
    assert _consume_sso(bot_client, url).status_code == 401


def test_hmac_rejects_unsigned_tampered_expired_and_replayed_requests(
    bot_client: TestClient,
) -> None:
    assert (
        bot_client.get("/api/bot/me", headers={"X-Moyin-Bot-Key": TEST_BOT_KEY}).status_code == 401
    )
    assert _request(bot_client, "GET", "/api/bot/me", signature="0" * 64).status_code == 401
    assert (
        _request(
            bot_client, "GET", "/api/bot/me", timestamp=str(int(time.time()) - 600)
        ).status_code
        == 401
    )
    _bind(bot_client)
    nonce = secrets.token_urlsafe(24)
    assert _request(bot_client, "GET", "/api/bot/me", nonce=nonce).status_code == 200
    response = _request(bot_client, "GET", "/api/bot/me", nonce=nonce)
    assert response.status_code == 409
    _private_response(response)


def test_sso_invalid_or_missing_token_never_caches_or_echoes_secret(bot_client: TestClient) -> None:
    secret = "unknown-secret-token-with-valid-shape-12345"
    response = bot_client.post(
        "/api/bot/sso/consume",
        data={"token": secret},
        headers={"Origin": "https://moyin.test"},
        follow_redirects=False,
    )
    assert response.status_code == 401
    assert secret not in response.text
    _private_response(response)
    missing = bot_client.get("/api/bot/sso/consume", follow_redirects=False)
    assert missing.status_code == 422
    _private_response(missing)


@pytest.mark.parametrize(
    "origin",
    [
        None,
        "null",
        "https://attacker.test",
        "https://moyin.test.attacker.test",
        "http://moyin.test",
    ],
)
def test_sso_cross_origin_posts_cannot_consume_token(
    bot_client: TestClient, origin: str | None
) -> None:
    _bind(bot_client)
    url = _sso_url(bot_client)
    headers = {} if origin is None else {"Origin": origin}
    response = bot_client.post(
        "/api/bot/sso/consume",
        data={"token": url.split("token=")[1]},
        headers=headers,
        follow_redirects=False,
    )
    assert response.status_code == 403
    assert "set-cookie" not in response.headers
    _private_response(response)
    assert _consume_sso(bot_client, url).status_code == 303


def test_sso_same_origin_fetch_metadata_allows_missing_origin(bot_client: TestClient) -> None:
    _bind(bot_client)
    url = _sso_url(bot_client)
    response = bot_client.post(
        "/api/bot/sso/consume",
        data={"token": url.split("token=")[1]},
        headers={
            "Sec-Fetch-Site": "same-origin",
            "Sec-Fetch-Mode": "navigate",
            "Sec-Fetch-Dest": "document",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303


def test_concurrent_sso_consumption_has_exactly_one_winner(bot_client: TestClient) -> None:
    _bind(bot_client)
    token = _sso_url(bot_client).split("token=")[1]

    def consume() -> bool:
        try:
            consume_sso_token(token)
            return True
        except BotSsoError:
            return False

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(lambda _: consume(), range(2))) == [False, True]


def test_concurrent_binding_consumption_has_exactly_one_winner(bot_client: TestClient) -> None:
    _login(bot_client)
    code = _issue(bot_client)

    def consume(user_id: str) -> bool:
        try:
            consume_bind_code(
                code=code, corp_id="corp-test", platform="wecom", wecom_user_id=user_id
            )
            return True
        except BotBindingError:
            return False

    users = ["student-1", "student-2"]
    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = dict(zip(users, pool.map(consume, users), strict=True))
    assert sorted(outcomes.values()) == [False, True]
    winner = next(user_id for user_id, accepted in outcomes.items() if accepted)
    from app.services.bot_integration import resolve_binding

    resolved = resolve_binding(corp_id="corp-test", platform="wecom", wecom_user_id=winner)
    assert resolved["accountId"] == 1
    loser = next(user_id for user_id, accepted in outcomes.items() if not accepted)
    with pytest.raises(BotBindingError):
        resolve_binding(corp_id="corp-test", platform="wecom", wecom_user_id=loser)


def test_expired_credentials_are_rejected_without_consumption(bot_client: TestClient) -> None:
    code, _ = create_bind_code(account_role="student", account_id=1,
                               created_by_teacher_id=1, ttl_seconds=1)
    time.sleep(1.05)
    assert (
        _request(bot_client, "POST", "/api/bot/bind/consume", payload={"code": code}).status_code
        == 409
    )
    with pytest.raises(BotBindingError):
        resolve_binding(corp_id="corp-test", platform="wecom", wecom_user_id="wecom-user-1")

    _login(bot_client)
    code = _issue(bot_client)
    assert _request(bot_client, "POST", "/api/bot/bind/consume", payload={"code": code}).status_code == 200
    binding = _request(bot_client, "GET", "/api/bot/me").json()
    token, _ = create_sso_token(account_role="student", account_id=1,
                                binding_id=binding["bindingId"], redirect_path="/student", ttl_seconds=1)
    time.sleep(1.05)
    with pytest.raises(BotSsoError):
        consume_sso_token(token)


@pytest.mark.parametrize(
    "base",
    [
        "",
        "http://moyin.test",
        "https://user:pass@moyin.test",
        "https://moyin.test/path",
        "https://moyin.test?token=value",
        "https://moyin.test#fragment",
    ],
)
def test_production_sso_requires_fixed_https_origin(
    bot_client: TestClient, monkeypatch: pytest.MonkeyPatch, base: str
) -> None:
    _bind(bot_client)
    monkeypatch.setattr(settings, "app_env", "production")
    monkeypatch.setattr(settings, "bot_public_base_url", base)
    response = _request(
        bot_client, "POST", "/api/bot/sso-url", payload={"redirectPath": "/student"}
    )
    assert response.status_code == 503
    _private_response(response)


def test_teacher_sso_preserves_password_reset_gate_and_admin_role(bot_client: TestClient) -> None:
    _login(bot_client)
    code = _issue(bot_client, role="teacher", account="00002", name="普通教师")
    assert (
        _request(bot_client, "POST", "/api/bot/bind/consume", payload={"code": code}).status_code
        == 200
    )
    assert (
        _request(
            bot_client, "POST", "/api/bot/sso-url", payload={"redirectPath": "/admin/database"}
        ).status_code
        == 422
    )
    with get_connection() as connection:
        connection.execute(
            "UPDATE teacher_accounts SET must_change_password = 1 WHERE employee_no = '00002'"
        )
    response = _consume_sso(bot_client, _sso_url(bot_client))
    assert response.status_code == 303
    assert response.headers["location"] == "/academic-flow"
    assert bot_client.get("/api/auth/teacher/me").json()["mustChangePassword"] is True
    assert _request(bot_client, "GET", "/api/bot/student/flows").status_code == 403
    assert (
        bot_client.post(
            "/api/bot/bind-codes", json={"role": "teacher", "account": "00002", "name": "普通教师"}
        ).status_code
        == 403
    )


def test_bound_system_admin_receives_password_login_link(bot_client: TestClient) -> None:
    _login(bot_client)
    code = _issue(bot_client, role="teacher", account="00001", name="管理员")
    assert _request(bot_client, "POST", "/api/bot/bind/consume", payload={"code": code}).status_code == 200
    url = _sso_url(bot_client, "/admin/database")
    assert url == "/login"
    # This fixture intentionally leaves unified_identity_read disabled, and the
    # database console requires a unified user session even for an administrator.
    assert bot_client.get("/api/admin/database/tables").status_code == 503


def test_bot_sso_cannot_issue_a_session_after_account_becomes_admin(bot_client: TestClient) -> None:
    _login(bot_client)
    code = _issue(bot_client, role="teacher", account="00002", name="普通教师")
    assert _request(bot_client, "POST", "/api/bot/bind/consume", payload={"code": code}).status_code == 200
    url = _sso_url(bot_client)

    bot_client.cookies.clear()
    with get_connection() as connection:
        connection.execute("UPDATE teacher_accounts SET role = 'super_admin' WHERE employee_no = '00002'")

    response = _consume_sso(bot_client, url)
    assert response.status_code == 401
    assert "set-cookie" not in response.headers
    assert bot_client.get("/api/admin/users").status_code == 503
