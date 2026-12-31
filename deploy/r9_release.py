"""Private cold backups and guarded recovery copies for the pinned r9 release.

`cold-backup` is read-only by default. `--execute` briefly stops existing
services and restores their original active states; it does not upgrade them.
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import shutil
import socket
import sqlite3
import stat
import subprocess
import tarfile
import time
import urllib.request
import uuid
from contextlib import closing, contextmanager
from pathlib import Path

SOURCE_SHA = "e761ed8631ea5fcccfea97afb08125895fc63dee"
CANDIDATE_SHA = "aff41e98fc46ebf09423b7e28d21a625afdec7672e3a5cdbb8466a1efd8a17a6"
UNITS = ("moyin-web.service", "astrbot.service", "moyin-backend.service")
COMPONENTS = (
    "backend/app",
    "backend/scripts",
    "backend/runtime",
    "backend/storage",
    "backend/.env",
    "backend/pyproject.toml",
    "backend/uv.lock",
    "frontend-dist",
    "astrbot/data",
    "astrbot/.astrbot",
    "astrbot/astrbot.lock",
    "nginx-user/nginx.conf",
)
SKIP_PARTS = {"node_modules", "__pycache__", ".venv", ".pytest_cache", ".git"}
LEDGERS = ("extension-deletions.json", "cognitive-privacy-erasures.json")


def digest_file(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def private_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = path.parent / ("." + path.name + "." + uuid.uuid4().hex + ".tmp")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(value, f, ensure_ascii=False, indent=2)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())
    os.replace(temporary, path)
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def selected_files(root):
    root = Path(root).resolve(strict=True)
    found = {}
    host_sources = tuple(p.name for p in root.glob("AstrBot-source-*"))
    for component in (*COMPONENTS, *host_sources):
        base = root / component
        if not base.exists() and not base.is_symlink():
            continue
        paths = (
            [base]
            if not base.is_dir() or base.is_symlink()
            else [base, *sorted(base.rglob("*"))]
        )
        for p in paths:
            relative = p.relative_to(root)
            if set(relative.parts) & SKIP_PARTS:
                continue
            if p.is_symlink():
                raise ValueError("Backup symlink requires review: " + str(relative))
            if p.is_file():
                found[str(relative)] = p
            elif not p.is_dir() and not stat.S_ISSOCK(p.lstat().st_mode):
                raise ValueError("Unsupported backup entry: " + str(relative))
    return found


def inventory_tree(root):
    return {
        name: {
            "sha256": digest_file(p),
            "size": p.stat().st_size,
            "mode": stat.S_IMODE(p.stat().st_mode),
        }
        for name, p in selected_files(root).items()
    }


def sqlite_integrity(path, scratch):
    # Read a private copy, including WAL, so SQLite cannot alter the saved source.
    path = Path(path)
    scratch = Path(scratch)
    scratch.mkdir(mode=0o700)
    target = scratch / "app.db"
    for suffix in ("", "-wal"):
        source = Path(str(path) + suffix)
        if source.exists():
            shutil.copyfile(source, Path(str(target) + suffix))
            Path(str(target) + suffix).chmod(0o600)
    with closing(sqlite3.connect(target.as_uri() + "?mode=ro", uri=True)) as db:
        result = db.execute("PRAGMA integrity_check").fetchone()[0]
    if result != "ok":
        raise ValueError("SQLite integrity check failed")
    return result


def validate_archive(archive, files):
    with tarfile.open(archive, "r:gz") as t:
        members = t.getmembers()
        if len(members) != len(files) or {m.name for m in members} != set(files):
            raise ValueError("Unexpected archive members")
        for m in members:
            p = Path(m.name)
            if p.is_absolute() or ".." in p.parts or not m.isfile():
                raise ValueError("Unsafe archive member")
            item = files[m.name]
            if m.size != item["size"] or m.mode != item["mode"]:
                raise ValueError("Backup archive metadata mismatch")
            h = hashlib.sha256()
            with t.extractfile(m) as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    h.update(chunk)
            if h.hexdigest() != item["sha256"]:
                raise ValueError("Backup archive digest mismatch")


def archive_backup(root, destination, *, extra_files=None):
    root = Path(root).resolve(strict=True)
    dest = Path(destination).resolve()
    if dest == root or root in dest.parents or dest.exists():
        raise ValueError("Fresh backup outside live root required")
    for name in LEDGERS:
        if not (root / "backend/storage" / name).is_file():
            raise ValueError("Missing privacy ledger: " + name)
    paths = selected_files(root)
    before = inventory_tree(root)
    extras = {}
    for name, p in (extra_files or {}).items():
        if Path(name).is_absolute() or ".." in Path(name).parts or name in paths:
            raise ValueError("Invalid extra backup path")
        p = Path(p)
        if p.is_symlink() or not p.is_file():
            raise ValueError("Invalid extra backup file")
        extras[name] = p
    records = {
        **before,
        **{
            name: {
                "sha256": digest_file(p),
                "size": p.stat().st_size,
                "mode": stat.S_IMODE(p.stat().st_mode),
            }
            for name, p in extras.items()
        },
    }
    required = sum(x["size"] for x in records.values())
    if shutil.disk_usage(dest.parent).free < max(1024**3, required * 2):
        raise ValueError("Insufficient backup space")
    dest.mkdir(mode=0o700)
    archive = dest / "backup.tar.gz"
    try:
        with tarfile.open(archive, "x:gz", compresslevel=1) as t:
            for name, p in {**paths, **extras}.items():
                t.add(p, arcname=name, recursive=False)
        archive.chmod(0o600)
        if before != inventory_tree(root):
            raise ValueError("Live source changed during cold backup")
        validate_archive(archive, records)
        integrity = sqlite_integrity(
            root / "backend/storage/app.db", dest / "sqlite-verification"
        )
        if before != inventory_tree(root):
            raise ValueError("Live source changed during integrity validation")
        manifest = {
            "schemaVersion": 1,
            "root": str(root),
            "sourceCommit": None,
            "archiveSha256": digest_file(archive),
            "files": records,
            "fileCount": len(records),
            "bytesUncompressed": required,
            "sqliteIntegrity": integrity,
            "privacyLedgersIncluded": list(LEDGERS),
            "complete": True,
            "scope": "local-code-storage-config-plugin-static-service-units; existing environments retained in place",
            "remoteOssObjectsIncluded": False,
        }
        private_json(dest / "manifest.json", manifest)
        return manifest
    except BaseException:
        if archive.exists():
            archive.chmod(0o600)
        raise


def restore_copy(backup, destination):
    backup = Path(backup)
    dest = Path(destination).resolve()
    m = json.loads((backup / "manifest.json").read_text())
    if (
        not m.get("complete")
        or digest_file(backup / "backup.tar.gz") != m["archiveSha256"]
    ):
        raise ValueError("Backup digest mismatch")
    validate_archive(backup / "backup.tar.gz", m["files"])
    if dest.exists():
        raise ValueError("Fresh recovery destination required")
    dest.mkdir(mode=0o700)
    with tarfile.open(backup / "backup.tar.gz") as t:
        for member in t.getmembers():
            p = dest / member.name
            p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            with t.extractfile(member) as source, p.open("xb") as target:
                shutil.copyfileobj(source, target, 1024 * 1024)
            p.chmod(member.mode)
    scratch = dest.parent / (dest.name + "-sqlite-verification")
    if sqlite_integrity(dest / "backend/storage/app.db", scratch) != "ok":
        raise ValueError("Restore integrity failure")
    return {"verified": True, "files": m["fileCount"], "destination": str(dest)}


def storage_fingerprint(storage):
    storage = Path(storage)
    values = {}
    for p in sorted(storage.rglob("*")):
        if p.is_symlink():
            raise ValueError("Storage symlink requires review")
        if not p.is_file() or p.name in {"writer.lock", "ipc.key", "app.db-shm"}:
            continue
        values[str(p.relative_to(storage))] = digest_file(p)
    return hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()


def assert_rollback_unchanged(storage, expected):
    if storage_fingerprint(storage) != expected:
        raise ValueError("Post-switch data changed; blind data rollback refused")


def systemctl(*args, check=True):
    return subprocess.run(
        ["systemctl", "--user", *args],
        capture_output=True,
        text=True,
        timeout=120,
        check=check,
    )


def active_units():
    return {
        unit: systemctl("is-active", unit, check=False).stdout.strip() == "active"
        for unit in UNITS
    }


def service_files():
    extras = {}
    for unit in UNITS:
        fragment = systemctl(
            "show", unit, "-p", "FragmentPath", "--value"
        ).stdout.strip()
        if not fragment:
            raise ValueError("Missing service definition: " + unit)
        extras["systemd/user/" + unit] = Path(fragment)
        paths = systemctl("show", unit, "-p", "DropInPaths", "--value").stdout.split()
        for index, p in enumerate(paths):
            extras[f"systemd/user/{unit}.d/{index:02d}-{Path(p).name}"] = Path(p)
    return extras


def assert_legacy_layout(root):
    active_root = systemctl(
        "show", "moyin-backend.service", "-p", "WorkingDirectory", "--value"
    ).stdout.strip()
    if Path(active_root) != Path(root) / "backend":
        raise ValueError("Active backend layout differs from the legacy backup root")


def writer_processes(root):
    """Find local processes whose cwd is under this installation, without exposing argv."""
    root = Path(root).resolve()
    found = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit() or int(entry.name) == os.getpid():
            continue
        try:
            cwd = (entry / "cwd").resolve(strict=True)
            if cwd == root or root in cwd.parents:
                found.append(
                    {
                        "pid": int(entry.name),
                        "cwd": str(cwd),
                        "cgroup": (entry / "cgroup").read_text(),
                    }
                )
        except (OSError, PermissionError):
            continue
    return found


def check_managed_writers(root):
    for unit in UNITS:
        if (
            systemctl("show", unit, "-p", "KillMode", "--value").stdout.strip()
            != "control-group"
        ):
            raise ValueError("Service must stop its full control group: " + unit)
    groups = [
        systemctl("show", unit, "-p", "ControlGroup", "--value").stdout.strip()
        for unit in UNITS
    ]
    if not all(groups):
        raise ValueError("Missing service control groups")
    processes = writer_processes(root)
    for process in processes:
        paths = [line.split(":", 2)[-1] for line in process["cgroup"].splitlines()]
        if not any(
            path == group or path.startswith(group + "/")
            for path in paths
            for group in groups
        ):
            raise ValueError(
                "Unmanaged process in live directory; review PID " + str(process["pid"])
            )
    return [{"pid": p["pid"], "cwd": p["cwd"]} for p in processes]


def assert_stopped(root):
    if any(active_units().values()):
        raise ValueError("A write service failed to stop")
    if writer_processes(root):
        raise ValueError("A live-directory process remains after stop")
    for port in (8000, 18080):
        with socket.socket() as connection:
            connection.settimeout(1)
            if connection.connect_ex(("127.0.0.1", port)) == 0:
                raise ValueError("A live listener remains after stop")


def health():
    out = {}
    for port in (8000, 18080):
        with urllib.request.urlopen(
            f"http://127.0.0.1:{port}/api/health", timeout=10
        ) as response:
            out[str(port)] = response.status
    return out


@contextmanager
def stopped_services(root, report):
    before = active_units()
    report["beforeServices"] = before
    if not all(before.values()):
        raise ValueError("Expected all three existing services active")
    report["managedWriters"] = check_managed_writers(root)
    stopped_at = time.monotonic()
    try:
        systemctl("stop", *UNITS)
        assert_stopped(root)
        # Hold the same advisory writer lock while the raw owner/WAL files are copied.
        path = Path(root) / "backend/storage/extensions-json/writer.lock"
        with path.open("a+b") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            report["writersStopped"] = True
            yield
    finally:
        errors = []
        for unit in reversed(UNITS):
            if before[unit]:
                try:
                    systemctl("start", unit)
                except subprocess.SubprocessError:
                    errors.append(unit)
        for _ in range(15):
            try:
                report["health"] = health()
                break
            except (OSError, ValueError):
                time.sleep(1)
        report["outageSeconds"] = round(time.monotonic() - stopped_at, 2)
        report["afterServices"] = active_units()
        if (
            errors
            or not all(report["afterServices"].values())
            or report.get("health") != {"8000": 200, "18080": 200}
        ):
            raise RuntimeError(
                "Old service recovery requires attention: " + ",".join(errors)
            )


def cold_backup(root, destination, execute=False):
    root = Path(root).resolve(strict=True)
    dest = Path(destination).resolve()
    assert_legacy_layout(root)
    if not execute:
        return {
            "dryRun": True,
            "root": str(root),
            "backup": str(dest),
            "services": active_units(),
            "liveVersionChanged": False,
        }
    report = {"schemaVersion": 1, "action": "cold-backup", "liveVersionChanged": False}
    extras = service_files()
    dest.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        with stopped_services(root, report):
            manifest = archive_backup(root, dest, extra_files=extras)
            report.update(
                backup=str(dest),
                files=manifest["fileCount"],
                archiveSha256=manifest["archiveSha256"],
                verified=True,
            )
    finally:
        private_json(dest.parent / (dest.name + "-operation.json"), report)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    p = sub.add_parser("cold-backup")
    p.add_argument("--root", type=Path, required=True)
    p.add_argument("--destination", type=Path, required=True)
    p.add_argument("--execute", action="store_true")
    p = sub.add_parser("restore-copy")
    p.add_argument("--backup", type=Path, required=True)
    p.add_argument("--destination", type=Path, required=True)
    args = parser.parse_args()
    out = (
        cold_backup(args.root, args.destination, args.execute)
        if args.action == "cold-backup"
        else restore_copy(args.backup, args.destination)
    )
    print(json.dumps(out, ensure_ascii=False))


if __name__ == "__main__":
    main()
