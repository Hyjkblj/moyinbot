import asyncio

from app.services import memory_consistency_runner as runner


def _task(fields, memories):
    return {"fields": fields, "memories": memories}


def test_canonical_exact_fields_bypass_the_model():
    task = _task(
        [{"ref": "f1", "label": "专业名称"}],
        [
            {"ref": "m1", "label": "专业", "value": "软件工程"},
            {"ref": "m2", "label": "专业名称", "value": "软件工程"},
        ],
    )
    assert runner._deterministic_prefill_matches(task) == {
        "f1": {"sources": [
            {"ref": "m1", "value": "软件工程"},
            {"ref": "m2", "value": "软件工程"},
        ]},
    }


def test_canonical_conflict_is_left_for_the_model():
    task = _task(
        [{"ref": "f1", "label": "专业名称"}],
        [
            {"ref": "m1", "label": "专业", "value": "软件工程"},
            {"ref": "m2", "label": "专业名称", "value": "计算机科学"},
        ],
    )
    assert runner._deterministic_prefill_matches(task) == {}


def test_component_extraction_is_left_for_the_model():
    task = _task(
        [{"ref": "f1", "label": "专业名称"}],
        [{"ref": "m1", "label": "专业班级", "value": "24软件工程3班"}],
    )
    assert runner._deterministic_prefill_matches(task) == {}


def test_prefill_matching_cache_is_keyed_by_fields_and_memories(monkeypatch):
    runner._PREFILL_CACHE.clear()
    calls = []

    async def matching(task, config, *, prefill=False, cancelled=None):
        calls.append(task)
        return {"matches": {field["ref"]: {"sources": [
            {"ref": "m1", "value": "备注原值"},
        ]} for field in task["fields"]}}

    monkeypatch.setattr(runner, "_run_matching", matching)
    task = _task(
        [{"ref": "f1", "label": "备注"}],
        [{"ref": "m1", "label": "备注", "value": "备注原值"}],
    )
    config = {"baseUrl": "https://model.invalid", "model": "test-model"}

    first = asyncio.run(runner._prefill_matches(task, config))
    second = asyncio.run(runner._prefill_matches(task, config))

    assert first == second
    assert len(calls) == 1
    runner._PREFILL_CACHE.clear()
