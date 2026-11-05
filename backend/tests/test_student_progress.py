from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest

from app.core.config import SuperAdminConfig, settings
from app.core.database import get_connection, initialize_database
from app.repositories.student_progress import (
    list_student_progress,
    list_teacher_risk,
    list_teacher_risk_page,
    refresh_progress_batch,
    refresh_student_progress,
    review_risk_assessment,
)


def _setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[int, int, int, int]:
    import app.repositories.student_progress as progress

    monkeypatch.setattr(
        progress, "_now", lambda value=None: value or datetime(2026, 11, 5, 12, tzinfo=UTC)
    )
    monkeypatch.setattr(settings, "database_path", str(tmp_path / "progress.db"))
    monkeypatch.setattr(
        settings,
        "super_admins",
        [SuperAdminConfig(name="管理员", account="00000", password="Pass1234")],
    )
    initialize_database()
    now = "2026-11-05T00:00:00+00:00"
    config = {
        "nodes": [
            {
                "id": "n1",
                "kind": "form",
                "title": "第一项",
                "deadlineAt": "2026-11-04T00:00:00+00:00",
            },
            {
                "id": "n2",
                "kind": "form",
                "title": "第二项",
                "deadlineAt": "2026-11-04T00:00:00+00:00",
            },
        ],
        "edges": [{"id": "e1", "source": "n1", "target": "n2"}],
    }
    with get_connection() as connection:
        connection.execute(
            """INSERT INTO teacher_accounts
               (employee_no, name, password_hash, status, role, created_at, updated_at)
               VALUES ('t1', '教师一', 'hash', 'active', 'teacher', ?, ?)""",
            (now, now),
        )
        teacher_one = int(
            connection.execute(
                "SELECT id FROM teacher_accounts WHERE employee_no = 't1'"
            ).fetchone()[0]
        )
        connection.execute(
            """INSERT INTO teacher_accounts
               (employee_no, name, password_hash, status, role, created_at, updated_at)
               VALUES ('t2', '教师二', 'hash', 'active', 'teacher', ?, ?)""",
            (now, now),
        )
        teacher_two = int(
            connection.execute(
                "SELECT id FROM teacher_accounts WHERE employee_no = 't2'"
            ).fetchone()[0]
        )
        student_ids = []
        for student_no, name in (("s1", "学生一"), ("s2", "学生二")):
            connection.execute(
                """INSERT INTO student_accounts
                   (student_no, name, password_hash, status, account_kind, created_at, updated_at)
                   VALUES (?, ?, 'hash', 'active', 'normal', ?, ?)""",
                (student_no, name, now, now),
            )
            student_ids.append(int(connection.execute("SELECT last_insert_rowid()").fetchone()[0]))
        flow_id = str(uuid4())
        version_id = str(uuid4())
        connection.execute(
            """INSERT INTO flows
               (id, name, owner_id, status, draft_config, created_at, updated_at)
               VALUES (?, '流程一', ?, 'published', ?, ?, ?)""",
            (flow_id, str(teacher_one), json.dumps(config), now, now),
        )
        connection.execute(
            """INSERT INTO flow_versions
               (id, flow_id, version_no, config_snapshot, config_hash, status, published_by, published_at)
               VALUES (?, ?, 1, ?, 'hash', 'published', ?, ?)""",
            (version_id, flow_id, json.dumps(config), str(teacher_one), now),
        )
        for student_no, name in (("s1", "学生一"), ("s2", "学生二")):
            connection.execute(
                """INSERT INTO flow_roster_entries
                   (flow_id, student_no, name, status, created_at, updated_at, updated_by)
                   VALUES (?, ?, ?, 'active', ?, ?, ?)""",
                (flow_id, student_no, name, now, now, str(teacher_one)),
            )
        instance_ids = []
        for account_id in student_ids:
            instance_id = str(uuid4())
            instance_ids.append(instance_id)
            connection.execute(
                """INSERT INTO flow_instances
                   (id, flow_version_id, student_account_id, status, started_at, last_active_at)
                   VALUES (?, ?, ?, 'in_progress', ?, ?)""",
                (instance_id, version_id, account_id, now, now),
            )
            connection.executemany(
                """INSERT INTO node_instances
                   (id, flow_instance_id, node_key, status, opened_at, attempt_no)
                   VALUES (?, ?, ?, ?, ?, 0)""",
                [
                    (str(uuid4()), instance_id, "n1", "approved", now),
                    (str(uuid4()), instance_id, "n2", "available", now),
                ],
            )
        n1 = connection.execute(
            "SELECT id FROM node_instances WHERE flow_instance_id = ? AND node_key = 'n1'",
            (instance_ids[0],),
        ).fetchone()[0]
        connection.execute(
            """INSERT INTO node_submissions
               (id, node_instance_id, attempt_no, idempotency_key, payload_snapshot, status, submitted_at)
               VALUES (?, ?, 0, 's1-n1', '{}', 'approved', ?)""",
            (str(uuid4()), n1, "2026-11-03T00:00:00+00:00"),
        )
    return student_ids[0], student_ids[1], teacher_one, teacher_two


def test_progress_snapshot_is_explainable_and_idempotent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, _second, _teacher_one, _teacher_two = _setup(tmp_path, monkeypatch)
    as_of = "2026-11-05T12:00:00+00:00"
    first_result = refresh_student_progress(first, as_of=datetime.fromisoformat(as_of))
    snapshot = first_result["snapshots"][0]
    assert snapshot["completedRequired"] == 1
    assert snapshot["totalRequired"] == 2
    assert snapshot["remainingRequired"] == 1
    assert snapshot["overdueHours"] == 36.0
    assert first_result["risk"]["band"] in {"low", "medium", "high"}
    with get_connection() as connection:
        count = connection.execute("SELECT COUNT(*) FROM student_progress_snapshots").fetchone()[0]
    refresh_student_progress(first, as_of=datetime.fromisoformat(as_of))
    with get_connection() as connection:
        assert (
            connection.execute("SELECT COUNT(*) FROM student_progress_snapshots").fetchone()[0]
            == count
        )


def test_teacher_scope_and_review(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    first, second, teacher_one, teacher_two = _setup(tmp_path, monkeypatch)
    frozen = refresh_student_progress(first, owner_id=teacher_one)
    result = list_teacher_risk(teacher_one)
    assert {item["accountId"] for item in result} == {first, second}
    assert list_teacher_risk(teacher_two) == []
    assessment_id = next(item["risk"]["id"] for item in result if item["accountId"] == first)
    assert assessment_id == frozen["risk"]["id"]
    reviewed = review_risk_assessment(
        str(assessment_id),
        teacher_one,
        is_super_admin=False,
        status="confirmed",
        note="已人工联系",
    )
    assert reviewed["reviewStatus"] == "confirmed"
    with pytest.raises(KeyError):
        review_risk_assessment(
            str(assessment_id), teacher_two, is_super_admin=False, status="dismissed", note=""
        )


def test_not_started_is_frozen_without_creating_runtime(tmp_path, monkeypatch):
    first, second, teacher, _ = _setup(tmp_path, monkeypatch)
    with get_connection() as db:
        db.execute("DELETE FROM flow_instances WHERE student_account_id = ?", (second,))
    snapshot = refresh_student_progress(second)["snapshots"][0]
    assert snapshot["progressState"] == "not_started"
    assert snapshot["flowInstanceId"] is None
    assert snapshot["remainingRequired"] == snapshot["totalRequired"] == 2
    assert snapshot["completionProbability"] is None
    assert snapshot["confidenceInterval"] == {}
    assert snapshot["overdueHours"] == 72
    page = list_teacher_risk_page(teacher)
    assert any(item["accountId"] == second and item["risk"]["id"] for item in page["items"])
    assert list_student_progress(first)["snapshots"][0]["accountId"] == first
    with get_connection() as db:
        assert (
            db.execute(
                "SELECT COUNT(*) FROM flow_instances WHERE student_account_id = ?", (second,)
            ).fetchone()[0]
            == 0
        )


def test_gets_do_not_write_snapshots_or_assessments(tmp_path, monkeypatch):
    first, _, teacher, _ = _setup(tmp_path, monkeypatch)
    assert "risk" not in list_student_progress(first)
    pending = list_teacher_risk_page(teacher)["items"]
    assert all(item["refreshPending"] and item["risk"]["id"] is None for item in pending)
    with get_connection() as db:
        assert db.execute("SELECT COUNT(*) FROM student_progress_snapshots").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM student_risk_assessments").fetchone()[0] == 0


def test_batch_cursor_resume_and_cooldown(tmp_path, monkeypatch):
    first, second, _, _ = _setup(tmp_path, monkeypatch)
    now = datetime(2026, 11, 5, 12, tzinfo=UTC)
    assert refresh_progress_batch(now, batch_size=1) == 1
    with get_connection() as db:
        assert (
            db.execute("SELECT after_account_id FROM student_progress_refresh_state").fetchone()[0]
            == first
        )
    initialize_database()  # process restart preserves migration and cursor state
    assert refresh_progress_batch(now, batch_size=1) == 1
    with get_connection() as db:
        assert (
            db.execute("SELECT after_account_id FROM student_progress_refresh_state").fetchone()[0]
            == second
        )
    assert refresh_progress_batch(now, batch_size=1) == 0
    assert refresh_progress_batch(now, batch_size=1) == 0
    # Advance the actual test clock, rather than backfilling live state.
    import app.repositories.student_progress as progress

    monkeypatch.setattr(progress, "_now", lambda value=None: value or now + timedelta(seconds=301))
    assert refresh_progress_batch(batch_size=1) == 1


def test_failed_account_does_not_block_later_accounts(tmp_path, monkeypatch):
    first, second, _, _ = _setup(tmp_path, monkeypatch)
    import app.repositories.student_progress as progress

    original = progress._refresh

    def broken(db, account_id, current, owner_id=None):
        if account_id == first:
            raise ValueError("bad source configuration")
        return original(db, account_id, current, owner_id)

    monkeypatch.setattr(progress, "_refresh", broken)
    assert refresh_progress_batch(batch_size=10) == 2
    with get_connection() as db:
        accounts = {r[0] for r in db.execute("SELECT account_id FROM student_progress_snapshots")}
        assert accounts == {second}
        assert (
            db.execute("SELECT after_account_id FROM student_progress_refresh_state").fetchone()[0]
            == second
        )


def test_historical_replay_is_rejected(tmp_path, monkeypatch):
    first, _, _, _ = _setup(tmp_path, monkeypatch)
    with pytest.raises(ValueError, match="历史"):
        refresh_student_progress(first, datetime(2026, 10, 1, tzinfo=UTC))


def test_freeze_and_review_survive_same_bucket_refresh(tmp_path, monkeypatch):
    first, _, teacher, _ = _setup(tmp_path, monkeypatch)
    initial = refresh_student_progress(first, owner_id=teacher)
    assessment_id = initial["risk"]["id"]
    review_risk_assessment(
        assessment_id, teacher, is_super_admin=False, status="dismissed", note="已核查"
    )
    with get_connection() as db:
        db.execute(
            "UPDATE node_instances SET status = 'approved' WHERE flow_instance_id IN (SELECT id FROM flow_instances WHERE student_account_id = ?)",
            (first,),
        )
    repeated = refresh_student_progress(first, owner_id=teacher)
    assert repeated["snapshots"] == initial["snapshots"]
    assert repeated["risk"]["score"] == initial["risk"]["score"]
    assert repeated["risk"]["reviewStatus"] == "dismissed"
    with get_connection() as db:
        assert (
            db.execute(
                "SELECT COUNT(*) FROM audit_logs WHERE action = 'student_risk_review'"
            ).fetchone()[0]
            == 1
        )


@pytest.mark.parametrize("change", ["revoke", "transfer", "disable"])
def test_access_is_revalidated_before_review(tmp_path, monkeypatch, change):
    first, _, teacher, other = _setup(tmp_path, monkeypatch)
    assessment = refresh_student_progress(first, owner_id=teacher)["risk"]
    with get_connection() as db:
        if change == "revoke":
            db.execute("UPDATE flow_roster_entries SET status = 'revoked' WHERE student_no = 's1'")
        elif change == "transfer":
            db.execute("UPDATE flows SET owner_id = ?", (str(other),))
        else:
            db.execute("UPDATE student_accounts SET status = 'inactive' WHERE id = ?", (first,))
    with pytest.raises(KeyError):
        review_risk_assessment(
            assessment["id"], teacher, is_super_admin=False, status="confirmed", note=""
        )


def test_expired_assessment_cannot_be_reviewed(tmp_path, monkeypatch):
    first, _, teacher, _ = _setup(tmp_path, monkeypatch)
    assessment = refresh_student_progress(first, owner_id=teacher)["risk"]
    with get_connection() as db:
        db.execute("UPDATE student_risk_assessments SET expires_at = '2026-01-01T00:00:00+00:00'")
    with pytest.raises(ValueError, match="过期"):
        review_risk_assessment(
            assessment["id"], teacher, is_super_admin=False, status="confirmed", note=""
        )
    stale = next(i for i in list_teacher_risk_page(teacher)["items"] if i["accountId"] == first)
    assert stale["refreshPending"] and stale["risk"]["id"] is None


def test_completed_flows_have_no_inactivity_risk(tmp_path, monkeypatch):
    first, _, _, _ = _setup(tmp_path, monkeypatch)
    with get_connection() as db:
        db.execute("UPDATE node_instances SET status = 'approved'")
        db.execute("UPDATE flow_instances SET last_active_at = '2026-01-01T00:00:00+00:00'")
    result = refresh_student_progress(first)
    assert result["risk"]["score"] == 0
    assert result["risk"]["factors"]["inactivity"] == 0


def test_rejections_and_future_attempts_do_not_accelerate_pace(tmp_path, monkeypatch):
    first, _, _, _ = _setup(tmp_path, monkeypatch)
    with get_connection() as db:
        node = db.execute(
            "SELECT n.id FROM node_instances n JOIN flow_instances i ON i.id=n.flow_instance_id WHERE i.student_account_id=? AND n.node_key='n2'",
            (first,),
        ).fetchone()[0]
        for attempt, status, date in [
            (1, "rejected", "2026-11-04"),
            (2, "audit_error", "2026-11-04"),
            (3, "approved", "2026-11-06"),
        ]:
            db.execute(
                "INSERT INTO node_submissions(id,node_instance_id,attempt_no,idempotency_key,payload_snapshot,status,submitted_at) VALUES(?,?,?,?,?,?,?)",
                (str(uuid4()), node, attempt, str(attempt), "{}", status, date + "T00:00:00+00:00"),
            )
    s = refresh_student_progress(first)["snapshots"][0]
    assert s["pace30d"] == round(1 / 30, 4)
    assert s["evidence"]["submissionCount"] == 3
    assert s["evidence"]["rejectionCount"] == 1
    assert s["completionProbability"] is None
    assert s["calibrated"] is False


def test_latest_version_preview_and_override_deadlines(tmp_path, monkeypatch):
    first, second, _, _ = _setup(tmp_path, monkeypatch)
    with get_connection() as db:
        row = db.execute("SELECT * FROM flow_versions").fetchone()
        db.execute(
            "INSERT INTO flow_versions(id,flow_id,version_no,config_snapshot,config_hash,status,published_by,published_at) VALUES('preview',?,2,?,'hash','preview',?,?)",
            (row["flow_id"], row["config_snapshot"], row["published_by"], row["published_at"]),
        )
        instance = db.execute(
            "SELECT id FROM flow_instances WHERE student_account_id=?", (first,)
        ).fetchone()[0]
        db.execute(
            "INSERT INTO node_deadline_overrides(flow_instance_id,node_key,deadline_at,reason,created_by,created_at) VALUES(?,'n2','2026-12-01T00:00:00+00:00','延期','t','2026-11-05')",
            (instance,),
        )
    assert list_student_progress(first)["snapshots"][0]["overdueHours"] == 0
    with get_connection() as db:
        db.execute("UPDATE flow_versions SET status = 'published' WHERE id = 'preview'")
    snapshots = list_student_progress(second)["snapshots"]
    assert len(snapshots) == 1 and snapshots[0]["flowVersionId"] == "preview"
    assert snapshots[0]["progressState"] == "not_started"


def test_branch_routes_exclude_unselected_work_and_control_nodes(tmp_path, monkeypatch):
    first, _, _, _ = _setup(tmp_path, monkeypatch)
    config = {
        "nodes": [
            {"id": "choice", "kind": "branch"},
            {"id": "n1", "kind": "form"},
            {"id": "n2", "kind": "form"},
            {"id": "merge", "kind": "or_gate"},
        ],
        "edges": [
            {"id": "a", "source": "choice", "target": "n1", "sourcePort": "branch:a"},
            {"id": "b", "source": "choice", "target": "n2", "sourcePort": "branch:b"},
            {"id": "c", "source": "n1", "target": "merge"},
            {"id": "d", "source": "n2", "target": "merge"},
        ],
    }
    with get_connection() as db:
        db.execute("UPDATE flows SET draft_config = ?", (json.dumps(config),))
        db.execute("UPDATE flow_versions SET config_snapshot = ?", (json.dumps(config),))
        instance = db.execute(
            "SELECT id FROM flow_instances WHERE student_account_id = ?", (first,)
        ).fetchone()[0]
        db.execute(
            "INSERT INTO node_instances(id,flow_instance_id,node_key,status,attempt_no) VALUES('choice-node',?,'choice','approved',1)",
            (instance,),
        )
        db.execute(
            "INSERT INTO node_submissions(id,node_instance_id,attempt_no,idempotency_key,payload_snapshot,status,submitted_at) VALUES('choice-sub','choice-node',1,'choice',?,'approved','2026-11-05T00:00:00+00:00')",
            (json.dumps({"branchId": "a"}),),
        )
    s = list_student_progress(first)["snapshots"][0]
    assert s["declaredRequired"] == 2 and s["totalRequired"] == 1
    assert s["remainingRequired"] == 0 and s["completedRequired"] == 1
    assert s["evidence"]["submissionCount"] == 1  # branch command is not learning work


def test_v1_migration_preserves_history_and_is_idempotent(tmp_path, monkeypatch):
    first, _, _, _ = _setup(tmp_path, monkeypatch)
    frozen = refresh_student_progress(first)["snapshots"][0]
    with get_connection() as db:
        # Simulate the schema persisted by stage two, retaining its real rows.
        db.execute("UPDATE student_progress_snapshots SET model_version='rules-v1'")
        db.execute("ALTER TABLE student_progress_snapshots DROP COLUMN payload_json")
        db.execute("ALTER TABLE student_risk_assessments DROP COLUMN source_refs_json")
        db.execute("DROP TABLE student_progress_refresh_state")
        db.execute("DELETE FROM schema_migrations WHERE id='20261105_student_progress_cache_v2'")
    initialize_database()
    initialize_database()
    with get_connection() as db:
        row = db.execute(
            "SELECT * FROM student_progress_snapshots WHERE id=?", (frozen["snapshotId"],)
        ).fetchone()
        assert row["model_version"] == "rules-v1"
        assert row["completed_required"] == frozen["completedRequired"]
        assert row["payload_json"] is None
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []


def test_authenticated_student_summary_and_teacher_review_api(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from app.main import app
    from app.services.security import create_session, create_teacher_session

    first, _, teacher, other = _setup(tmp_path, monkeypatch)
    refresh_student_progress(first)
    with get_connection() as db:
        db.execute("UPDATE student_accounts SET phone='13800138000' WHERE id=?", (first,))
    with TestClient(app, follow_redirects=False) as client:
        assert client.get("/api/student/progress-summary").status_code == 401
        client.cookies.set("oa_session", create_session(first))
        student = client.get("/api/student/progress-summary?account_id=99999")
        assert student.status_code == 200 and student.json()["accountId"] == first
        assert "risk" not in student.json()
        assert client.get("/api/workflow-admin/student-risk").status_code == 401
        client.cookies.set("teacher_session", create_teacher_session(teacher))
        response = client.get("/api/workflow-admin/student-risk?limit=1")
        assert response.status_code == 200
        assert response.json()["total"] == 2
        assessment_id = next(
            i["risk"]["id"]
            for i in client.get("/api/workflow-admin/student-risk").json()["items"]
            if i["accountId"] == first
        )
        reviewed = client.put(
            f"/api/workflow-admin/student-risk/{assessment_id}/review",
            json={"status": "confirmed", "note": "已联系"},
        )
        assert reviewed.status_code == 200 and reviewed.json()["reviewStatus"] == "confirmed"
        client.cookies.set("teacher_session", create_teacher_session(other))
        denied = client.put(
            f"/api/workflow-admin/student-risk/{assessment_id}/review", json={"status": "dismissed"}
        )
        assert denied.status_code == 404


def test_student_deletion_cleans_frozen_facts_and_audits(tmp_path, monkeypatch):
    from app.repositories.user_deletion import preview, start

    first, second, teacher, _ = _setup(tmp_path, monkeypatch)
    refresh_student_progress(first)
    refresh_student_progress(second)
    list_teacher_risk_page(teacher)
    summary = preview("student", first)
    assert summary["counts"]["student_progress_snapshots"] == 1
    start("student", first, "s1", summary["digest"], False)
    with get_connection() as db:
        assert (
            db.execute(
                "SELECT COUNT(*) FROM student_risk_assessments WHERE account_id=?", (first,)
            ).fetchone()[0]
            == 0
        )
        assert (
            db.execute(
                "SELECT COUNT(*) FROM student_progress_snapshots WHERE account_id=?", (second,)
            ).fetchone()[0]
            == 1
        )
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []


def test_teacher_scopes_never_share_other_flow_factors(tmp_path, monkeypatch):
    first, _, teacher, other = _setup(tmp_path, monkeypatch)
    with get_connection() as db:
        row = db.execute("SELECT * FROM flow_versions").fetchone()
        db.execute(
            "INSERT INTO flows(id,name,owner_id,status,draft_config,created_at,updated_at) VALUES('other-flow','另一位教师流程',?,'published',?,'2026-01-01','2026-01-01')",
            (str(other), row["config_snapshot"]),
        )
        db.execute(
            "INSERT INTO flow_versions(id,flow_id,version_no,config_snapshot,config_hash,published_by,published_at) VALUES('other-version','other-flow',1,?,'hash',?,'2026-01-01')",
            (row["config_snapshot"], str(other)),
        )
        db.execute(
            "INSERT INTO flow_roster_entries(flow_id,student_no,name,created_at,updated_at,updated_by) VALUES('other-flow','s1','学生一','2026-01-01','2026-01-01','t')"
        )
    refresh_student_progress(first)
    mine = next(i for i in list_teacher_risk(teacher) if i["accountId"] == first)["risk"]
    theirs = list_teacher_risk(other)[0]["risk"]
    assert len(mine["sourceRefs"]) == len(theirs["sourceRefs"]) == 1
    assert mine["sourceRefs"][0]["flowId"] != "other-flow"
    assert theirs["sourceRefs"][0]["flowId"] == "other-flow"
    with pytest.raises(KeyError):
        review_risk_assessment(
            theirs["id"], teacher, is_super_admin=False, status="confirmed", note=""
        )
    assert len(list_teacher_risk_page(teacher, is_super_admin=True)["items"]) == 2


def test_risk_filter_and_sort_precede_pagination_past_500_students(tmp_path, monkeypatch):
    first, _, teacher, _ = _setup(tmp_path, monkeypatch)
    with get_connection() as db:
        flow_id = db.execute("SELECT id FROM flows").fetchone()[0]
        for i in range(501):
            db.execute(
                "INSERT INTO student_accounts(student_no,name,password_hash,created_at,updated_at) VALUES(?,?,'hash','2026-01-01','2026-01-01')",
                (f"bulk-{i}", f"姓名{i}"),
            )
            db.execute(
                "INSERT INTO flow_roster_entries(flow_id,student_no,name,created_at,updated_at,updated_by) VALUES(?,?,?,'2026-01-01','2026-01-01','t')",
                (flow_id, f"bulk-{i}", f"姓名{i}"),
            )
        last = db.execute("SELECT MAX(id) FROM student_accounts").fetchone()[0]
        # Two expired required nodes make this not-started record a medium risk.
    refresh_student_progress(last)
    page = list_teacher_risk_page(teacher, band="medium", limit=1)
    assert page["total"] == 1 and page["items"][0]["accountId"] == last
    all_page = list_teacher_risk_page(teacher, limit=1, offset=502)
    assert all_page["total"] == 503 and len(all_page["items"]) == 1
    assert all_page["items"][0]["accountId"] != first
