"""Private, rebuildable JSON snapshots for the student memory graph."""
from __future__ import annotations

import hashlib
import json
import os
import stat
import time
import uuid
from pathlib import Path
from typing import Any

from app.core.config import settings

_FORMAT = "student-memory-graph-cache-v1"
_MAX_SNAPSHOT_BYTES = 16 * 1024 * 1024


def _update_file(operation, *args, **kwargs):
    """Windows readers can briefly hold a handle without delete sharing."""
    for attempt in range(5):
        try:
            return operation(*args, **kwargs)
        except OSError as exc:
            if os.name != "nt" or getattr(exc, "winerror", None) not in {32, 33} or attempt == 4:
                raise
            time.sleep(0.01 * 2 ** attempt)


def _validate_snapshot(value: dict[str, Any]) -> None:
    manifest, data = value["manifest"], value["data"]
    if any(not isinstance(manifest.get(key), str) or not manifest[key] for key in (
            "snapshotId", "asOf", "sourceStateHash", "taxonomyHash", "policyVersion", "builtAt", "refreshAfter")):
        raise ValueError("Student memory graph manifest is incomplete")
    revision = manifest.get("sourceRevision")
    if (not isinstance(revision, dict)
            or any(type(revision.get(key)) is not int or revision[key] < 0 for key in (
                "ownerSourceRevision", "sqlSourceRevision", "ownerPrivacyFenceRevision", "sqlPrivacyFenceRevision"))
            or revision.get("privacyFenceRevision") !=
                f"{revision['ownerPrivacyFenceRevision']}:{revision['sqlPrivacyFenceRevision']}"):
        raise ValueError("Student memory graph revision is invalid")
    if (not isinstance(manifest.get("stats"), dict)
            or not isinstance(manifest.get("coverage"), dict)
            or not isinstance(manifest.get("sourceWatermarks"), dict)):
        raise TypeError("Student memory graph metadata is invalid")
    for key in ("sessions", "sessionRelations", "nodes", "relations", "activity"):
        if not isinstance(data.get(key), list) or any(not isinstance(item, dict) for item in data[key]):
            raise TypeError("Student memory graph data is invalid")
    for node in data["nodes"]:
        if not isinstance(node.get("entityRef") or node.get("candidateRef"), str):
            raise TypeError("Student memory graph node is invalid")


def _identity_digest(identity: str) -> str:
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()


def _root(*, create: bool) -> Path:
    storage = Path(settings.database_path).resolve().parent
    derived = storage / "derived"
    root = derived / "student-memory-graph"
    for directory in (derived, root):
        if directory.exists() and directory.is_symlink():
            raise OSError("Student memory graph cache cannot be a symlink")
        if create:
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            try:
                os.chmod(directory, 0o700)
            except OSError:
                if os.name != "nt":
                    raise
    return root


def _path(identity: str, *, create: bool) -> Path:
    return _root(create=create) / (_identity_digest(identity) + ".json")


def read_snapshot(identity: str) -> dict[str, Any] | None:
    path = _path(identity, create=False)
    if not path.exists():
        return None
    if path.is_symlink() or not stat.S_ISREG(path.stat().st_mode):
        raise OSError("Student memory graph cache file is not regular")
    if path.stat().st_size > _MAX_SNAPSHOT_BYTES:
        raise ValueError("Student memory graph cache file exceeds its size limit")
    value = json.loads(path.read_text(encoding="utf-8"))
    if (not isinstance(value, dict) or value.get("format") != _FORMAT
            or value.get("identityHash") != _identity_digest(identity)
            or not isinstance(value.get("manifest"), dict)
            or not isinstance(value.get("data"), dict)):
        raise ValueError("Student memory graph cache file is invalid")
    _validate_snapshot(value)
    return value


def publish_snapshot(identity: str, manifest: dict[str, Any], data: dict[str, Any]) -> None:
    path = _path(identity, create=True)
    payload = json.dumps({
        "format": _FORMAT,
        "identityHash": _identity_digest(identity),
        "manifest": manifest,
        "data": data,
    }, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    if len(payload) > _MAX_SNAPSHOT_BYTES:
        raise ValueError("Student memory graph snapshot exceeds its size limit")

    temporary = path.with_name("." + path.name + "." + uuid.uuid4().hex + ".tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, 0o600)
        _update_file(os.replace, temporary, path)
        if os.name != "nt":
            directory_fd = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
    finally:
        temporary.unlink(missing_ok=True)


def remove_snapshot(identity: str) -> bool:
    path = _path(identity, create=False)
    if not path.exists():
        return False
    if path.is_symlink():
        raise OSError("Student memory graph cache file cannot be a symlink")
    _update_file(path.unlink, missing_ok=True)
    return True


def remove_abandoned_temporary_files() -> int:
    root = _root(create=False)
    if not root.exists():
        return 0
    removed = 0
    for path in root.glob(".*.tmp"):
        if path.is_symlink() or path.is_file():
            path.unlink(missing_ok=True)
        removed += 1
    return removed
