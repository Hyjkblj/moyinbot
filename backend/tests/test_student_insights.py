"""Synthetic SQL, authenticated sessions and JSON IPC for student chart facts."""

import copy
import json
from datetime import UTC, datetime

import pytest
from test_answer_sheet import answer_key, answer_sheet_node
from test_bot_integration import _login
from test_personal_filling_notifications import _business_snapshot, _flow, _instance
from test_personal_filling_notifications import client as client  # noqa: PLC0414

from app.core.database import get_connection
from app.core.extension_state import status as json_status
from app.repositories import learning_analysis, student_insight_timeline, student_observations
from app.repositories.cognitive_sequence import append_task_events
from app.services.security import create_session

AS_OF = datetime(2026, 11, 16, 4, tzinfo=UTC)
AT = "2026-11-10T04:00:00+00:00"
PRIVATE = "PRIVATE_STUDENT_PAYLOAD_7316"


@pytest.fixture(autouse=True)
def freeze_snapshot_time(monkeypatch):
    monkeypatch.setattr(student_observations, "_now", lambda: AS_OF)
    monkeypatch.setattr(student_insight_timeline, "_now", lambda: AS_OF)
    monkeypatch.setattr(learning_analysis, "now", lambda: AS_OF.isoformat())


def _student_two():
    with get_connection() as db:
        db.execute("""INSERT INTO student_accounts
            (id,student_no,name,password_hash,must_change_password,phone,created_at,updated_at)
            VALUES (2,'20260002','学生乙','synthetic-unused-hash',0,'13800138001',?,?)""", (AT, AT))


def _form(key, **extra):
    return {"id": key, "title": key, "kind": "form", "infoFields": [], **extra}


def _attempts(instance, key, rows, *, reset=0):
    node_id = f"{instance}-{key}"
    with get_connection() as db:
        db.execute("""INSERT INTO node_instances
            (id,flow_instance_id,node_key,status,attempt_no,attempt_reset_no,opened_at)
            VALUES (?,?,?,?,?,?,?)""", (node_id, instance, key, rows[-1][0], len(rows), reset, AT))
        for number, (state, at, payload) in enumerate(rows, 1):
            db.execute("""INSERT INTO node_submissions
                (id,node_instance_id,attempt_no,idempotency_key,payload_snapshot,status,submitted_at)
                VALUES (?,?,?,?,?,?,?)""", (f"{node_id}-s{number}", node_id, number, f"key-{number}",
                                          json.dumps(payload), state, at))
    return node_id


def _get(client, path):
    response = client.get("/api/student/observations" + path)
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    assert PRIVATE not in response.text
    return response.json()


def _event(event_id, kind, *, at=AT, context=None, payload=None):
    return {"eventId": event_id, "eventType": kind, "occurredAt": at,
            "context": context or {}, "payload": payload or {"private": PRIVATE}}


def test_task_nodes_use_actual_required_kinds_and_effective_time_without_mutating(client):
    nodes = [_form("done"), {"id": "notice", "kind": "announcement", "title": "公告"},
             _form("waiting"), _form("later", startAt="2026-11-20T00:00:00Z"),
             _form("overdue", deadlineAt="2026-11-01T00:00:00Z"),
             {"id": "auto", "kind": "or_gate", "title": "自动节点"}]
    _flow("tasks", {"nodes": nodes, "edges": []}, students=(1,))
    instance = _instance("tasks", status="in_progress")
    _attempts(instance, "done", [("approved", AT, {"private": PRIVATE})])
    _attempts(instance, "waiting", [("reviewing", AT, {})])
    _attempts(instance, "later", [("rejected", AT, {})])
    before = _business_snapshot()
    result = student_observations.task_performance(1)["flows"][0]
    assert result["requiredNodes"] == result["submissionRequiredNodes"] == 5
    assert result["submittedNodes"] == 3
    assert result["pendingReviewNodes"] == 1
    assert result["availableNodes"] == 1  # The announcement needs an explicit submission.
    by_key = {node["nodeKey"]: node for node in result["nodes"]}
    assert "auto" not in by_key
    assert by_key["later"]["state"] == "scheduled"
    assert by_key["overdue"]["state"] == "expired" and by_key["overdue"]["overdue"]
    assert by_key["notice"]["nodeId"] is None and by_key["notice"]["canOpen"]
    metrics = {m["id"]: m for m in student_observations.behavior_metrics({"flows": [result]})}
    assert (metrics["submission_coverage"]["numerator"], metrics["submission_coverage"]["denominator"]) == (3, 5)
    assert (metrics["attempt_pass"]["numerator"], metrics["attempt_pass"]["denominator"]) == (1, 2)
    assert _business_snapshot() == before


def test_current_attempt_reset_and_invalidations_are_not_activity_or_behavior(client):
    _flow("reset", {"nodes": [_form("a")], "edges": []}, students=(1,))
    instance = _instance("reset", status="in_progress")
    _attempts(instance, "a", [("approved", AT, {}), ("invalidated", AT, {}),
                              ("rejected", AT, {}), ("approved", "2026-11-17T00:00:00Z", {})], reset=1)
    task = student_observations.task_performance(1)["flows"][0]
    assert task["currentSubmissionCount"] == 1
    assert task["currentApprovedAttempts"] == 0 and task["currentDecidedAttempts"] == 1
    client.cookies.set("oa_session", create_session(1))
    assert _get(client, "/activity?month=2026-11")["submissionCount"] == 1
    items = _get(client, "/insights-timeline?month=2026-11&kind=submission")["items"]
    assert len(items) == 1 and items[0]["attemptNo"] == 3


@pytest.mark.parametrize("invisible", ["revoked", "new_version", "cancelled", "preview"])
def test_all_three_projections_drop_currently_unauthorized_instances(client, invisible):
    _flow("hidden", {"nodes": [_form("a")], "edges": []}, students=(1,))
    instance = _instance("hidden", status="in_progress")
    _attempts(instance, "a", [("approved", AT, {})])
    with get_connection() as db:
        if invisible == "revoked":
            db.execute("UPDATE flow_roster_entries SET status='revoked' WHERE flow_id='hidden'")
        elif invisible == "new_version":
            db.execute("""INSERT INTO flow_versions
                (id,flow_id,version_no,config_snapshot,config_hash,status,published_by,published_at)
                SELECT 'hidden-v2',flow_id,2,config_snapshot,config_hash,status,published_by,published_at
                FROM flow_versions WHERE id='hidden-v1'""")
        elif invisible == "cancelled":
            db.execute("UPDATE flow_instances SET status='cancelled' WHERE id=?", (instance,))
        else:
            db.execute("""INSERT INTO flow_preview_sessions
                (id,teacher_account_id,preview_student_account_id,flow_id,flow_version_id,
                 flow_instance_id,token_hash,status,expires_at,created_at)
                VALUES ('preview',1,1,'hidden','hidden-v1',?,'test-token','active',?,?)""",
                       (instance, "2026-12-01T00:00:00Z", AT))
    client.cookies.set("oa_session", create_session(1))
    assert _get(client, "/activity?month=2026-11")["submissionCount"] == 0
    assert _get(client, "/insights-timeline?month=2026-11")["items"] == []
    assert learning_analysis.collect_learning_analysis(1)["projection"]["scoreSeries"] == []
    task = student_observations.task_performance(1)["flows"]
    assert not task or (invisible == "new_version" and task[0]["currentSubmissionCount"] == 0)


def test_selected_branch_excludes_other_branch_without_advancing_runtime(client):
    config = {"nodes": [{"id": "choice", "kind": "branch", "title": "选择",
                         "branches": [{"id": "left"}, {"id": "right"}]}, _form("left"), _form("right")],
              "edges": [{"source": "choice", "target": "left", "sourcePort": "branch:left"},
                        {"source": "choice", "target": "right", "sourcePort": "branch:right"}]}
    _flow("branch", config, students=(1,))
    instance = _instance("branch", status="in_progress")
    _attempts(instance, "choice", [("approved", AT, {"branchId": "left"})])
    _attempts(instance, "left", [("approved", AT, {})])
    _attempts(instance, "right", [("approved", AT, {"private": PRIVATE})])
    before = _business_snapshot()
    task = student_observations.task_performance(1)["flows"][0]
    assert task["requiredNodes"] == 1 and [n["nodeKey"] for n in task["nodes"]] == ["left"]
    assert student_insight_timeline.submission_activity(1, "2026-11")["submissionCount"] == 1
    assert _business_snapshot() == before


def _quiz(feedback="question_result"):
    node = answer_sheet_node()
    node["answerSheet"]["gradingPolicy"]["feedback"] = feedback
    config = {"nodes": [node], "edges": []}
    _flow("quiz", config, students=(1,))
    private = copy.deepcopy(config)
    private["nodes"][0]["answerSheetKey"] = answer_key()
    with get_connection() as db:
        db.execute("UPDATE flows SET draft_config=? WHERE id='quiz'", (json.dumps(private),))
    instance = _instance("quiz", status="in_progress")
    wrong = {"answers": {"q1": {"selectedOptionId": "o1"},
                         "q2": {"selectedOptionIds": ["o1", "o3"]},
                         "q3": {"blankValues": {"b1": "incorrect"}}}}
    right = copy.deepcopy(wrong)
    right["answers"]["q1"]["selectedOptionId"] = "o2"
    right["answers"]["q3"]["blankValues"]["b1"] = "four"
    _attempts(instance, "quiz", [("rejected", "2026-11-09T00:00:00Z", wrong), ("approved", AT, right)])


@pytest.mark.parametrize("feedback", ["score_only", "question_result", "full_after_deadline"])
def test_score_series_recalculates_same_rubric_and_never_releases_answers(client, feedback):
    _quiz(feedback)
    before = _business_snapshot()
    projection = learning_analysis.collect_learning_analysis(1)["projection"]
    series = projection["scoreSeries"]
    assert len(series) == 1 and series[0]["recalculated"] is True
    assert series[0]["passingScore"] is None and series[0]["resetEpoch"] == 0
    assert [p["score"] for p in series[0]["points"]] == [3, 8]
    assert [p["attemptNo"] for p in series[0]["points"]] == [1, 2]
    assert all(p["maxScore"] == 8 for p in series[0]["points"])
    assert bool(series[0]["points"][0]["categories"]) is (feedback != "score_only")
    encoded = json.dumps(series, ensure_ascii=False)
    for private in ("acceptedAnswers", "correctOption", "blankValues", "standardAnswers", "four", "incorrect", "gradingHash"):
        assert private not in encoded
    assert _business_snapshot() == before
    with get_connection() as db:
        draft = json.loads(db.execute("SELECT draft_config FROM flows WHERE id='quiz'").fetchone()[0])
        draft["nodes"][0]["answerSheetKey"]["answers"]["q1"]["correctOptionId"] = "o1"
        db.execute("UPDATE flows SET draft_config=? WHERE id='quiz'", (json.dumps(draft),))
    revised = learning_analysis.collect_learning_analysis(1)["projection"]["scoreSeries"][0]
    assert revised["rubricId"] != series[0]["rubricId"]
    assert [p["score"] for p in revised["points"]] == [5, 6]


def test_missing_grading_key_does_not_hide_task_metadata_or_invent_zero(client):
    _quiz()
    with get_connection() as db:
        draft = json.loads(db.execute("SELECT draft_config FROM flows WHERE id='quiz'").fetchone()[0])
        draft["nodes"][0].pop("answerSheetKey")
        db.execute("UPDATE flows SET draft_config=? WHERE id='quiz'", (json.dumps(draft),))
    assert student_observations.task_performance(1)["flows"][0]["grades"] == []
    projection = learning_analysis.collect_learning_analysis(1)["projection"]
    assert projection["scoreSeries"] == [] and projection["partial"]


def test_score_series_excludes_attempts_before_reset_and_keeps_current_epoch(client):
    _quiz()
    with get_connection() as db:
        db.execute("UPDATE node_instances SET attempt_reset_no=1 WHERE node_key='quiz'")
    series = learning_analysis.collect_learning_analysis(1)["projection"]["scoreSeries"]
    assert len(series) == 1 and series[0]["resetEpoch"] == 1
    assert [point["attemptNo"] for point in series[0]["points"]] == [2]


def test_observations_release_score_series_only_when_enabled_and_include_current_ratios(client):
    _quiz()
    client.cookies.set("oa_session", create_session(1))
    disabled = _get(client, "")
    assert disabled["learningAnalysis"]["status"] == "disabled"
    assert disabled["learningAnalysis"]["scoreSeries"] == []
    assert disabled["learningAnalysis"]["behaviorMetrics"] == []
    assert client.put("/api/student/observations/preferences", json={"enabled": True}).status_code == 200
    result = _get(client, "")
    assert len(result["learningAnalysis"]["scoreSeries"]) == 1
    assert len(result["learningAnalysis"]["behaviorMetrics"]) == 3
    assert result["learningAnalysis"]["behaviorScope"] == "current_visible_task_snapshot"
    assert result["learningAnalysis"]["mastery"] is None
    assert "standardAnswers" not in json.dumps(result)


def test_activity_covers_more_than_a_timeline_page_and_shanghai_midnight(client):
    _flow("month", {"nodes": [_form("a")], "edges": []}, students=(1,))
    instance = _instance("month", status="in_progress")
    _attempts(instance, "a", [("approved", "2026-10-31T16:00:00Z", {})] * 35
              + [("rejected", "2026-11-15T15:59:59Z", {}), ("approved", "2026-11-15T16:00:00Z", {})])
    client.cookies.set("oa_session", create_session(1))
    before, seq = _business_snapshot(), json_status()["seq"]
    result = _get(client, "/activity?month=2026-11")
    by_day = {d["date"]: d["submissionCount"] for d in result["days"]}
    assert by_day["2026-11-01"] == 35
    assert by_day["2026-11-15"] == by_day["2026-11-16"] == 1
    assert by_day["2026-11-02"] == 0 and by_day["2026-11-17"] is None
    assert result["submissionCount"] == 37 and result["activeDays"] == 3
    assert result["coverageStart"] == "2026-11-01" and result["coverageEnd"] == "2026-11-16"
    assert result["scope"] == "current_visible_retained_valid_submissions" and not result["partial"]
    first = _get(client, "/insights-timeline?month=2026-11&kind=submission")
    assert len(first["items"]) == 30 and first["nextCursor"]
    page = client.get("/api/student/observations/insights-timeline", params={
        "month": "2026-11", "kind": "submission", "cursor": json.dumps(first["nextCursor"])})
    assert page.status_code == 200, page.text
    second = page.json()
    assert len(second["items"]) == 7 and second["nextCursor"] is None
    assert not {i["id"] for i in first["items"]} & {i["id"] for i in second["items"]}
    assert _business_snapshot() == before and json_status()["seq"] == seq


def test_score_selection_is_bounded_but_month_counts_are_not(client):
    _flow("many", {"nodes": [_form("a")], "edges": []}, students=(1,))
    _attempts(_instance("many", status="in_progress"), "a", [("approved", AT, {})] * 301)
    projection = learning_analysis.collect_learning_analysis(1)["projection"]
    assert projection["partial"] and projection["coverage"]["boundedSelection"]
    assert projection["coverage"]["retainedSubmissions"] == 300
    assert student_insight_timeline.submission_activity(1, "2026-11")["submissionCount"] == 301


def test_canonical_timeline_deduplicates_archive_snapshots_and_keeps_safe_operations(client):
    _flow("timeline", {"nodes": [_form("a")], "edges": []}, students=(1,))
    instance = _instance("timeline", status="in_progress")
    node_id = _attempts(instance, "a", [("approved", AT, {"private": PRIVATE})])
    append_task_events(1, [
        _event("snapshot", "task.submission.snapshot", context={"nodeInstanceId": node_id}),
        _event("submit-retry", "task.submit_node.completed", context={"nodeInstanceId": node_id}),
        _event("download", "task.record_template_download.completed", context={"nodeInstanceId": node_id}),
        _event("unlinked-old", "task.save_node_draft.completed"),
    ])
    client.cookies.set("oa_session", create_session(1))
    seq = json_status()["seq"]
    result = _get(client, "/insights-timeline?month=2026-11")
    assert [i["kind"] for i in result["items"]].count("submission") == 1
    operations = [i for i in result["items"] if i["kind"] == "operation"]
    assert len(operations) == 2
    generic = next(i for i in operations if i["flowId"] is None)
    assert generic["flowName"] is None and generic["nodeName"] is None
    assert not result["partial"] and json_status()["seq"] == seq
    filtered = _get(client, "/insights-timeline?month=2026-11&date=2026-11-10&kind=operation")
    assert len(filtered["items"]) == 2
    assert _get(client, "/insights-timeline?month=2026-11&date=2026-11-09")["items"] == []
    with get_connection() as db:
        db.execute("UPDATE flow_roster_entries SET status='revoked' WHERE flow_id='timeline'")
    remaining = _get(client, "/insights-timeline?month=2026-11")["items"]
    assert len(remaining) == 1 and remaining[0]["flowName"] is None


def test_manual_review_links_only_exact_submission_and_never_returns_report_or_remark(client):
    _flow("reviews", {"nodes": [_form("a"), _form("b")], "edges": []}, students=(1,))
    instance = _instance("reviews", status="in_progress")
    a = _attempts(instance, "a", [("approved", AT, {})])
    b = _attempts(instance, "b", [("reviewing", AT, {})])
    with get_connection() as db:
        for review_id, node_id, submission_id in [("good", a, a + "-s1"), ("wrong-node", b, a + "-s1")]:
            db.execute("""INSERT INTO audit_manual_reviews
                (id,flow_instance_id,node_instance_id,node_key,evidence_hash,evidence_snapshot,teacher_id,remark,created_at)
                VALUES (?,?,?,?,?,?,?,?,?)""", (review_id, instance, node_id, node_id[-1], "hash",
                json.dumps({"sources": [{"submissionId": submission_id, "submission": PRIVATE}], "passed": True}),
                1, PRIVATE, "2026-11-11T04:00:00Z"))
    client.cookies.set("oa_session", create_session(1))
    result = _get(client, "/insights-timeline?month=2026-11&kind=review")
    assert len(result["items"]) == 1
    item = result["items"][0]
    assert item["nodeId"] == a and item["status"] == "approved"
    assert item["steps"] == [{"title": "正式提交", "at": AT},
                             {"title": "审核步骤通过", "at": "2026-11-11T04:00:00+00:00"}]


def test_automatic_review_requires_boolean_conclusion_exact_node_and_past_timestamp(client):
    _flow("auto-review", {"nodes": [_form("a"), _form("b")], "edges": []}, students=(1,))
    instance = _instance("auto-review", status="in_progress")
    a = _attempts(instance, "a", [("reviewing", AT, {})])
    b = _attempts(instance, "b", [("reviewing", AT, {})])
    with get_connection() as db:
        for step, (job, node, passed, finished) in enumerate([
            ("ok", a, True, "2026-11-11T12:00:00+08:00"),
            ("wrong-node", b, True, "2026-11-12T04:00:00Z"),
            ("string-true", a, "true", "2026-11-13T04:00:00Z"),
            ("future", a, True, "2026-11-17T04:00:00Z"),
        ]):
            db.execute("""INSERT INTO audit_jobs
                (id,submission_id,node_instance_id,flow_id,node_key,step_index,script_id,script_generation,
                 script_content_hash,policy_generation,policy_hash,effective_params_json,
                 effective_settings_json,status,next_attempt_at,result_json,finished_at,created_at,updated_at)
                VALUES (?,?,?,'auto-review',?,?,'synthetic',1,'hash',1,'policy','{}','{}','succeeded',?,?,?,?,?)""",
                (job, a + "-s1", node, node[-1], step, AT, json.dumps({"passed": passed, "report": PRIVATE}),
                 finished, AT, AT))
    client.cookies.set("oa_session", create_session(1))
    items = _get(client, "/insights-timeline?month=2026-11&kind=review")["items"]
    assert len(items) == 1 and items[0]["nodeId"] == a
    assert items[0]["status"] == "reviewing" and items[0]["title"] == "审核进度更新"
    assert items[0]["at"] == "2026-11-11T04:00:00+00:00"


def test_real_cookie_scopes_activity_and_timeline_to_each_student(client):
    _student_two()
    _flow("shared", {"nodes": [_form("a")], "edges": []})
    for student, count in [(1, 7), (2, 2)]:
        _attempts(_instance("shared", student=student, status="in_progress"), "a", [("approved", AT, {})] * count)
        client.cookies.set("oa_session", create_session(student))
        assert _get(client, "/activity?month=2026-11")["submissionCount"] == count
        assert len(_get(client, "/insights-timeline?month=2026-11")["items"]) == count


@pytest.mark.parametrize("path", ["/activity", "/insights-timeline"])
def test_private_endpoints_require_student_session_even_with_teacher_cookie(client, path):
    result = client.get("/api/student/observations" + path)
    assert result.status_code == 401 and result.headers["cache-control"] == "no-store"
    _login(client)
    result = client.get("/api/student/observations" + path)
    assert result.status_code == 401 and result.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("path", ["", "/activity", "/insights-timeline"])
@pytest.mark.parametrize("token", ["", "synthetic-preview"])
def test_teacher_preview_never_reuses_real_student_cookie(client, path, token):
    client.cookies.set("oa_session", create_session(1))
    result = client.get("/api/student/observations" + path, headers={"X-Flow-Preview-Token": token})
    assert result.status_code == 403 and result.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("query", [
    {"month": "2026-13"}, {"month": "2026-1"}, {"kind": "raw"},
    {"month": "2026-11", "date": "2026-10-31"}, {"date": "2026-11-31"},
    {"cursor": "not-json"}, {"cursor": json.dumps(["invalid", 0, "a" * 64])},
    {"cursor": json.dumps([AT, True, "a" * 64])}, {"cursor": json.dumps([AT, 9, "a" * 64])},
])
def test_malformed_timeline_filters_are_explicit_422(client, query):
    client.cookies.set("oa_session", create_session(1))
    response = client.get("/api/student/observations/insights-timeline", params=query)
    assert response.status_code == 422, response.text
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("path", ["/activity", "/insights-timeline"])
def test_private_endpoints_validation_errors_also_disable_caching(client, path):
    client.cookies.set("oa_session", create_session(1))
    response = client.get("/api/student/observations" + path, params={"month": "2026-111"})
    assert response.status_code == 422 and response.headers["cache-control"] == "no-store"
