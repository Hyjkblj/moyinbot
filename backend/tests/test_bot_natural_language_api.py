import json
from datetime import UTC, datetime, timedelta
from urllib.parse import quote
from uuid import uuid4

from test_bot_integration import bot_client, _bind, _issue, _request  # noqa: F401

from app.core.database import get_connection
from app.repositories.student_companion import upsert_notification_preferences


def _identity(client):
    response = _request(client, "GET", "/api/bot/me")
    assert response.status_code == 200
    return response.json()


def _guard(identity):
    return {"expectedBindingId": identity["bindingId"], "expectedBoundAt": identity["boundAt"]}


def test_binding_idempotency_and_payload_conflict(bot_client):
    _bind(bot_client)
    identity = _identity(bot_client)
    code = _issue(bot_client)
    payload = {"code": code, "requestId": str(uuid4()), **_guard(identity)}
    first = _request(bot_client, "POST", "/api/bot/bind/consume", payload=payload)
    assert first.status_code == 200, first.text
    replay = _request(bot_client, "POST", "/api/bot/bind/consume", payload=payload)
    assert replay.status_code == 200 and replay.json() == first.json()
    changed = _request(bot_client, "POST", "/api/bot/bind/consume", payload={**payload, "code": "DIFFERENT"})
    assert changed.status_code == 409
    assert _request(bot_client, "POST", "/api/bot/bind/consume", payload={
        "code": _issue(bot_client), "expectedUnbound": True,
    }).status_code == 409


def test_guarded_unbind_rejects_stale_binding_before_revocation(bot_client):
    _bind(bot_client)
    identity = _identity(bot_client)
    bad = _request(bot_client, "POST", "/api/bot/unbind", payload={
        **_guard(identity), "expectedBoundAt": "old-time", "requestId": str(uuid4()),
    })
    assert bad.status_code == 409
    assert _identity(bot_client)["bindingId"] == identity["bindingId"]
    good = _request(bot_client, "POST", "/api/bot/unbind", payload={
        **_guard(identity), "requestId": str(uuid4()),
    })
    assert good.status_code == 200 and good.json()["revoked"]
    assert _request(bot_client, "GET", "/api/bot/me").status_code == 403


def test_notification_toggle_preserves_preferences_and_deduplicates(bot_client):
    _bind(bot_client)
    identity = _identity(bot_client)
    existing = upsert_notification_preferences(
        1, channel="wecom", enabled=True, event_types=["review_rejected"],
        quiet_start="21:30", quiet_end="08:30", timezone="Asia/Shanghai", max_per_day=7,
    )
    payload = {"enabled": False, "requestId": str(uuid4()), **_guard(identity)}
    response = _request(bot_client, "PATCH", "/api/bot/student/notification-preferences/enabled", payload=payload)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["enabled"] is False
    for key in ("eventTypes", "quietStart", "quietEnd", "timezone", "maxPerDay"):
        assert result[key] == existing[key]
    _request(bot_client, "PATCH", "/api/bot/student/notification-preferences/enabled", payload={
        **payload, "requestId": str(uuid4()), "enabled": True,
    })
    # Retrying an old action must not undo a newer preference change.
    assert _request(bot_client, "PATCH", "/api/bot/student/notification-preferences/enabled", payload=payload).status_code == 200
    current = _request(bot_client, "GET", "/api/bot/student/notification-preferences").json()
    assert current[0]["enabled"] is True
    stale = _request(bot_client, "PATCH", "/api/bot/student/notification-preferences/enabled", payload={
        **payload, "requestId": str(uuid4()), "expectedBoundAt": "old-time",
    })
    assert stale.status_code == 409


def test_work_summary_is_read_only_and_does_not_expose_configuration(bot_client):
    _bind(bot_client)
    identity = _identity(bot_client)
    flow_id, version_id = str(uuid4()), str(uuid4())
    now = "2026-11-06T00:00:00+00:00"
    config = {"nodes": [{"id": "n1", "title": "报告材料", "kind": "form",
                         "deadlineAt": "2026-11-20T10:00:00+00:00",
                         "prompt": "PRIVATE_MODEL_PROMPT", "infoFields": []}], "edges": []}
    with get_connection() as connection:
        connection.execute("INSERT INTO flows (id,name,owner_id,status,draft_config,created_at,updated_at) VALUES (?,?,1,'published',?,?,?)",
                           (flow_id, "实验报告", json.dumps(config), now, now))
        connection.execute("INSERT INTO flow_versions (id,flow_id,version_no,config_snapshot,config_hash,status,published_by,published_at) VALUES (?,?,1,?,'hash','published','1',?)",
                           (version_id, flow_id, json.dumps(config), now))
        connection.execute("INSERT INTO flow_roster_entries (flow_id,student_no,name,status,created_at,updated_at,updated_by) VALUES (?,'20260001','学生','active',?,?,'1')",
                           (flow_id, now, now))
    response = _request(bot_client, "GET", "/api/bot/student/work-summary?offset=0&limit=8")
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["bindingId"] == identity["bindingId"] and data["total"] == 1
    assert data["items"][0]["remainingCount"] == 1
    assert data["items"][0]["nodes"][0]["effectiveDeadline"] == "2026-11-20T10:00:00+00:00"
    assert "PRIVATE_MODEL_PROMPT" not in response.text and "config_snapshot" not in response.text
    assert "password" not in response.text and "risk" not in response.text
    with get_connection() as connection:
        assert connection.execute("SELECT COUNT(*) FROM flow_instances").fetchone()[0] == 0
    denied = _request(bot_client, "GET", "/api/bot/student/work-summary", user_id="another-user")
    assert denied.status_code == 403
    assert _request(bot_client, "GET", f"/api/bot/student/work-summary?flowId={uuid4()}").json()["items"] == []
    assert _request(bot_client, "GET", "/api/bot/student/work-summary?search=NO_MATCH").json()["items"] == []
    assert _request(bot_client, "GET", f"/api/bot/student/work-summary?search={quote('实验')}").json()["total"] == 1
    assert _request(bot_client, "GET", "/api/bot/student/work-summary?offset=1&limit=1").json()["items"] == []

    # Entered flows expose the student's effective deadline, without changing
    # stored node state or returning the student's submission/draft payload.
    instance_id, node_id = str(uuid4()), str(uuid4())
    extended_deadline = (datetime.now(UTC) + timedelta(days=30)).isoformat()
    with get_connection() as connection:
        connection.execute("INSERT INTO flow_instances (id,flow_version_id,student_account_id,status,started_at,last_active_at) VALUES (?,?,1,'in_progress',?,?)",
                           (instance_id, version_id, now, now))
        connection.execute("INSERT INTO node_instances (id,flow_instance_id,node_key,status,opened_at) VALUES (?,?,'n1','draft',?)",
                           (node_id, instance_id, now))
        connection.execute("INSERT INTO node_deadline_overrides (flow_instance_id,node_key,deadline_at,reason,created_by,created_at) VALUES (?,'n1',?,'延期','1',?)",
                           (instance_id, extended_deadline, now))
    updated = _request(bot_client, "GET", f"/api/bot/student/work-summary?flowId={flow_id}")
    item = updated.json()["items"][0]
    assert item["flowInstanceId"] == instance_id and item["remainingCount"] == 1
    assert item["nodes"][0]["effectiveDeadline"] == extended_deadline
    assert item["nodes"][0]["deadlineSource"] == "student_override"
    assert item["nodes"][0]["state"] == "draft"
    with get_connection() as connection:
        assert connection.execute("SELECT status FROM node_instances WHERE id = ?", (node_id,)).fetchone()[0] == "draft"
