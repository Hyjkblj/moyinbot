"""Preview, backfill and verify unified user mappings against the configured SQLite database."""

import argparse
import hashlib
import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path


def inventory(database: Path) -> tuple[dict, list]:
    counts = {}
    fingerprint = hashlib.sha256()
    source = hashlib.sha256()
    accounts = []
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as connection:
        connection.execute("BEGIN")
        for kind in ("student", "teacher"):
            table = f"{kind}_accounts"
            columns = {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}
            if not columns:
                raise ValueError(f"数据库缺少 {table}")
            anchors = [
                column if column in columns else "NULL"
                for column in ("user_id", "user_generation")
            ]
            where = "WHERE account_kind = 'normal'" if kind == "student" and "account_kind" in columns else ""
            statement = f"SELECT id, created_at, status, {', '.join(anchors)} FROM {table} {where} ORDER BY id"
            summary = {"total": 0, "active": 0, "anchored": 0, "missing": 0, "incomplete": 0}
            for row in connection.execute(statement):
                fingerprint.update(json.dumps([kind, *row], separators=(",", ":")).encode() + b"\n")
                source.update(json.dumps([kind, *row[:3]], separators=(",", ":")).encode() + b"\n")
                accounts.append((kind, *row))
                summary["total"] += 1
                summary["active"] += row[2] == "active"
                category = "anchored" if all(row[3:]) else "incomplete" if any(row[3:]) else "missing"
                summary[category] += 1
            counts[kind] = summary
    return {
        "sqlFingerprint": fingerprint.hexdigest(),
        "planId": source.hexdigest(),
        "accounts": counts,
    }, accounts


def _table_columns(connection, table: str) -> set[str]:
    return {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}


def resource_inventory(database: Path) -> dict:
    """Count unified-owner anchors on business resources without changing data."""
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as connection:
        connection.execute("BEGIN")
        tables = {
            row[0]
            for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        columns = {
            table: _table_columns(connection, table)
            for table in (
                "flows", "flow_roster_entries", "flow_instances", "student_accounts",
                "teacher_accounts", "flow_assets", "student_uploaded_files",
                "receiver_uploaded_files", "teacher_drive_files", "task_file_snapshots",
                "node_instances", "node_submissions", "flow_versions",
                "memory_flow_event_outbox", "student_memory_graph_revisions",
            )
            if table in tables
        }

        def count(source: str, where: str = "", joins: str = "") -> int | None:
            table = source.split()[0]
            if table not in tables:
                return None
            statement = f"SELECT COUNT(*) FROM {source} {joins}"
            if where:
                statement += f" WHERE {where}"
            return int(connection.execute(statement).fetchone()[0])

        resources: dict[str, dict] = {}
        flow_columns = columns.get("flows", set())
        flows = {"total": count("flows")}
        if {"publisher_user_id", "publisher_user_generation"} <= flow_columns:
            flows["missingPublisher"] = count(
                "flows",
                "publisher_user_id IS NULL OR publisher_user_generation IS NULL",
            )
        resources["flows"] = flows

        roster_columns = columns.get("flow_roster_entries", set())
        rosters = {"total": count("flow_roster_entries")}
        if "binding_state" in roster_columns:
            rosters["bound"] = count("flow_roster_entries", "binding_state = 'bound'")
            rosters["legacy"] = count("flow_roster_entries", "binding_state = 'legacy'")
            if {"receiver_user_id", "receiver_user_generation"} <= roster_columns:
                rosters["boundMissingReceiver"] = count(
                    "flow_roster_entries",
                    "binding_state = 'bound' AND (receiver_user_id IS NULL OR receiver_user_generation IS NULL)",
                )
        resources["rosters"] = rosters

        instance_columns = columns.get("flow_instances", set())
        instances = {"total": count("flow_instances")}
        if {"receiver_user_id", "receiver_user_generation"} <= instance_columns:
            instances["missingReceiver"] = count(
                "flow_instances",
                "receiver_user_id IS NULL OR receiver_user_generation IS NULL",
            )
        if "assignment_id" in instance_columns:
            instances["missingAssignment"] = count("flow_instances", "assignment_id IS NULL")
        resources["instances"] = instances

        student_files = {"total": count("student_uploaded_files")}
        if {"id", "account_kind", "user_id", "user_generation"} <= columns.get("student_accounts", set()):
            student_files["unmappedOwner"] = count(
                "student_uploaded_files AS f",
                "a.id IS NULL OR (a.account_kind = 'normal' AND ("
                + "a.user_id IS NULL OR a.user_generation IS NULL))",
                "LEFT JOIN student_accounts a ON a.id = f.student_account_id",
            )
        resources["studentFiles"] = student_files

        receiver_files = {"total": count("receiver_uploaded_files")}
        if {"user_id", "user_generation"} <= columns.get("teacher_accounts", set()) \
                and {"user_id", "user_generation"} <= columns.get("student_accounts", set()):
            receiver_files["invalidOwner"] = count(
                "receiver_uploaded_files AS f",
                "NOT EXISTS (SELECT 1 FROM teacher_accounts t WHERE t.user_id = f.receiver_user_id "
                "AND t.user_generation = f.receiver_user_generation) AND NOT EXISTS ("
                "SELECT 1 FROM student_accounts a WHERE a.user_id = f.receiver_user_id "
                "AND a.user_generation = f.receiver_user_generation)",
            )
        resources["receiverFiles"] = receiver_files

        task_files = {"total": count("task_file_snapshots")}
        snapshot_columns = columns.get("task_file_snapshots", set())
        node_columns = columns.get("node_instances", set())
        submission_columns = columns.get("node_submissions", set())
        version_columns = columns.get("flow_versions", set())
        if "node_instance_id" in snapshot_columns and "id" in node_columns:
            task_files["orphanNode"] = count(
                "task_file_snapshots AS s",
                "s.node_instance_id IS NOT NULL AND n.id IS NULL",
                "LEFT JOIN node_instances n ON n.id = s.node_instance_id",
            )
        if {"node_instance_id", "submission_id"} <= snapshot_columns and "node_instance_id" in submission_columns:
            task_files["submissionMismatch"] = count(
                "task_file_snapshots AS s",
                "s.submission_id IS NOT NULL AND (b.id IS NULL OR b.node_instance_id != s.node_instance_id)",
                "LEFT JOIN node_submissions b ON b.id = s.submission_id",
            )
        if {"flow_id", "flow_version_id"} <= snapshot_columns and {"id", "flow_id"} <= version_columns:
            task_files["versionMismatch"] = count(
                "task_file_snapshots AS s",
                "s.flow_version_id IS NOT NULL AND (v.id IS NULL OR v.flow_id != s.flow_id)",
                "LEFT JOIN flow_versions v ON v.id = s.flow_version_id",
            )
        if (
            {"node_instance_id", "flow_version_id"} <= snapshot_columns
            and "flow_instance_id" in node_columns
            and "flow_version_id" in instance_columns
        ):
            task_files["instanceVersionMismatch"] = count(
                "task_file_snapshots AS s",
                "s.node_instance_id IS NOT NULL AND i.flow_version_id IS NOT NULL "
                "AND s.flow_version_id IS NOT NULL AND i.flow_version_id != s.flow_version_id",
                "JOIN node_instances n ON n.id = s.node_instance_id "
                "JOIN flow_instances i ON i.id = n.flow_instance_id",
            )
        resources["taskFiles"] = task_files

        assets = {"total": count("flow_assets")}
        asset_columns = columns.get("flow_assets", set())
        if {"id", "user_id", "user_generation"} <= columns.get("teacher_accounts", set()) \
                and "created_by" in asset_columns:
            canonical = "a.created_by_user_id IS NULL" if "created_by_user_id" in asset_columns else "1 = 1"
            assets["unmappedOwner"] = count(
                "flow_assets AS a",
                f"(a.created_by IS NULL OR t.id IS NULL OR t.user_id IS NULL OR t.user_generation IS NULL) AND {canonical}",
                "LEFT JOIN teacher_accounts t ON t.id = a.created_by",
            )
        resources["assets"] = assets

        drive = {"total": count("teacher_drive_files")}
        drive_columns = columns.get("teacher_drive_files", set())
        if {"owner_user_id", "owner_user_generation"} <= drive_columns:
            drive["unmappedOwner"] = count(
                "teacher_drive_files",
                "owner_user_id IS NULL OR owner_user_generation IS NULL",
            )
        resources["drive"] = drive

        memory: dict[str, dict] = {}
        for table in ("memory_flow_event_outbox", "student_memory_graph_revisions"):
            if table not in tables or not {"id", "account_kind", "user_id", "user_generation"} <= columns.get("student_accounts", set()):
                continue
            memory[table] = {
                "total": count(table),
                "unmappedOwner": count(
                    f"{table} AS m",
                    "a.id IS NULL OR (a.account_kind = 'normal' AND ("
                    + "a.user_id IS NULL OR a.user_generation IS NULL))",
                    "LEFT JOIN student_accounts a ON a.id = m.student_account_id",
                ),
            }
        resources["memory"] = memory
        resources["foreignKeyViolations"] = len(connection.execute("PRAGMA foreign_key_check").fetchall())
    return resources


def reconciliation_issues(resources: dict) -> list[dict]:
    """Return actionable blockers for switching all business to unified users."""
    issues: list[dict] = []

    def add(code: str, value: object) -> None:
        if isinstance(value, int) and value > 0:
            issues.append({"code": code, "count": value})

    add("FLOW_PUBLISHER_MISSING", resources.get("flows", {}).get("missingPublisher"))
    add("ROSTER_RECEIVER_MISSING", resources.get("rosters", {}).get("boundMissingReceiver"))
    add("INSTANCE_RECEIVER_MISSING", resources.get("instances", {}).get("missingReceiver"))
    add("INSTANCE_ASSIGNMENT_MISSING", resources.get("instances", {}).get("missingAssignment"))
    add("STUDENT_FILE_OWNER_UNMAPPED", resources.get("studentFiles", {}).get("unmappedOwner"))
    add("RECEIVER_FILE_OWNER_INVALID", resources.get("receiverFiles", {}).get("invalidOwner"))
    add("TASK_FILE_NODE_MISSING", resources.get("taskFiles", {}).get("orphanNode"))
    add("TASK_FILE_SUBMISSION_MISMATCH", resources.get("taskFiles", {}).get("submissionMismatch"))
    add("TASK_FILE_VERSION_MISMATCH", resources.get("taskFiles", {}).get("versionMismatch"))
    add(
        "TASK_FILE_INSTANCE_VERSION_MISMATCH",
        resources.get("taskFiles", {}).get("instanceVersionMismatch"),
    )
    add("ASSET_OWNER_UNMAPPED", resources.get("assets", {}).get("unmappedOwner"))
    add("DRIVE_OWNER_UNMAPPED", resources.get("drive", {}).get("unmappedOwner"))
    for table, value in resources.get("memory", {}).items():
        add(f"MEMORY_OWNER_UNMAPPED:{table}", value.get("unmappedOwner"))
    add("FOREIGN_KEY_VIOLATION", resources.get("foreignKeyViolations"))
    return issues


def preview(database: Path) -> dict:
    """Read-only plan report. Preview is informational; only apply/verify set ``ok``."""
    report, _ = inventory(database)
    resources = resource_inventory(database)
    return {"mode": "preview", **report, "resources": resources, "issues": reconciliation_issues(resources)}


def run_migration(database: Path, mode: str, plan_id: str | None) -> dict:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
    from app.core.config import settings
    from app.core.extension_state import StateConflict, StateUnavailable
    from app.repositories.users import resolve_mapping
    from app.services.user_identity import ensure_account_mapping

    if database.resolve() != Path(settings.database_path).resolve():
        raise ValueError("数据库路径必须与当前 Moyin 配置一致")
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as connection:
        for table in ("student_accounts", "teacher_accounts"):
            columns = {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}
            if not {"user_id", "user_generation"} <= columns:
                raise ValueError("请先启动含统一用户锚点迁移的后端版本")
    report, accounts = inventory(database)
    if mode == "apply" and report["planId"] != plan_id:
        raise ValueError("账号快照已变化或计划编号缺失，请重新预览")
    if mode == "apply" and any(item["incomplete"] for item in report["accounts"].values()):
        raise ValueError("存在不完整锚点，请先对账")

    issues = []
    verified = 0
    for kind, account_id, created_at, _, user_id, generation in accounts:
        digest = hashlib.sha256(str(created_at).encode()).hexdigest()[:24]
        subject = f"{kind}:{account_id}:{digest}"
        try:
            if mode == "apply":
                mapping = ensure_account_mapping(kind, account_id, subject)
                user_id, generation = mapping["userId"], mapping["userGeneration"]
            if not user_id or not generation:
                issues.append({"accountType": kind, "accountId": account_id, "code": "ANCHOR_MISSING"})
                continue
            resolve_mapping(user_id, generation, subject)
            verified += 1
        except (StateUnavailable, sqlite3.Error):
            issues.append({"accountType": kind, "accountId": account_id, "code": "STORAGE_UNAVAILABLE"})
            break
        except (StateConflict, ValueError):
            issues.append({"accountType": kind, "accountId": account_id, "code": "MAPPING_CONFLICT"})

    after, _ = inventory(database)
    if after["planId"] != report["planId"]:
        issues.append({"code": "ACCOUNT_SNAPSHOT_CHANGED"})
    resources = resource_inventory(database)
    issues.extend(reconciliation_issues(resources))
    return {"mode": mode, **after, "resources": resources, "verified": verified, "issues": issues, "ok": not issues}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["preview", "apply", "verify"])
    parser.add_argument("--database", required=True, type=Path)
    parser.add_argument("--plan-id")
    arguments = parser.parse_args()
    if arguments.command == "preview":
        result = preview(arguments.database)
    else:
        try:
            result = run_migration(arguments.database, arguments.command, arguments.plan_id)
        except (ValueError, sqlite3.Error) as exc:
            parser.exit(1, f"{exc}\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    sys.exit(0 if result.get("ok", True) else 1)
