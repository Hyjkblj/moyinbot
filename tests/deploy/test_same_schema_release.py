"""Cold-backup and failure fencing for the already migrated release path."""
import importlib.util
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "deploy"))
spec = importlib.util.spec_from_file_location("same_schema_release", Path(__file__).resolve().parents[2] / "deploy/same_schema_release.py")
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)


def roots(tmp_path):
    storage = tmp_path / "storage"
    storage.mkdir()
    with sqlite3.connect(storage / "app.db") as db:
        db.execute("CREATE TABLE item(id INTEGER PRIMARY KEY,value TEXT)")
        db.execute("INSERT INTO item(value) VALUES ('keep-current-data')")
    (storage / "extension-deletions.json").write_text('{"deleted":["generation-1"]}')
    (storage / "cognitive-privacy-erasures.json").write_text('{"privateErasure":"retained"}')
    (storage / "writer.lock").touch()
    return {"storage": storage}


def test_cold_backup_restores_actual_sqlite_and_keeps_privacy_files(tmp_path):
    sources = roots(tmp_path)
    before = release.inventory(sources)
    destination = tmp_path / "backup"
    result = release.backup(sources, destination)
    assert result["restoredSQLite"] == "ok" and result["foreignKeyErrors"] == 0
    assert result["files"] == 3
    with sqlite3.connect(destination / "sqlite-restore/app.db") as db:
        assert db.execute("SELECT value FROM item").fetchone()[0] == "keep-current-data"
    assert before == release.inventory(sources)
    assert (destination / "backup.tar.gz").stat().st_mode & 0o777 == 0o600
    manifest = __import__("json").loads((destination / "manifest.json").read_text())
    assert "storage/extension-deletions.json" in manifest["files"]
    assert "storage/cognitive-privacy-erasures.json" in manifest["files"]


def test_backup_refuses_existing_destination_and_symlinks(tmp_path):
    sources = roots(tmp_path)
    existing = tmp_path / "existing"
    existing.mkdir()
    with pytest.raises(ValueError, match="Fresh"):
        release.backup(sources, existing)
    (sources["storage"] / "foreign").symlink_to(tmp_path / "outside")
    with pytest.raises(ValueError, match="symlink"):
        release.backup(sources, tmp_path / "fresh")


def test_backup_refuses_inadequate_space_before_creating_archive(tmp_path, monkeypatch):
    sources = roots(tmp_path)
    monkeypatch.setattr(release.shutil, "disk_usage", lambda _: SimpleNamespace(free=1))
    destination = tmp_path / "backup"
    with pytest.raises(ValueError, match="Insufficient"):
        release.backup(sources, destination)
    assert not destination.exists()


def test_changed_source_cannot_be_accepted_as_a_cold_backup(tmp_path, monkeypatch):
    sources = roots(tmp_path)
    original = release.inventory
    calls = []

    def changing(value):
        calls.append(True)
        if len(calls) == 2:
            (sources["storage"] / "new-write").write_text("during backup")
        return original(value)

    monkeypatch.setattr(release, "inventory", changing)
    with pytest.raises(ValueError, match="changed"):
        release.backup(sources, tmp_path / "backup")


def test_preflight_rejects_unreviewed_runtime_change_before_service_stop(tmp_path, monkeypatch):
    dirs = {key: tmp_path / key for key in ("old", "new", "live", "storage")}
    for path in dirs.values():
        path.mkdir()
    args = SimpleNamespace(**dirs, target="target-sha")

    def git(root, *arguments):
        if arguments[:2] == ("rev-parse", "HEAD"):
            return release.BASE if root == args.old else args.target
        if arguments[0] == "status":
            return ""
        return "backend/app/core/database.py"

    monkeypatch.setattr(release, "git", git)
    monkeypatch.setattr(release, "systemctl", lambda *a, **kw: pytest.fail("service action before source review"))
    with pytest.raises(ValueError, match="reviewed"):
        release.preflight(args)
