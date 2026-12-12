from pathlib import Path
from types import SimpleNamespace

import pytest

from app.core import extension_state
from app.core.extension_state import StateConflict
from app.repositories import excel_memory_jobs


def test_retry_failed_job_requeues_from_zero_attempts(tmp_path: Path):
    owner = SimpleNamespace(data={}, key_index=None, root=tmp_path / "extensions-json")
    transaction = extension_state.Transaction(owner)
    token = extension_state._active.set(transaction)
    try:
        target = {
            "key": "subjects/student:1:g/excelMemory/jobs/version-node",
            "subject": "student:1:g",
            "accountId": 1,
            "versionId": "version",
            "nodeKey": "node",
            "templateFingerprint": "template-v1",
        }
        transaction.put(target["key"], {**target, "status": "failed", "attempts": 3, "epoch": 0})

        result = excel_memory_jobs._retry_failed_job(target)

        assert result["status"] == "queued"
        assert result["attempts"] == 0
        assert result["epoch"] == 0
        assert result["templateFingerprint"] == "template-v1"
    finally:
        extension_state._active.reset(token)


def test_retry_failed_job_rejects_non_failed_state(tmp_path: Path):
    owner = SimpleNamespace(data={}, key_index=None, root=tmp_path / "extensions-json")
    transaction = extension_state.Transaction(owner)
    token = extension_state._active.set(transaction)
    try:
        target = {
            "key": "subjects/student:1:g/excelMemory/jobs/version-node",
            "subject": "student:1:g",
            "accountId": 1,
            "versionId": "version",
            "nodeKey": "node",
            "templateFingerprint": "template-v1",
        }
        transaction.put(target["key"], {**target, "status": "ready", "attempts": 1})

        with pytest.raises(StateConflict):
            excel_memory_jobs._retry_failed_job(target)
    finally:
        extension_state._active.reset(token)


def _active_transaction(tmp_path):
    owner = SimpleNamespace(data={}, key_index=None, root=tmp_path / "extensions-json")
    transaction = extension_state.Transaction(owner)
    return transaction, extension_state._active.set(transaction)


_TARGET = {
    "key": "subjects/student:1:g/excelMemory/jobs/version-node",
    "subject": "student:1:g",
    "accountId": 1,
    "versionId": "version",
    "nodeKey": "node",
    "templateFingerprint": "template-v1",
}


def test_ensure_requeues_stale_empty_job(tmp_path: Path):
    transaction, token = _active_transaction(tmp_path)
    try:
        transaction.put(_TARGET["key"], {**_TARGET, "status": "empty", "attempts": 1, "epoch": 0,
                                          "recheckAt": "2000-01-01T00:00:00+00:00"})
        result = excel_memory_jobs._ensure(dict(_TARGET))
        assert result["status"] == "queued"
        assert result["attempts"] == 0
    finally:
        extension_state._active.reset(token)


def test_ensure_requeues_stale_failed_job(tmp_path: Path):
    transaction, token = _active_transaction(tmp_path)
    try:
        transaction.put(_TARGET["key"], {**_TARGET, "status": "failed", "attempts": 3, "epoch": 0,
                                          "recheckAt": "2000-01-01T00:00:00+00:00"})
        result = excel_memory_jobs._ensure(dict(_TARGET))
        assert result["status"] == "queued"
        assert result["attempts"] == 0
    finally:
        extension_state._active.reset(token)


def test_ensure_keeps_fresh_empty_job_without_requeue(tmp_path: Path):
    transaction, token = _active_transaction(tmp_path)
    try:
        transaction.put(_TARGET["key"], {**_TARGET, "status": "empty", "attempts": 1, "epoch": 0,
                                          "recheckAt": "2999-01-01T00:00:00+00:00"})
        result = excel_memory_jobs._ensure(dict(_TARGET))
        assert result["status"] == "empty"
    finally:
        extension_state._active.reset(token)


def test_ensure_keeps_ready_job_without_requeue(tmp_path: Path):
    transaction, token = _active_transaction(tmp_path)
    try:
        transaction.put(_TARGET["key"], {**_TARGET, "status": "ready", "attempts": 1, "epoch": 0,
                                          "recheckAt": "2000-01-01T00:00:00+00:00",
                                          "artifact": {"fileId": "f"}})
        result = excel_memory_jobs._ensure(dict(_TARGET))
        assert result["status"] == "ready"
    finally:
        extension_state._active.reset(token)