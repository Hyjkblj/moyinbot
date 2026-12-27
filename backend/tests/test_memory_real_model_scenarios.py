"""Opt-in semantic scenarios against the configured memory model.

Run with MOYIN_ACCEPTANCE_REAL_MODEL=1. All values below are synthetic.
"""

import asyncio
import os

import pytest

from app.core.config import settings
from app.repositories import memory_consistency
from app.services import memory_consistency_runner

pytestmark = pytest.mark.skipif(
    os.environ.get("MOYIN_ACCEPTANCE_REAL_MODEL") != "1",
    reason="set MOYIN_ACCEPTANCE_REAL_MODEL=1 to call the configured memory model",
)


def _configured_model(monkeypatch):
    if not settings.assistant_chat_api_key or not settings.assistant_chat_model:
        pytest.skip("assistant chat model is not configured")
    monkeypatch.setattr(settings, "assistant_chat_enabled", True)
    return memory_consistency_runner.model_config()


def test_real_model_prefills_major_from_synthetic_major_class_record(monkeypatch):
    config = _configured_model(monkeypatch)
    task = {
        "flowTitle": "学生信息确认",
        "nodeTitle": "个人信息",
        "fields": [{"ref": "field-major", "label": "专业名称"}],
        "memories": [
            {"ref": "memory-class", "label": "专业班级", "value": "24级软件工程3班",
             "flowTitle": "新生信息登记", "nodeTitle": "专业班级"},
            {"ref": "memory-college", "label": "学院", "value": "信息工程学院",
             "flowTitle": "新生信息登记", "nodeTitle": "学院"},
        ],
    }

    matches = asyncio.run(memory_consistency_runner._prefill_matches(task, config))

    assert matches["field-major"]["sources"] == [{"ref": "memory-class", "value": "软件工程"}]


def test_real_model_audits_matching_and_conflicting_synthetic_memories(monkeypatch):
    config = _configured_model(monkeypatch)
    task = {
        "ruleText": "核对本次课题和当前专业与本人已记录的信息是否一致。",
        "context": "同一名学生的2026年秋季毕业设计信息。",
        "variables": [
            {"ref": "v1", "expression": "毕业设计课题"},
            {"ref": "v2", "expression": "专业名称"},
        ],
        "fields": [
            {"ref": "f1", "id": "topic", "label": "本次课题", "value": "社区雨洪韧性评估"},
            {"ref": "f2", "id": "major", "label": "当前专业", "value": "软件工程"},
        ],
        "memories": [
            {"ref": "m1", "label": "开题报告课题名称",
             "value": "校园食堂供应链碳排放核算", "fieldLabel": "毕业设计课题",
             "context": "同一名学生2026年秋季毕业设计", "qualifiers": {"role": "毕业设计课题"}},
            {"ref": "m2", "label": "本科专业", "value": "软件工程",
             "fieldLabel": "专业名称", "context": "学生当前学籍信息"},
        ],
    }

    decisions = asyncio.run(memory_consistency_runner._compare(task, config, lambda: False))
    result = memory_consistency.evaluate(task, {field["ref"]: field for field in task["fields"]},
                                         decisions, complete=True)

    assert result["outcome"] == "conflict"
    assert {item["variableRef"]: item["status"] for item in result["items"]} == {
        "v1": "conflict",
        "v2": "consistent",
    }
