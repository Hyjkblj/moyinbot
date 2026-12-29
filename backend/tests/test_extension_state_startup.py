"""Owner startup publishes IPC credentials atomically for polling clients."""
import io
from types import SimpleNamespace

import pytest

from app.core import extension_state as state


def test_startup_never_exposes_an_incomplete_key_to_polling_clients(tmp_path, monkeypatch):
    owner = SimpleNamespace(failed=False, log=io.BytesIO(), lock=io.BytesIO())
    monkeypatch.setattr(state, "state_root", lambda: tmp_path)
    monkeypatch.setattr(state, "JournalStore", lambda root: owner)
    key_path = tmp_path / "ipc.key"
    observations = []
    original_fsync = state.os.fsync

    def poll_during_fsync(descriptor):
        observations.append(len(key_path.read_bytes()) if key_path.exists() else None)
        original_fsync(descriptor)

    def listener_ready(*args, **kwargs):
        assert len(state._auth_key(tmp_path)) == 32
        assert key_path.stat().st_mode & 0o777 == 0o600
        raise RuntimeError("stop before accepting connections")

    monkeypatch.setattr(state.os, "fsync", poll_during_fsync)
    monkeypatch.setattr(state, "Listener", listener_ready)
    with pytest.raises(RuntimeError, match="stop before accepting"):
        state.serve()
    assert observations == [None, 32]
    assert not list(tmp_path.glob("*.tmp"))


def test_startup_preserves_an_existing_invalid_key_and_fails_closed(tmp_path, monkeypatch):
    owner = SimpleNamespace(failed=False, log=io.BytesIO(), lock=io.BytesIO())
    monkeypatch.setattr(state, "state_root", lambda: tmp_path)
    monkeypatch.setattr(state, "JournalStore", lambda root: owner)
    key_path = tmp_path / "ipc.key"
    key_path.write_bytes(b"invalid")
    with pytest.raises(state.StateUnavailable):
        state.serve()
    assert key_path.read_bytes() == b"invalid"
