"""Release backups and transitions must fail closed without touching live services."""

import importlib.util
import io
import json
import sqlite3
import tarfile
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "deploy/r9_release.py"
spec = importlib.util.spec_from_file_location("r9_release", SCRIPT)
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)


def fixture_root(tmp_path):
    live = tmp_path / "live"
    (live / "backend/storage/extensions-json").mkdir(parents=True)
    (live / "backend/.env").write_text("PRIVATE_KEY=test-secret\n")
    (live / "backend/app").mkdir()
    (live / "backend/app/main.py").write_text("old-code")
    (live / "frontend-dist").mkdir()
    (live / "frontend-dist/index.html").write_text("old-index")
    (live / "astrbot/data").mkdir(parents=True)
    (live / "astrbot/data/config.json").write_text('{"key":"private"}')
    for name in ("extension-deletions.json", "cognitive-privacy-erasures.json"):
        (live / "backend/storage" / name).write_text(
            '{"schemaVersion":1,"subjects":{}}'
        )
    with sqlite3.connect(live / "backend/storage/app.db") as db:
        db.execute("CREATE TABLE records(id INTEGER PRIMARY KEY, value TEXT)")
        db.execute("INSERT INTO records(value) VALUES ('business')")
    (live / "backend/storage/extensions-json/current.json").write_text(
        '{"generation":"g"}'
    )
    return live


def test_private_backup_roundtrip_and_tamper_rejection(tmp_path):
    live = fixture_root(tmp_path)
    dest = tmp_path / "backup"
    manifest = release.archive_backup(live, dest)
    assert manifest["sqliteIntegrity"] == "ok"
    assert manifest["fileCount"] >= 7
    assert "test-secret" not in json.dumps(manifest)
    assert dest.stat().st_mode & 0o077 == 0
    assert (dest / "backup.tar.gz").stat().st_mode & 0o077 == 0
    restored = tmp_path / "restored"
    release.restore_copy(dest, restored)
    assert (restored / "backend/.env").read_bytes() == (
        live / "backend/.env"
    ).read_bytes()
    assert release.inventory_tree(restored) == release.inventory_tree(live)
    with (dest / "backup.tar.gz").open("ab") as f:
        f.write(b"tampered")
    with pytest.raises(ValueError, match="digest"):
        release.restore_copy(dest, tmp_path / "must-not-exist")
    assert not (tmp_path / "must-not-exist").exists()


def test_backup_refuses_foreign_symlink_and_missing_privacy_ledger(tmp_path):
    live = fixture_root(tmp_path)
    (live / "backend/storage/foreign").symlink_to(tmp_path.parent)
    with pytest.raises(ValueError, match="symlink"):
        release.archive_backup(live, tmp_path / "bad")
    (live / "backend/storage/foreign").unlink()
    (live / "backend/storage/extension-deletions.json").rename(live / "ledger-missing")
    with pytest.raises(ValueError, match="ledger"):
        release.archive_backup(live, tmp_path / "missing")


def test_rollback_fence_rejects_new_business_and_deletion_writes(tmp_path):
    live = fixture_root(tmp_path)
    storage = live / "backend/storage"
    expected = release.storage_fingerprint(storage)
    release.assert_rollback_unchanged(storage, expected)
    with sqlite3.connect(storage / "app.db") as db:
        db.execute("INSERT INTO records(value) VALUES ('new-write')")
    with pytest.raises(ValueError, match="changed"):
        release.assert_rollback_unchanged(storage, expected)


def test_archive_path_traversal_and_unexpected_members_are_rejected(tmp_path):
    live = fixture_root(tmp_path)
    dest = tmp_path / "backup"
    release.archive_backup(live, dest)
    target = tmp_path / "untrusted.tar.gz"
    with tarfile.open(target, "w:gz") as t:
        data = b"malicious"
        m = tarfile.TarInfo("../escape")
        m.size = len(data)
        t.addfile(m, io.BytesIO(data))
    with pytest.raises(ValueError, match="archive"):
        release.validate_archive(
            target, {"../escape": {"sha256": "bad", "size": 9, "mode": 0o600}}
        )
    assert not (tmp_path / "escape").exists()


def test_service_failure_still_restores_original_services(tmp_path, monkeypatch):
    live = fixture_root(tmp_path)
    calls = []
    monkeypatch.setattr(
        release, "active_units", lambda: {u: True for u in release.UNITS}
    )
    monkeypatch.setattr(release, "check_managed_writers", lambda root: [])

    def command(*args, **kwargs):
        calls.append(args)
        if args[0] == "stop":
            raise RuntimeError("simulated stop failure")

    monkeypatch.setattr(release, "systemctl", command)
    monkeypatch.setattr(release, "health", lambda: {"8000": 200, "18080": 200})
    with pytest.raises(RuntimeError, match="simulated"):
        with release.stopped_services(live, {}):
            pass
    assert [c for c in calls if c[0] == "start"] == [
        ("start", u) for u in reversed(release.UNITS)
    ]


def test_wal_commits_are_backed_up_without_changing_source(tmp_path):
    live = fixture_root(tmp_path)
    db = sqlite3.connect(live / "backend/storage/app.db")
    try:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("INSERT INTO records(value) VALUES ('only-in-wal')")
        db.commit()
        before = release.inventory_tree(live)
        assert before["backend/storage/app.db-wal"]["size"] > 0
        manifest = release.archive_backup(live, tmp_path / "wal-backup")
        assert release.inventory_tree(live) == before
        restored = tmp_path / "wal-restored"
        release.restore_copy(tmp_path / "wal-backup", restored)
        assert release.inventory_tree(restored) == before
        with sqlite3.connect(restored / "backend/storage/app.db") as conn:
            assert conn.execute("SELECT value FROM records ORDER BY id").fetchall() == [
                ("business",),
                ("only-in-wal",),
            ]
        assert manifest["sqliteIntegrity"] == "ok"
    finally:
        db.close()


def test_privacy_deletion_alone_prevents_rollback(tmp_path):
    live = fixture_root(tmp_path)
    storage = live / "backend/storage"
    expected = release.storage_fingerprint(storage)
    (storage / "extension-deletions.json").write_text(
        '{"subjects":{"user:test":{"deleted":true}}}'
    )
    with pytest.raises(ValueError, match="changed"):
        release.assert_rollback_unchanged(storage, expected)


def test_unmanaged_live_writer_is_refused_before_stopping(tmp_path, monkeypatch):
    live = fixture_root(tmp_path)
    monkeypatch.setattr(
        release,
        "writer_processes",
        lambda root: [{"pid": 999, "cwd": str(root), "cgroup": "0::/other.service\n"}],
    )
    monkeypatch.setattr(
        release,
        "systemctl",
        lambda *args, **kw: type(
            "Result",
            (),
            {
                "stdout": "control-group\n"
                if "KillMode" in args
                else "/user.slice/expected.service\n"
            },
        )(),
    )
    with pytest.raises(ValueError, match="Unmanaged"):
        release.check_managed_writers(live)
