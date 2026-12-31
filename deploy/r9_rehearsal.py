"""Final-SHA migration and data preservation checks inside a guarded recovery copy."""

import asyncio
import hashlib
import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path

from r9_release import LEDGERS, SOURCE_SHA, private_json

INVARIANTS = {
    "flows": ("id", "name", "description", "draft_config", "created_at"),
    "flow_versions": (
        "id",
        "flow_id",
        "version_no",
        "config_snapshot",
        "config_hash",
        "status",
        "published_at",
    ),
    "flow_roster_entries": ("id", "flow_id", "name", "status", "created_at"),
    "flow_instances": (
        "id",
        "flow_version_id",
        "status",
        "started_at",
        "last_active_at",
    ),
    "node_instances": ("id", "flow_instance_id", "node_key", "status", "attempt_no"),
    "node_submissions": (
        "id",
        "node_instance_id",
        "attempt_no",
        "idempotency_key",
        "payload_snapshot",
        "status",
        "submitted_at",
    ),
    "flow_assets": ("id", "flow_id", "node_key", "storage_key", "sha256"),
    "student_uploaded_files": ("id", "node_instance_id", "storage_key", "sha256"),
    "student_accounts": (
        "id",
        "student_no",
        "name",
        "password_hash",
        "status",
        "created_at",
    ),
    "teacher_accounts": (
        "id",
        "employee_no",
        "name",
        "password_hash",
        "status",
        "created_at",
    ),
    "memory_consistency_confirmations": (
        "id",
        "student_account_id",
        "subject_generation",
        "node_instance_id",
        "submission_id",
        "operation_id",
        "request_hash",
        "target_fingerprint",
        "conflict_fingerprint",
        "items_json",
        "receipt_json",
        "created_at",
    ),
}


def inventory(path):
    out = {}
    with closing(sqlite3.connect(path)) as db:
        for table, columns in INVARIANTS.items():
            available = {r[1] for r in db.execute(f'PRAGMA table_info("{table}")')}
            if not available:
                continue
            names = [n for n in columns if n in available]
            selection = ",".join('"' + n + '"' for n in names)
            values = db.execute(
                f'SELECT {selection} FROM "{table}" ORDER BY id'
            ).fetchall()
            values = [
                [
                    json.loads(v)
                    if n in {"draft_config", "config_snapshot", "payload_snapshot"}
                    and isinstance(v, str)
                    else v
                    for n, v in zip(names, row)
                ]
                for row in values
            ]
            out[table] = {
                "rows": len(values),
                "sha256": hashlib.sha256(
                    json.dumps(
                        values,
                        sort_keys=True,
                        ensure_ascii=False,
                        separators=(",", ":"),
                    ).encode()
                ).hexdigest(),
            }
    return out


async def http_checks():
    import httpx
    from app.main import app

    out = {}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="https://release.invalid"
    ) as client:
        for path, accepted in (
            ("/api/health", {200}),
            ("/api/admin/users", {401, 403}),
            ("/api/workflow-admin/group-flow-grants", {401, 403}),
        ):
            code = (await client.get(path)).status_code
            if code not in accepted:
                raise ValueError("Unexpected smoke status: " + path)
            out[path] = code
    return out


def main():
    root = Path(os.environ["MOYIN_PREFLIGHT_ROOT"]).resolve(strict=True)
    if os.environ.get("MOYIN_PREFLIGHT_GUARD_ACTIVE") != "1":
        raise ValueError("Guard not active")
    # Only migration credentials/config survive; no outgoing model, OSS, SMS or Bot calls.
    from dotenv import dotenv_values

    live_env = Path(os.environ["MOYIN_RELEASE_CONFIG"])
    allowed = {
        "SUPER_ADMINS",
        "INITIAL_ADMIN_NAME",
        "INITIAL_ADMIN_ACCOUNT",
        "INITIAL_ADMIN_PASSWORD",
        "AUDIT_CONFIG_ENCRYPTION_KEY",
        "APP_ENV",
    }
    for key, value in dotenv_values(live_env).items():
        if key in allowed and value is not None:
            os.environ[key] = value
    os.environ.update(
        DATABASE_PATH=str(root / "backend/storage/app.db"),
        STORAGE_ROOT=str(root / "backend/storage"),
        UNIFIED_IDENTITY_READ="true",
        UNIFIED_IDENTITY_WRITE="true",
        UNIFIED_TASK_PRIVATE="true",
        UNIFIED_MEMORY_EVENTS="true",
        UNIFIED_WORKSPACE="true",
        UNIFIED_DRIVE="true",
        UNIFIED_TASK_VISIBILITY="true",
        OSS_BUCKET="",
        BOT_API_KEY="",
        ASSISTANT_CHAT_ENABLED="false",
        ASSISTANT_CHAT_API_KEY="",
    )
    from app.core.config import settings
    from app.core.database import initialize_database
    from app.core.extension_state import shutdown_existing, state_root
    from migrate_unified_users import inventory as identity_inventory, run_migration

    if root not in state_root().resolve().parents:
        raise ValueError("Foreign owner")
    if settings.assistant_chat_api_key or settings.oss_bucket or settings.bot_api_key:
        raise ValueError("External credential leaked into rehearsal")
    db = root / "backend/storage/app.db"
    old = inventory(db)
    privacy = {
        name: json.loads((root / "backend/storage" / name).read_text())
        for name in LEDGERS
    }
    report = {
        "schemaVersion": 1,
        "sourceCommit": SOURCE_SHA,
        "lifespanStarted": False,
        "externalServicesEnabled": False,
    }
    try:
        initialize_database()
        once = inventory(db)
        initialize_database()
        twice = inventory(db)
        plan, _ = identity_inventory(db)
        applied = run_migration(db, "apply", plan["planId"])
        verified = run_migration(db, "verify", None)
        new = inventory(db)
        report.update(
            repeatable=once == twice,
            preserved={name: value == new.get(name) for name, value in old.items()},
            tableCounts={name: value["rows"] for name, value in new.items()},
            identityApply=applied,
            identityVerify=verified,
        )
        with closing(sqlite3.connect(db)) as conn:
            report["integrity"] = conn.execute("PRAGMA integrity_check").fetchone()[0]
            report["foreignKeyViolations"] = len(
                conn.execute("PRAGMA foreign_key_check").fetchall()
            )
        report["http"] = asyncio.run(http_checks())
    finally:
        shutdown_existing()
    report["privacyPreserved"] = {
        name: all(
            json.loads((root / "backend/storage" / name).read_text())
            .get("subjects", {})
            .get(k)
            == v
            for k, v in data.get("subjects", {}).items()
        )
        for name, data in privacy.items()
    }
    report["passed"] = (
        report["repeatable"]
        and all(report["preserved"].values())
        and all(report["privacyPreserved"].values())
        and report["integrity"] == "ok"
        and report["foreignKeyViolations"] == 0
        and verified["ok"]
        and applied["ok"]
    )
    private_json(root / "r9-rehearsal-report.json", report)
    print(
        json.dumps(
            {
                k: v
                for k, v in report.items()
                if k not in {"identityApply", "identityVerify"}
            },
            ensure_ascii=False,
        ),
        flush=True,
    )
    if not report["passed"]:
        raise ValueError("Final SHA rehearsal failed")


if __name__ == "__main__":
    main()
