"""Pinned code-only release for an already migrated r9 installation.

Defaults to preflight. Keeps runtime data in place; never restores a database.
Environment and JS dependencies are reused only when lock files are identical.
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import tarfile
import time
from contextlib import closing
from pathlib import Path

from r9_release import (
    UNITS,
    active_units,
    digest_file,
    health,
    private_json,
    service_files,
    storage_fingerprint,
    systemctl,
    writer_processes,
)

BASE = "e761ed8631ea5fcccfea97afb08125895fc63dee"
PRODUCT_FILES = {
    "backend/app/api/router.py", "backend/app/api/routes/student_observations.py",
    "backend/app/repositories/bot_outbox.py", "backend/app/repositories/cognitive_sequence.py",
    "backend/app/repositories/private_tasks.py", "backend/app/repositories/sequence_authorization.py",
    "backend/app/repositories/sequence_sources.py", "backend/app/services/notification_events.py",
    "backend/runtime/memory-agent/core/plugins/memory/run-memory-job.js",
    "backend/runtime/memory-agent/core/plugins/memory/unified-entities.js",
}
LOCKS = ("backend/pyproject.toml", "backend/uv.lock", "backend/runtime/javascript/package.json",
         "backend/runtime/javascript/package-lock.json")


def git(root, *args):
    return subprocess.check_output(["git", "-C", str(root), *args], text=True).strip()


def private_copy(source, dest):
    dest = Path(dest)
    fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with Path(source).open("rb") as src, os.fdopen(fd, "wb") as out:
        shutil.copyfileobj(src, out)
        out.flush()
        os.fsync(out.fileno())


def inventory(roots):
    result = {}
    for label, root in roots.items():
        root = Path(root)
        if not root.exists():
            continue
        for path in ([root] if root.is_file() else sorted(root.rglob("*"))):
            if path.is_symlink():
                raise ValueError("Backup symlink requires review")
            if not path.is_file() or path.name in {"writer.lock", "ipc.key", "app.db-shm"}:
                continue
            name = label if root.is_file() else label + "/" + str(path.relative_to(root))
            result[name] = (path, digest_file(path), path.stat().st_size)
    return result


def backup(roots, destination):
    if destination.exists():
        raise ValueError("Fresh backup directory required")
    files = inventory(roots)
    if shutil.disk_usage(destination.parent).free < max(1024**3, sum(x[2] for x in files.values()) * 2):
        raise ValueError("Insufficient free disk for cold backup")
    destination.mkdir(mode=0o700)
    archive = destination / "backup.tar.gz"
    with tarfile.open(archive, "x:gz", compresslevel=1) as out:
        for name, (path, _, _) in files.items():
            out.add(path, arcname=name, recursive=False)
    archive.chmod(0o600)
    with tarfile.open(archive) as saved:
        if len(saved.getmembers()) != len(files):
            raise ValueError("Backup member mismatch")
        for member in saved.getmembers():
            if not member.isfile() or member.name not in files:
                raise ValueError("Backup member invalid")
            with saved.extractfile(member) as stream:
                actual = hashlib.file_digest(stream, "sha256").hexdigest()
            if actual != files[member.name][1]:
                raise ValueError("Backup digest mismatch")
    if files != inventory(roots):
        raise ValueError("Data changed during cold backup")
    private_json(destination / "manifest.json", {"files": {k: {"sha256": h, "size": n}
        for k, (_, h, n) in files.items()}, "archiveSha256": digest_file(archive)})
    # Verify a restored DB including its WAL, leaving the saved archive intact.
    restored = destination / "sqlite-restore"
    restored.mkdir(mode=0o700)
    for suffix in ("", "-wal"):
        source = roots["storage"] / ("app.db" + suffix)
        if source.exists():
            private_copy(source, restored / ("app.db" + suffix))
    with closing(sqlite3.connect(restored / "app.db")) as db:
        if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError("Restored SQLite integrity failure")
        if db.execute("PRAGMA foreign_key_check").fetchall():
            raise ValueError("Restored SQLite foreign key failure")
    return {"files": len(files), "archiveSha256": digest_file(archive), "restoredSQLite": "ok", "foreignKeyErrors": 0}


def db_summary(path):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        tables = ("flows", "flow_versions", "flow_roster_entries", "flow_instances", "node_instances",
                  "node_submissions", "flow_assets", "student_accounts", "teacher_accounts")
        counts = {t: db.execute("SELECT count(*) FROM " + t).fetchone()[0] for t in tables}
        schema = db.execute("SELECT type,name,tbl_name,sql FROM sqlite_master ORDER BY type,name").fetchall()
        return {"counts": counts, "schemaSha256": hashlib.sha256(json.dumps(schema).encode()).hexdigest(),
                "integrity": db.execute("PRAGMA integrity_check").fetchone()[0],
                "foreignKeyErrors": len(db.execute("PRAGMA foreign_key_check").fetchall())}


def preflight(args):
    for root in (args.old, args.new, args.live, args.storage):
        if not root.is_absolute() or not root.is_dir() or any(c.isspace() or c in '\0"\\%' for c in str(root)):
            raise ValueError("Invalid release path")
    if git(args.old, "rev-parse", "HEAD") != BASE or git(args.new, "rev-parse", "HEAD") != args.target:
        raise ValueError("Unexpected Git baseline or target")
    for root in (args.old, args.new):
        if git(root, "status", "--porcelain", "--untracked-files=no"):
            raise ValueError("Tracked source is modified")
    names = set(git(args.new, "diff", "--name-only", BASE, args.target, "--", "backend/app", "backend/runtime").splitlines())
    if names != PRODUCT_FILES:
        raise ValueError("Runtime diff differs from reviewed same-schema patch")
    if git(args.new, "diff", "--name-only", BASE, args.target, "--", "frontend", "integrations"):
        raise ValueError("Frontend/plugin change requires a different release plan")
    for name in LOCKS:
        if digest_file(args.old / name) != digest_file(args.new / name):
            raise ValueError("Dependency declaration changed")
    cwd = systemctl("show", "moyin-backend.service", "-p", "WorkingDirectory", "--value").stdout.strip()
    if Path(cwd) != args.old / "backend" or not all(active_units().values()):
        raise ValueError("Unexpected active layout or unhealthy services")
    override = Path.home() / ".config/systemd/user/moyin-backend.service.d/90-moyin-r9.conf"
    if not override.is_file() or str(args.old) not in override.read_text():
        raise ValueError("Unexpected service override")
    if (args.new / "backend/.env").read_text() != (args.old / "backend/.env").read_text().replace(str(args.old), str(args.new)):
        raise ValueError("Release configuration drift")
    if (args.new / "backend/.venv").resolve() != args.old / "backend/.venv":
        raise ValueError("Unexpected locked dependency reuse")
    for name in ("extension-deletions.json", "cognitive-privacy-erasures.json"):
        if not (args.storage / name).is_file():
            raise ValueError("Privacy ledger missing")
    groups = [systemctl("show", u, "-p", "ControlGroup", "--value").stdout.strip() for u in UNITS]
    for unit in UNITS:
        if systemctl("show", unit, "-p", "KillMode", "--value").stdout.strip() != "control-group":
            raise ValueError("Service does not stop child writers")
    for root in (args.old, args.storage, args.live / "astrbot"):
        for process in writer_processes(root):
            paths = [x.split(":", 2)[-1] for x in process["cgroup"].splitlines()]
            if not any(group and any(p == group or p.startswith(group + "/") for p in paths) for group in groups):
                raise ValueError("Unmanaged writer requires review")
    return override


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("old", "new", "live", "storage", "backup", "report"):
        parser.add_argument("--" + key, type=Path, required=True)
    parser.add_argument("--target", required=True)
    parser.add_argument("--execute", action="store_true")
    args = parser.parse_args()
    os.umask(0o077)
    override = preflight(args)
    report = {"targetCommit": args.target, "previousCommit": BASE, "dryRun": not args.execute,
              "dependencyLocksUnchanged": True, "storageKeptInPlace": True, "databaseRestored": False}
    if not args.execute:
        report["health"] = health()
        print(json.dumps(report))
        return
    if args.backup.exists() or args.report.exists():
        raise ValueError("Fresh backup and operation report required")
    args.backup.parent.mkdir(exist_ok=True, parents=True, mode=0o700)
    old_override = override.read_bytes()
    switched = False
    before_fingerprint = None
    roots = {"storage": args.storage, "astrbot-data": args.live / "astrbot/data",
             "astrbot-state": args.live / "astrbot/.astrbot", "release-env": args.old / "backend/.env",
             "new-env": args.new / "backend/.env"}
    roots.update({k: v for k, v in service_files().items()})
    started = time.monotonic()
    try:
        systemctl("stop", *UNITS)
        if any(active_units().values()) or any(writer_processes(p) for p in (args.old, args.storage, args.live / "astrbot")):
            raise ValueError("A writer remains after stop")
        with (args.storage / "extensions-json/writer.lock").open("a+b") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            report["before"] = db_summary(args.storage / "app.db")
            report["backup"] = backup(roots, args.backup)
            private_copy(override, args.backup / "previous-override.conf")
            before_fingerprint = storage_fingerprint(args.storage)
            next_override = override.with_name(".release-next.tmp")
            fd = os.open(next_override, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as out:
                out.write(old_override.replace(str(args.old).encode(), str(args.new).encode()))
                out.flush()
                os.fsync(out.fileno())
            os.replace(next_override, override)
            switched = True
            report["phase"] = "source-switched-services-stopped"
            private_json(args.report, report)
        systemctl("daemon-reload")
        for unit in reversed(UNITS):
            systemctl("start", unit)
        for attempt in range(30):
            try:
                report["health"] = health()
                if all(active_units().values()):
                    break
            except OSError:
                pass
            time.sleep(1)
        else:
            raise ValueError("New service health timeout")
        report["after"] = db_summary(args.storage / "app.db")
        if report["before"] != report["after"]:
            raise ValueError("Business data or schema changed across code-only release")
        report.update(phase="active", outageSeconds=round(time.monotonic() - started, 2), services=active_units())
    except BaseException:
        systemctl("stop", *UNITS, check=False)
        if not switched or before_fingerprint == storage_fingerprint(args.storage):
            override.write_bytes(old_override)
            override.chmod(0o600)
            systemctl("daemon-reload")
            for unit in reversed(UNITS):
                systemctl("start", unit, check=False)
            report["phase"] = "previous-source-restored"
        else:
            report["phase"] = "data-review-required-services-stopped"
        raise
    finally:
        private_json(args.report, report)
    print(json.dumps(report))


if __name__ == "__main__":
    main()
