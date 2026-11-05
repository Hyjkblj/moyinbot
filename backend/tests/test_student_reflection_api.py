"""Signed HTTP roundtrip through the same binding boundary used by AstrBot."""

import asyncio
import importlib.util
import sys
from pathlib import Path

import httpx
import pytest

from app.core.config import SuperAdminConfig, settings
from app.core.database import get_connection, initialize_database
from app.main import app
from app.services.bot_integration import create_bind_code


def test_signed_automatic_memory_reflection_rejects_identity_and_evidence_injection(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "database_path", str(tmp_path / "signed-reflection.db"))
    monkeypatch.setattr(settings, "bot_api_key", "reflection-roundtrip-key-of-at-least-32-bytes")
    monkeypatch.setattr(settings, "super_admins", [SuperAdminConfig(name="admin", account="00001", password="Pass1234")])
    initialize_database()
    with get_connection() as connection:
        connection.execute(
            """INSERT INTO student_accounts(id,student_no,name,password_hash,phone,created_at,updated_at)
            VALUES (1,'reflection-student','student','hash','13800138000','2026-11-05','2026-11-05')"""
        )
    code, _ = create_bind_code(account_role="student", account_id=1, created_by_teacher_id=1)
    teacher_code, _ = create_bind_code(account_role="teacher", account_id=1, created_by_teacher_id=1)
    source = Path(__file__).resolve().parents[2] / "integrations/astrbot_plugin_moyin/client.py"
    spec = importlib.util.spec_from_file_location("reflection_http_client", source)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)

    async def scenario():
        client = module.MoyinClient({"moyin_base_url": "https://moyin.test", "bot_api_key": settings.bot_api_key,
                                     "channel_id": "reflection-channel", "platform": "weixin_oc", "adapter_id": "adapter"})
        await client.close()
        client._client = httpx.AsyncClient(base_url="https://moyin.test", transport=httpx.ASGITransport(app=app))
        sender = module.SenderContext("student-user", "reflection-channel")
        other = module.SenderContext("teacher-user", "reflection-channel")
        try:
            with pytest.raises(module.MoyinApiError, match="403"):
                await client._request("GET", "/api/bot/student/companion", sender)
            identity = await client.bind(sender, code)
            await client.bind(other, teacher_code)
            with pytest.raises(module.MoyinApiError, match="403"):
                await client._request("GET", "/api/bot/student/companion", other)
            guard = {"expectedBindingId": identity["bindingId"], "expectedBoundAt": identity["boundAt"]}
            payload = {**guard, "sourceRef": "plain-message", "userText": "我更喜欢分步骤解释。", "assistantText": "我们可以分三步来看。"}
            with pytest.raises(module.MoyinApiError, match="422"):
                await client._request("POST", "/api/bot/student/companion/turns", sender, json={**payload, "accountId": 2})
            with pytest.raises(module.MoyinApiError, match="409"):
                await client._request("POST", "/api/bot/student/companion/turns", sender, json={**payload, "expectedBoundAt": "old-generation"})
            context = await client._request("POST", "/api/bot/student/companion/turns", sender, json=payload)
            turn_id = context["pendingTurnIds"][0]
            reflection = {**guard, "sourceTurnIds": [turn_id], "expectedVersion": context["profile"]["version"],
                          "memoryActions": [{"action": "create", "content": "喜欢分步骤解释", "memoryType": "preference",
                                             "confidence": .96, "evidence": [{"turnId": turn_id, "quote": "我更喜欢分步骤解释"}]}]}
            invalid = {**reflection, "memoryActions": [{**reflection["memoryActions"][0], "evidence": [{"turnId": turn_id, "quote": "助手自己编造"}]}]}
            with pytest.raises(module.MoyinApiError, match="422"):
                await client._request("POST", "/api/bot/student/companion/reflections", sender, json=invalid)
            result = await client._request("POST", "/api/bot/student/companion/reflections", sender, json=reflection)
            assert result["changedMemories"][0]["content"] == "喜欢分步骤解释"
            replay = await client._request("POST", "/api/bot/student/companion/reflections", sender, json=reflection)
            assert replay["duplicate"] is True
            disabled = await client._request("PUT", "/api/bot/student/companion/preferences", sender, json={**guard, "enabled": False})
            assert disabled["memories"] == [] and disabled["profile"]["enabled"] is False
        finally:
            await client.close()

    asyncio.run(scenario())
