import importlib.util
import sqlite3
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "deploy" / "migrate_unified_users.py"
SPEC = importlib.util.spec_from_file_location("migrate_unified_users", SCRIPT)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def create_database(path: Path) -> Path:
    connection = sqlite3.connect(path)
    connection.executescript(
        """
        CREATE TABLE student_accounts (id INTEGER PRIMARY KEY, created_at TEXT, status TEXT,
            account_kind TEXT, user_id TEXT, user_generation TEXT);
        CREATE TABLE teacher_accounts (id INTEGER PRIMARY KEY, created_at TEXT, status TEXT,
            user_id TEXT, user_generation TEXT);
        CREATE TABLE flows (id TEXT PRIMARY KEY, publisher_user_id TEXT, publisher_user_generation TEXT);
        CREATE TABLE flow_roster_entries (id INTEGER PRIMARY KEY, binding_state TEXT,
            receiver_user_id TEXT, receiver_user_generation TEXT);
        CREATE TABLE flow_instances (id TEXT PRIMARY KEY, receiver_user_id TEXT,
            receiver_user_generation TEXT, assignment_id TEXT);
        CREATE TABLE student_uploaded_files (id TEXT PRIMARY KEY, student_account_id INTEGER);
        CREATE TABLE receiver_uploaded_files (id TEXT PRIMARY KEY, receiver_user_id TEXT, receiver_user_generation TEXT);
        CREATE TABLE flow_assets (id TEXT PRIMARY KEY, created_by INTEGER, created_by_user_id TEXT);
        CREATE TABLE teacher_drive_files (id TEXT PRIMARY KEY, owner_teacher_id INTEGER,
            owner_user_id TEXT, owner_user_generation TEXT);
        CREATE TABLE task_file_snapshots (id TEXT PRIMARY KEY);
        CREATE TABLE memory_flow_event_outbox (id TEXT PRIMARY KEY, student_account_id INTEGER);
        CREATE TABLE student_memory_graph_revisions (student_account_id INTEGER PRIMARY KEY);
        INSERT INTO student_accounts VALUES (1, 'c1', 'active', 'normal', 'u1', 'g1');
        INSERT INTO student_accounts VALUES (2, 'c2', 'active', 'normal', NULL, NULL);
        INSERT INTO student_accounts VALUES (3, 'c3', 'active', 'preview', NULL, NULL);
        INSERT INTO teacher_accounts VALUES (1, 't1', 'active', 'tu1', 'tg1');
        INSERT INTO flows VALUES ('f1', 'tu1', 'tg1'), ('f2', NULL, NULL);
        INSERT INTO flow_roster_entries VALUES (1, 'bound', 'u1', 'g1'), (2, 'bound', NULL, NULL), (3, 'legacy', NULL, NULL);
        INSERT INTO flow_instances VALUES ('i1', 'u1', 'g1', 'a1'), ('i2', NULL, NULL, 'a2'), ('i3', 'u1', 'g1', NULL);
        INSERT INTO student_uploaded_files VALUES ('sf1', 1), ('sf2', 2), ('sf3', 3);
        INSERT INTO receiver_uploaded_files VALUES ('rf1', 'tu1', 'tg1'), ('rf2', 'missing', 'gen');
        INSERT INTO flow_assets VALUES ('a1', 1, NULL), ('a2', NULL, NULL);
        INSERT INTO teacher_drive_files VALUES ('d1', 1, 'tu1', 'tg1'), ('d2', 1, NULL, NULL);
        INSERT INTO task_file_snapshots VALUES ('tf1');
        INSERT INTO memory_flow_event_outbox VALUES ('m1', 1), ('m2', 2), ('m3', 3);
        INSERT INTO student_memory_graph_revisions VALUES (1), (3);
        """
    )
    connection.commit()
    connection.close()
    return path


def test_preview_reports_legacy_resource_owner_gaps(tmp_path: Path) -> None:
    database = create_database(tmp_path / "legacy.db")
    before = database.read_bytes()
    report = MODULE.preview(database)
    assert database.read_bytes() == before
    resources = report["resources"]
    assert resources["flows"] == {"total": 2, "missingPublisher": 1}
    assert resources["rosters"] == {"total": 3, "bound": 2, "legacy": 1, "boundMissingReceiver": 1}
    assert resources["instances"] == {"total": 3, "missingReceiver": 1, "missingAssignment": 1}
    assert resources["studentFiles"] == {"total": 3, "unmappedOwner": 1}
    assert resources["receiverFiles"] == {"total": 2, "invalidOwner": 1}
    assert resources["assets"] == {"total": 2, "unmappedOwner": 1}
    assert resources["drive"] == {"total": 2, "unmappedOwner": 1}
    assert resources["memory"]["memory_flow_event_outbox"] == {"total": 3, "unmappedOwner": 1}
    assert resources["memory"]["student_memory_graph_revisions"] == {"total": 2, "unmappedOwner": 0}
    issues = {item["code"]: item["count"] for item in report["issues"]}
    assert issues == {
        "FLOW_PUBLISHER_MISSING": 1,
        "ROSTER_RECEIVER_MISSING": 1,
        "INSTANCE_RECEIVER_MISSING": 1,
        "INSTANCE_ASSIGNMENT_MISSING": 1,
        "STUDENT_FILE_OWNER_UNMAPPED": 1,
        "RECEIVER_FILE_OWNER_INVALID": 1,
        "ASSET_OWNER_UNMAPPED": 1,
        "DRIVE_OWNER_UNMAPPED": 1,
        "MEMORY_OWNER_UNMAPPED:memory_flow_event_outbox": 1,
    }


def test_preview_is_repeatable_and_ignores_preview_account_memory(tmp_path: Path) -> None:
    database = create_database(tmp_path / "legacy.db")
    first = MODULE.preview(database)
    second = MODULE.preview(database)
    assert first == second
    assert first["accounts"]["student"] == {
        "total": 2, "active": 2, "anchored": 1, "missing": 1, "incomplete": 0,
    }


def test_preview_handles_old_account_schema_without_anchors(tmp_path: Path) -> None:
    database = tmp_path / "old.db"
    connection = sqlite3.connect(database)
    connection.executescript(
        """
        CREATE TABLE student_accounts (id INTEGER PRIMARY KEY, created_at TEXT, status TEXT);
        CREATE TABLE teacher_accounts (id INTEGER PRIMARY KEY, created_at TEXT, status TEXT);
        INSERT INTO student_accounts VALUES (1, 'c1', 'active');
        INSERT INTO teacher_accounts VALUES (1, 't1', 'active');
        """
    )
    connection.commit()
    connection.close()
    report = MODULE.preview(database)
    assert report["accounts"]["student"]["missing"] == 1
    assert report["resources"]["flows"]["total"] is None
    assert report["issues"] == []


def test_preview_reports_task_snapshot_relational_gaps(tmp_path: Path) -> None:
    database = tmp_path / "task-files.db"
    connection = sqlite3.connect(database)
    connection.executescript(
        """
        CREATE TABLE student_accounts (id INTEGER PRIMARY KEY, created_at TEXT, status TEXT,
            account_kind TEXT, user_id TEXT, user_generation TEXT);
        CREATE TABLE teacher_accounts (id INTEGER PRIMARY KEY, created_at TEXT, status TEXT,
            user_id TEXT, user_generation TEXT);
        CREATE TABLE flow_versions (id TEXT PRIMARY KEY, flow_id TEXT);
        CREATE TABLE flow_instances (id TEXT PRIMARY KEY, flow_version_id TEXT);
        CREATE TABLE node_instances (id TEXT PRIMARY KEY, flow_instance_id TEXT);
        CREATE TABLE node_submissions (id TEXT PRIMARY KEY, node_instance_id TEXT);
        CREATE TABLE task_file_snapshots (
            id TEXT PRIMARY KEY, flow_id TEXT, flow_version_id TEXT,
            node_instance_id TEXT, submission_id TEXT);
        INSERT INTO flow_versions VALUES ('v1', 'f1'), ('v2', 'f2');
        INSERT INTO flow_instances VALUES ('i1', 'v1'), ('i2', 'v2');
        INSERT INTO node_instances VALUES ('n1', 'i1'), ('n2', 'i2');
        INSERT INTO node_submissions VALUES ('s1', 'n1'), ('s2', 'n2');
        INSERT INTO task_file_snapshots VALUES
            ('ok', 'f1', 'v1', 'n1', 's1'),
            ('orphan-node', 'f1', 'v1', 'missing', NULL),
            ('wrong-submission', 'f1', 'v1', 'n1', 's2'),
            ('wrong-version', 'f1', 'v2', NULL, NULL),
            ('wrong-instance-version', 'f1', 'v1', 'n2', NULL);
        """
    )
    connection.commit()
    connection.close()
    report = MODULE.preview(database)
    assert report["resources"]["taskFiles"] == {
        "total": 5, "orphanNode": 1, "submissionMismatch": 1,
        "versionMismatch": 1, "instanceVersionMismatch": 1,
    }
    issues = {item["code"]: item["count"] for item in report["issues"]}
    assert issues == {
        "TASK_FILE_NODE_MISSING": 1,
        "TASK_FILE_SUBMISSION_MISMATCH": 1,
        "TASK_FILE_VERSION_MISMATCH": 1,
        "TASK_FILE_INSTANCE_VERSION_MISMATCH": 1,
    }
