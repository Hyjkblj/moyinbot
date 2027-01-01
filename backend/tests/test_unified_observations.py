"""Personal projections must follow the current canonical subject and assignment."""
from contextlib import closing

import pytest
from test_private_tasks import _enter, _new_task, _publish, _sample_users
from test_private_tasks import storage as storage  # noqa: PLC0414
from test_unified_memory import _submit

from app.core.database import get_connection, initialize_database
from app.core.extension_state import StateConflict
from app.repositories import student_assessment as assessment
from app.services.extension_worker import run_student_assessment
from app.services.security import utc_now_iso


def get(client, suffix="", prefix="/api/student/observations", status=200):
    response = client.get(prefix + suffix)
    assert response.status_code == status, response.text
    assert response.headers["Cache-Control"] == "no-store"
    return response.json()


@pytest.mark.parametrize("kind", ["student", "teacher"])
def test_private_observations_include_real_unified_submissions_and_drop_revoked_ones(storage, kind):
    initialize_database()
    with _sample_users() as people:
        sender, _ = people["student"][0]
        receiver, person = people[kind][1]
        other, _ = people["teacher" if kind == "student" else "student"][1]
        task = _new_task(sender, "个人观察模拟任务")
        _publish(sender, task, [person["userId"]], hidden=True)
        _submit(receiver, _enter(receiver, task), "PRIVATE_RESPONSE_MUST_NOT_LEAK")
        response = get(receiver)
        assert response["taskPerformance"]["flows"][0]["flowId"] == task
        assert response["taskPerformance"]["flows"][0]["currentSubmissionCount"] == 1
        assert get(other)["taskPerformance"]["flows"] == []
        month = utc_now_iso()[:7]
        assert get(receiver, "/activity?month=" + month)["submissionCount"] == 1
        page = get(receiver, "/insights-timeline?month=" + month)
        assert len([e for e in page["items"] if e["kind"] == "submission"]) == 1
        assert "PRIVATE_RESPONSE_MUST_NOT_LEAK" not in str(response) + str(page)
        assert get(receiver, "/timeline")["items"]
        enabled = receiver.put("/api/student/observations/preferences", json={"enabled": True})
        assert enabled.status_code == 200, enabled.text
        learning = get(receiver)["learningAnalysis"]
        assert learning["practice"]["taskNodes"] == 1 and learning["practice"]["submissionCount"] == 1
        assert get(other)["assessmentPreference"]["enabled"] is False
        assert get(receiver, prefix="/api/workspace/observations")["taskPerformance"]["flows"]
        for method, endpoint in (("GET", ""), ("PUT", "/preferences")):
            stale = receiver.request(method, "/api/workspace/observations" + endpoint,
                                     json={"enabled": False} if method == "PUT" else None,
                                     headers={"X-Moyin-User-Generation": "old-generation"})
            assert stale.status_code == 409
            assert stale.headers["Cache-Control"] == "no-store"
        assert get(receiver)["assessmentPreference"]["enabled"]
        assert receiver.get("/api/student/observations", headers={"X-Flow-Preview-Token": "preview"}).status_code == 403
        assert receiver.put("/api/student/observations/preferences", json={"enabled": False},
                            headers={"X-Flow-Preview-Token": "preview"}).status_code == 403
        with closing(get_connection()) as db, db:
            db.execute("UPDATE flow_roster_entries SET status='revoked' WHERE flow_id=?", (task,))
        assert get(receiver)["taskPerformance"]["flows"] == []
        assert get(receiver, "/activity?month=" + month)["submissionCount"] == 0
        assert get(receiver, "/insights-timeline?month=" + month)["items"] == []
        assert get(receiver, "/timeline")["items"] == []


def test_observation_uses_selected_session_not_other_namespace_same_numeric_id(storage):
    initialize_database()
    with _sample_users() as people:
        receiver, _ = people["teacher"][1]
        other, _ = people["student"][1]
        receiver.cookies.set("oa_session", other.cookies.get("oa_session"))
        # Conflicting legacy cookies cannot override or leak the selected identity.
        assert receiver.get("/api/student/observations").status_code == 401


def test_canonical_assessment_worker_processes_both_origins_and_checks_generation(storage):
    initialize_database()
    with _sample_users() as people:
        for kind in ("student", "teacher"):
            receiver, person = people[kind][1]
            response = receiver.put("/api/student/observations/preferences", json={"enabled": True})
            assert response.status_code == 200, response.text
        for _ in range(3):
            run_student_assessment()
        from app.core.extension_state import checkpoint_state
        checkpoint_state()
        # Owner-issued selection and snapshots must include both canonical pairs.
        for kind in ("student", "teacher"):
            _, person = people[kind][1]
            scope = {"user_id": person["userId"], "user_generation": person["userGeneration"]}
            projection = assessment.assessment_preference_projection(None, **scope)
            assert projection["enabled"]
            from app.services.local_semantic_model import release_status
            assert assessment.prepare_assessment(None, release_status()["fingerprint"], **scope) is None
            snapshot = assessment.prepare_assessment(None, "unmatched-model", **scope)
            assert snapshot is not None
            assessment.set_assessment_preference(None, False, **scope)
            with pytest.raises(StateConflict):
                assessment.save_assessment(snapshot, {"status": "not_available", "signals": []}, "unmatched-model", [])
            assert not assessment.assessment_preference_projection(None, **scope)["enabled"]
            with pytest.raises((StateConflict, ValueError)):
                assessment.assessment_preference_projection(None, user_id=person["userId"], user_generation="old-generation")
