"""Real signed HTTP + persisted state + background engine, using a fake LLM."""

import asyncio
import json
from pathlib import Path

import httpx

from app.core.config import SuperAdminConfig, settings
from app.core.database import get_connection, initialize_database
from app.main import app
from app.services.bot_integration import create_bind_code


def test_automatic_chat_to_memory_affect_and_slow_profile_roundtrip(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2]))
    from integrations.astrbot_plugin_moyin.automatic_companion import AutomaticCompanion
    from integrations.astrbot_plugin_moyin.client import MoyinClient, SenderContext

    monkeypatch.setattr(settings, "database_path", str(tmp_path / "automatic-pipeline.db"))
    monkeypatch.setattr(settings, "bot_api_key", "automatic-pipeline-secret-over-thirty-two-bytes")
    monkeypatch.setattr(settings, "super_admins", [SuperAdminConfig(name="admin", account="00001", password="Pass1234")])
    initialize_database()
    with get_connection() as connection:
        connection.execute(
            "INSERT INTO student_accounts(id,student_no,name,password_hash,phone,created_at,updated_at) "
            "VALUES (1,'pipeline-student','student','hash','13800138000','2026-11-05','2026-11-05')"
        )
    code, _ = create_bind_code(account_role="student", account_id=1, created_by_teacher_id=1)

    async def scenario():
        client = MoyinClient({"moyin_base_url": "https://moyin.test", "bot_api_key": settings.bot_api_key,
                              "channel_id": "pipeline", "adapter_id": "test", "platform": "weixin_oc"})
        await client.close()
        client._client = httpx.AsyncClient(base_url="https://moyin.test", transport=httpx.ASGITransport(app=app))
        sender = SenderContext("student-user", "pipeline")
        identity = await client.bind(sender, code)
        errors, prompts = [], []

        async def generate(prompt, _umo):
            state = json.loads(prompt)
            prompts.append(state)
            turn = state["turns"][-1]
            evidence = [{"turnId": turn["id"], "quote": turn["userText"]}]
            result = {"memoryActions": [], "affect": {"mode": "gentle", "intensity": .3, "evidence": evidence}}
            if len(state["turns"]) == 1:
                result["memoryActions"] = [{"action": "create", "content": "偏好先看步骤",
                    "memoryType": "preference", "confidence": .95, "evidence": evidence}]
            if len(state["turns"]) == 3:
                result["memoryActions"] = [{"action": "update", "memoryId": state["memories"][0]["id"],
                    "content": "偏好用三个步骤解释", "memoryType": "preference", "confidence": .96,
                    "evidence": evidence}]
            if len(state["turns"]) >= 3:
                result["profile"] = {"warmth": .9, "directness": .7, "initiative": .6, "detail": .3,
                    "reason": "多轮反馈倾向更简洁、温暖的分步解释", "evidence": [
                        {"turnId": item["id"], "quote": item["userText"]} for item in state["turns"][:3]]}
            return json.dumps(result, ensure_ascii=False)

        engine = AutomaticCompanion(client, generate, report_error=errors.append)
        try:
            messages = ["我更习惯先看步骤", "这样解释我能跟上", "以后用三个步骤解释就好",
                        "先讲关键点让我没那么紧张", "今天的例子我做出来了", "这种方式对我有帮助"]
            for number, message in enumerate(messages):
                engine.schedule(sender, identity, source_ref=f"normal-{number}", user_text=message,
                                assistant_text="我们继续分步骤看", umo="student-private")
                await engine.drain()
                assert not errors, errors
                current = await client.companion_context(sender)
                assert current["pendingTurnIds"] == []
                if number < 5:
                    assert current["profile"]["warmth"] == .5
            assert len(prompts) == 6
            assert current["memories"][0]["content"] == "偏好用三个步骤解释"
            assert current["memories"][0]["sourceType"] == "chat_extraction"
            assert current["affect"]["mode"] == "gentle"
            assert current["profile"]["warmth"] == .55
            assert current["profile"]["detail"] == .45
            await engine.close()
            initialize_database()
            restored = await client.companion_context(sender)
            assert restored["profile"] == current["profile"]
            assert restored["memories"] == current["memories"]
            await client.set_companion_enabled(sender, False, binding_id=identity["bindingId"], bound_at=identity["boundAt"])
            resumed = AutomaticCompanion(client, generate)
            resumed.schedule(sender, identity, source_ref="after-off", user_text="这轮不再记录",
                             assistant_text="", umo="student-private")
            await resumed.drain()
            assert len(prompts) == 6
            assert (await client.companion_context(sender))["memories"] == []
            await resumed.close()
        finally:
            await engine.close()
            await client.close()

    asyncio.run(scenario())
