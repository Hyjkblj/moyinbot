import json
import sqlite3
import asyncio

import pytest
from fastapi import HTTPException

from app.api.routes import student_memory_fill
from app.core.config import settings
from app.core.database import SCHEMA
from app.core.database import get_connection
from app.services import memory_fill_artifacts, memory_fill_application_worker


def seed_database(database_path, now):
    with sqlite3.connect(database_path) as connection:
        connection.executescript(SCHEMA)
        connection.execute(
            "INSERT INTO student_accounts(id,student_no,name,password_hash,created_at,updated_at) "
            "VALUES (1,'1','Student','-',?,?)", (now, now),
        )
        connection.execute(
            "INSERT INTO flows(id,name,created_at,updated_at) VALUES ('flow','Flow',?,?)", (now, now),
        )
        connection.execute(
            """INSERT INTO flow_versions(id,flow_id,version_no,config_snapshot,config_hash,published_by,published_at)
               VALUES ('version','flow',1,'{}','hash','teacher',?)""", (now,),
        )
        connection.execute(
            """INSERT INTO flow_instances(id,flow_version_id,student_account_id,started_at,last_active_at)
               VALUES ('instance','version',1,?,?)""", (now, now),
        )
        connection.execute(
            "INSERT INTO node_instances(id,flow_instance_id,node_key,status) "
            "VALUES ('node-1','instance','form','available')",
        )
        connection.execute(
            """INSERT INTO memory_fill_operations
               (id,operation_id,node_instance_id,student_account_id,operation_kind,status,
                request_json,scope_json,preview_json,created_at,updated_at,expires_at)
               VALUES ('task','op-1','node-1',1,'workbook','ready',?,?,?,?,?,?)""",
            (
                json.dumps({"targetKind": "workbook", "fieldIds": []}),
                "{}",
                json.dumps({"fillPlanRef": "plan-1", "draftRevision": 4}),
                now,
                now,
                "2099-12-01T10:00:00+00:00",
            ),
        )


def test_workbook_application_queue_reuses_same_selection_and_rejects_changed_selection(tmp_path, monkeypatch):
    database_path = str(tmp_path / "app.db")
    monkeypatch.setattr(settings, "database_path", database_path)
    now = "2026-12-01T10:00:00+00:00"
    seed_database(database_path, now)

    first = student_memory_fill._queue_workbook_application(
        "node-1", 1, "op-1", "plan-1", ["item-b", "item-a"],
    )
    retry = student_memory_fill._queue_workbook_application(
        "node-1", 1, "op-1", "plan-1", ["item-a", "item-b"],
    )

    assert first == {"operationId": "op-1", "status": "processing"}
    assert retry == first
    with pytest.raises(HTTPException) as error:
        student_memory_fill._queue_workbook_application(
            "node-1", 1, "op-1", "plan-1", ["item-c"],
        )
    assert error.value.status_code == 409


def test_workbook_application_worker_runs_queued_request_and_marks_it_completed(tmp_path, monkeypatch):
    database_path = str(tmp_path / "app.db")
    monkeypatch.setattr(settings, "database_path", database_path)
    seed_database(database_path, "2026-12-01T10:00:00+00:00")
    student_memory_fill._queue_workbook_application("node-1", 1, "op-1", "plan-1", ["item-a"])
    calls = []
    monkeypatch.setattr(memory_fill_artifacts, "apply_workbook_fill", lambda *args: calls.append(args))

    assert asyncio.run(memory_fill_application_worker.run_one_memory_fill_application()) is True

    with get_connection() as connection:
        job = connection.execute(
            "SELECT status,attempts FROM memory_fill_apply_jobs WHERE operation_id='op-1'",
        ).fetchone()
    assert job["status"] == "completed"
    assert job["attempts"] == 1
    assert calls == [("node-1", 1, "op-1", "plan-1", ["item-a"])]
