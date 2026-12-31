"""Verify a cold restore with the previous code; exercise rollback data fences."""

import asyncio
import json
import os
import sqlite3
from pathlib import Path

from r9_rehearsal import inventory
from r9_release import (
    LEDGERS,
    assert_rollback_unchanged,
    private_json,
    storage_fingerprint,
)


def main():
    root = Path(os.environ["MOYIN_PREFLIGHT_ROOT"]).resolve(strict=True)
    if os.environ.get("MOYIN_PREFLIGHT_GUARD_ACTIVE") != "1":
        raise ValueError("Guard not active")
    from dotenv import dotenv_values

    allowed = {
        "SUPER_ADMINS",
        "INITIAL_ADMIN_NAME",
        "INITIAL_ADMIN_ACCOUNT",
        "INITIAL_ADMIN_PASSWORD",
        "AUDIT_CONFIG_ENCRYPTION_KEY",
        "APP_ENV",
    }
    for key, value in dotenv_values(os.environ["MOYIN_RELEASE_CONFIG"]).items():
        if key in allowed and value is not None:
            os.environ[key] = value
    os.environ.update(
        DATABASE_PATH=str(root / "backend/storage/app.db"),
        STORAGE_ROOT=str(root / "backend/storage"),
        OSS_BUCKET="",
        BOT_API_KEY="",
        ASSISTANT_CHAT_ENABLED="false",
        ASSISTANT_CHAT_API_KEY="",
    )
    from app.core.database import initialize_database
    from app.core.extension_state import shutdown_existing, state_root

    if root not in state_root().resolve().parents:
        raise ValueError("Foreign owner")
    db = root / "backend/storage/app.db"
    before = inventory(db)
    ledgers = {name: (root / "backend/storage" / name).read_bytes() for name in LEDGERS}
    try:
        initialize_database()
        after = inventory(db)
        import httpx
        from app.main import app

        async def check_health():
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="https://recovery.invalid",
            ) as client:
                response = await client.get("/api/health")
                if response.status_code != 200:
                    raise ValueError("Old code health failed")
                return {"/api/health": response.status_code}

        http = asyncio.run(check_health())
    finally:
        shutdown_existing()
    report = {
        "oldCodeRecoveryPassed": before == after,
        "http": http,
        "lifespanStarted": False,
        "externalServicesEnabled": False,
        "tableCounts": {k: v["rows"] for k, v in after.items()},
        "privacyPreserved": all(
            (root / "backend/storage" / name).read_bytes() == v
            for name, v in ledgers.items()
        ),
    }
    with sqlite3.connect(db) as connection:
        report["integrity"] = connection.execute("PRAGMA integrity_check").fetchone()[0]
        report["foreignKeyViolations"] = len(
            connection.execute("PRAGMA foreign_key_check").fetchall()
        )
    storage = root / "backend/storage"
    baseline = storage_fingerprint(storage)
    assert_rollback_unchanged(storage, baseline)
    with sqlite3.connect(db) as connection:
        connection.execute(
            "CREATE TABLE r9_rollback_fence_probe(id INTEGER PRIMARY KEY, value TEXT)"
        )
        connection.execute(
            "INSERT INTO r9_rollback_fence_probe(value) VALUES ('synthetic-write-in-disposable-copy')"
        )
    report["newWriteRefused"] = False
    try:
        assert_rollback_unchanged(storage, baseline)
    except ValueError:
        report["newWriteRefused"] = True
    baseline = storage_fingerprint(storage)
    # Synthetic privacy marker is isolated to this disposable recovery copy.
    path = storage / LEDGERS[0]
    data = json.loads(path.read_text())
    data.setdefault("subjects", {})["r9-rehearsal-only"] = {"deleted": True}
    private_json(path, data)
    report["newDeletionRefused"] = False
    try:
        assert_rollback_unchanged(storage, baseline)
    except ValueError:
        report["newDeletionRefused"] = True
    report["passed"] = (
        all(
            report[k]
            for k in (
                "oldCodeRecoveryPassed",
                "privacyPreserved",
                "newWriteRefused",
                "newDeletionRefused",
            )
        )
        and report["integrity"] == "ok"
        and report["foreignKeyViolations"] == 0
    )
    private_json(root / "r9-rollback-report.json", report)
    print(json.dumps(report), flush=True)
    if not report["passed"]:
        raise ValueError("Old code recovery failed")


if __name__ == "__main__":
    main()
