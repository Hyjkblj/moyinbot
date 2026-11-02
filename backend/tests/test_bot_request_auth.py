import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Annotated

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from app.core.config import SuperAdminConfig, settings
from app.core.database import initialize_database
from app.services.bot_request_auth import (
    create_bot_signature,
    create_bot_signature_v2,
    verify_bot_request,
)

TEST_KEY = "isolated-test-bot-key-with-at-least-32-bytes"


@pytest.fixture
def signed_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(settings, "database_path", str(tmp_path / "signed.db"))
    monkeypatch.setattr(settings, "bot_api_key", TEST_KEY)
    monkeypatch.setattr(
        settings,
        "super_admins",
        [SuperAdminConfig(name="admin", account="00001", password="Pass1234")],
    )
    initialize_database()
    app = FastAPI()

    @app.api_route("/signed", methods=["GET", "POST"])
    async def echo(identity: Annotated[dict[str, str], Depends(verify_bot_request)]):
        return identity

    with TestClient(app) as client:
        yield client


def signed_headers(*, target="/signed", body=b"", timestamp=None, nonce="test_nonce_1234567890"):
    timestamp = str(int(time.time())) if timestamp is None else str(timestamp)
    return {
        "X-WeCom-Corp-Id": "test-corp",
        "X-WeCom-User-Id": "test-user",
        "X-WeCom-Platform": "wecom",
        "X-Moyin-Bot-Timestamp": timestamp,
        "X-Moyin-Bot-Nonce": nonce,
        "X-Moyin-Bot-Signature": create_bot_signature(
            "POST",
            target,
            body,
            "test-corp",
            "test-user",
            "wecom",
            timestamp,
            nonce,
            TEST_KEY,
        ),
    }


def signed_headers_v2(
    *, target="/signed", body=b"", timestamp=None, nonce="test_v2_nonce_1234567890"
):
    timestamp = str(int(time.time())) if timestamp is None else str(timestamp)
    return {
        "X-Moyin-Bot-Channel": "test-channel",
        "X-Moyin-Bot-User": "test-user",
        "X-Moyin-Bot-Timestamp": timestamp,
        "X-Moyin-Bot-Nonce": nonce,
        "X-Moyin-Bot-Signature": create_bot_signature_v2(
            "POST",
            target,
            body,
            "test-channel",
            "test-user",
            timestamp,
            nonce,
            TEST_KEY,
        ),
    }


def test_compact_v2_identity_is_accepted_and_normalized(signed_client):
    result = signed_client.post("/signed", headers=signed_headers_v2())
    assert result.status_code == 200
    assert result.json() == {
        "channelId": "test-channel",
        "corpId": "test-channel",
        "userId": "test-user",
        "platform": "weixin_oc",
        "protocolVersion": "v2",
    }


def test_compact_v2_signature_rejects_user_tampering(signed_client):
    headers = signed_headers_v2()
    headers["X-Moyin-Bot-User"] = "someone-else"
    assert signed_client.post("/signed", headers=headers).status_code == 401


def test_valid_body_and_query_are_signed(signed_client):
    body = '{"中文":"学生"}'.encode()
    headers = signed_headers(target="/signed?view=student", body=body)
    result = signed_client.post("/signed?view=student", content=body, headers=headers)
    assert result.status_code == 200
    assert result.json()["userId"] == "test-user"
    assert "X-Moyin-Bot-Key" not in headers


@pytest.mark.parametrize("change", ["body", "identity", "query", "method", "signature"])
def test_signature_rejects_tampering(signed_client, change):
    body = b'{"value":1}'
    headers = signed_headers(body=body)
    target, method = "/signed", "POST"
    if change == "body":
        body = b'{"value":2}'
    elif change == "identity":
        headers["X-WeCom-User-Id"] = "someone-else"
    elif change == "query":
        target += "?admin=1"
    elif change == "method":
        method = "GET"
    else:
        headers["X-Moyin-Bot-Signature"] = "0" * 64
    assert signed_client.request(method, target, content=body, headers=headers).status_code == 401


@pytest.mark.parametrize("offset", [-601, 601])
def test_rejects_stale_or_future_request(signed_client, offset):
    headers = signed_headers(timestamp=int(time.time()) + offset)
    assert signed_client.post("/signed", headers=headers).status_code == 401


def test_replay_is_rejected_after_first_use(signed_client):
    headers = signed_headers()
    assert signed_client.post("/signed", headers=headers).status_code == 200
    assert signed_client.post("/signed", headers=headers).status_code == 409


def test_concurrent_requests_cannot_reuse_nonce(signed_client):
    headers = signed_headers()
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(
            pool.map(lambda _: signed_client.post("/signed", headers=headers).status_code, range(2))
        )
    assert sorted(results) == [200, 409]


def test_legacy_raw_key_cannot_authenticate(signed_client):
    assert signed_client.post("/signed", headers={"X-Moyin-Bot-Key": TEST_KEY}).status_code == 401


def test_unconfigured_key_fails_closed(signed_client, monkeypatch):
    monkeypatch.setattr(settings, "bot_api_key", "too-short")
    assert signed_client.post("/signed", headers=signed_headers()).status_code == 503


def test_body_size_is_limited(signed_client, monkeypatch):
    monkeypatch.setattr(settings, "bot_request_max_bytes", 1024)
    body = b"x" * 1025
    assert (
        signed_client.post("/signed", content=body, headers=signed_headers(body=body)).status_code
        == 413
    )
