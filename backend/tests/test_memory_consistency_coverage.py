import pytest

from app.repositories.memory_consistency import evaluate


def _task():
    return {"ruleText": "r", "context": "c", "variables": [{"ref": "v1", "expression": "姓名"}],
            "fields": [{"ref": "f1", "label": "姓名", "value": "张三"}],
            "memories": [{"ref": "m1", "label": "姓名", "value": "张三"}]}


def _fields():
    return {"f1": {"id": "k1", "label": "姓名", "value": "张三"}}


def test_complete_result_marks_full_coverage():
    result = evaluate(_task(), _fields(), [{"variableRef": "v1", "status": "consistent",
                                            "fieldRef": "f1", "memoryRefs": ["m1"]}], complete=True)
    assert result["coverage"] == "complete"
    assert result["outcome"] == "step_passed"


def test_incomplete_result_marks_partial_coverage():
    result = evaluate(_task(), _fields(), [], complete=False)
    assert result["coverage"] == "partial"
    assert result["outcome"] == "inconclusive"
    assert result["items"][0]["status"] == "unresolved"


def test_partial_coverage_never_conflicts():
    result = evaluate(_task(), _fields(), [{"variableRef": "v1", "status": "conflict",
                                            "fieldRef": "f1", "memoryRefs": ["m1"]}], complete=False)
    assert result["coverage"] == "partial"
    assert result["outcome"] != "conflict"
