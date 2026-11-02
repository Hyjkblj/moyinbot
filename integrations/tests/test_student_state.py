from datetime import UTC, datetime, timedelta

from integrations.astrbot_plugin_moyin.student_state import StudentStateStore


def test_student_state_isolated_and_persists(tmp_path):
    path = tmp_path / "student_state.json"
    first = StudentStateStore(path, max_memories=2)
    preference = "\u559c\u6b22\u7528\u4e09\u4e2a\u8981\u70b9"
    homework = "\u53ea\u770b\u81ea\u5df1\u7684\u4f5c\u4e1a"
    assert first.remember("student-a", preference)
    assert first.remember("student-a", preference) is False
    assert first.remember("student-b", homework)
    assert first.list_memories("student-a") == [preference]
    assert first.list_memories("student-b") == [homework]

    second = StudentStateStore(path, max_memories=2)
    assert second.list_memories("student-a") == [preference]
    assert second.forget("student-a", 1)
    assert second.list_memories("student-a") == []


def test_emotion_mode_changes_and_decays(tmp_path):
    store = StudentStateStore(tmp_path / "state.json")
    start = datetime(2026, 1, 1, tzinfo=UTC)
    assert store.observe("student-a", "\u6211\u538b\u529b\u5f88\u5927\uff0c\u62c5\u5fc3\u6765\u4e0d\u53ca", start)["mode"] == "steady"
    assert store.observe("student-a", "\u6211\u5f88\u7d2f\uff0c\u8fd8\u662f\u62c5\u5fc3", start + timedelta(minutes=1))["mode"] == "gentle"
    assert store.observe("student-a", "\u6211\u5d29\u6e83\u4e86\uff0c\u771f\u7684\u5f88\u7126\u8651", start + timedelta(minutes=2))["mode"] == "supportive"
    assert store.observe("student-a", "\u8bf7\u7b80\u77ed\u76f4\u63a5\u56de\u7b54", start + timedelta(minutes=3))["mode"] == "supportive"
    assert store.snapshot("student-a")["emotion_mode"] == "supportive"

    later = start + timedelta(hours=8)
    store.observe("student-a", "", later)
    assert store.snapshot("student-a")["emotion_mode"] in {"focused", "steady"}


def test_sensitive_memory_is_rejected_and_malformed_entries_are_ignored(tmp_path):
    path = tmp_path / "state.json"
    path.write_text(
        '{"version": 1, "students": {"student-a": {"memories": [123, {"text": "ok"}], "emotion": {}}}}',
        encoding="utf-8",
    )
    store = StudentStateStore(path)
    assert store.list_memories("student-a") == ["ok"]
    assert store.remember("student-a", "\u5bc6\u7801\u662f abc123") is False
    assert store.remember("student-a", "\u6211\u7684\u624b\u673a\u53f7\u662f 13800138000") is False
    assert store.remember("student-a", "\u8bb0\u4f4f\u8fd9\u4e2a\u504f\u597d") is True
