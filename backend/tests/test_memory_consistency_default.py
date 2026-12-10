import pytest

from app.domain.memory_consistency import DEFAULT_RULE_TEXT, compile_consistency, private_submission


def test_form_node_enabled_by_default():
    assert private_submission({"kind": "form"}) is True


def test_file_node_enabled_by_default():
    assert private_submission({"kind": "file"}) is True


def test_answer_sheet_node_enabled():
    assert private_submission({"kind": "answer_sheet"}) is True


def test_confirmation_node_excluded():
    assert private_submission({"kind": "confirmation"}) is False


def test_branch_node_excluded():
    assert private_submission({"kind": "branch"}) is False


def test_default_rule_without_config():
    rule = compile_consistency({"kind": "form"})
    assert rule is not None
    assert rule["ruleText"] == DEFAULT_RULE_TEXT
    assert rule["variables"] == []
    assert rule["mode"] == "enforce"


def test_non_consistency_kind_returns_none():
    assert compile_consistency({"kind": "confirmation"}) is None

def test_fifty_cells_accepted():
    cells = [{"sheet": "S", "cell": f"A{i + 2}", "label": f"字段{i}"} for i in range(50)]
    rule = compile_consistency({"kind": "file", "templateAsset": {"originalName": "t.xlsx"},
                                "consistencyReview": {"ruleText": "{{姓名}}", "cells": cells}})
    assert len(rule["cells"]) == 50


def test_fifty_one_cells_rejected():
    cells = [{"sheet": "S", "cell": f"A{i + 2}", "label": f"字段{i}"} for i in range(51)]
    with pytest.raises(ValueError):
        compile_consistency({"kind": "file", "templateAsset": {"originalName": "t.xlsx"},
                             "consistencyReview": {"ruleText": "{{姓名}}", "cells": cells}})
