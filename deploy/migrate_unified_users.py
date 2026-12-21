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


def preview(database: Path) -> dict:
    report, _ = inventory(database)
    return {"mode": "preview", **report}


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
    return {"mode": mode, **after, "verified": verified, "issues": issues, "ok": not issues}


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
