#!/usr/bin/env python3
"""Read-only MemoryAgent v3 readiness report; never starts services or calls a model."""
import argparse
import hashlib
import json
import os
import sqlite3
import sys
from pathlib import Path
from urllib.parse import quote

MIGRATION = "20261211_memory_consistency_v3"
RUNTIME_FILES = (
    "audit-job-runner.mts",
    "consistency-protocol.mts",
    "core/index.js",
)


def read_env(path):
    values = {}
    if not path:
        return values
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    except OSError:
        return values
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip().strip("\"").strip("'")
        values[key.strip()] = value
    return values


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def database_report(path):
    result = {"mode": "read-only", "exists": Path(path).is_file(), "schemaPresent": False,
              "migrationPresent": False, "tables": {}, "auditJobCounts": {}, "error": None}
    if not result["exists"]:
        result["error"] = "database_missing"
        return result
    uri = "file:" + quote(str(Path(path).resolve()).replace("\\", "/"), safe="/:\\") + "?mode=ro"
    connection = None
    try:
        connection = sqlite3.connect(uri, uri=True, timeout=5)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only=ON")
        names = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        required = {"schema_migrations", "audit_jobs", "node_submissions", "node_instances",
                    "memory_consistency_confirmations"}
        result["tables"] = {name: name in names for name in sorted(required)}
        result["schemaPresent"] = required <= names
        if "schema_migrations" in names:
            result["migrationPresent"] = connection.execute(
                "SELECT 1 FROM schema_migrations WHERE id=?", (MIGRATION,)).fetchone() is not None
        if "audit_jobs" in names:
            for row in connection.execute("SELECT status, COUNT(*) AS n FROM audit_jobs GROUP BY status"):
                result["auditJobCounts"][str(row["status"])] = int(row["n"])
        try:
            result["databaseIntegrity"] = connection.execute("PRAGMA quick_check").fetchone()[0]
        except sqlite3.Error:
            result["databaseIntegrity"] = "unknown"
    except (sqlite3.Error, OSError, ValueError):
        result["error"] = "database_unreadable_or_schema_incompatible"
    finally:
        if connection is not None:
            connection.close()
    return result


def build_report(database, runtime_root, env_file):
    env = read_env(env_file)
    # Environment variables override .env just as they do in the service process.
    def setting(name, default=""):
        return os.environ.get(name, env.get(name, default)).strip()

    root = Path(runtime_root)
    files = {}
    for relative in RUNTIME_FILES:
        path = root / relative
        files[relative] = {"exists": path.is_file(), "sha256": sha256(path) if path.is_file() else None}
    db = database_report(database)
    v3_enabled = setting("MEMORY_CONSISTENCY_V3_ENABLED", "false").lower() in {"1", "true", "yes", "on"}
    backfill_enabled = setting("MEMORY_HISTORY_BACKFILL_ENABLED", "false").lower() in {"1", "true", "yes", "on"}
    model_values = [setting("ASSISTANT_CHAT_ENABLED", "false").lower() in {"1", "true", "yes", "on"},
                    bool(setting("ASSISTANT_CHAT_BASE_URL")), bool(setting("ASSISTANT_CHAT_API_KEY")),
                    bool(setting("ASSISTANT_CHAT_MODEL"))]
    runtime_ready = all(item["exists"] for item in files.values())
    ready = (db["exists"] and db["schemaPresent"] and db["migrationPresent"]
             and db.get("databaseIntegrity") == "ok" and runtime_ready and v3_enabled
             and not backfill_enabled and all(model_values))
    return {
        "reportVersion": 1,
        "scope": "read-only local inspection; no server connection, model call, mutation, or history processing",
        "overall": "ready_for_operator_review" if ready else "blocked",
        "database": db,
        "runtime": {"root": str(root), "ready": runtime_ready, "files": files},
        "configuration": {"v3Enabled": v3_enabled, "historyBackfillEnabled": backfill_enabled,
                          "modelCredentialsConfigured": all(model_values)},
        "operatorNotes": ["Readiness is not deployment approval or business acceptance.",
                          "Confirm server baseline hashes and a dedicated test flow before enabling v3.",
                          "Keep history backfill disabled during the first server assessment."],
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", required=True, help="SQLite file path; opened in read-only URI mode")
    parser.add_argument("--runtime-root", required=True, help="backend/runtime/memory-agent directory")
    parser.add_argument("--env-file", help="optional backend .env path; values are never printed")
    parser.add_argument("--json", action="store_true", help="print JSON only")
    args = parser.parse_args(argv)
    report = build_report(args.database, args.runtime_root, args.env_file)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2))
    else:
        print("MemoryAgent v3 preflight: " + report["overall"])
        print("Database: read-only; schema=%s migration=%s integrity=%s" % (
            report["database"]["schemaPresent"], report["database"]["migrationPresent"],
            report["database"].get("databaseIntegrity", "unknown")))
        print("Gates: v3=%s history-backfill=%s model-configured=%s" % (
            report["configuration"]["v3Enabled"], report["configuration"]["historyBackfillEnabled"],
            report["configuration"]["modelCredentialsConfigured"]))
        print("Runtime files: %d/%d present" % (sum(x["exists"] for x in report["runtime"]["files"].values()),
                                                len(report["runtime"]["files"])))
        if report["database"]["error"]:
            print("Database issue: " + report["database"]["error"])
    return 0 if report["overall"] == "ready_for_operator_review" else 2


if __name__ == "__main__":
    sys.exit(main())
