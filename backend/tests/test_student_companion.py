from __future__ import annotations

from pathlib import Path

import pytest

from app.core.config import SuperAdminConfig, settings
from app.core.database import get_connection, initialize_database
from app.repositories.student_companion import (
    apply_personality_event,
    create_memory,
    get_affect_state,
    get_notification_preferences,
    list_memories,
    set_memory_status,
    update_memory,
    upsert_notification_preferences,
)


def _setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[int, int]:
    monkeypatch.setattr(settings, "database_path", str(tmp_path / "companion.db"))
    monkeypatch.setattr(
        settings,
        "super_admins",
        [SuperAdminConfig(name="管理员", account="00001", password="Pass1234")],
    )
    initialize_database()
    with get_connection() as connection:
        now = "2026-11-05T00:00:00+00:00"
        connection.execute(
            """
            INSERT INTO student_accounts
                (student_no, name, password_hash, status, account_kind, created_at, updated_at)
            VALUES (?, ?, ?, 'active', 'normal', ?, ?)
            """,
            ("00001", "甲", "hash", now, now),
        )
        first = int(connection.execute("SELECT id FROM student_accounts WHERE student_no = '00001'").fetchone()[0])
        connection.execute(
            """
            INSERT INTO student_accounts
                (student_no, name, password_hash, status, account_kind, created_at, updated_at)
            VALUES (?, ?, ?, 'active', 'normal', ?, ?)
            """,
            ("00002", "乙", "hash", now, now),
        )
        second = int(connection.execute("SELECT id FROM student_accounts WHERE student_no = '00002'").fetchone()[0])
    return first, second


def test_memory_isolation_confirmation_and_delete(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    first, second = _setup(tmp_path, monkeypatch)
    proposed = create_memory(first, content="喜欢用清单", status="proposed")
    create_memory(second, content="喜欢用表格", status="active")

    assert [item["content"] for item in list_memories(first)] == []
    assert list_memories(first, include_proposed=True)[0]["id"] == proposed["id"]
    assert set_memory_status(first, proposed["id"], "active")["status"] == "active"
    assert update_memory(first, proposed["id"], content="喜欢用三点清单")["content"] == "喜欢用三点清单"
    assert list_memories(first)[0]["content"] == "喜欢用三点清单"
    assert set_memory_status(first, proposed["id"], "deleted")
    assert list_memories(first) == []
    assert len(list_memories(second)) == 1


def test_personality_event_is_idempotent_and_preferences_are_scoped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, second = _setup(tmp_path, monkeypatch)
    first_event = apply_personality_event(
        first,
        event_type="overdue",
        source_ref="node-1",
        reason={"overdueHours": 2},
    )
    duplicate = apply_personality_event(first, event_type="overdue", source_ref="node-1")
    assert first_event["duplicate"] is False
    assert duplicate["duplicate"] is True
    assert get_affect_state(first)["mode"] == "concerned"
    apply_personality_event(
        first,
        event_type="overdue",
        source_ref="node-24",
        reason={"overdueHours": 24},
    )
    assert get_affect_state(first)["mode"] == "firm"
    assert get_affect_state(second)["mode"] == "steady"
    with get_connection() as connection:
        connection.execute(
            "UPDATE student_affect_state SET expires_at = '2020-01-01T00:00:00+00:00' WHERE account_id = ?",
            (first,),
        )
    assert get_affect_state(first)["mode"] == "steady"
    with get_connection() as connection:
        projected = apply_personality_event(
            first,
            event_type="submitted",
            source_ref="node-1-submitted",
            connection=connection,
        )
    assert projected["state"]["mode"] == "supportive"

    saved = upsert_notification_preferences(
        first,
        channel="wecom_ai_bot",
        enabled=True,
        event_types=["overdue"],
        quiet_start="22:00",
        quiet_end="07:00",
        timezone="Asia/Shanghai",
        max_per_day=2,
    )
    assert saved["enabled"] is True
    assert get_notification_preferences(first)[0]["eventTypes"] == ["overdue"]
    assert get_notification_preferences(second) == []


