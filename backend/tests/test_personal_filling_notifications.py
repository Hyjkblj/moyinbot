"""Synthetic, isolated acceptance for personal proactive filling references."""

import json
from datetime import UTC, datetime, timedelta

import pytest
from test_bot_integration import _bind, _issue, _login, _request, bot_client

from app.core.database import get_connection
from app.core.extension_state import shutdown_existing
from app.repositories.bot_outbox import OutboxConflictError, enqueue_event, list_events
from app.repositories.personal_filling import digest, put_filling_rules
from app.services import personal_filling
from app.services.security import get_current_flow_actor


@pytest.fixture
def client(tmp_path, monkeypatch):
    generator = bot_client.__wrapped__(tmp_path, monkeypatch)
    try:
        instance = next(generator)
        _bind(instance)
        yield instance
    finally:
        generator.close()
        shutdown_existing()


def _field(key, label=None):
    return {"id": key, "label": label or key, "type": "text", "required": True}


def _node(key, fields, **extra):
    return {"id": key, "title": key, "kind": "form", "infoFields": fields, **extra}


def _flow(flow_id, config, students=(1, 2), owner=1):
    encoded = json.dumps(config, ensure_ascii=False)
    now = "2026-09-01T00:00:00+00:00"
    with get_connection() as connection:
        connection.execute(
            """INSERT INTO flows(id,name,owner_id,status,draft_config,created_at,updated_at)
               VALUES (?,?,?,'published',?,?,?)""", (flow_id, flow_id, owner, encoded, now, now))
        connection.execute(
            """INSERT INTO flow_versions(id,flow_id,version_no,config_snapshot,config_hash,status,published_by,published_at)
               VALUES (?,?,1,?,?,'published',?,?)""",
            (flow_id + '-v1', flow_id, encoded, digest(config), str(owner), now))
        for student in students:
            account = connection.execute("SELECT student_no,name FROM student_accounts WHERE id=?", (student,)).fetchone()
            connection.execute(
                """INSERT INTO flow_roster_entries(flow_id,student_no,name,status,created_at,updated_at,updated_by)
                   VALUES (?,?,?,'active',?,?,'1')""",
                (flow_id, account["student_no"], account["name"], now, now))


def _instance(flow="history", student=1, status="completed"):
    instance_id = f"{flow}-i{student}"
    with get_connection() as connection:
        connection.execute(
            """INSERT INTO flow_instances(id,flow_version_id,student_account_id,status,started_at,last_active_at)
               VALUES (?,?,?,?,?,?)""",
            (instance_id, flow + "-v1", student, status,
             "2026-09-01T00:00:00+00:00", "2026-09-07T00:00:00+00:00"))
    return instance_id


def _submission(instance, key, day, *, value=None, event=None, attempts=1, status="approved"):
    node_id = f"{instance}-{key}"
    with get_connection() as connection:
        connection.execute(
            """INSERT INTO node_instances(id,flow_instance_id,node_key,status,attempt_no)
               VALUES (?,?,?,?,?)""", (node_id, instance, key, status, attempts))
        for attempt in range(1, attempts + 1):
            payload = {"event": event or key, "date": f"2026-09-{day:02}",
                       "score": str(value if value is not None else 80 + day), "total": str(day)}
            connection.execute(
                """INSERT INTO node_submissions(id,node_instance_id,attempt_no,idempotency_key,payload_snapshot,status,submitted_at)
                   VALUES (?,?,?,?,?,?,?)""",
                (f"{node_id}-s{attempt}", node_id, attempt, f"key{attempt}",
                 json.dumps(payload), status, f"2026-09-{day:02}T04:00:00+00:00"))


def _rule(field="count", operation="count_distinct_events", source_keys=None):
    source_keys = source_keys or [f"e{number}" for number in range(1, 8)]
    sources = [{"flowVersionId": "history-v1", "nodeKey": key, "dateFieldId": "date",
                **({"eventKeyFieldId": "event"} if operation == "count_distinct_events"
                   else {"valueFieldId": "total" if field == "total" else "score"})}
               for key in source_keys]
    return {"targetNodeKey": "fill", "targetFieldId": field, "operation": operation,
            "periodLabel": "本学期", "periodStart": "2026-09-01", "periodEnd": "2027-02-01",
            "scopeLabel": "配置表单中当前有效通过的体测登记", "unit": "分" if field == "score" else "次",
            "sources": sources}


def _save_rules(client, rules=None, generation=0):
    return client.put("/api/workflows/target/versions/target-v1/filling-rules",
                      json={"expectedGeneration": generation, "rules": rules if rules is not None else [
                          _rule(), _rule("score", "latest_value"), _rule("total", "latest_value")]})


def _seed(client):
    with get_connection() as connection:
        connection.execute(
            """INSERT INTO student_accounts(student_no,name,password_hash,must_change_password,phone,created_at,updated_at)
               VALUES ('20260002','学生乙','not-used',0,'13800138002','2026-01-01','2026-01-01')""")
    code = _issue(client, account="20260002", name="学生乙")
    assert _request(client, "POST", "/api/bot/bind/consume", payload={"code": code}, user_id="student-b").status_code == 200
    history = {"nodes": [_node(f"e{number}", [_field("event"), _field("date"), _field("score"), _field("total")])
                          for number in range(1, 8)], "edges": []}
    target = {"nodes": [_node("fill", [_field("count", "体测次数"), _field("score", "最近成绩"),
                                      _field("total", "累计登记次数"), _field("unknown", "其他信息")])], "edges": []}
    _flow("history", history)
    _flow("target", target)
    for student, count in ((1, 7), (2, 2)):
        instance_id = _instance(student=student)
        for day in range(1, count + 1):
            _submission(instance_id, f"e{day}", day, attempts=7 if student == 1 and day == 1 else 1)
    saved = _save_rules(client)
    assert saved.status_code == 200, saved.text


def _claim(client, student=1, business_key=None, version="target-v1"):
    enqueue_event("published", business_key or f"target-student-{student}", "student", student,
                  {"flowId": "target", "flowVersionId": version, "flowName": "体测信息表"})
    response = _request(client, "POST", "/api/bot/notifications/claim", payload={"limit": 20}, user_id="worker:test")
    assert response.status_code == 200, response.text
    return next(event for event in response.json()["events"] if event["accountId"] == student)


def _validate(client, event, worker="worker:test"):
    return _request(client, "POST", f"/api/bot/notifications/{event['id']}/validate", payload={}, user_id=worker)


def _items(response):
    assert response.status_code == 200, response.text
    return {item["fieldId"]: item for item in response.json()["fillingPreview"]["items"]}


def _business_snapshot():
    with get_connection() as connection:
        return {table: [tuple(row) for row in connection.execute(f"SELECT * FROM {table}")]
                for table in ("flow_instances", "node_instances", "node_drafts", "node_submissions", "sqlite_master")}


def test_each_private_reminder_contains_own_7_or_2_and_latest_not_sum(client):
    _seed(client)
    a, b = _claim(client), _claim(client, student=2)
    before = _business_snapshot()
    ar, br = _validate(client, a), _validate(client, b)
    ai, bi = _items(ar), _items(br)
    assert ai["count"]["suggestedValue"] == "7"
    assert bi["count"]["suggestedValue"] == "2"
    assert ai["total"]["suggestedValue"] == "7"  # Not 28 or 13 submission attempts.
    assert bi["total"]["suggestedValue"] == "2"
    assert ai["score"]["suggestedValue"] == "87"
    assert ai["count"]["evidenceCount"] == 7 and ai["count"]["evidenceHasMore"]
    assert ai["unknown"]["status"] == "unmapped" and ai["unknown"]["suggestedValue"] is None
    assert "history-i2" not in ar.text and "history-i1" not in br.text
    assert ar.json()["recipient"]["bindingId"] == a["bindingId"]
    assert ar.headers["cache-control"] == "no-store"
    assert _business_snapshot() == before  # No enter/draft/submit/schema/runtime advancement.
    for event in list_events(account_role="student", account_id=1):
        assert set(event["payload"]) == {"flowId", "flowVersionId", "flowName"}
    # Re-read after service restart: private results were not cached in the outbox.
    shutdown_existing()
    assert _items(_validate(client, a))["count"]["suggestedValue"] == "7"


def test_seven_attempts_of_one_form_are_one_independent_registered_event(client):
    _seed(client)
    assert _save_rules(client, [_rule(source_keys=["e1"])], generation=1).status_code == 200
    item = _items(_validate(client, _claim(client)))["count"]
    assert item["suggestedValue"] == "1" and item["evidenceCount"] == 1


@pytest.mark.parametrize("status,reset", [("reviewing", 0), ("rejected", 0), ("cancelled", 0),
                                          ("invalidated", 0), ("approved", 7)])
def test_non_current_or_unapproved_history_is_not_zero(client, status, reset):
    _seed(client)
    assert _save_rules(client, [_rule(source_keys=["e1"])], generation=1).status_code == 200
    with get_connection() as connection:
        connection.execute("UPDATE node_instances SET status=?,attempt_reset_no=? WHERE id='history-i1-e1'", (status, reset))
    item = _items(_validate(client, _claim(client)))["count"]
    assert item["status"] == "insufficient_evidence" and item["suggestedValue"] is None


def _change_payload(node_id, **changes):
    with get_connection() as connection:
        row = connection.execute("SELECT id,payload_snapshot FROM node_submissions WHERE node_instance_id=? ORDER BY attempt_no DESC LIMIT 1", (node_id,)).fetchone()
        payload = json.loads(row["payload_snapshot"])
        payload.update(changes)
        connection.execute("UPDATE node_submissions SET payload_snapshot=? WHERE id=?", (json.dumps(payload), row["id"]))


def test_same_event_in_two_forms_is_deduplicated_but_equal_scores_are_not(client):
    _seed(client)
    _change_payload("history-i1-e7", event="e1", date="2026-09-01", score="81")
    assert _items(_validate(client, _claim(client)))["count"]["suggestedValue"] == "6"
    _change_payload("history-i1-e7", event="e7", date="2026-09-07", score="81")
    assert _items(_validate(client, _claim(client, business_key="fresh")))["count"]["suggestedValue"] == "7"


@pytest.mark.parametrize("changes", [{"event": "e1"}, {"date": "2026/09/07"}, {"date": ""}, {"event": ""}])
def test_ambiguous_dates_or_event_identity_never_produce_a_number(client, changes):
    _seed(client)
    _change_payload("history-i1-e7", **changes)
    item = _items(_validate(client, _claim(client)))["count"]
    assert item["status"] == "conflict" and item["suggestedValue"] is None


def test_period_is_business_date_not_submission_date(client):
    _seed(client)
    for number in range(1, 8):
        _change_payload(f"history-i1-e{number}", date=f"2026-08-{number:02}")
    item = _items(_validate(client, _claim(client)))["count"]
    assert item["status"] == "insufficient_evidence" and item["suggestedValue"] is None


@pytest.mark.parametrize("kind", ["roster", "completed", "version", "unbind", "wrong_worker", "generation"])
def test_invalid_recipient_or_target_stops_the_entire_validate(client, kind):
    _seed(client)
    event = _claim(client)
    with get_connection() as connection:
        if kind == "roster":
            connection.execute("UPDATE flow_roster_entries SET status='revoked' WHERE flow_id='target' AND student_no='20260001'")
        elif kind == "version":
            connection.execute("UPDATE flow_versions SET status='disabled' WHERE id='target-v1'")
        elif kind == "generation":
            connection.execute("UPDATE student_accounts SET created_at='2026-11-15T00:00:00+00:00' WHERE id=1")
    if kind == "completed":
        _instance(flow="target", status="completed")
    elif kind == "unbind":
        identity = _request(client, "GET", "/api/bot/me").json()
        assert _request(client, "POST", "/api/bot/unbind", payload={"expectedBindingId": identity["bindingId"],
                         "expectedBoundAt": identity["boundAt"]}).status_code == 200
    assert _validate(client, event, worker="worker:other" if kind == "wrong_worker" else "worker:test").status_code == 409


def test_missing_history_permission_discards_entire_preview_but_keeps_authorized_notice(client):
    _seed(client)
    event = _claim(client)
    with get_connection() as connection:
        connection.execute("UPDATE flow_roster_entries SET status='revoked' WHERE flow_id='history' AND student_no='20260001'")
    response = _validate(client, event)
    assert response.status_code == 200
    assert response.json()["fillingPreview"]["status"] == "unavailable"
    assert response.json()["fillingPreview"]["items"] == []
    assert "history-i1" not in response.text


def test_query_timeout_keeps_base_notification_but_still_revalidates(client, monkeypatch):
    _seed(client)
    event = _claim(client)
    def timeout(_context):
        raise TimeoutError("synthetic timeout; no personal content")
    monkeypatch.setattr(personal_filling, "build_filling_preview", timeout)
    response = _validate(client, event)
    assert response.status_code == 200
    assert response.json()["fillingPreview"]["status"] == "unavailable"
    assert response.json()["recipient"]["accountId"] == 1
    with get_connection() as connection:
        connection.execute("UPDATE flow_roster_entries SET status='revoked' WHERE flow_id='target' AND student_no='20260001'")
    assert _validate(client, event).status_code == 409


def test_source_changed_between_snapshots_rejects_stale_numbers(client, monkeypatch):
    _seed(client)
    event = _claim(client)
    original = personal_filling.build_filling_preview
    calls = []
    def changed(context):
        result = original(context)
        calls.append(True)
        if len(calls) == 1:
            _change_payload("history-i1-e7", score="99")
        return result
    monkeypatch.setattr(personal_filling, "build_filling_preview", changed)
    assert _validate(client, event).status_code == 409


def test_rule_changed_during_projection_rejects_stale_numbers(client, monkeypatch):
    _seed(client)
    event = _claim(client)
    owner = get_current_flow_actor(None, client.cookies.get("teacher_session"), None)
    original = personal_filling.build_filling_preview
    calls = []
    def changed(context):
        result = original(context)
        calls.append(True)
        if len(calls) == 1:
            changed_rules = put_filling_rules("target", "target-v1", owner, {"expectedGeneration": 1, "rules": []})
            assert changed_rules["generation"] == 2
        return result
    monkeypatch.setattr(personal_filling, "build_filling_preview", changed)
    assert _validate(client, event).status_code == 409


def test_other_worker_channel_cannot_obtain_a_preview(client, monkeypatch):
    _seed(client)
    event = _claim(client)
    def unexpected(_context):
        pytest.fail("must check signed channel before reading student answers")
    monkeypatch.setattr(personal_filling, "build_filling_preview", unexpected)
    with pytest.raises(OutboxConflictError):
        personal_filling.validate_with_filling_preview(event["id"], "worker:test", channel_id="other-channel", platform="wecom")


def test_teacher_rules_have_no_student_answers_and_enforce_owner_cas_schema(client):
    _seed(client)
    path = "/api/workflows/target/versions/target-v1/filling-rules"
    response = client.get(path)
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    assert response.json()["generation"] == 1 and "87" not in response.text
    assert _save_rules(client, [], generation=0).status_code == 409
    bad = _rule()
    bad["sources"][0]["nodeKey"] = "does-not-exist"
    assert _save_rules(client, [bad], generation=1).status_code == 422
    bad = _rule()
    del bad["sources"][0]["eventKeyFieldId"]
    assert _save_rules(client, [bad], generation=1).status_code == 422
    injected = {"expectedGeneration": 1, "rules": [], "studentId": 2}
    assert client.put(path, json=injected).status_code == 422
    _login(client, ordinary=True)
    assert client.get(path).status_code == 404
    assert client.put(path, json={"expectedGeneration": 1, "rules": []}).status_code == 404


def test_unentered_flow_only_lists_current_open_root_fields_without_entering(client):
    _seed(client)
    with get_connection() as connection:
        config = json.loads(connection.execute("SELECT config_snapshot FROM flow_versions WHERE id='target-v1'").fetchone()[0])
        config["nodes"].extend([_node("future", [_field("future")], startAt="2099-01-01T00:00:00+08:00"),
                                _node("child", [_field("child")])])
        config["edges"].append({"source": "fill", "target": "child"})
        connection.execute("UPDATE flow_versions SET config_snapshot=? WHERE id='target-v1'", (json.dumps(config),))
        connection.execute("UPDATE flows SET draft_config=? WHERE id='target'", (json.dumps(config),))
    items = _items(_validate(client, _claim(client)))
    assert set(items) == {"count", "score", "total", "unknown"}
    with get_connection() as connection:
        assert connection.execute("SELECT COUNT(*) FROM flow_instances WHERE flow_version_id='target-v1'").fetchone()[0] == 0


def test_selected_branch_and_completed_nodes_do_not_surface_other_fields(client):
    _seed(client)
    config = {"nodes": [
        {"id": "choose", "kind": "branch", "title": "选择", "branches": [{"id": "a", "label": "A"}, {"id": "b", "label": "B"}]},
        _node("fill", [_field("count", "体测次数")]), _node("other", [_field("private-other")]),
        _node("done", [_field("completed")])], "edges": [
            {"source": "choose", "target": "fill", "sourcePort": "branch:a"},
            {"source": "choose", "target": "other", "sourcePort": "branch:b"}]}
    with get_connection() as connection:
        connection.execute("UPDATE flow_versions SET config_snapshot=? WHERE id='target-v1'", (json.dumps(config),))
        connection.execute("UPDATE flows SET draft_config=? WHERE id='target'", (json.dumps(config),))
    instance = _instance(flow="target", status="in_progress")
    _submission(instance, "choose", 1)
    _change_payload(f"{instance}-choose", branchId="a")
    _submission(instance, "done", 1)
    with get_connection() as connection:
        for key in ("fill", "other"):
            connection.execute("INSERT INTO node_instances(id,flow_instance_id,node_key,status) VALUES (?,?,?,'available')", (f"{instance}-{key}", instance, key))
    assert set(_items(_validate(client, _claim(client)))) == {"count"}


def test_target_schema_change_requires_rule_review_instead_of_guessing(client):
    _seed(client)
    with get_connection() as connection:
        config = json.loads(connection.execute("SELECT config_snapshot FROM flow_versions WHERE id='target-v1'").fetchone()[0])
        config["nodes"][0]["infoFields"][0]["label"] = "上学年体测次数"
        connection.execute("UPDATE flow_versions SET config_snapshot=? WHERE id='target-v1'", (json.dumps(config),))
        connection.execute("UPDATE flows SET draft_config=? WHERE id='target'", (json.dumps(config),))
    item = _items(_validate(client, _claim(client)))["count"]
    assert item["status"] == "conflict" and item["suggestedValue"] is None


def test_no_rules_still_gives_fields_without_fabricating_history(client):
    _seed(client)
    assert _save_rules(client, [], generation=1).status_code == 200
    items = _items(_validate(client, _claim(client)))
    assert len(items) == 4 and all(item["status"] == "unmapped" and item["suggestedValue"] is None for item in items.values())


def test_latest_equal_time_conflict_does_not_choose_an_arbitrary_value(client):
    _seed(client)
    rule = _rule("score", "latest_value", ["e1", "e2"])
    assert _save_rules(client, [rule], generation=1).status_code == 200
    _change_payload("history-i1-e2", date="2026-09-01")
    with get_connection() as connection:
        connection.execute("UPDATE node_submissions SET submitted_at='2026-09-01T04:00:00+00:00' WHERE node_instance_id='history-i1-e2'")
    assert _items(_validate(client, _claim(client)))["score"]["status"] == "conflict"


def test_incompatible_units_are_not_silently_copied(client):
    _seed(client)
    _change_payload("history-i1-e7", score="87厘米")
    item = _items(_validate(client, _claim(client)))["score"]
    assert item["status"] == "conflict" and item["suggestedValue"] is None


def test_rules_can_be_prepared_before_publish_but_only_for_the_next_version(client):
    _seed(client)
    path = "/api/workflows/target/versions/draft/filling-rules"
    prepared = client.put(path, json={"expectedGeneration": 0, "rules": [_rule()]})
    assert prepared.status_code == 200 and prepared.json()["targetVersionNo"] == 2
    def publish_version(number):
        with get_connection() as connection:
            row = connection.execute("SELECT config_snapshot,config_hash FROM flow_versions WHERE id='target-v1'").fetchone()
            connection.execute(
                """INSERT INTO flow_versions(id,flow_id,version_no,config_snapshot,config_hash,status,published_by,published_at)
                   VALUES (?,'target',?,?,?,'published','1','2026-11-15T00:00:00+00:00')""",
                (f"target-v{number}", number, row["config_snapshot"], row["config_hash"]))
    publish_version(2)
    event = _claim(client, version="target-v2", business_key="version2")
    assert _items(_validate(client, event))["count"]["suggestedValue"] == "7"
    assert event["payload"]["h5Url"] == "https://moyin.test/workspace?section=flows&view=received&openFlow=target"
    publish_version(3)
    item = _items(_validate(client, _claim(client, version="target-v3", business_key="version3")))["count"]
    assert item["status"] == "unmapped" and item["suggestedValue"] is None


def test_existing_nonempty_target_draft_is_not_recommended_again_or_used_as_history(client):
    _seed(client)
    instance = _instance(flow="target", status="in_progress")
    with get_connection() as connection:
        connection.execute("INSERT INTO node_instances(id,flow_instance_id,node_key,status) VALUES (? ,?,'fill','draft')", (instance + '-fill', instance))
        connection.execute("INSERT INTO node_drafts(node_instance_id,payload,updated_at) VALUES (?,?,?)",
                           (instance + '-fill', json.dumps({"count": "9", "score": " "}), "2026-11-15T00:00:00+00:00"))
    before = _business_snapshot()
    items = _items(_validate(client, _claim(client)))
    assert "count" not in items and items["score"]["suggestedValue"] == "87"
    assert _business_snapshot() == before


@pytest.mark.parametrize("separator", ["\x85", "\u2028", "\u2029"])
def test_multiline_history_never_becomes_a_suggested_value(client, separator):
    _seed(client)
    rule = _rule("score", "latest_value")
    rule["unit"] = ""
    assert _save_rules(client, [rule], generation=1).status_code == 200
    _change_payload("history-i1-e7", score=f"first{separator}second")
    assert _items(_validate(client, _claim(client)))["score"]["status"] == "conflict"


def test_real_query_budget_exhaustion_is_optional_not_a_guessed_number(client, monkeypatch):
    _seed(client)
    monkeypatch.setattr(personal_filling, "QUERY_SECONDS", -1)
    response = _validate(client, _claim(client))
    assert response.status_code == 200
    assert response.json()["fillingPreview"]["status"] == "unavailable"


@pytest.mark.parametrize("overdue", [False, True])
def test_deadline_reminder_uses_current_node_but_expired_fields_are_not_writable(client, overdue):
    _seed(client)
    instance = _instance(flow="target", status="in_progress")
    due = (datetime.now(UTC) + timedelta(hours=-1 if overdue else 1)).isoformat()
    with get_connection() as connection:
        config = json.loads(connection.execute("SELECT config_snapshot FROM flow_versions WHERE id='target-v1'").fetchone()[0])
        config["nodes"][0]["deadlineAt"] = due
        for sql in ("UPDATE flow_versions SET config_snapshot=? WHERE id='target-v1'",
                    "UPDATE flows SET draft_config=? WHERE id='target'"):
            connection.execute(sql, (json.dumps(config),))
        connection.execute("INSERT INTO node_instances(id,flow_instance_id,node_key,status) VALUES (?,?,'fill','draft')",
                           (instance + '-fill', instance))
    enqueue_event("deadline_overdue" if overdue else "deadline_reminder", "deadline-test", "student", 1,
                  {"flowId": "target", "flowVersionId": "target-v1", "flowInstanceId": instance,
                   "nodeInstanceId": instance + '-fill', "nodeKey": "fill", "deadlineAt": due, "window": "1h"})
    response = _request(client, "POST", "/api/bot/notifications/claim", payload={}, user_id="worker:test")
    assert response.status_code == 200 and len(response.json()["events"]) == 1, response.text
    items = _items(_validate(client, response.json()["events"][0]))
    assert items == {} if overdue else items["count"]["suggestedValue"] == "7"


@pytest.mark.parametrize("approved", [False, True])
def test_review_events_only_offer_fields_when_revision_is_needed(client, approved):
    _seed(client)
    instance = _instance(flow="target", status="completed" if approved else "in_progress")
    status = "approved" if approved else "rejected"
    _submission(instance, "fill", 1, status=status)
    node_id = instance + '-fill'
    enqueue_event("review_approved" if approved else "review_rejected", "review-test", "student", 1,
                  {"flowId": "target", "flowVersionId": "target-v1", "flowInstanceId": instance,
                   "nodeInstanceId": node_id, "nodeKey": "fill", "submissionId": node_id + '-s1', "status": status})
    response = _request(client, "POST", "/api/bot/notifications/claim", payload={}, user_id="worker:test")
    assert response.status_code == 200 and len(response.json()["events"]) == 1, response.text
    items = _items(_validate(client, response.json()["events"][0]))
    assert items == {} if approved else items["count"]["suggestedValue"] == "7"


def test_opt_out_after_claim_stops_both_preview_and_base_notice(client):
    from app.repositories.student_companion import upsert_notification_preferences

    _seed(client)
    event = _claim(client)
    upsert_notification_preferences(1, channel="wecom", enabled=False, event_types=[],
                                    quiet_start=None, quiet_end=None, timezone="UTC", max_per_day=10)
    assert _validate(client, event).status_code == 409
