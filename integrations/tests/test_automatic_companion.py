import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from integrations.astrbot_plugin_moyin.automatic_companion import AutomaticCompanion
from integrations.astrbot_plugin_moyin.client import MoyinApiError, SenderContext
from integrations.astrbot_plugin_moyin.companion_reflection import (
    ReflectionFormatError,
    parse_reflection,
    reflection_prompt,
)
from integrations.astrbot_plugin_moyin.third_party import persistent_memory_capture
from integrations.astrbot_plugin_moyin.third_party.persistent_memory_adapter import (
    PersistentMemoryAdapter,
)

IDENTITY = {"accountId": 1, "bindingId": "binding-a", "boundAt": "2026-11-05T00:00:00+00:00"}
TEXT = "周五前要把这道几何证明再做一遍"


def context():
    return {
        "bindingId": "binding-a", "boundAt": IDENTITY["boundAt"],
        "profile": {"version": 1, "enabled": True, "warmth": .5,
                    "directness": .5, "initiative": .5, "detail": .5},
        "affect": {"mode": "steady"}, "memories": [], "deletedMemories": [],
        "pendingTurnIds": ["t-1"],
        "turns": [{"id": "t-1", "userText": TEXT, "assistantText": "学生患有焦虑症"}],
    }


def plan():
    return {"memoryActions": [{
        "action": "create", "content": "计划周五前再做一次几何证明", "memoryType": "goal",
        "confidence": .95, "evidence": [{"turnId": "t-1", "quote": TEXT}],
    }]}


def client():
    return SimpleNamespace(
        channel_id="channel", adapter_id="adapter", platform="weixin_oc",
        me=AsyncMock(return_value=dict(IDENTITY)),
        record_companion_turn=AsyncMock(return_value=context()),
        apply_companion_reflection=AsyncMock(return_value={"changedMemories": [], "invalidatedMemoryIds": []}),
        companion_context=AsyncMock(return_value=context()),
    )


def test_normal_chat_without_capture_keyword_is_semantically_processed():
    assert not persistent_memory_capture.should_capture(TEXT)

    async def scenario():
        api = client()
        generated = AsyncMock(return_value=json.dumps(plan(), ensure_ascii=False))
        engine = AutomaticCompanion(api, generated)
        engine.schedule(SenderContext("user", "channel"), IDENTITY,
                        source_ref="message-1", user_text=TEXT, assistant_text="好", umo="private")
        await engine.drain()
        api.record_companion_turn.assert_awaited_once()
        generated.assert_awaited_once()
        applied = api.apply_companion_reflection.await_args.args[1]
        assert applied["memoryActions"][0]["memoryType"] == "goal"
        assert applied["sourceTurnIds"] == ["t-1"]
        assert api.apply_companion_reflection.await_args.kwargs["bound_at"] == IDENTITY["boundAt"]
        await engine.close()

    asyncio.run(scenario())


def test_assistant_invention_cannot_supply_memory_evidence():
    invalid = plan()
    invalid["memoryActions"][0]["evidence"][0]["quote"] = "学生患有焦虑症"
    with pytest.raises(ReflectionFormatError):
        parse_reflection(json.dumps(invalid, ensure_ascii=False), context())
    assert "学生患有焦虑症" not in reflection_prompt(context())


def test_explicit_update_gets_canonical_version_and_normalizes_upstream_action():
    state = context()
    state["memories"] = [{"id": "m-1", "version": 7, "content": "喜欢长篇", "status": "active"}]
    data = plan()
    data["memoryActions"][0].update(action="updata", memoryId="m-1")
    result = parse_reflection(json.dumps(data, ensure_ascii=False), state)
    assert result["memoryActions"][0]["action"] == "update"
    assert result["memoryActions"][0]["memoryVersion"] == 7
    data["memoryActions"][0]["memoryId"] = "other-student-memory"
    with pytest.raises(ReflectionFormatError):
        parse_reflection(json.dumps(data, ensure_ascii=False), state)


@pytest.mark.parametrize("change", [
    {"accountId": 2}, {"bindingId": "binding-new"}, {"boundAt": "2026-11-06T00:00:00+00:00"},
])
def test_queued_turn_is_discarded_after_identity_or_generation_change(change):
    async def scenario():
        api = client()
        api.me.return_value = {**IDENTITY, **change}
        generator = AsyncMock()
        engine = AutomaticCompanion(api, generator)
        engine.schedule(SenderContext("user", "channel"), IDENTITY,
                        source_ref="message-1", user_text=TEXT, assistant_text="", umo="private")
        await engine.drain()
        api.record_companion_turn.assert_not_awaited()
        generator.assert_not_awaited()
    asyncio.run(scenario())


def test_bad_model_output_leaves_pending_turn_for_retry_without_sending_messages():
    async def scenario():
        api, errors = client(), []
        engine = AutomaticCompanion(api, AsyncMock(return_value="not-json"), report_error=errors.append)
        engine.schedule(SenderContext("user", "channel"), IDENTITY,
                        source_ref="message-1", user_text=TEXT, assistant_text="", umo="private")
        await engine.drain()
        api.record_companion_turn.assert_awaited_once()
        api.apply_companion_reflection.assert_not_awaited()
        assert errors == ["ReflectionFormatError"]
    asyncio.run(scenario())


def test_background_generation_does_not_block_schedule_and_shutdown_cancels_safely():
    async def scenario():
        started, release = asyncio.Event(), asyncio.Event()
        async def generate(*_):
            started.set()
            await release.wait()
            return "{}"
        api = client()
        engine = AutomaticCompanion(api, generate)
        engine.schedule(SenderContext("user", "channel"), IDENTITY,
                        source_ref="message-1", user_text=TEXT, assistant_text="", umo="private")
        await asyncio.wait_for(started.wait(), 1)
        assert not release.is_set()
        await engine.close()
        assert not engine._tasks
        api.apply_companion_reflection.assert_not_awaited()
    asyncio.run(scenario())


def test_concurrent_reflection_conflict_rereads_disabled_canonical_state():
    async def scenario():
        api = client()
        api.apply_companion_reflection.side_effect = MoyinApiError("版本冲突")
        api.companion_context.return_value = {**context(), "profile": {"enabled": False}}
        generator = AsyncMock(return_value=json.dumps(plan(), ensure_ascii=False))
        engine = AutomaticCompanion(api, generator)
        engine.schedule(SenderContext("user", "channel"), IDENTITY,
                        source_ref="message-1", user_text=TEXT, assistant_text="", umo="private")
        await engine.drain()
        generator.assert_awaited_once()
        api.companion_context.assert_awaited_once()
    asyncio.run(scenario())


def test_sensitive_input_never_enters_queue():
    api = client()
    engine = AutomaticCompanion(api, AsyncMock())
    engine.schedule(SenderContext("user", "channel"), IDENTITY, source_ref="private",
                    user_text="我的验证码是123456", assistant_text="", umo="private")
    assert not engine._tasks
    api.record_companion_turn.assert_not_awaited()


def test_pause_discards_queued_original_text_only_for_selected_student():
    async def scenario():
        api = client()
        second = {**IDENTITY, "accountId": 2, "bindingId": "binding-b"}
        async def identity(sender):
            return IDENTITY if sender.user_id == "user" else second
        api.me.side_effect = identity
        engine = AutomaticCompanion(api, AsyncMock(return_value='{"memoryActions":[]}'))
        for user, account in (("user", IDENTITY), ("other", second)):
            engine.schedule(SenderContext(user, "channel"), account,
                            source_ref="queued", user_text=TEXT, assistant_text="", umo="private")
        await engine.cancel_account("1")
        await engine.drain()
        assert [call.args[0].user_id for call in api.record_companion_turn.await_args_list] == ["other"]
        assert not engine._owners
    asyncio.run(scenario())


def test_derived_metadata_is_parsed_and_malformed_data_is_ignored():
    assert PersistentMemoryAdapter._metadata('{"canonicalMemoryId":"m-1"}') == {"canonicalMemoryId": "m-1"}
    assert PersistentMemoryAdapter._metadata("broken") == {}
    assert PersistentMemoryAdapter._metadata("[]") == {}
