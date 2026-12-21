"""Read-only inventory of account generations and unified user anchors."""

import argparse
import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path


def preview(database: Path) -> dict:
    counts = {}
    fingerprint = hashlib.sha256()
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
                summary["total"] += 1
                summary["active"] += row[2] == "active"
                category = "anchored" if all(row[3:]) else "incomplete" if any(row[3:]) else "missing"
                summary[category] += 1
            counts[kind] = summary
    return {"mode": "preview", "sqlFingerprint": fingerprint.hexdigest(), "accounts": counts}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["preview"])
    parser.add_argument("--database", required=True, type=Path)
    arguments = parser.parse_args()
    print(json.dumps(preview(arguments.database), ensure_ascii=False, indent=2))
