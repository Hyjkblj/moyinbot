"""Private self-report, governance withdrawal and human-support authorization."""

import asyncio
import importlib.util
import json
import sys
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi import HTTPException

from app.core.config import SuperAdminConfig, settings
from app.core.database import get_connection, initialize_database
from app.main import app
from app.services import psychology
from app.services.bot_integration import consume_sso_token, create_bind_code, create_sso_token
from app.services.security import create_session, create_teacher_session


@pytest.fixture
def private_psychology(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "database_path", str(tmp_path / "psychology.db"))
    monkeypatch.setattr(settings, "super_admins", [SuperAdminConfig(name="admin", account="00001", password="Pass1234")])
    monkeypatch.setattr(settings, "bot_api_key", "private-psychology-signature-key-at-least-32-bytes")
    monkeypatch.setattr(settings, "psychology_encryption_key", Fernet.generate_key().decode())
    monkeypatch.setattr(settings, "psychology_support_staff_ids", [2])
    monkeypatch.setattr(settings, "psychology_support_contacts", [
        {"title": "Configured contact", "phone": "12345"},
        {"title": "Invalid", "url": "javascript:alert(1)"},
    ])
    monkeypatch.setattr(settings, "psychology_retention_days", 30)
    catalog_path = tmp_path / "test-only-catalog.json"
    monkeypatch.setattr(settings, "psychology_catalog_path", str(catalog_path))
    now = datetime.now(UTC)
    # Synthetic fixture only: never packaged as a product scale or WHO instrument.
    scale = {"id": "synthetic_test", "version": "test-1", "title": "Synthetic test fixture",
             "status": "approved", "sourceUrl": "https://example.test/synthetic",
             "license": "Test fixture only", "reviewer": "Test reviewer fixture",
             "reviewedAt": (now - timedelta(days=1)).isoformat(),
             "reviewExpiresAt": (now + timedelta(days=10)).isoformat(),
             "minAge": 18, "maxAge": 99,
             "items": [{"id": "first", "text": "Fixture A"}, {"id": "second", "text": "Fixture B"}],
             "choices": [{"value": 0, "label": "Zero"}, {"value": 1, "label": "One"}, {"value": 2, "label": "Two"}],
             "scoring": {"type": "sum", "multiplier": 4}}
    catalog_path.write_text(json.dumps({"scales": [scale]}), encoding="utf-8")
    initialize_database()
    with get_connection() as connection:
        for account_id in (1, 2):
            connection.execute(
                """INSERT INTO student_accounts(id,student_no,name,password_hash,phone,created_at,updated_at)
                VALUES (?,?,?,?,?,?,?)""",
                (account_id, f"psy-{account_id}", f"Student {account_id}", "hash", f"1380013800{account_id}", now.isoformat(), now.isoformat()),
            )
        for teacher_id in (2, 3):
            connection.execute(
                """INSERT INTO teacher_accounts(id,employee_no,name,password_hash,created_at,updated_at)
                VALUES (?,?,?,?,?,?)""",
                (teacher_id, f"staff-{teacher_id}", f"Teacher {teacher_id}", "hash", now.isoformat(), now.isoformat()),
            )
    return {"path": catalog_path, "scale": scale}


def _start():
    return psychology.start_session(1, scaleId="synthetic_test", version="test-1", age=20,
                                    consentVersion=psychology.CONSENT_VERSION, consent=True)


def _result():
    session = _start()
    return psychology.submit_session(1, session["id"], answers={"first": 1, "second": 2}, requestId="submission_001")


def _request(result_id=None, **overrides):
    data = {"reason": "PRIVATE_REASON_需要帮助", "consentVersion": psychology.CONSENT_VERSION,
            "consent": True, "sharedResultId": result_id, "shareResultConsent": bool(result_id),
            "requestId": "support_request_001"}
    data.update(overrides)
    return psychology.create_request(1, **data)


def test_deterministic_scoring_privacy_ownership_and_replay(private_psychology):
    session = _start()
    for bad in ({"first": 1}, {"first": 1, "second": 2, "third": 1},
                {"first": 8, "second": 2}, {"first": True, "second": 2}):
        with pytest.raises(HTTPException) as error:
            psychology.submit_session(1, session["id"], answers=bad, requestId="submission_bad")
        assert error.value.status_code == 422
    result = psychology.submit_session(1, session["id"], answers={"first": 1, "second": 2}, requestId="submission_001")
    assert result["rawScore"] == 3 and result["score"] == 12
    assert "不构成" in result["interpretation"]
    assert psychology.submit_session(1, session["id"], answers={"first": 1, "second": 2}, requestId="submission_001")["duplicate"]
    with pytest.raises(HTTPException) as changed:
        psychology.submit_session(1, session["id"], answers={"first": 0, "second": 0}, requestId="submission_001")
    assert changed.value.status_code == 409
    assert psychology.list_results(2) == {"items": []}
    with pytest.raises(HTTPException) as other:
        psychology.delete_result(2, result["id"])
    assert other.value.status_code == 404
    request = _request(result["id"])
    with get_connection() as connection:
        stored = connection.execute("SELECT payload_encrypted FROM psychology_sessions").fetchone()[0]
        support = connection.execute("SELECT payload_encrypted FROM psychology_support_requests").fetchone()[0]
        audit = [dict(row) for row in connection.execute("SELECT * FROM psychology_audit_events")]
        assert connection.execute("SELECT COUNT(*) FROM student_memory").fetchone()[0] == 0
    assert "first" not in stored and "rawScore" not in stored and "PRIVATE_REASON" not in support
    assert "PRIVATE_REASON" not in json.dumps(audit)
    assert psychology.staff_requests(2)["items"][0]["sharedResult"]["score"] == 12
    psychology.delete_result(1, result["id"])
    assert psychology.list_results(1) == {"items": []}
    assert "sharedResult" not in psychology.staff_requests(2)["items"][0]
    assert request["status"] == "pending"


@pytest.mark.parametrize("field,value", [
    ("status", "draft"), ("license", ""), ("reviewer", ""), ("items", []), ("minAge", 17),
    ("reviewExpiresAt", "2000-01-01T00:00:00+00:00"),
    ("choices", [{"value": 0, "label": "a"}, {"value": 0, "label": "b"}]),
])
def test_unreviewed_invalid_or_expired_scales_fail_closed(private_psychology, field, value):
    scale = deepcopy(private_psychology["scale"])
    scale[field] = value
    private_psychology["path"].write_text(json.dumps({"scales": [scale]}), encoding="utf-8")
    assert psychology.catalog(1)["scales"][0]["available"] is False
    with pytest.raises(HTTPException) as error:
        _start()
    assert error.value.status_code == 409


def test_catalog_retraction_and_same_version_mutation_stop_submission(private_psychology):
    session = _start()
    scale = deepcopy(private_psychology["scale"])
    scale["items"][0]["text"] = "Changed after session started"
    private_psychology["path"].write_text(json.dumps({"scales": [scale]}), encoding="utf-8")
    with pytest.raises(HTTPException) as error:
        psychology.submit_session(1, session["id"], answers={"first": 1, "second": 2}, requestId="submission_001")
    assert error.value.status_code == 409
    scale["status"] = "withdrawn"
    private_psychology["path"].write_text(json.dumps({"scales": [scale]}), encoding="utf-8")
    with pytest.raises(HTTPException) as retracted:
        psychology.submit_session(1, session["id"], answers={"first": 1, "second": 2}, requestId="submission_001")
    assert retracted.value.status_code == 409


def test_encryption_and_staff_configuration_fail_closed(private_psychology, monkeypatch):
    for invalid in ("", "not-a-fernet-key"):
        monkeypatch.setattr(settings, "psychology_encryption_key", invalid)
        assert psychology.catalog(1)["supportAvailable"] is False
        with pytest.raises(HTTPException) as error:
            _request()
        assert error.value.status_code == 503
    monkeypatch.setattr(settings, "psychology_encryption_key", Fernet.generate_key().decode())
    monkeypatch.setattr(settings, "psychology_support_staff_ids", [])
    with pytest.raises(HTTPException) as no_staff:
        _request()
    assert no_staff.value.status_code == 503
    assert psychology.catalog(1)["contacts"] == [{"title": "Configured contact", "phone": "12345"}]


def test_explicit_sharing_authorization_state_machine_and_withdrawal(private_psychology):
    result = _result()
    with pytest.raises(HTTPException) as no_consent:
        _request(result["id"], shareResultConsent=False)
    assert no_consent.value.status_code == 422
    with pytest.raises(HTTPException) as other_result:
        psychology.create_request(2, reason="help", consentVersion=psychology.CONSENT_VERSION, consent=True,
                                  sharedResultId=result["id"], shareResultConsent=True, requestId="other_request_001")
    assert other_result.value.status_code == 404
    request = _request(result["id"])
    for unauthorized_staff in (1, 3):
        with pytest.raises(HTTPException) as denied:
            psychology.staff_requests(unauthorized_staff)
        assert denied.value.status_code == 403
    with pytest.raises(HTTPException) as invalid_transition:
        psychology.update_request(2, request["id"], status="closed", note="", expectedVersion=1)
    assert invalid_transition.value.status_code == 409
    accepted = psychology.update_request(2, request["id"], status="accepted", note="PRIVATE_STAFF_NOTE", expectedVersion=1)
    assert accepted["version"] == 2
    with pytest.raises(HTTPException) as stale:
        psychology.update_request(2, request["id"], status="contacted", note="overwrite", expectedVersion=1)
    assert stale.value.status_code == 409
    assert "staffNote" not in psychology.list_requests(1)["items"][0]
    with get_connection() as connection:
        assert "PRIVATE_STAFF_NOTE" not in connection.execute("SELECT payload_encrypted FROM psychology_support_requests").fetchone()[0]
        assert "PRIVATE_STAFF_NOTE" not in json.dumps([dict(row) for row in connection.execute("SELECT * FROM psychology_audit_events")])
    withdrawn = psychology.withdraw_request(1, request["id"])
    assert withdrawn["status"] == "withdrawn" and "reason" not in withdrawn
    assert psychology.staff_requests(2) == {"items": [], "total": 0}
    with pytest.raises(HTTPException) as withdrawn_error:
        psychology.update_request(2, request["id"], status="closed", note="late", expectedVersion=withdrawn["version"])
    assert withdrawn_error.value.status_code == 410


def test_retention_clears_ciphertext_even_when_read_is_rejected(private_psychology):
    result = _result()
    request = _request(result["id"])
    with get_connection() as connection:
        connection.execute("UPDATE psychology_sessions SET expires_at='2000-01-01T00:00:00+00:00'")
        connection.execute("UPDATE psychology_support_requests SET expires_at='2000-01-01T00:00:00+00:00'")
    with pytest.raises(HTTPException):
        psychology.update_request(2, request["id"], status="accepted", note="", expectedVersion=1)
    with get_connection() as connection:
        session = connection.execute("SELECT status,payload_encrypted FROM psychology_sessions").fetchone()
        support = connection.execute("SELECT status,payload_encrypted FROM psychology_support_requests").fetchone()
        assert tuple(session) == ("expired", None) and tuple(support) == ("expired", None)
        connection.execute("DELETE FROM student_accounts WHERE id=1")
        assert connection.execute("SELECT COUNT(*) FROM psychology_audit_events").fetchone()[0] == 0


def test_real_signed_http_and_cookie_routes_share_isolation_boundary(private_psychology, monkeypatch):
    source = Path(__file__).resolve().parents[2] / "integrations/astrbot_plugin_moyin/client.py"
    spec = importlib.util.spec_from_file_location("psychology_http_client", source)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    code, _ = create_bind_code(account_role="student", account_id=1, created_by_teacher_id=1)

    async def scenario():
        client = module.MoyinClient({"moyin_base_url": "https://moyin.test", "bot_api_key": settings.bot_api_key,
                                     "channel_id": "psychology-channel", "platform": "weixin_oc", "adapter_id": "adapter"})
        await client.close()
        client._client = httpx.AsyncClient(base_url="https://moyin.test", transport=httpx.ASGITransport(app=app))
        sender = module.SenderContext("psychology-user", "psychology-channel")
        try:
            identity = await client.bind(sender, code)
            token, _ = create_sso_token(account_role="student", account_id=1,
                                        binding_id=identity["bindingId"], redirect_path="/student/support")
            assert consume_sso_token(token)["redirectPath"] == "/student/support"
            catalog = await client._request("GET", "/api/bot/student/psychology/catalog", sender)
            assert catalog["scales"][0]["available"] is True
            session = await client._request("POST", "/api/bot/student/psychology/sessions", sender,
                json={"scaleId": "synthetic_test", "version": "test-1", "age": 20,
                      "consentVersion": psychology.CONSENT_VERSION, "consent": True})
            submitted = await client._request("POST", f"/api/bot/student/psychology/sessions/{session['id']}/submit", sender,
                json={"answers": {"first": 1, "second": 2}, "requestId": "http_submission_001"})
            assert submitted["score"] == 12
            async with httpx.AsyncClient(base_url="https://moyin.test", transport=httpx.ASGITransport(app=app)) as web:
                web.cookies.set("oa_session", create_session(1))
                result = await web.get("/api/student/psychology/results")
                assert result.headers["cache-control"] == "no-store"
                assert result.json()["items"][0]["id"] == session["id"]
                invalid = await web.post("/api/student/psychology/requests", json={"reason": "PRIVATE_ECHO_TEST"})
                assert invalid.status_code == 422 and "PRIVATE_ECHO_TEST" not in invalid.text
                denied = await web.post("/api/student/psychology/requests", json={
                    "reason": "PRIVATE_REASON", "consentVersion": psychology.CONSENT_VERSION,
                    "consent": True, "requestId": "http_support_001", "accountId": 2})
                assert denied.status_code == 422
                web.cookies.set("teacher_session", create_teacher_session(1))
                assert (await web.get("/api/psychology-support/requests")).status_code == 403
                web.cookies.set("oa_session", create_session(2))
                assert (await web.delete(f"/api/student/psychology/results/{session['id']}")).status_code == 404
        finally:
            await client.close()
    asyncio.run(scenario())
