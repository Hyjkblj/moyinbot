from integrations.astrbot_plugin_moyin.third_party.persistent_memory_adapter import (
    student_scope,
)


def test_persistent_memory_scope_is_student_specific() -> None:
    first_scope = student_scope("wecom:main", "adapter:1", 12)
    second_scope = student_scope("wecom:main", "adapter:1", 13)
    assert first_scope == "moyin:wecom%3Amain:adapter%3A1:12"
    assert first_scope != second_scope
