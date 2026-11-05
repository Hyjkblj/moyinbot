from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta

import pytest

from app.core.config import SuperAdminConfig, settings
from app.core.database import get_connection, initialize_database
from app.repositories.student_companion import (
    create_memory,
    get_affect_state,
    list_memories,
    set_memory_status,
    update_memory,
)
from app.repositories.student_reflection import (
    ReflectionConflictError,
    append_companion_turn,
    apply_chat_reflection,
    get_companion_context,
    set_companion_enabled,
)
from app.services.bot_integration import revoke_bindings


def test_upgrade_preserves_existing_memory_affect_and_notification_rows():
    from app.core.database import _apply_student_companion_migration
    from app.core.student_reflection_migration import migrate_student_reflection

    connection = sqlite3.connect(":memory:")
    try:
        connection.execute("PRAGMA foreign_keys = ON")
        connection.executescript("""
            CREATE TABLE student_accounts(id INTEGER PRIMARY KEY);
            CREATE TABLE wecom_identity_bindings(id TEXT PRIMARY KEY);
            CREATE TABLE schema_migrations(id TEXT PRIMARY KEY,applied_at TEXT NOT NULL);
            INSERT INTO student_accounts VALUES(1);
        """)
        _apply_student_companion_migration(connection)
        connection.execute("""
            INSERT INTO student_memory(id,account_id,memory_type,content_json,source_type,status,
                valid_from,created_at,updated_at,version)
            VALUES('old-memory',1,'preference','"喜欢图解"','explicit_command','active','old','old','old',4)
        """)
        connection.execute("""
            INSERT INTO student_affect_state(account_id,mode,intensity,last_transition_at,updated_at)
            VALUES(1,'focused',.4,'old','old')
        """)
        connection.execute("INSERT INTO notification_preferences(account_id,channel,updated_at) VALUES(1,'weixin_oc','old')")
        connection.commit()
        migrate_student_reflection(connection)
        migrate_student_reflection(connection)
        assert connection.execute("SELECT content_json,version FROM student_memory").fetchone() == ('"喜欢图解"', 4)
        assert connection.execute("SELECT mode,intensity FROM student_affect_state").fetchone() == ("focused", .4)
        assert connection.execute("SELECT COUNT(*) FROM notification_preferences").fetchone()[0] == 1
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
        connection.execute("UPDATE student_memory SET source_type='chat_extraction'")
        connection.execute("UPDATE student_affect_state SET mode='gentle'")
    finally:
        connection.close()


@pytest.fixture
def students(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "database_path", str(tmp_path / "reflection.db"))
    monkeypatch.setattr(settings, "super_admins", [SuperAdminConfig(name="admin", account="00001", password="Pass1234")])
    initialize_database()
    now = datetime.now(UTC).isoformat()
    with get_connection() as connection:
        for account_id in (1, 2):
            connection.execute(
                "INSERT INTO student_accounts(id,student_no,name,password_hash,phone,created_at,updated_at) VALUES (?,?,?,?,?,?,?)",
                (account_id, str(account_id), f"学生{account_id}", "hash", f"1380013800{account_id}", now, now),
            )
            connection.execute(
                """INSERT INTO wecom_identity_bindings
                (id,corp_id,platform,wecom_user_id,account_role,account_id,bound_at,last_seen_at)
                VALUES (?, 'test-channel','weixin_oc',?,'student',?,?,?)""",
                (f"binding-{account_id}", f"user-{account_id}", account_id, now, now),
            )
    return 1, 2


def _turn(text="我喜欢先看结论，再看具体步骤。", source="ordinary-1", account=1):
    return append_companion_turn(account, f"binding-{account}", source_ref=source, user_text=text, assistant_text="我会调整回答方式。")


def _evidence(context, index=-1):
    turn = context["turns"][index]
    return {"turnId": turn["id"], "quote": turn["userText"]}


def _action(context, content="喜欢先看结论，再看步骤", **overrides):
    return {"action": "create", "content": content, "memoryType": "preference", "confidence": .94,
            "evidence": [_evidence(context)], **overrides}


def _reflect(context, actions=None, **kwargs):
    return apply_chat_reflection(1, "binding-1", source_turn_ids=context["pendingTurnIds"],
                                 expected_version=context["profile"]["version"], memory_actions=actions or [], **kwargs)


def test_ordinary_conversation_memory_and_affect_are_persistent_and_idempotent(students):
    context = _turn()
    duplicate = _turn()
    assert duplicate["duplicate"] is True
    assert len(duplicate["turns"]) == 1
    applied = _reflect(context, [_action(context)], affect={"mode": "gentle", "intensity": .3, "evidence": [_evidence(context)]})
    assert applied["memories"][0]["status"] == "active"
    assert applied["memories"][0]["sourceType"] == "chat_extraction"
    assert applied["affect"]["mode"] == "gentle"
    assert not applied["pendingTurnIds"]
    replay = _reflect(context, [_action(context)])
    assert replay["duplicate"] is True and not replay["applied"]
    assert replay["profile"]["version"] == applied["profile"]["version"]
    pending = _turn("我下周计划复习函数。", "ordinary-2")
    initialize_database()
    restored = get_companion_context(1, "binding-1")
    assert restored["pendingTurnIds"] == pending["pendingTurnIds"]
    assert restored["memories"] == pending["memories"]
    assert get_companion_context(2, "binding-2")["memories"] == []


def test_bad_quote_or_assistant_only_fact_rolls_back_entire_batch(students):
    context = _turn()
    invalid = _action(context, content="凭空推测", evidence=[{"turnId": context["turns"][0]["id"], "quote": "助手猜测学生很懒"}])
    with pytest.raises(ValueError, match="用户原话"):
        _reflect(context, [_action(context), invalid])
    assert list_memories(1) == []
    assert get_companion_context(1, "binding-1")["pendingTurnIds"] == context["pendingTurnIds"]


def test_other_student_turn_and_merge_target_cannot_be_used(students):
    context = _turn()
    other_context = _turn("我喜欢图表。", account=2)
    with pytest.raises(ValueError, match="用户原话"):
        _reflect(context, [_action(context, evidence=[_evidence(other_context)])])
    first = create_memory(1, content="本人记录", status="active")
    other = create_memory(2, content="其他学生记录", status="active")
    merge = _action(context, action="merge", memoryIds=[first["id"], other["id"]])
    with pytest.raises(ReflectionConflictError):
        _reflect(context, [merge])
    assert [item["content"] for item in list_memories(1)] == ["本人记录"]
    assert [item["content"] for item in list_memories(2)] == ["其他学生记录"]


def test_personal_memory_merge_and_retirement_remove_outdated_facts(students):
    first = create_memory(1, content="先看步骤", status="active")
    second = create_memory(1, content="需要三个要点", status="active")
    other = create_memory(2, content="其他人的偏好", status="active")
    context = _turn("用三个步骤解释更适合我。", "merge-evidence")
    merged = _reflect(context, [_action(
        context, content="偏好用三个步骤解释", action="merge",
        memoryIds=[first["id"], second["id"]],
        memoryVersions={first["id"]: first["version"], second["id"]: second["version"]},
    )])
    assert set(merged["invalidatedMemoryIds"]) == {first["id"], second["id"]}
    assert [m["content"] for m in list_memories(1)] == ["偏好用三个步骤解释"]
    remaining = list_memories(1)[0]
    context = _turn("这个偏好已经不适用了。", "retire-evidence")
    _reflect(context, [_action(context, action="retire", memoryId=remaining["id"], memoryVersion=remaining["version"])])
    assert list_memories(1) == []
    assert list_memories(2)[0]["id"] == other["id"]


def test_profile_and_memory_versions_reject_old_generation(students):
    context = _turn()
    with pytest.raises(ReflectionConflictError, match="个人状态"):
        apply_chat_reflection(1, "binding-1", source_turn_ids=context["pendingTurnIds"], expected_version=999, memory_actions=[])
    memory = create_memory(1, content="先看步骤", status="active")
    update_memory(1, memory["id"], content="学生刚更正的偏好")
    with pytest.raises(ReflectionConflictError, match="记忆已更新"):
        _reflect(context, [_action(context, action="update", memoryId=memory["id"], memoryVersion=memory["version"])])
    assert list_memories(1)[0]["content"] == "学生刚更正的偏好"


def test_profile_moves_slowly_only_after_multiple_new_turns(students):
    for index in range(6):
        context = _turn(f"这是第{index + 1}次反馈，我希望少解释一些，直接给结论。", f"style-{index}")
        profile = None
        if index >= 2:
            profile = {"warmth": 1, "directness": 1, "initiative": 0, "detail": 0,
                       "evidence": [_evidence(context, i) for i in range(index - 2, index + 1)], "reason": "反复表达简洁偏好"}
        result = _reflect(context, profile=profile)
        assert result["profile"]["directness"] == (.55 if index == 5 else .5)
    following = _turn("今天我有一个新问题。", "style-7")
    unchanged = _reflect(following, profile=profile)
    assert unchanged["profile"]["directness"] == .55
    initialize_database()
    assert get_companion_context(1, "binding-1")["profile"]["detail"] == .45


def test_low_confidence_proposal_and_short_lived_support_signal(students):
    context = _turn("我最近有些压力，希望一步一步来。")
    result = _reflect(context, [_action(context, content="近期压力较大，希望拆解步骤", memoryType="support_signal", confidence=.7)])
    assert result["memories"][0]["status"] == "proposed"
    assert result["memories"][0]["validUntil"] is not None
    assert list_memories(1) == []


def test_opt_out_discards_sources_and_deleted_memory_cannot_be_relearned(students):
    context = _turn()
    disabled = set_companion_enabled(1, "binding-1", False)
    assert disabled["memories"] == [] and disabled["turns"] == []
    assert _turn("关闭期间的普通聊天", "off")["skipped"]
    set_companion_enabled(1, "binding-1", True)
    with pytest.raises(ReflectionConflictError):
        _reflect(context)
    fresh = _turn("我喜欢先看结论。", "fresh")
    record = create_memory(1, content="喜欢先看结论", status="active")
    set_memory_status(1, record["id"], "deleted")
    assert get_companion_context(1, "binding-1")["turns"] == []
    with pytest.raises(ReflectionConflictError):
        _reflect(fresh, [_action(fresh, content="同一偏好的改写")])
    fresh = _turn("我喜欢先看结论。", "after-deletion")
    with pytest.raises(ReflectionConflictError, match="已删除"):
        _reflect(fresh, [_action(fresh, content="喜欢先看结论")])
    assert list_memories(1) == []


def test_binding_revocation_and_reactivation_reject_queued_old_turns(students):
    context = _turn()
    old_epoch = context["boundAt"]
    revoke_bindings(account_role="student", account_id=1, actor_id="test", binding_id="binding-1")
    with pytest.raises(ReflectionConflictError, match="绑定已变更"):
        _reflect(context)
    with get_connection() as connection:
        connection.execute("UPDATE wecom_identity_bindings SET status='active',bound_at='2099-01-01T00:00:00+00:00' WHERE id='binding-1'")
    with pytest.raises(ReflectionConflictError, match="绑定已变更"):
        append_companion_turn(1, "binding-1", source_ref="old-queued", user_text="旧事件不能进入新绑定", expected_bound_at=old_epoch)
    assert get_companion_context(1, "binding-1")["turns"] == []


def test_sensitive_content_is_skipped_and_manual_affect_override_is_preserved(students):
    assert _turn("我的密码是 some-secret", "sensitive")["skipped"]
    assert get_companion_context(1, "binding-1")["turns"] == []
    context = _turn()
    get_affect_state(1)
    with get_connection() as connection:
        connection.execute("UPDATE student_affect_state SET mode='focused',manual_override=1 WHERE account_id=1")
    result = _reflect(context, affect={"mode": "gentle", "intensity": .4, "evidence": [_evidence(context)]})
    assert result["affect"]["mode"] == "focused"


def test_source_retention_is_bounded(students):
    old = (datetime.now(UTC) - timedelta(days=31)).isoformat()
    now = datetime.now(UTC).isoformat()
    with get_connection() as connection:
        connection.executemany(
            """INSERT INTO student_companion_turns(id,account_id,binding_id,source_ref,user_text,created_at)
            VALUES (?,1,'binding-1',?,'普通聊天',?)""",
            [(str(index), str(index), now) for index in range(110)] + [("old", "old", old)],
        )
    context = get_companion_context(1, "binding-1")
    assert len(context["turns"]) == 24
    with get_connection() as connection:
        assert connection.execute("SELECT COUNT(*) FROM student_companion_turns").fetchone()[0] == 100
        assert connection.execute("SELECT 1 FROM student_companion_turns WHERE id='old'").fetchone() is None
