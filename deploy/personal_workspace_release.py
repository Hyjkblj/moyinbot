"""Reviewed personal-workspace patch: source, desktop assets and Bot plugin.

A fresh cold backup is mandatory. Runtime data stays in place; rollback never
restores a database. The plan pins both commits and every built static file.
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import time
import urllib.request
from pathlib import Path

from r9_release import (
    UNITS,
    active_units,
    digest_file,
    health,
    private_json,
    service_files,
    systemctl,
    writer_processes,
)
from same_schema_release import LOCKS, backup, db_summary, git, private_copy

PREVIOUS = "2a6710b339286cbfd9032a047a4992965ce38e1c"
REVIEWED = {
    "backend/app/api/router.py", "backend/app/api/routes/student_observations.py",
    "backend/app/repositories/cognitive_sequence.py", "backend/app/repositories/learning_analysis.py",
    "backend/app/repositories/student_assessment.py", "backend/app/repositories/student_insight_facts.py",
    "backend/app/repositories/student_insight_timeline.py", "backend/app/repositories/student_observations.py",
    "backend/app/repositories/student_progress.py", "backend/app/repositories/personal_observation_scope.py",
    "backend/app/services/extension_worker.py", "frontend/src/features/academic-flow/RuntimeFormFields.tsx",
    "frontend/src/features/auth/PersonalTimeline.tsx", "frontend/src/features/auth/StudentAccountPage.tsx",
    "frontend/src/features/auth/StudentObservations.tsx", "frontend/src/features/auth/observationTypes.ts",
    "frontend/src/features/auth/studentAccount.css", "integrations/astrbot_plugin_moyin/wecom_pairing.py",
}


def static_manifest(root):
    files = {}
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise ValueError("Static assets must not contain symlinks")
        if path.is_file():
            files[str(path.relative_to(root))] = digest_file(path)
    if "index.html" not in files:
        raise ValueError("Static index missing")
    return files


def plugin_manifest(root):
    files = {}
    for path in sorted(root.rglob("*")):
        if "__pycache__" in path.parts:
            continue
        if path.is_symlink():
            raise ValueError("Plugin symlink requires review")
        if path.is_file():
            files[str(path.relative_to(root))] = digest_file(path)
    return files


def preflight(plan):
    if not re.fullmatch(r"[0-9a-f]{40}", plan["target"]):
        raise ValueError("Full target commit required")
    keys = ("old", "new", "live", "storage", "backup", "report", "static", "staticManifest", "plugin")
    paths = {}
    for key in keys:
        p = Path(plan[key])
        if (not p.is_absolute() or p != p.resolve() or p == Path("/")
                or any(c.isspace() or c in '\0"\\%' for c in str(p))):
            raise ValueError("Invalid release path")
        paths[key] = p
    old, new = paths["old"], paths["new"]
    protected = [paths[k] for k in ("old", "new", "live", "storage")]
    staged = [paths[k] for k in ("backup", "static", "plugin", "staticManifest", "report")]
    for i, path in enumerate(staged):
        for other in (*protected, *staged[i + 1:]):
            if path == other or path in other.parents or other in path.parents:
                raise ValueError("Release paths overlap")
    if old == new or old in new.parents or new in old.parents:
        raise ValueError("Release sources overlap")
    for name in ("old", "new", "live", "storage", "static", "plugin"):
        if not paths[name].is_dir():
            raise ValueError("Release directory missing")
    if paths["backup"].exists() or paths["report"].exists():
        raise ValueError("Fresh backup and report required")
    config = json.loads((paths["live"] / "astrbot/data/config/astrbot_plugin_moyin_config.json").read_text(encoding="utf-8-sig"))
    pairing_db = Path(config.get("wecom_cli_pairing_db") or paths["live"] / "astrbot/data/plugin_data/astrbot_plugin_moyin/wecom_pairings.db")
    if not pairing_db.is_absolute() or pairing_db != pairing_db.resolve() or not pairing_db.is_file():
        raise ValueError("Pairing database requires an existing absolute path")
    paths["pairings"] = pairing_db.parent
    for path in staged:
        if path == paths["pairings"] or paths["pairings"] in path.parents or path in paths["pairings"].parents:
            raise ValueError("Release path overlaps pairing data")
    if git(old, "rev-parse", "HEAD") != PREVIOUS or git(new, "rev-parse", "HEAD") != plan["target"]:
        raise ValueError("Source commit mismatch")
    for source in (old, new):
        if git(source, "status", "--porcelain", "--untracked-files=no"):
            raise ValueError("Tracked source changed")
    changed = set(git(new, "diff", "--name-only", PREVIOUS, plan["target"], "--",
                      "backend/app", "backend/runtime", "frontend/src", "integrations/astrbot_plugin_moyin").splitlines())
    if changed != REVIEWED:
        raise ValueError("Runtime changes differ from reviewed scope")
    for name in (*LOCKS, "frontend/package.json", "frontend/package-lock.json"):
        if digest_file(old / name) != digest_file(new / name):
            raise ValueError("Dependencies changed")
    if (new / "backend/.venv").resolve() != (old / "backend/.venv").resolve():
        raise ValueError("Unexpected environment")
    if ((new / "backend/runtime/javascript/node_modules").resolve()
            != (old / "backend/runtime/javascript/node_modules").resolve()):
        raise ValueError("Unexpected JavaScript environment")
    if (new / "backend/.env").read_text() != (old / "backend/.env").read_text().replace(str(old), str(new)):
        raise ValueError("Configuration changed")
    built = json.loads(paths["staticManifest"].read_text())
    inputs = set(git(new, "ls-files", "frontend").splitlines())
    if (built["sourceCommit"] != plan["target"] or static_manifest(paths["static"]) != built["files"]
            or set(built["sourceBlobs"]) != inputs):
        raise ValueError("Static source or digest mismatch")
    for name, expected in built["sourceBlobs"].items():
        if git(new, "rev-parse", "HEAD:" + name) != expected:
            raise ValueError("Build input differs from pinned source")
    plugin_source = new / "integrations/astrbot_plugin_moyin"
    if plugin_manifest(plugin_source) != plugin_manifest(paths["plugin"]):
        raise ValueError("Plugin staging mismatch")
    if (plugin_manifest(old / "integrations/astrbot_plugin_moyin")
            != plugin_manifest(paths["live"] / "astrbot/data/plugins/astrbot_plugin_moyin")):
        raise ValueError("Live plugin differs or contains unpreserved data")
    override = Path.home() / ".config/systemd/user/moyin-backend.service.d/90-moyin-r9.conf"
    if not all(active_units().values()) or str(old) not in override.read_text():
        raise ValueError("Unexpected active services")
    if systemctl("show", "moyin-backend.service", "-p", "WorkingDirectory", "--value").stdout.strip() != str(old / "backend"):
        raise ValueError("Unexpected running directory")
    groups = [systemctl("show", u, "-p", "ControlGroup", "--value").stdout.strip() for u in UNITS]
    for u in UNITS:
        if systemctl("show", u, "-p", "KillMode", "--value").stdout.strip() != "control-group":
            raise ValueError("Service child writer control missing")
    for root in (old, new, paths["storage"], paths["live"], paths["pairings"]):
        for process in writer_processes(root):
            scopes = [x.split(":", 2)[-1] for x in process["cgroup"].splitlines()]
            if not any(g and any(p == g or p.startswith(g + "/") for p in scopes) for g in groups):
                raise ValueError("Unmanaged writer")
    for name in ("extension-deletions.json", "cognitive-privacy-erasures.json"):
        if not (paths["storage"] / name).is_file():
            raise ValueError("Privacy ledger missing")
    return paths, override


def runtime_fingerprint(paths):
    """Include Bot and external pairing writes; ignore only ephemeral caches."""
    roots = {"storage": paths["storage"], "bot": paths["live"] / "astrbot/data",
             "bot-state": paths["live"] / "astrbot/.astrbot", "pairings": paths["pairings"]}
    values = {}
    for label, root in roots.items():
        values[label] = {}
        if not root.exists():
            values[label] = None
            continue
        for path in sorted(root.rglob("*")):
            if "__pycache__" in path.parts:
                continue
            if path.is_symlink():
                raise ValueError("Runtime data symlink requires review")
            if (path.is_file() and path.name not in {"writer.lock", "ipc.key"}
                    and not path.name.endswith("-shm")):
                values[label][str(path.relative_to(root))] = digest_file(path)
    return values


def swap_directory(current, candidate, previous):
    if not current.is_dir() or not candidate.is_dir() or previous.exists():
        raise ValueError("Fresh directory swap required")
    current.rename(previous)
    try:
        candidate.rename(current)
    except BaseException:
        previous.rename(current)
        raise


def execute(plan, *, mutate=False):
    paths, override = preflight(plan)
    report = {"targetCommit": plan["target"], "previousCommit": PREVIOUS, "dryRun": not mutate,
              "runtimeDataKeptInPlace": True, "databaseRestored": False}
    if not mutate:
        return {**report, "health": health()}
    old, new, live, storage, dest = (paths[k] for k in ("old", "new", "live", "storage", "backup"))
    if dest.exists() or paths["report"].exists():
        raise ValueError("Fresh backup and report required")
    dest.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    roots = {"storage": storage, "astrbot-data": live / "astrbot/data", "astrbot-state": live / "astrbot/.astrbot",
             "pairings": paths["pairings"], "old-env": old / "backend/.env", "new-env": new / "backend/.env",
             "frontend": live / "frontend-dist", **service_files()}
    original_override = override.read_bytes()
    replaced = []
    fingerprint = None
    writer_roots = (old, new, storage, live, paths["pairings"])
    started = time.monotonic()
    try:
        systemctl("stop", *UNITS)
        if any(active_units().values()) or any(writer_processes(p) for p in writer_roots):
            raise ValueError("A writer remains")
        with (storage / "extensions-json/writer.lock").open("a+b") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            report["before"] = db_summary(storage / "app.db")
            report["backup"] = backup(roots, dest)
            private_copy(override, dest / "previous-override.conf")
            fingerprint = runtime_fingerprint(paths)
            for current, candidate, previous in (
                (live / "frontend-dist", paths["static"], dest / "previous-frontend"),
                (live / "astrbot/data/plugins/astrbot_plugin_moyin", paths["plugin"], dest / "previous-plugin"),
            ):
                swap_directory(current, candidate, previous)
                replaced.append((current, candidate, previous))
                # No writers are running; account for the intentional code swap.
                fingerprint = runtime_fingerprint(paths)
            temp = override.with_name(".personal-release-next.tmp")
            fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as out:
                out.write(original_override.replace(str(old).encode(), str(new).encode()))
                out.flush()
                os.fsync(out.fileno())
            os.replace(temp, override)
            report["phase"] = "source-switched-services-stopped"
            private_json(paths["report"], report)
        systemctl("daemon-reload")
        # Wait for the API before allowing the Bot worker to claim notifications.
        systemctl("start", "moyin-backend.service")
        for _ in range(40):
            try:
                with urllib.request.urlopen("http://127.0.0.1:8000/api/health", timeout=2) as response:
                    if response.status == 200:
                        break
            except OSError:
                pass
            time.sleep(1)
        else:
            raise ValueError("Backend health timeout")
        systemctl("start", "moyin-web.service", "astrbot.service")
        for _ in range(30):
            try:
                report["health"] = health()
                if all(active_units().values()):
                    break
            except OSError:
                pass
            time.sleep(1)
        else:
            raise ValueError("Service health timeout")
        report["after"] = db_summary(storage / "app.db")
        if report["before"] != report["after"]:
            raise ValueError("Database summary changed")
        report.update(phase="active", services=active_units(), outageSeconds=round(time.monotonic() - started, 2))
    except BaseException:
        systemctl("stop", *UNITS, check=False)
        stopped = not any(active_units().values()) and not any(writer_processes(p) for p in writer_roots)
        if stopped and (fingerprint is None or fingerprint == runtime_fingerprint(paths)):
            override.write_bytes(original_override)
            override.chmod(0o600)
            for current, candidate, previous in reversed(replaced):
                current.rename(candidate)
                previous.rename(current)
            systemctl("daemon-reload")
            for unit in reversed(UNITS):
                systemctl("start", unit, check=False)
            report["phase"] = "previous-source-restored"
        else:
            report["phase"] = "data-review-required-services-stopped"
        raise
    finally:
        private_json(paths["report"], report)
    return report


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--plan", type=Path, required=True)
    p.add_argument("--execute", action="store_true")
    args = p.parse_args()
    os.umask(0o077)
    print(json.dumps(execute(json.loads(args.plan.read_text()), mutate=args.execute)))


if __name__ == "__main__":
    main()
