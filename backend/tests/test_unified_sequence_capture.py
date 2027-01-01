"""Capture uses the receiver's canonical identity and active resource grant."""
from contextlib import closing

import pytest
from test_private_tasks import _enter, _new_task, _publish, _sample_users
from test_private_tasks import storage as storage  # noqa: PLC0414

from app.core.database import get_connection, initialize_database
from app.services.security import utc_now_iso


@pytest.mark.parametrize("kind", ["student", "teacher"])
def test_unified_receiver_can_capture_and_revocation_immediately_blocks_capture(storage, kind):
    initialize_database()
    with _sample_users() as people:
        publisher, _ = people["student"][0]
        receiver, identity = people[kind][1]
        outsider, _ = people["teacher" if kind == "student" else "student"][1]
        task = _new_task(publisher, "填写采集验收")
        _publish(publisher, task, [identity["userId"]])
        instance = _enter(receiver, task)
        url = "/api/workflow-runtime/sequence-session"
        params = {"instance_id": instance["instanceId"]}
        response = receiver.get(url, params=params)
        assert response.status_code == 200, response.text
        assert response.headers["Cache-Control"] == "no-store"
        token = response.json()["subjectToken"]
        denied = outsider.get(url, params=params)
        assert denied.status_code == 403
        assert denied.headers["Cache-Control"] == "no-store"
        assert receiver.get(url, params=params, headers={"X-Flow-Preview-Token": "preview"}).status_code == 403
        event = {"eventId": "field-1", "eventType": "task.field.changed", "occurredAt": utc_now_iso(),
                 "context": {"nodeInstanceId": instance["nodeInstanceId"]},
                 "payload": {"fieldId": "response", "before": "", "after": "模拟填写"}}
        event_url = "/api/workflow-runtime/sequence-events"
        body = {"subjectToken": token, "events": [event]}
        assert receiver.post(event_url, json={**body, "subjectToken": "stale-generation"}).status_code == 409
        for accepted, duplicates in ((["field-1"], []), ([], ["field-1"])):
            captured = receiver.post(event_url, json=body)
            assert captured.status_code == 200, captured.text
            assert captured.json() == {"accepted": accepted, "duplicates": duplicates}
        assert outsider.post(event_url, json=body).status_code in {409, 422}
        with closing(get_connection()) as db, db:
            db.execute("UPDATE flow_roster_entries SET status='revoked' WHERE flow_id=?", (task,))
        assert receiver.get(url, params=params).status_code == 403
        denied = receiver.post(event_url, json=body)
        assert denied.status_code == 422
        assert denied.headers["Cache-Control"] == "no-store"
