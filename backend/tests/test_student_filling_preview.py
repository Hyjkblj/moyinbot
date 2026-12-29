"""Real student-session references without notification leases or writes."""

import json

import pytest
from test_bot_integration import _request
from test_personal_filling_notifications import (
    _business_snapshot,
    _change_payload,
    _field,
    _instance,
    _save_rules,
    _seed,
)
from test_personal_filling_notifications import (
    client as client,  # noqa: PLC0414 -- Re-export the shared pytest fixture.
)

from app.core.database import get_connection
from app.core.extension_state import StateUnavailable
from app.core.extension_state import status as json_status
from app.repositories.bot_outbox import list_events
from app.repositories.student_companion import upsert_notification_preferences
from app.services import personal_filling
from app.services.security import create_session


def _target(student=1):
    instance = _instance("target", student=student, status="in_progress")
    node_id = instance + "-fill"
    with get_connection() as connection:
        connection.execute(
            "INSERT INTO node_instances(id,flow_instance_id,node_key,status) VALUES (?,?,'fill','available')",
            (node_id, instance),
        )
    return node_id


def _as_student(client, student=1):
    client.cookies.set("oa_session", create_session(student))


def _get(client, node_id="target-i1-fill", **kwargs):
    return client.get(f"/api/student/node-instances/{node_id}/filling-preview", **kwargs)


def test_cookie_student_gets_current_values_without_leases_or_business_writes(client):
    _seed(client)
    _target()
    _as_student(client)
    # Web references do not require a Bot binding or enabled notifications.
    upsert_notification_preferences(1, channel="wecom", enabled=False, event_types=[],
                                   quiet_start="00:00", quiet_end="23:59", timezone="Asia/Shanghai", max_per_day=0)
    identity = _request(client, "GET", "/api/bot/me").json()
    assert _request(client, "POST", "/api/bot/unbind", payload={
        "expectedBindingId": identity["bindingId"], "expectedBoundAt": identity["boundAt"],
    }).status_code == 200
    with get_connection() as connection:
        connection.execute("INSERT INTO node_drafts(node_instance_id,payload,updated_at) VALUES (?,?,?)",
                           ("target-i1-fill", json.dumps({"count": "999"}), "2026-11-16T00:00:00+00:00"))
    before = _business_snapshot()
    before_seq = json_status()["seq"]
    before_events = list_events(account_role="student", account_id=1)
    result = _get(client)
    assert result.status_code == 200, result.text
    body = result.json()
    assert set(body) == {"status", "instanceId", "flowVersionId", "nodeInstanceId", "nodeKey",
                         "attemptNo", "asOf", "items", "hasMore"}
    assert body["instanceId"] == "target-i1" and body["nodeInstanceId"] == "target-i1-fill"
    items = {item["fieldId"]: item for item in body["items"]}
    assert items["count"]["suggestedValue"] == "7"  # Server draft does not suppress a locally cleared field.
    assert items["score"]["suggestedValue"] == "87"
    assert items["total"]["suggestedValue"] == "7"
    assert items["unknown"]["status"] == "unmapped" and items["unknown"]["suggestedValue"] is None
    assert all(set(item) <= {"fieldId", "fieldLabel", "status", "suggestedValue", "unit", "operation", "basis"}
               for item in body["items"])
    assert "history-i1" not in result.text and "subjectKey" not in result.text and "evidence" not in result.text
    assert result.headers["cache-control"] == "no-store"
    assert _business_snapshot() == before
    assert json_status()["seq"] == before_seq
    assert list_events(account_role="student", account_id=1) == before_events


def test_distinct_real_students_only_read_their_own_nodes_and_values(client):
    _seed(client)
    _target()
    _target(2)
    _as_student(client, 2)
    assert _get(client).status_code == 404
    response = _get(client, "target-i2-fill")
    assert response.status_code == 200, response.text
    items = {item["fieldId"]: item for item in response.json()["items"]}
    assert items["count"]["suggestedValue"] == "2" and items["total"]["suggestedValue"] == "2"


@pytest.mark.parametrize("header", ["", "teacher-preview-token"])
def test_preview_header_is_rejected_even_with_real_student_cookie(client, header):
    _seed(client)
    _target()
    _as_student(client)
    response = _get(client, headers={"X-Flow-Preview-Token": header})
    assert response.status_code == 403 and "items" not in response.json()


def test_teacher_cookie_and_bot_identity_do_not_replace_real_student_session(client):
    _seed(client)
    _target()
    assert client.cookies.get("teacher_session")
    assert client.cookies.get("oa_session") is None
    assert _request(client, "GET", "/api/bot/me").status_code == 200
    assert _get(client).status_code == 401


def test_preview_instance_is_rejected_even_with_a_real_student_cookie(client):
    _seed(client)
    _target()
    _as_student(client)
    with get_connection() as connection:
        connection.execute(
            """INSERT INTO flow_preview_sessions
               (id,teacher_account_id,preview_student_account_id,flow_id,flow_version_id,flow_instance_id,
                token_hash,status,expires_at,created_at)
               VALUES ('preview',1,1,'target','target-v1','target-i1','preview-token','active',
                       '2099-01-01T00:00:00+00:00','2026-11-16T00:00:00+00:00')""",
        )
    response = _get(client)
    assert response.status_code == 404 and "suggestedValue" not in response.text


@pytest.mark.parametrize("change", ["revoked", "old_version", "completed", "reviewing", "future", "expired", "non_form"])
def test_inaccessible_or_nonwritable_target_never_returns_suggestions(client, change):
    _seed(client)
    _target()
    _as_student(client)
    with get_connection() as connection:
        if change == "revoked":
            connection.execute("UPDATE flow_roster_entries SET status='revoked' WHERE flow_id='target'")
        elif change == "old_version":
            row = connection.execute("SELECT * FROM flow_versions WHERE id='target-v1'").fetchone()
            connection.execute(
                """INSERT INTO flow_versions(id,flow_id,version_no,config_snapshot,config_hash,status,published_by,published_at)
                   VALUES ('target-v2','target',2,?,?,'published','1','2026-11-16T00:00:00+00:00')""",
                (row["config_snapshot"], row["config_hash"]),
            )
        elif change == "completed":
            connection.execute("UPDATE flow_instances SET status='completed' WHERE id='target-i1'")
        elif change == "reviewing":
            connection.execute("UPDATE node_instances SET status='reviewing' WHERE id='target-i1-fill'")
        else:
            config = json.loads(connection.execute("SELECT config_snapshot FROM flow_versions WHERE id='target-v1'").fetchone()[0])
            if change == "non_form":
                config["nodes"][0]["kind"] = "announcement"
            else:
                config["nodes"][0]["startAt" if change == "future" else "deadlineAt"] = (
                    "2099-01-01T00:00:00+08:00" if change == "future" else "2020-01-01T00:00:00+08:00")
            connection.execute("UPDATE flow_versions SET config_snapshot=? WHERE id='target-v1'", (json.dumps(config),))
            if change in {"future", "expired"}:
                # Runtime scheduling overlays mutable parameters from the current node.
                connection.execute("UPDATE flows SET draft_config=? WHERE id='target'", (json.dumps(config),))
    response = _get(client)
    assert response.status_code in {404, 409}, response.text
    assert "suggestedValue" not in response.text


def test_field_batches_are_bounded_validated_and_can_read_later_fields(client):
    _seed(client)
    _target()
    _as_student(client)
    with get_connection() as connection:
        config = json.loads(connection.execute("SELECT config_snapshot FROM flow_versions WHERE id='target-v1'").fetchone()[0])
        config["nodes"][0]["infoFields"].extend(_field(f"later-{index}") for index in range(25))
        connection.execute("UPDATE flow_versions SET config_snapshot=? WHERE id='target-v1'", (json.dumps(config),))
    response = _get(client)
    assert response.status_code == 200 and len(response.json()["items"]) == 20 and response.json()["hasMore"]
    response = _get(client, params=[("fieldIds", "later-24")])
    assert response.status_code == 200 and [item["fieldId"] for item in response.json()["items"]] == ["later-24"]
    for fields in (["unknown", "unknown"], ["not-a-field"], [""]):
        assert _get(client, params=[("fieldIds", field) for field in fields]).status_code == 422
    assert _get(client, params=[("fieldIds", f"later-{index}") for index in range(21)]).status_code == 422


def test_source_schema_conflict_returns_no_guessed_values(client):
    _seed(client)
    _target()
    _as_student(client)
    with get_connection() as connection:
        config = json.loads(connection.execute("SELECT config_snapshot FROM flow_versions WHERE id='history-v1'").fetchone()[0])
        config["nodes"][0]["infoFields"][0]["label"] = "Changed meaning"
        connection.execute("UPDATE flow_versions SET config_snapshot=? WHERE id='history-v1'", (json.dumps(config),))
    response = _get(client)
    assert response.status_code == 200, response.text
    items = {item["fieldId"]: item for item in response.json()["items"]}
    assert all(items[field]["status"] == "conflict" and items[field]["suggestedValue"] is None
               for field in ("count", "score", "total"))


@pytest.mark.parametrize("change", ["source", "rules", "generation"])
def test_changes_during_computation_discard_private_result(client, monkeypatch, change):
    _seed(client)
    _target()
    _as_student(client)
    original = personal_filling._student_preview_snapshot
    calls = []

    def changed(*args):
        result = original(*args)
        calls.append(True)
        if len(calls) == 1:
            if change == "source":
                _change_payload("history-i1-e7", score="777")
            elif change == "rules":
                from fastapi.testclient import TestClient
                # A selected receiver session must not authorize publisher writes.
                publisher = TestClient(client.app)
                try:
                    publisher.cookies.set("teacher_session", client.cookies.get("teacher_session"))
                    assert _save_rules(publisher, [], generation=1).status_code == 200
                finally:
                    publisher.close()
            else:
                with get_connection() as connection:
                    connection.execute("UPDATE student_accounts SET created_at='2026-11-16' WHERE id=1")
        return result

    monkeypatch.setattr(personal_filling, "_student_preview_snapshot", changed)
    response = _get(client)
    assert response.status_code in {403, 409}, response.text
    assert "suggestedValue" not in response.text and "777" not in response.text


@pytest.mark.parametrize("failure", ["budget", "source_access", "json_state"])
def test_unavailable_history_or_query_budget_never_returns_cached_values(client, monkeypatch, failure):
    _seed(client)
    _target()
    _as_student(client)
    if failure == "budget":
        monkeypatch.setattr(personal_filling, "QUERY_SECONDS", -1)
    elif failure == "json_state":
        def unavailable(*_args):
            raise StateUnavailable("private diagnostic sentinel")
        monkeypatch.setattr(personal_filling, "student_filling_context", unavailable)
    else:
        with get_connection() as connection:
            connection.execute("UPDATE flow_roster_entries SET status='revoked' WHERE flow_id='history' AND student_no='20260001'")
    response = _get(client)
    assert response.status_code == 503, response.text
    assert "private diagnostic sentinel" not in response.text
    assert "suggestedValue" not in response.text and response.headers["cache-control"] == "no-store"
