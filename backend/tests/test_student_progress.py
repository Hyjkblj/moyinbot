from __future__ import annotations

import json
from pathlib import Path
from uuid import uuid4

import pytest

from app.core.config import SuperAdminConfig, settings
from app.core.database import get_connection, initialize_database
from app.repositories.student_progress import (
    list_teacher_risk,
    refresh_student_progress,
    review_risk_assessment,
)


def _setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[int, int, int, int]:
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
            {"id": "n1", "kind": "form", "title": "第一项", "deadlineAt": "2026-11-04T00:00:00+00:00"},
            {"id": "n2", "kind": "form", "title": "第二项", "deadlineAt": "2026-11-04T00:00:00+00:00"},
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
        teacher_one = int(connection.execute("SELECT id FROM teacher_accounts WHERE employee_no = 't1'").fetchone()[0])
        connection.execute(
            """INSERT INTO teacher_accounts
               (employee_no, name, password_hash, status, role, created_at, updated_at)
               VALUES ('t2', '教师二', 'hash', 'active', 'teacher', ?, ?)""",
            (now, now),
        )
        teacher_two = int(connection.execute("SELECT id FROM teacher_accounts WHERE employee_no = 't2'").fetchone()[0])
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


def test_progress_snapshot_is_explainable_and_idempotent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    first, _second, _teacher_one, _teacher_two = _setup(tmp_path, monkeypatch)
    as_of = "2026-11-05T12:00:00+00:00"
    first_result = refresh_student_progress(first, as_of=__import__("datetime").datetime.fromisoformat(as_of))
    snapshot = first_result["snapshots"][0]
    assert snapshot["completedRequired"] == 1
    assert snapshot["totalRequired"] == 2
    assert snapshot["remainingRequired"] == 1
    assert snapshot["overdueHours"] == 36.0
    assert first_result["risk"]["band"] in {"low", "medium", "high"}
    with get_connection() as connection:
        count = connection.execute("SELECT COUNT(*) FROM student_progress_snapshots").fetchone()[0]
    refresh_student_progress(first, as_of=__import__("datetime").datetime.fromisoformat(as_of))
    with get_connection() as connection:
        assert connection.execute("SELECT COUNT(*) FROM student_progress_snapshots").fetchone()[0] == count


def test_teacher_scope_and_review(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    first, second, teacher_one, teacher_two = _setup(tmp_path, monkeypatch)
    result = list_teacher_risk(teacher_one)
    assert {item["accountId"] for item in result} == {first, second}
    assert list_teacher_risk(teacher_two) == []
    assessment_id = refresh_student_progress(first, owner_id=teacher_one)["accountId"]
    with get_connection() as connection:
        assessment_id = connection.execute(
            "SELECT id FROM student_risk_assessments WHERE account_id = ?", (assessment_id,)
        ).fetchone()[0]
    reviewed = review_risk_assessment(
        str(assessment_id), teacher_one, is_super_admin=False, status="confirmed", note="已人工联系",
    )
    assert reviewed["reviewStatus"] == "confirmed"
    with pytest.raises(KeyError):
        review_risk_assessment(str(assessment_id), teacher_two, is_super_admin=False, status="dismissed", note="")
