"""Pinned r9 cutover: defaults to a plan; --execute is required for mutations.

prepare validates a recovery copy without changing live services. switch takes a
fresh cold backup inside the stopped-services window, migrates a new runtime,
then changes the service override/static/plugin. rollback refuses data changes.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import tarfile
import time
from pathlib import Path

from r9_release import (
    CANDIDATE_SHA,
    SOURCE_SHA,
    archive_backup,
    digest_file,
    private_json,
    restore_copy,
    stopped_services,
    storage_fingerprint,
    systemctl,
    service_files,
    active_units,
    health,
    assert_stopped,
    UNITS,
    writer_processes,
    assert_legacy_layout,
)

UNIFIED_FLAGS = (
    "UNIFIED_IDENTITY_READ",
    "UNIFIED_IDENTITY_WRITE",
    "UNIFIED_TASK_PRIVATE",
    "UNIFIED_TASK_VISIBILITY",
    "UNIFIED_MEMORY_EVENTS",
    "UNIFIED_WORKSPACE",
    "UNIFIED_DRIVE",
)


def validate_plan(plan):
    keys = (
        "liveRoot",
        "releaseRoot",
        "candidate",
        "workRoot",
        "backupRoot",
        "toolRoot",
    )
    for k in keys:
        value = plan[k]
        if (
            not isinstance(value, str)
            or not Path(value).is_absolute()
            or any(c.isspace() or c in '\0"\\%' for c in value)
        ):
            raise ValueError("Invalid path in plan: " + k)
    live = Path(plan["liveRoot"]).resolve(strict=True)
    release = Path(plan["releaseRoot"]).resolve(strict=True)
    work = Path(plan["workRoot"]).resolve()
    if any(
        work == p or p in work.parents or work in p.parents for p in (live, release)
    ):
        raise ValueError("Work root must be separate from live/source directories")
    backup = Path(plan["backupRoot"]).resolve()
    if any(
        backup == p or p in backup.parents or backup in p.parents
        for p in (live, release, work)
    ):
        raise ValueError("Backup root must be separate from source/work directories")
    if (
        len(str(work / "runtime/backend/storage/extensions-json/state.sock").encode())
        > 103
    ):
        raise ValueError("Work root is too long for Unix owner socket")
    if (
        Path(plan["candidate"]).is_symlink()
        or digest_file(plan["candidate"]) != CANDIDATE_SHA
    ):
        raise ValueError("Candidate digest mismatch")
    sha = subprocess.check_output(
        ["git", "-C", str(release), "rev-parse", "HEAD"], text=True
    ).strip()
    if sha != SOURCE_SHA:
        raise ValueError("Source commit mismatch")
    subprocess.run(
        ["git", "-C", str(release), "diff", "--exit-code", "HEAD", "--"],
        check=True,
        capture_output=True,
    )
    if not (release / "backend/.venv/bin/python").is_file():
        raise ValueError("Locked environment is not prepared")
    with tarfile.open(plan["candidate"]) as t:
        manifest = json.load(t.extractfile("MANIFEST.json"))
        if (
            manifest.get("gitHead") != SOURCE_SHA
            or manifest.get("sourceKind") != "git-commit"
        ):
            raise ValueError("Unpinned candidate")
        wanted = {"MANIFEST.json"} | {
            "payload/" + name
            for name, r in manifest["files"].items()
            if r["action"] != "reuse"
        }
        if set(t.getnames()) != wanted or len(t.getmembers()) != len(wanted):
            raise ValueError("Candidate member mismatch")
        for name, row in manifest["files"].items():
            p = Path(name)
            if p.is_absolute() or ".." in p.parts:
                raise ValueError("Invalid candidate path")
            source = manifest.get("provenance", {}).get(name, {}).get("gitPath")
            if source and digest_file(release / source) != row["sha256"]:
                raise ValueError("Candidate/source mismatch: " + name)
            if row["action"] != "reuse":
                if not t.getmember("payload/" + name).isfile():
                    raise ValueError("Non-file candidate payload")
                if (
                    hashlib.sha256(t.extractfile("payload/" + name).read()).hexdigest()
                    != row["sha256"]
                ):
                    raise ValueError("Candidate payload changed")
    for name in ("job-runner.js", "fill-job-runner.js", "package.json"):
        if (release / "backend/runtime/memory-agent" / name).exists():
            raise ValueError("Retired runtime entry in release")
    return manifest


def check_live_baseline(plan, manifest):
    live = Path(plan["liveRoot"])
    assert_legacy_layout(live)
    for name, row in manifest["files"].items():
        p = live / name
        actual = digest_file(p) if p.is_file() and not p.is_symlink() else None
        if actual != row["beforeSha256"]:
            raise ValueError("Live baseline changed: " + name)
    for name, expected in manifest["deleteAfterReview"].items():
        p = live / name
        if p.is_symlink() or not p.is_file() or digest_file(p) != expected:
            raise ValueError("Retired entry changed: " + name)


def materialize_static(plan, manifest, dest):
    live = Path(plan["liveRoot"])
    dest = Path(dest)
    dest.mkdir(parents=True, mode=0o700)
    with tarfile.open(plan["candidate"]) as t:
        for name, row in manifest["files"].items():
            if not name.startswith("frontend-dist/"):
                continue
            target = dest / Path(name).relative_to("frontend-dist")
            target.parent.mkdir(parents=True, exist_ok=True)
            if row["action"] == "reuse":
                shutil.copy2(live / name, target)
            else:
                with t.extractfile("payload/" + name) as src, target.open("xb") as out:
                    shutil.copyfileobj(src, out)
            if digest_file(target) != row["sha256"]:
                raise ValueError("Static copy mismatch")


def migrate_copy(plan, runtime):
    tools = Path(plan["toolRoot"])
    source = Path(plan["releaseRoot"])
    env = dict(os.environ)
    env.update(
        MOYIN_PREFLIGHT_ROOT=str(runtime),
        MOYIN_RELEASE_CONFIG=str(Path(plan["liveRoot"]) / "backend/.env"),
        PYTHONDONTWRITEBYTECODE="1",
        OPENBLAS_NUM_THREADS="1",
        PYTHONPATH=os.pathsep.join(
            map(
                str,
                (
                    tools / "release_sandbox",
                    source / "backend",
                    source / "deploy",
                    tools,
                ),
            )
        ),
    )
    result = subprocess.run(
        [
            str(source / "backend/.venv/bin/python"),
            "-B",
            str(tools / "r9_rehearsal.py"),
        ],
        cwd=source / "backend",
        env=env,
        text=True,
        capture_output=True,
        timeout=180,
    )
    (Path(runtime) / "migration-stdout.log").write_text(result.stdout)
    (Path(runtime) / "migration-stderr.log").write_text(result.stderr)
    for p in Path(runtime).glob("migration-*.log"):
        p.chmod(0o600)
    if result.returncode:
        raise ValueError("Migration rehearsal failed; inspect private runtime logs")
    report = json.loads((Path(runtime) / "r9-rehearsal-report.json").read_text())
    if not report.get("passed"):
        raise ValueError("Migration invariants failed")
    return report


def render_env(plan, runtime, path=None):
    # Preserve original values verbatim and replace only the release's explicit overrides.
    source = Path(plan["releaseRoot"])
    live = Path(plan["liveRoot"])
    path = Path(path) if path else source / "backend/.env"
    if path.exists():
        raise ValueError("Release .env already exists; use a fresh release checkout")
    overrides = {k: "true" for k in UNIFIED_FLAGS}
    overrides.update(
        DATABASE_PATH=str(runtime / "backend/storage/app.db"),
        STORAGE_ROOT=str(runtime / "backend/storage"),
        AUDIT_TEMP_ROOT=str(runtime / "backend/storage/audit-tmp"),
        AUDIT_NODE_EXECUTABLE=str(live / ".local/node/bin/node"),
        AUDIT_NODE_MODULES_PATH=str(source / "backend/runtime/javascript/node_modules"),
    )
    lines = (live / "backend/.env").read_text().splitlines()
    lines = [
        line for line in lines if line.split("=", 1)[0].strip().upper() not in overrides
    ]
    data = (
        "\n".join(lines)
        + "\n"
        + "\n".join(k + "=" + v for k, v in overrides.items())
        + "\n"
    )
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(data)
    return path


def validate_configuration(plan, runtime, path):
    source = Path(plan["releaseRoot"])
    tools = Path(plan["toolRoot"])
    runtime = Path(runtime)
    env = {
        **os.environ,
        "PYTHONDONTWRITEBYTECODE": "1",
        "MOYIN_PREFLIGHT_ROOT": str(runtime),
        "PYTHONPATH": str(tools / "release_sandbox")
        + os.pathsep
        + str(source / "backend"),
    }
    script = (
        "import sys;from pathlib import Path;from app.core.config import Settings;"
        "s=Settings(_env_file=sys.argv[1]);"
        'assert Path(s.database_path)==Path(sys.argv[2])/"backend/storage/app.db";'
        'assert Path(s.storage_root)==Path(sys.argv[2])/"backend/storage";'
        "assert all(getattr(s,k.lower()) for k in " + repr(UNIFIED_FLAGS) + ");"
        "assert Path(s.audit_node_executable).is_file();"
        'assert Path(s.audit_node_modules_path).is_dir();print("configuration-valid")'
    )
    result = subprocess.run(
        [
            str(source / "backend/.venv/bin/python"),
            "-B",
            "-c",
            script,
            str(path),
            str(runtime),
        ],
        cwd=source / "backend",
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    if result.returncode:
        log = runtime / "configuration-validation-private.log"
        log.write_text(result.stderr)
        log.chmod(0o600)
        raise ValueError(
            "Release configuration rejected; inspect private runtime validation log"
        )
    return True


def prepare(plan, backup, work, render=False):
    manifest = validate_plan(plan)
    check_live_baseline(plan, manifest)
    work = Path(work)
    if work.exists():
        raise ValueError("Fresh transition work root required")
    work.mkdir(parents=True, mode=0o700)
    runtime = work / "runtime"
    restore_copy(backup, runtime)
    report = migrate_copy(plan, runtime)
    materialize_static(plan, manifest, work / "frontend-dist")
    plugin = Path(plan["releaseRoot"]) / "integrations/astrbot_plugin_moyin"
    shutil.copytree(
        plugin,
        work / "astrbot_plugin_moyin",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
    )
    config = render_env(plan, runtime, work / "release.env")
    validate_configuration(plan, runtime, config)
    if render:
        target = Path(plan["releaseRoot"]) / "backend/.env"
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(config.read_bytes())
    return {
        "prepared": True,
        "migrationPassed": report["passed"],
        "configurationValid": True,
        "runtime": str(runtime),
        "workRoot": str(work),
    }


def backend_override(plan, runtime):
    source = Path(plan["releaseRoot"])
    live = Path(plan["liveRoot"])
    return (
        "[Service]\nWorkingDirectory="
        + str(source / "backend")
        + "\nExecStart=\nExecStart="
        + str(source / "backend/.venv/bin/python")
        + " -m uvicorn app.main:app --host 127.0.0.1 --port 8000\n"
        + 'Environment="PYTHONPATH='
        + str(source / "backend")
        + '"\nEnvironment="PYTHONDONTWRITEBYTECODE=1"\n'
        + 'Environment="MOYIN_MEMORY_CHAT_ROOT='
        + str(live / "astrbot/data/memory-sessions")
        + '"\n'
        + 'Environment="DATABASE_PATH='
        + str(runtime / "backend/storage/app.db")
        + '"\n'
        + 'Environment="STORAGE_ROOT='
        + str(runtime / "backend/storage")
        + '"\n'
        + 'Environment="AUDIT_TEMP_ROOT='
        + str(runtime / "backend/storage/audit-tmp")
        + '"\n'
        + 'Environment="AUDIT_NODE_EXECUTABLE='
        + str(live / ".local/node/bin/node")
        + '"\n'
        + 'Environment="AUDIT_NODE_MODULES_PATH='
        + str(source / "backend/runtime/javascript/node_modules")
        + '"\n'
        + "".join('Environment="' + key + '=true"\n' for key in UNIFIED_FLAGS)
    )


def transition_fingerprint(plan, runtime):
    # Include Bot state and deletion ledgers, not just the SQL database.
    return {
        "backend": storage_fingerprint(Path(runtime) / "backend/storage"),
        "astrbot": storage_fingerprint(Path(plan["liveRoot"]) / "astrbot/data"),
    }


def assert_no_new_data(plan, record):
    if transition_fingerprint(plan, record["runtime"]) != record["rollbackFingerprint"]:
        raise ValueError("Post-switch data changed; blind data rollback refused")


def undo_layout(plan, record):
    work = Path(record["workRoot"])
    live = Path(plan["liveRoot"])
    override = Path(record["override"])
    if override.exists():
        override.rename(work / "reverted-backend-override.conf")
    for name, target in reversed(
        (
            ("frontend-dist", live / "frontend-dist"),
            (
                "astrbot_plugin_moyin",
                live / "astrbot/data/plugins/astrbot_plugin_moyin",
            ),
        )
    ):
        parked = work / "previous-layout" / name
        if parked.exists():
            if target.exists():
                target.rename(work / ("rejected-" + name))
            parked.rename(target)
    systemctl("daemon-reload")


def restore_old_services():
    for unit in reversed(UNITS):
        systemctl("start", unit)
    for _ in range(15):
        try:
            if health() == {"8000": 200, "18080": 200} and all(active_units().values()):
                return
        except (OSError, ValueError):
            pass
        time.sleep(1)
    raise RuntimeError("Old services did not recover; inspect service state")


def recover_failed_start(plan, operation):
    systemctl("stop", *UNITS)
    assert_stopped(plan["liveRoot"])
    for root in (plan["releaseRoot"], operation["runtime"]):
        if writer_processes(root):
            raise ValueError("New release process still running")
    try:
        assert_no_new_data(plan, operation)
    except ValueError:
        operation["phase"] = "data-review-required-services-stopped"
        raise
    undo_layout(plan, operation)
    operation["phase"] = "reverted-after-start-failure"
    restore_old_services()


def switch(plan):
    manifest = validate_plan(plan)
    check_live_baseline(plan, manifest)
    verify_dependencies(plan)
    work = Path(plan["workRoot"])
    backup = Path(plan["backupRoot"])
    live = Path(plan["liveRoot"])
    if work.exists() or backup.exists():
        raise ValueError("Fresh switch work and backup paths required")
    work.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    backup.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    override = (
        Path.home() / ".config/systemd/user/moyin-backend.service.d/90-moyin-r9.conf"
    )
    if override.exists():
        raise ValueError("Existing release override requires explicit review")
    operation = {
        "phase": "stopping",
        "sourceCommit": SOURCE_SHA,
        "backup": str(backup),
        "workRoot": str(work),
        "override": str(override),
        "liveRoot": str(live),
        "releaseRoot": plan["releaseRoot"],
        "candidateSha256": CANDIDATE_SHA,
    }
    state = work.parent / (work.name + "-transition.json")
    private_json(state, operation)
    try:
        with stopped_services(live, operation):
            backup_manifest = archive_backup(live, backup, extra_files=service_files())
            operation["backupArchiveSha256"] = backup_manifest["archiveSha256"]
            operation["phase"] = "backup-verified"
            private_json(state, operation)
            prepared = prepare(plan, backup, work, render=True)
            runtime = Path(prepared["runtime"])
            layout = work / "previous-layout"
            layout.mkdir()
            operation["runtime"] = str(runtime)
            operation["phase"] = "swapping-layout"
            private_json(state, operation)
            try:
                for name, target in (
                    ("frontend-dist", live / "frontend-dist"),
                    (
                        "astrbot_plugin_moyin",
                        live / "astrbot/data/plugins/astrbot_plugin_moyin",
                    ),
                ):
                    parked = layout / name
                    target.rename(parked)
                    (work / name).rename(target)
                override.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                fd = os.open(override, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "w") as f:
                    f.write(backend_override(plan, runtime))
                systemctl("daemon-reload")
                operation.update(
                    phase="restart-pending",
                    rollbackFingerprint=transition_fingerprint(plan, runtime),
                )
                private_json(state, operation)
            except BaseException:
                undo_layout(plan, operation)
                operation["phase"] = "reverted-before-restart"
                raise
        operation["phase"] = "active"
    except BaseException:
        if operation["phase"] == "restart-pending":
            recover_failed_start(plan, operation)
        raise
    finally:
        private_json(state, operation)
    return operation


def verify_dependencies(plan):
    tools = Path(plan["toolRoot"])
    source = Path(plan["releaseRoot"])
    result = subprocess.run(
        [
            str(source / "backend/.venv/bin/python"),
            "-B",
            str(tools / "r9_dependencies.py"),
            "--live",
            plan["liveRoot"],
            "--release",
            plan["releaseRoot"],
            "--tools",
            str(tools),
            "--output",
            str(tools / "dependencies-at-switch.json"),
        ],
        capture_output=True,
        text=True,
        timeout=150,
    )
    if result.returncode:
        raise ValueError("Dependency recheck failed before stopping services")


def rollback(plan, state):
    state = Path(state)
    record = json.loads(state.read_text())
    runtime = Path(record["runtime"])
    live = Path(plan["liveRoot"])
    work = Path(record["workRoot"])
    if record.get("phase") != "active":
        raise ValueError("Rollback only supports an active recorded transition")
    if (
        record.get("sourceCommit") != SOURCE_SHA
        or work != Path(plan["workRoot"])
        or runtime != work / "runtime"
    ):
        raise ValueError("Transition state belongs to another release")
    if (
        any(record.get(k) != plan[k] for k in ("liveRoot", "releaseRoot"))
        or record.get("candidateSha256") != CANDIDATE_SHA
    ):
        raise ValueError("Transition roots or artifact mismatch")
    backup = Path(record["backup"])
    if (
        backup != Path(plan["backupRoot"])
        or digest_file(backup / "backup.tar.gz") != record["backupArchiveSha256"]
    ):
        raise ValueError("Rollback backup identity or digest mismatch")
    expected_override = (
        Path.home() / ".config/systemd/user/moyin-backend.service.d/90-moyin-r9.conf"
    )
    if Path(record["override"]) != expected_override:
        raise ValueError("Unexpected service override")
    out = {"phase": "rolling-back"}
    with stopped_services(live, out):
        if writer_processes(plan["releaseRoot"]) or writer_processes(runtime):
            raise ValueError("Release process remains active")
        assert_no_new_data(plan, record)
        undo_layout(plan, record)
        record["phase"] = "rolled-back"
        private_json(state, record)
    return {**out, "phase": "rolled-back", "businessDataRestored": False}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=("preflight", "prepare", "switch", "rollback"))
    p.add_argument("--plan", type=Path, required=True)
    p.add_argument("--backup", type=Path)
    p.add_argument("--state", type=Path)
    p.add_argument("--execute", action="store_true")
    a = p.parse_args()
    plan = json.loads(a.plan.read_text())
    manifest = validate_plan(plan)
    if a.action == "preflight":
        check_live_baseline(plan, manifest)
        out = {
            "preflightPassed": True,
            "sourceCommit": SOURCE_SHA,
            "liveChanged": False,
        }
    elif not a.execute:
        out = {
            "dryRun": True,
            "action": a.action,
            "sourceCommit": SOURCE_SHA,
            "workRoot": plan["workRoot"],
            "backupRoot": plan["backupRoot"],
        }
    elif a.action == "prepare":
        out = prepare(plan, a.backup, plan["workRoot"])
    elif a.action == "switch":
        out = switch(plan)
    else:
        out = rollback(plan, a.state)
    print(json.dumps(out, ensure_ascii=False))


if __name__ == "__main__":
    main()
