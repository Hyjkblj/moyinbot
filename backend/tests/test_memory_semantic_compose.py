from app.domain.memory_semantic_parts import compose_from_units


def test_compose_exact_covering():
    units = ["软件工程", "3班"]
    assert compose_from_units("软件工程3班", units) == [(0, 4), (4, 6)]


def test_compose_returns_none_when_characters_uncovered():
    units = ["软件工程", "3班"]
    assert compose_from_units("24软件工程3班", units) is None


def test_compose_returns_none_when_order_mismatch():
    units = ["3班", "软件工程"]
    assert compose_from_units("软件工程3班", units) is None


def test_compose_ignores_unrelated_units():
    units = ["教育学", "软件工程", "3班"]
    assert compose_from_units("软件工程3班", units) == [(0, 4), (4, 6)]


def test_compose_returns_none_for_empty_inputs():
    assert compose_from_units("", ["软件工程"]) is None
    assert compose_from_units("软件工程", []) is None
    assert compose_from_units(None, ["软件工程"]) is None


def test_compose_single_unit_covering_whole_value():
    assert compose_from_units("软件工程", ["软件工程"]) == [(0, 4)]