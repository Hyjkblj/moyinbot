import asyncio
import base64
import importlib
import json
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import httpx
import pytest


@pytest.mark.asyncio
async def test_wecom_adapter_captures_with_signed_binding_and_redacts_commands(
    tmp_path, monkeypatch
):
    moyin_root = Path(__file__).resolve().parents[2]
    monkeypatch.syspath_prepend(str(moyin_root))
    monkeypatch.syspath_prepend(str(moyin_root.parent / "AstrBot"))
    monkeypatch.setenv("ASTRBOT_ROOT", str(tmp_path / "astrbot"))
    plugin_module = importlib.import_module("integrations.astrbot_plugin_moyin.main")
    adapter_module = importlib.import_module(
        "astrbot.core.platform.sources.wecom_ai_bot.wecomai_adapter"
    )
    from astrbot.api.message_components import Plain
    from astrbot.core.message.message_event_result import MessageChain
    from astrbot.core.platform.astr_message_event import Metric

    root = tmp_path / "sessions"
    adapter = adapter_module.WecomAIBotAdapter(
        {
            "id": "wecom-main",
            "port": 0,
            "moyin_memory_session_root": root,
            "encoding_aes_key": base64.b64encode(bytes(32)).decode().rstrip("="),
        },
        {},
        asyncio.Queue(),
    )
    monkeypatch.setattr(Metric, "upload", AsyncMock())
    context = Mock()
    context.get_platform_inst.return_value = adapter
    context.conversation_manager.get_curr_conversation_id = AsyncMock(
        return_value="conv-1"
    )
    plugin = plugin_module.Main(
        context=context,
        config={
            "moyin_base_url": "https://moyin.example.invalid",
            "bot_api_key": "test-key-with-at-least-thirty-two-bytes",
            "platform": "wecom_ai_bot",
            "adapter_id": "wecom-main",
            "channel_id": "wecom-test",
            "memory_session_enabled": True,
            "notification_worker_enabled": False,
        },
    )

    requests = []

    def handle(request):
        requests.append(request)
        sender = request.headers["X-WeCom-User-Id"]
        assert request.method == "GET" and request.url.path == "/api/bot/me"
        assert request.headers["X-WeCom-Corp-Id"] == "wecom-test"
        assert len(request.headers["X-Moyin-Bot-Signature"]) == 64
        assert request.headers["X-WeCom-Platform"] == "wecom_ai_bot"
        if sender == "unbound-user":
            return httpx.Response(403, json={"detail": "unbound"})
        seen = sum(other.headers["X-WeCom-User-Id"] == sender for other in requests)
        return httpx.Response(
            200,
            json={
                "role": "student",
                "accountId": 37,
                "phoneBound": True,
                "platform": "wecom_ai_bot",
                "corpId": "wecom-test",
                "wecomUserId": sender,
                "bindingId": "binding-1",
                "bindingGeneration": "generation-2"
                if sender == "rebound-user" and seen > 1
                else "generation-1",
                "accountGeneration": "account-1",
                "boundAt": "2026-01-01T00:00:00Z",
            },
        )

    await plugin.client._client.aclose()
    plugin.client._client = httpx.AsyncClient(
        transport=httpx.MockTransport(handle), base_url=plugin.client.base_url
    )
    try:
        await plugin.connect_memory_session()
        for index, (sender, text) in enumerate(
            [
                ("bound-user", "我的申请材料已经提交"),
                ("bound-user", "/moyin bind PRIVATETOKEN"),
                ("bound-user", "配对码是 PRIVATEPAIRINGCODE"),
                ("unbound-user", "unbound data"),
                ("rebound-user", "绑定变更前的内容"),
            ]
        ):
            await adapter._handle_queued_message(
                {
                    "message_data": {
                        "chattype": "single",
                        "msgtype": "text",
                        "from": {"userid": sender},
                        "msgid": f"msg-{index}",
                        "text": {"content": text},
                    },
                    "session_id": f"wecom_ai_bot_wecomai_{sender}",
                    "stream_id": f"stream-{index}",
                    "received_at": "2026-11-01T00:00:00Z",
                }
            )
            event = adapter._event_queue.get_nowait()
            await event.send(MessageChain([Plain("已收到")]))
        await adapter.memory_session_capture.aclose()
    finally:
        await plugin.terminate()

    files = list(root.rglob("*.jsonl"))
    assert len(files) == 2
    histories = {
        records[0]["chat"]["peerKey"].split("_")[-1]: records
        for path in files
        if (
            records := [
                json.loads(line)
                for line in path.read_text(encoding="utf-8").split("\n")
                if line
            ]
        )
    }
    records = histories["bound-user"]
    assert records[0]["subject"] == {"userId": "37", "accountGeneration": "account-1"}
    assert [record["payload"]["text"] for record in records[1:]] == [
        "我的申请材料已经提交",
        "已收到",
    ]
    assert [record["sourceRef"]["conversationId"] for record in records[1:]] == [
        "conv-1",
        "conv-1",
    ]
    assert [record["payload"]["text"] for record in histories["rebound-user"][1:]] == [
        "绑定变更前的内容"
    ]
    assert len(requests) == 5
