from __future__ import annotations

import importlib.util
import json
import sqlite3
from pathlib import Path

import pytest

from app.services.student_progress_evaluation import evaluate_progress

SCRIPT = Path(__file__).resolve().parents[2] / "deploy/export_student_progress.py"
SPEC = importlib.util.spec_from_file_location("export_student_progress", SCRIPT)
export_module = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(export_module)


def _database(tmp_path: Path) -> Path:
    path = tmp_path / "frozen # snapshots.db"
    with sqlite3.connect(path) as connection:
        connection.execute("""CREATE TABLE student_progress_snapshots (
            id TEXT PRIMARY KEY, account_id INTEGER, flow_version_id TEXT,
            as_of TEXT, model_version TEXT, payload_json TEXT)""")
        connection.execute("CREATE TABLE student_memory (content TEXT)")
        connection.execute("INSERT INTO student_memory VALUES ('private chat memory')")
        connection.execute("CREATE TABLE student_risk_assessments (score REAL)")
        connection.execute("INSERT INTO student_risk_assessments VALUES (0.99)")
    return path


def _insert(path: Path, identifier: str, when: str, *, model: str = "rules-v2", payload=True):
    data = {
        "snapshotId": identifier,
        "accountId": 1,
        "flowVersionId": "v1",
        "asOf": when,
        "featureCutoffAt": when,
        "modelVersion": model,
        "horizonDays": 14,
        "completionProbability": None,
        "predictedFinishAt": None,
        "coldStart": True,
    }
    with sqlite3.connect(path) as connection:
        connection.execute(
            "INSERT INTO student_progress_snapshots VALUES (?, 1, 'v1', ?, ?, ?)",
            (identifier, when, model, json.dumps(data) if payload else None),
        )


def test_read_only_export_filters_and_works_with_evaluator(tmp_path: Path, monkeypatch):
    database = _database(tmp_path)
    _insert(database, "before", "2026-08-01T00:00:00Z")
    _insert(database, "included", "2026-09-01T00:00:00Z")
    _insert(database, "boundary", "2026-10-01T00:00:00Z")
    _insert(database, "unfrozen-v1", "2026-09-05T00:00:00Z", model="rules-v1", payload=False)
    _insert(database, "v1-with-payload", "2026-09-06T00:00:00Z", model="rules-v1")
    original = database.read_bytes()
    queries = []
    real_connect = sqlite3.connect

    def read_only_connection(target, **kwargs):
        assert target.endswith("?mode=ro") and kwargs == {"uri": True}
        connection = real_connect(target, **kwargs)
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            connection.execute("DELETE FROM student_progress_snapshots")
        connection.rollback()
        connection.set_trace_callback(queries.append)
        return connection

    monkeypatch.setattr(export_module.sqlite3, "connect", read_only_connection)
    output = tmp_path / "export.jsonl"
    assert (
        export_module.export_frozen_progress(
            database, output, start="2026-09-01T00:00:00+00:00", until="2026-10-01T00:00:00Z"
        )
        == 1
    )
    assert database.read_bytes() == original
    assert "PRAGMA query_only = ON" in queries
    assert all(
        "student_memory" not in query and "student_risk_assessments" not in query
        for query in queries
    )
    rows = [json.loads(line) for line in output.read_text("utf-8").splitlines()]
    assert rows[0]["snapshotId"] == "included"
    report = evaluate_progress(
        rows,
        [
            {
                "accountId": 1,
                "flowVersionId": "v1",
                "observedThrough": "2026-12-01T00:00:00Z",
                "completedAt": None,
            }
        ],
        evaluated_at="2026-12-01T00:00:00Z",
        train_end="2026-10-01T00:00:00Z",
        validation_end="2026-11-01T00:00:00Z",
    )
    assert report["overall"]["eligibleCount"] == 1
    assert report["overall"]["noProbabilityCount"] == 1


def test_output_cannot_overwrite_database_or_existing_file(tmp_path: Path):
    database = _database(tmp_path)
    with pytest.raises(ValueError, match="database"):
        export_module.export_frozen_progress(database, database)
    output = tmp_path / "existing.jsonl"
    output.write_text("keep this result", encoding="utf-8")
    with pytest.raises(FileExistsError):
        export_module.export_frozen_progress(database, output)
    assert output.read_text("utf-8") == "keep this result"


def test_failed_payload_validation_never_publishes_partial_output(tmp_path: Path):
    database = _database(tmp_path)
    _insert(database, "good", "2026-09-01T00:00:00Z")
    _insert(database, "bad", "2026-09-02T00:00:00Z")
    with sqlite3.connect(database) as connection:
        data = json.loads(
            connection.execute(
                "SELECT payload_json FROM student_progress_snapshots WHERE id='bad'"
            ).fetchone()[0]
        )
        data["featureCutoffAt"] = "2026-09-03T00:00:00Z"
        connection.execute(
            "UPDATE student_progress_snapshots SET payload_json=? WHERE id='bad'",
            (json.dumps(data),),
        )
    output = tmp_path / "failed.jsonl"
    with pytest.raises(ValueError, match="featureCutoffAt"):
        export_module.export_frozen_progress(database, output)
    assert not output.exists()
    assert list(tmp_path.glob(".failed.jsonl.*.tmp")) == []


def test_atomic_publish_does_not_overwrite_racing_writer(tmp_path: Path, monkeypatch):
    database = _database(tmp_path)
    _insert(database, "good", "2026-09-01T00:00:00Z")
    output = tmp_path / "raced.jsonl"
    real_link = export_module.os.link

    def racing_writer(source, destination):
        Path(destination).write_text("other writer", encoding="utf-8")
        real_link(source, destination)

    monkeypatch.setattr(export_module.os, "link", racing_writer)
    with pytest.raises(FileExistsError):
        export_module.export_frozen_progress(database, output)
    assert output.read_text("utf-8") == "other writer"
    assert list(tmp_path.glob(".raced.jsonl.*.tmp")) == []


def test_empty_database_yields_empty_frozen_export_without_backfill(tmp_path: Path):
    database = _database(tmp_path)
    _insert(database, "legacy", "2026-09-01T00:00:00Z", model="rules-v1", payload=False)
    output = tmp_path / "empty.jsonl"
    assert export_module.export_frozen_progress(database, output) == 0
    assert output.read_bytes() == b""
