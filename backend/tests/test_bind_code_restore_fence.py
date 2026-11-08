from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app.core.extension_state import JournalStore, _active
from app.services import bot_integration


class FakeTransaction:
    def __init__(self, values: dict[str, object]) -> None:
        self.values = values
        self.deleted: set[str] = set()

    def get(self, key: str, default=None):
        if key in self.deleted:
            return default
        return self.values.get(key, default)

    def delete(self, key: str) -> None:
        self.deleted.add(key)


def test_restore_projection_removes_codes_issued_by_purged_subject() -> None:
    teacher = "teacher:7:teacher-generation"
    student = "student:11:student-generation"
    store = object.__new__(JournalStore)
    store.data = {
        "bindCodes/deleted-issuer": {
            "subjectKey": student,
            "issuedBy": teacher,
        },
        "bindCodes/live-issuer": {
            "subjectKey": student,
            "issuedBy": "teacher:8:other-generation",
        },
    }

    store._purge_projection(teacher)

    assert "bindCodes/deleted-issuer" not in store.data
    assert "bindCodes/live-issuer" in store.data


def test_consumption_deletes_code_when_issuer_has_restore_tombstone(monkeypatch) -> None:
    code_hash = "a" * 64
    issuer = "teacher:7:teacher-generation"
    target = "student:11:student-generation"
    tx = FakeTransaction({
        "bindCodes/" + code_hash: {
            "subjectKey": target,
            "issuedBy": issuer,
            "expiresAt": "never",
        },
        "deletions/" + issuer: {"status": "purged", "at": datetime.now(UTC).isoformat()},
    })
    token = _active.set(tx)
    try:
        monkeypatch.setattr(bot_integration, "_find_binding", lambda *_: (None, None))
        monkeypatch.setattr(bot_integration, "bind_code_is_active", lambda *_: True)
        with pytest.raises(bot_integration.BotBindingError, match="签发人或目标账号已删除"):
            bot_integration.consume_code_hash(
                code_hash=code_hash,
                corp_id="corp",
                platform="wecom",
                wecom_user_id="external",
            )
    finally:
        _active.reset(token)
    assert "bindCodes/" + code_hash in tx.deleted
