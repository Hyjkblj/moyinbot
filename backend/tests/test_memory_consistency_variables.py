from app.repositories.memory_consistency import _derived_variables


def _fields(*pairs):
    return {f"f{i}": {"id": f"id{i}", "label": label, "value": value}
            for i, (label, value) in enumerate(pairs, 1)}


def test_skips_empty_values():
    result = _derived_variables(_fields(("姓名", "张三"), ("班级", ""), ("专业", None)))
    assert [item["expression"] for item in result] == ["姓名"]


def test_skips_blank_labels():
    result = _derived_variables(_fields(("姓名", "张三"), ("  ", "值")))
    assert [item["expression"] for item in result] == ["姓名"]


def test_skips_non_fact_labels():
    result = _derived_variables(_fields(
        ("姓名", "张三"), ("备注", "无"), ("附件说明", "见附件"), ("审核意见", "通过")))
    assert [item["expression"] for item in result] == ["姓名"]


def test_dedupes_repeated_labels():
    result = _derived_variables(_fields(("姓名", "张三"), ("姓名", "李四")))
    assert [item["expression"] for item in result] == ["姓名"]


def test_caps_at_eight_variables():
    pairs = [(f"字段{i}", f"值{i}") for i in range(12)]
    assert len(_derived_variables(_fields(*pairs))) == 8


def test_assigns_sequential_refs():
    result = _derived_variables(_fields(("姓名", "张三"), ("班级", "3班")))
    assert [item["ref"] for item in result] == ["v1", "v2"]


def test_returns_empty_when_nothing_comparable():
    assert _derived_variables(_fields(("备注", "无"), ("姓名", ""))) == []
