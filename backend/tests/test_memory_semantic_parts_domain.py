import pytest

from app.domain.memory_semantic_parts import (
    MAX_PARTS,
    allowed_predicates,
    label_for,
    normalize_predicate,
)


def test_normalize_predicate_lowercases_and_underscores():
    assert normalize_predicate("Major Name") == "major_name"
    assert normalize_predicate(" class-index ") == "class_index"


def test_normalize_predicate_maps_chinese_labels():
    assert normalize_predicate("入学年份") == "enrollment_year"
    assert normalize_predicate("所在专业") == "major_name"
    assert normalize_predicate("专业") == "major_name"
    assert normalize_predicate("入学时间") == "enrollment_year"


def test_normalize_predicate_rejects_unknown():
    assert normalize_predicate("my_random_field") is None
    assert normalize_predicate("") is None
    assert normalize_predicate(None) is None


def test_label_for_known_predicate():
    assert label_for("major_name") == "专业名称"
    assert label_for("enrollment_year") == "入学年份"


def test_allowed_predicates_is_bounded():
    preds = allowed_predicates()
    assert len(preds) <= MAX_PARTS * 8
    assert "major_name" in preds