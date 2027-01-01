"""Exercise failure recovery with real directories and all mutable data roots."""
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "deploy"))
import personal_workspace_release as release


@pytest.fixture
def deployment(tmp_path, monkeypatch):
    paths = {k: tmp_path / k for k in ("old", "new", "live", "storage", "backup", "static", "plugin")}
    paths["report"] = tmp_path / "operation.json"
    paths["pairings"] = tmp_path / "external-pairings"
    for key in ("old", "new", "live", "storage", "static", "plugin", "pairings"):
        paths[key].mkdir()
    (paths["storage"] / "extensions-json").mkdir()
    for name in ("frontend-dist", "astrbot/data/plugins/astrbot_plugin_moyin"):
        (paths["live"] / name).mkdir(parents=True)
    (paths["live"] / "frontend-dist/index.html").write_text("previous")
    (paths["static"] / "index.html").write_text("candidate")
    for parent in (paths["live"] / "astrbot/data/plugins/astrbot_plugin_moyin", paths["plugin"]):
        (parent / "main.py").write_text("code")
    (paths["pairings"] / "wecom_pairings.db").write_text("pairing-state")
    override = tmp_path / "override.conf"
    override.write_text(str(paths["old"]))
    running = {u: True for u in release.UNITS}
    calls = []
    captured = {}

    def systemctl(action, *units, **kwargs):
        calls.append((action, units))
        if action in {"start", "stop"}:
            for unit in units:
                running[unit] = action == "start"
        return SimpleNamespace(stdout="")

    def backup(roots, destination):
        captured.update(roots)
        destination.mkdir()
        return {"restoredSQLite": "ok"}

    monkeypatch.setattr(release, "preflight", lambda p: (paths, override))
    monkeypatch.setattr(release, "systemctl", systemctl)
    monkeypatch.setattr(release, "active_units", lambda: dict(running))
    monkeypatch.setattr(release, "writer_processes", lambda p: [])
    monkeypatch.setattr(release, "service_files", dict)
    monkeypatch.setattr(release, "backup", backup)
    monkeypatch.setattr(release, "db_summary", lambda p: {"integrity": "ok"})
    monkeypatch.setattr(release, "health", lambda: {"api": 200})
    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **kw: SimpleResponse())
    return paths, override, running, calls, captured


class SimpleResponse:
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass


@pytest.mark.parametrize("root", ["storage", "bot", "pairings"])
def test_failed_start_refuses_rollback_after_any_runtime_write(deployment, monkeypatch, root):
    paths, override, running, _, _ = deployment
    destination = paths["live"] / "astrbot/data" if root == "bot" else paths[root]

    def failure():
        (destination / "new-business-write").write_text("must-preserve")
        raise RuntimeError("injected post-start failure")

    monkeypatch.setattr(release, "health", failure)
    with pytest.raises(RuntimeError, match="injected"):
        release.execute({"target": "candidate"}, mutate=True)
    report = json.loads(paths["report"].read_text())
    assert report["phase"] == "data-review-required-services-stopped"
    assert override.read_text() == str(paths["new"])
    assert not any(running.values())
    assert (destination / "new-business-write").read_text() == "must-preserve"
    assert (paths["live"] / "frontend-dist/index.html").read_text() == "candidate"


def test_backup_includes_external_pairing_store(deployment):
    paths, _, running, _, captured = deployment
    report = release.execute({"target": "candidate"}, mutate=True)
    assert report["phase"] == "active" and all(running.values())
    assert paths["pairings"] in captured.values()


def test_failed_start_without_writes_restores_code_only(deployment, monkeypatch):
    paths, override, running, _, _ = deployment
    monkeypatch.setattr(release, "health", lambda: (_ for _ in ()).throw(RuntimeError("failure")))
    with pytest.raises(RuntimeError, match="failure"):
        release.execute({"target": "candidate"}, mutate=True)
    assert json.loads(paths["report"].read_text())["phase"] == "previous-source-restored"
    assert override.read_text() == str(paths["old"]) and all(running.values())
    assert (paths["live"] / "frontend-dist/index.html").read_text() == "previous"


def test_second_swap_failure_restores_first_swap(deployment, monkeypatch):
    paths, override, running, _, _ = deployment
    original = release.swap_directory

    def fail_plugin(current, candidate, previous):
        if candidate == paths["plugin"]:
            raise RuntimeError("second swap failure")
        return original(current, candidate, previous)

    monkeypatch.setattr(release, "swap_directory", fail_plugin)
    with pytest.raises(RuntimeError, match="second swap"):
        release.execute({"target": "candidate"}, mutate=True)
    assert override.read_text() == str(paths["old"]) and all(running.values())
    assert (paths["live"] / "frontend-dist/index.html").read_text() == "previous"


def test_atomic_swap_recovers_failed_candidate_rename(tmp_path, monkeypatch):
    current, candidate, previous = (tmp_path / name for name in ("current", "candidate", "previous"))
    current.mkdir()
    candidate.mkdir()
    (current / "index.html").write_text("keep")
    original = Path.rename

    def rename(path, target):
        if path == candidate:
            raise OSError("injected rename failure")
        return original(path, target)

    monkeypatch.setattr(Path, "rename", rename)
    with pytest.raises(OSError, match="injected"):
        release.swap_directory(current, candidate, previous)
    assert (current / "index.html").read_text() == "keep"
    assert not previous.exists()


def test_static_manifest_rejects_symlinks_and_tamper(tmp_path):
    (tmp_path / "index.html").write_text("reviewed")
    before = release.static_manifest(tmp_path)
    (tmp_path / "index.html").write_text("changed")
    assert before != release.static_manifest(tmp_path)
    (tmp_path / "link.js").symlink_to(tmp_path / "index.html")
    with pytest.raises(ValueError, match="symlink"):
        release.static_manifest(tmp_path)


@pytest.fixture
def candidate(tmp_path, monkeypatch):
    paths = {key: tmp_path / key for key in ("old", "new", "live", "storage", "backup", "report", "static", "staticManifest", "plugin")}
    for key in ("old", "new", "live", "storage", "static", "plugin"):
        paths[key].mkdir()
    env = tmp_path / "shared-env"
    env.mkdir()
    for key in ("old", "new"):
        root = paths[key]
        for name in (*release.LOCKS, "frontend/package.json", "frontend/package-lock.json"):
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("locked")
        (root / "backend/.venv").symlink_to(env, target_is_directory=True)
        (root / "backend/runtime/javascript/node_modules").symlink_to(env, target_is_directory=True)
        (root / "backend/.env").write_text("private-config")
        (root / "integrations/astrbot_plugin_moyin").mkdir(parents=True)
        (root / "integrations/astrbot_plugin_moyin/main.py").write_text("reviewed-code")
    (paths["plugin"] / "main.py").write_text("reviewed-code")
    live_plugin = paths["live"] / "astrbot/data/plugins/astrbot_plugin_moyin"
    live_plugin.mkdir(parents=True)
    (live_plugin / "main.py").write_text("reviewed-code")
    config = paths["live"] / "astrbot/data/config/astrbot_plugin_moyin_config.json"
    config.parent.mkdir()
    pairings = paths["live"] / "pairings"
    pairings.mkdir()
    (pairings / "wecom_pairings.db").write_text("private-data")
    config.write_text(json.dumps({"wecom_cli_pairing_db": str(pairings / "wecom_pairings.db")}))
    for name in ("extension-deletions.json", "cognitive-privacy-erasures.json"):
        (paths["storage"] / name).write_text("{}")
    (paths["static"] / "index.html").write_text("built")
    manifest = {"sourceCommit": "a" * 40, "files": release.static_manifest(paths["static"]),
                "sourceBlobs": {"frontend/src/main.ts": "blob"}}
    paths["staticManifest"].write_text(json.dumps(manifest))
    home = tmp_path / "home"
    override = home / ".config/systemd/user/moyin-backend.service.d/90-moyin-r9.conf"
    override.parent.mkdir(parents=True)
    override.write_text(str(paths["old"]))
    monkeypatch.setattr(Path, "home", lambda: home)

    def git(root, *args):
        if args == ("rev-parse", "HEAD"):
            return release.PREVIOUS if root == paths["old"] else "a" * 40
        if args[0] == "status":
            return ""
        if args[0] == "diff":
            return "\n".join(sorted(release.REVIEWED))
        if args[0] == "ls-files":
            return "frontend/src/main.ts"
        return "blob"

    def systemctl(*args, **kwargs):
        property_name = args[args.index("-p") + 1]
        return SimpleNamespace(stdout={"WorkingDirectory": str(paths["old"] / "backend"),
                                       "ControlGroup": "/services/test", "KillMode": "control-group"}[property_name])

    monkeypatch.setattr(release, "git", git)
    monkeypatch.setattr(release, "systemctl", systemctl)
    monkeypatch.setattr(release, "active_units", lambda: {u: True for u in release.UNITS})
    monkeypatch.setattr(release, "writer_processes", lambda p: [])
    return {**{k: str(v) for k, v in paths.items()}, "target": "a" * 40}


def test_full_preflight_accepts_pinned_inputs(candidate):
    paths, _ = release.preflight(candidate)
    assert paths["pairings"].is_dir()


@pytest.mark.parametrize("kind", ["missing-provenance", "static-tamper", "extra-plugin", "unpreserved-live-data", "path-overlap", "unreviewed-source"])
def test_full_preflight_refuses_unreviewed_inputs(candidate, monkeypatch, kind):
    if kind == "missing-provenance":
        p = Path(candidate["staticManifest"])
        manifest = json.loads(p.read_text())
        manifest["sourceBlobs"] = {}
        p.write_text(json.dumps(manifest))
    elif kind == "static-tamper":
        (Path(candidate["static"]) / "index.html").write_text("tampered")
    elif kind == "extra-plugin":
        (Path(candidate["plugin"]) / "unexpected.py").write_text("unreviewed")
    elif kind == "unpreserved-live-data":
        (Path(candidate["live"]) / "astrbot/data/plugins/astrbot_plugin_moyin/actual.db").write_text("keep")
    elif kind == "path-overlap":
        candidate["backup"] = str(Path(candidate["storage"]) / "backup")
    else:
        original = release.git
        monkeypatch.setattr(release, "git", lambda root, *args: "backend/app/unreviewed.py" if args[0] == "diff" else original(root, *args))
    with pytest.raises(ValueError):
        release.preflight(candidate)
