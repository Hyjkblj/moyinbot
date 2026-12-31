"""Exercise failed-start recovery and data fences without touching services."""

import importlib.util
import json
import sys
from contextlib import contextmanager
from pathlib import Path

import pytest

from test_r9_release import fixture_root, release

sys.modules["r9_release"] = release
spec = importlib.util.spec_from_file_location(
    "r9_transition", Path(__file__).resolve().parents[2] / "deploy/r9_transition.py"
)
transition = importlib.util.module_from_spec(spec)
spec.loader.exec_module(transition)


def switched_fixture(tmp_path, monkeypatch):
    live = fixture_root(tmp_path)
    work = tmp_path / "work"
    work.mkdir()
    runtime = fixture_root(work)
    runtime.rename(work / "runtime")
    runtime = work / "runtime"
    plugin = live / "astrbot/data/plugins/astrbot_plugin_moyin"
    plugin.mkdir(parents=True)
    (plugin / "main.py").write_text("old-plugin")
    layout = work / "previous-layout"
    layout.mkdir()
    for name, target in (
        ("frontend-dist", live / "frontend-dist"),
        ("astrbot_plugin_moyin", plugin),
    ):
        target.rename(layout / name)
        target.mkdir()
        (target / "new").write_text("new-version")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    override = (
        tmp_path / ".config/systemd/user/moyin-backend.service.d/90-moyin-r9.conf"
    )
    override.parent.mkdir(parents=True)
    override.write_text("[Service]\n# new version\n")
    backup = tmp_path / "backup"
    backup.mkdir()
    (backup / "backup.tar.gz").write_bytes(b"backup-fixture")
    plan = {
        "liveRoot": str(live),
        "releaseRoot": str(tmp_path / "release"),
        "workRoot": str(work),
        "backupRoot": str(backup),
    }
    record = {
        "phase": "active",
        "sourceCommit": release.SOURCE_SHA,
        "runtime": str(runtime),
        "workRoot": str(work),
        "override": str(override),
        "rollbackFingerprint": transition.transition_fingerprint(plan, runtime),
    }
    record.update(
        liveRoot=str(live),
        releaseRoot=plan["releaseRoot"],
        candidateSha256=release.CANDIDATE_SHA,
        backup=str(backup),
        backupArchiveSha256=release.digest_file(backup / "backup.tar.gz"),
    )
    monkeypatch.setattr(transition, "systemctl", lambda *a, **kw: None)
    monkeypatch.setattr(transition, "assert_stopped", lambda root: None)
    monkeypatch.setattr(transition, "writer_processes", lambda root: [])
    return plan, record


def test_failed_start_without_writes_restores_both_layouts_and_old_services(
    tmp_path, monkeypatch
):
    plan, record = switched_fixture(tmp_path, monkeypatch)
    restarted = []
    monkeypatch.setattr(
        transition, "restore_old_services", lambda: restarted.append(True)
    )
    transition.recover_failed_start(plan, record)
    live = Path(plan["liveRoot"])
    assert record["phase"] == "reverted-after-start-failure"
    assert restarted == [True]
    assert (live / "frontend-dist/index.html").read_text() == "old-index"
    assert (
        live / "astrbot/data/plugins/astrbot_plugin_moyin/main.py"
    ).read_text() == "old-plugin"
    assert not Path(record["override"]).exists()


@pytest.mark.parametrize(
    "changed", ["backend/storage/extension-deletions.json", "astrbot/data/config.json"]
)
def test_failed_start_after_data_or_bot_write_leaves_services_stopped_for_review(
    tmp_path, monkeypatch, changed
):
    plan, record = switched_fixture(tmp_path, monkeypatch)
    restarted = []
    root = (
        Path(record["runtime"])
        if changed.startswith("backend/")
        else Path(plan["liveRoot"])
    )
    (root / changed).write_text('{"changed":true}')
    monkeypatch.setattr(
        transition, "restore_old_services", lambda: restarted.append(True)
    )
    with pytest.raises(ValueError, match="changed"):
        transition.recover_failed_start(plan, record)
    assert record["phase"] == "data-review-required-services-stopped"
    assert restarted == []
    assert Path(record["override"]).exists()
    assert (Path(plan["liveRoot"]) / "frontend-dist/new").exists()


def test_rollback_rejects_state_from_another_work_directory(tmp_path, monkeypatch):
    plan, record = switched_fixture(tmp_path, monkeypatch)
    record["workRoot"] = str(tmp_path / "other")
    path = tmp_path / "state.json"
    path.write_text(json.dumps(record))
    with pytest.raises(ValueError, match="another release"):
        transition.rollback(plan, path)


def test_rollback_restores_old_layout_without_replacing_old_database(
    tmp_path, monkeypatch
):
    plan, record = switched_fixture(tmp_path, monkeypatch)
    calls = []
    old = release.digest_file(Path(plan["liveRoot"]) / "backend/storage/app.db")

    @contextmanager
    def window(root, report):
        calls.append("stop")
        yield
        calls.append("restart")

    monkeypatch.setattr(transition, "stopped_services", window)
    path = tmp_path / "state.json"
    path.write_text(json.dumps(record))
    out = transition.rollback(plan, path)
    assert calls == ["stop", "restart"]
    assert out["phase"] == "rolled-back"
    assert release.digest_file(Path(plan["liveRoot"]) / "backend/storage/app.db") == old
    assert (
        Path(plan["liveRoot"]) / "frontend-dist/index.html"
    ).read_text() == "old-index"


def test_backend_override_forces_all_unified_flags(tmp_path):
    plan = {
        "releaseRoot": str(tmp_path / "release"),
        "liveRoot": str(tmp_path / "live"),
    }
    config = transition.backend_override(plan, tmp_path / "runtime")
    assert all(
        'Environment="' + key + '=true"' in config for key in transition.UNIFIED_FLAGS
    )
    assert str(tmp_path / "runtime/backend/storage/app.db") in config


@pytest.mark.parametrize("failure", ["restart", "second-swap"])
def test_complete_switch_failure_restores_original_layout(
    tmp_path, monkeypatch, failure
):
    live = fixture_root(tmp_path)
    work = tmp_path / "work"
    plugin = live / "astrbot/data/plugins/astrbot_plugin_moyin"
    plugin.mkdir(parents=True)
    (plugin / "main.py").write_text("old-plugin")
    plan = {
        "liveRoot": str(live),
        "releaseRoot": str(tmp_path / "release"),
        "workRoot": str(work),
        "backupRoot": str(tmp_path / "backup"),
    }
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setattr(transition, "validate_plan", lambda p: {})
    monkeypatch.setattr(transition, "verify_dependencies", lambda p: None)
    monkeypatch.setattr(transition, "check_live_baseline", lambda *args: None)
    monkeypatch.setattr(
        transition,
        "archive_backup",
        lambda *args, **kw: {"archiveSha256": "fixture-sha"},
    )
    monkeypatch.setattr(transition, "service_files", lambda: {})
    monkeypatch.setattr(transition, "systemctl", lambda *args, **kw: None)
    monkeypatch.setattr(transition, "assert_stopped", lambda root: None)
    monkeypatch.setattr(transition, "writer_processes", lambda root: [])
    resumed = []
    monkeypatch.setattr(
        transition, "restore_old_services", lambda: resumed.append(True)
    )

    @contextmanager
    def window(root, report):
        yield
        if failure == "restart":
            raise RuntimeError("simulated restart failure")

    monkeypatch.setattr(transition, "stopped_services", window)

    def stage(plan, backup, work, render):
        work.mkdir()
        runtime = fixture_root(work)
        runtime.rename(work / "runtime")
        for name in ("frontend-dist", "astrbot_plugin_moyin"):
            (work / name).mkdir()
            (work / name / "new").write_text("new")
        return {"runtime": str(work / "runtime")}

    monkeypatch.setattr(transition, "prepare", stage)
    rename = Path.rename

    def fail_second(self, target):
        if failure == "second-swap" and self == work / "astrbot_plugin_moyin":
            raise OSError("simulated swap failure")
        return rename(self, target)

    monkeypatch.setattr(Path, "rename", fail_second)
    with pytest.raises((RuntimeError, OSError), match="simulated"):
        transition.switch(plan)
    assert (live / "frontend-dist/index.html").read_text() == "old-index"
    assert (plugin / "main.py").read_text() == "old-plugin"
    record = json.loads((tmp_path / "work-transition.json").read_text())
    assert record["phase"] == (
        "reverted-after-start-failure"
        if failure == "restart"
        else "reverted-before-restart"
    )
    assert resumed == ([True] if failure == "restart" else [])
