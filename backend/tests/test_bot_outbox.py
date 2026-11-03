import json
import secrets
import time
from pathlib import Path

from fastapi.testclient import TestClient

from app.core.config import SuperAdminConfig, settings
from app.core.database import get_connection, initialize_database
from app.main import app
from app.repositories.bot_outbox import (
    OutboxConflictError,
    ack_event,
    claim_events,
    enqueue_event,
    fail_event,
)
from app.services.bot_request_auth import create_bot_signature_v2


def _setup(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(settings, "database_path", str(tmp_path / "outbox.db"))
    monkeypatch.setattr(
        settings,
        "super_admins",
        [SuperAdminConfig(name="管理员", account="00001", password="Pass1234")],
    )
    initialize_database()
    now = "2026-01-01T00:00:00+00:00"
    with get_connection() as connection:
        connection.execute(
            """
            INSERT INTO student_accounts
                (student_no, name, password_hash, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            ("20260001", "学生", "hash", now, now),
        )
        connection.execute(
            """
            INSERT INTO wecom_identity_bindings
                (id, corp_id, platform, wecom_user_id, account_role, account_id,
                 bound_at, last_seen_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            ("binding-1", "channel-1", "weixin_oc", "wx-user-1", "student", 1, now, now),
        )


def test_outbox_claim_ack_is_idempotent(tmp_path: Path, monkeypatch) -> None:
    _setup(tmp_path, monkeypatch)
    first = enqueue_event("published", "flow:1:student:1", "student", 1, {"title": "作业"})
    duplicate = enqueue_event("published", "flow:1:student:1", "student", 1, {"title": "旧"})
    assert duplicate["id"] == first["id"]

    claimed = claim_events(channel_id="channel-1", worker_id="worker:test")
    assert len(claimed) == 1
    assert claimed[0]["payload"] == {"title": "作业"}
    sent = ack_event(first["id"], "worker:test")
    assert sent["status"] == "sent"
    assert claim_events(channel_id="channel-1", worker_id="worker:test") == []


def test_outbox_never_claims_another_platform_on_reused_channel(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch)
    event = enqueue_event("published", "flow:qq:student:1", "student", 1, {})
    assert claim_events(channel_id="channel-1", worker_id="worker:qq", platform="qq_official") == []
    with get_connection() as connection:
        assert connection.execute(
            "SELECT status FROM bot_outbox WHERE id = ?", (event["id"],)
        ).fetchone()[0] == "pending"
    # After a QQ binding exists, only the C2C identity is returned to its worker.
    with get_connection() as connection:
        connection.execute(
            """INSERT INTO wecom_identity_bindings
               (id, corp_id, platform, wecom_user_id, account_role, account_id, bound_at, last_seen_at)
               VALUES ('binding-qq', 'channel-1', 'qq_official', 'qq-openid', 'student', 1, '2026-01-01', '2026-01-01')"""
        )
    claimed = claim_events(channel_id="channel-1", worker_id="worker:qq", platform="qq_official")
    assert len(claimed) == 1
    assert claimed[0]["platform"] == "qq_official"
    assert claimed[0]["userId"] == "qq-openid"


def test_outbox_failure_retries_then_dead_letters(tmp_path: Path, monkeypatch) -> None:
    _setup(tmp_path, monkeypatch)
    event = enqueue_event(
        "deadline", "deadline:node:1:24h", "student", 1, {}, max_attempts=1
    )
    claimed = claim_events(channel_id="channel-1", worker_id="worker:test")
    assert claimed[0]["id"] == event["id"]
    failed = fail_event(event["id"], "worker:test", "context token missing")
    assert failed["status"] == "dead_letter"
    assert failed["last_error"] == "context token missing"


def test_outbox_ack_requires_current_lease_owner(tmp_path: Path, monkeypatch) -> None:
    _setup(tmp_path, monkeypatch)
    event = enqueue_event("review_approved", "submission:1:1", "student", 1, {})
    claim_events(channel_id="channel-1", worker_id="worker:test")
    try:
        ack_event(event["id"], "worker:other")
    except OutboxConflictError:
        pass
    else:
        raise AssertionError("ack from another worker must be rejected")


def test_outbox_does_not_claim_disabled_accounts(tmp_path: Path, monkeypatch) -> None:
    _setup(tmp_path, monkeypatch)
    with get_connection() as connection:
        connection.execute("UPDATE student_accounts SET status = 'disabled' WHERE id = 1")
    event = enqueue_event("published", "flow:disabled:student:1", "student", 1, {})
    assert claim_events(channel_id="channel-1", worker_id="worker:test") == []
    with get_connection() as connection:
        assert connection.execute("SELECT status FROM bot_outbox WHERE id = ?", (event["id"],)).fetchone()[0] == "pending"


def test_notification_worker_routes_are_scoped_and_signed(tmp_path: Path, monkeypatch) -> None:
    _setup(tmp_path, monkeypatch)
    monkeypatch.setattr(settings, "bot_api_key", "outbox-worker-key-with-at-least-32-bytes")
    event = enqueue_event("published", "flow:2:student:1", "student", 1, {"title": "作业"})

    def request(method: str, path: str, payload: object | None = None):
        body = b"" if payload is None else json.dumps(payload, separators=(",", ":")).encode()
        timestamp = str(int(time.time()))
        nonce = secrets.token_urlsafe(24)
        return client.request(
            method,
            path,
            content=body,
            headers={
                "Content-Type": "application/json",
                "X-Moyin-Bot-Channel": "channel-1",
                "X-Moyin-Bot-User": "worker:test",
                "X-Moyin-Bot-Timestamp": timestamp,
                "X-Moyin-Bot-Nonce": nonce,
                "X-Moyin-Bot-Signature": create_bot_signature_v2(
                    method,
                    path,
                    body,
                    "channel-1",
                    "worker:test",
                    timestamp,
                    nonce,
                    settings.bot_api_key,
                ),
            },
        )

    with TestClient(app) as client:
        claimed = request("POST", "/api/bot/notifications/claim", {"limit": 1})
        assert claimed.status_code == 200, claimed.text
        assert claimed.json()["events"][0]["id"] == event["id"]
        assert claimed.json()["events"][0]["userId"] == "wx-user-1"
        ack = request("POST", f"/api/bot/notifications/{event['id']}/ack", {})
        assert ack.status_code == 200, ack.text
        assert ack.json()["event"]["status"] == "sent"
