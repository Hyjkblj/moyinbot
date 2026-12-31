import asyncio
import hashlib
import hmac
import json

import httpx
import pytest

from integrations.astrbot_plugin_moyin.client import (
    MoyinApiError,
    MoyinClient,
    SenderContext,
)

CONFIG = {
    "moyin_base_url": "https://moyin.test",
    "bot_api_key": "test-key-with-at-least-thirty-two-bytes",
    "channel_id": "test-channel",
}
SENDER = SenderContext("test-user", "test-channel")
WECOM_CONFIG = {
    **CONFIG,
    "platform": "wecom_ai_bot",
    "adapter_id": "moyin-wecom-01",
}


def test_client_signs_actual_request_bytes_and_closes_pool():
    async def scenario():
        client = MoyinClient(CONFIG)
        await client.close()

        def handle(request):
            assert "X-Moyin-Bot-Key" not in request.headers
            canonical = json.dumps(
                [
                    "moyin-bot-v2",
                    request.method,
                    request.url.raw_path.decode("ascii"),
                    hashlib.sha256(request.content).hexdigest(),
                    "test-channel",
                    "test-user",
                    request.headers["X-Moyin-Bot-Timestamp"],
                    request.headers["X-Moyin-Bot-Nonce"],
                ],
                separators=(",", ":"),
                ensure_ascii=True,
            ).encode("ascii")
            expected = hmac.new(
                CONFIG["bot_api_key"].encode(), canonical, hashlib.sha256
            ).hexdigest()
            assert hmac.compare_digest(
                expected, request.headers["X-Moyin-Bot-Signature"]
            )
            return httpx.Response(200, json={"role": "student"})

        client._client = httpx.AsyncClient(
            base_url=CONFIG["moyin_base_url"], transport=httpx.MockTransport(handle)
        )
        assert await client.bind(SENDER, "绑定码") == {"role": "student"}
        await client.close()
        assert client._client.is_closed

    asyncio.run(scenario())


def test_wecom_ai_client_uses_legacy_v1_identity_headers():
    async def scenario():
        client = MoyinClient(WECOM_CONFIG)
        await client.close()

        def handle(request):
            assert "X-Moyin-Bot-Channel" not in request.headers
            assert request.headers["X-WeCom-Corp-Id"] == "test-channel"
            assert request.headers["X-WeCom-User-Id"] == "test-user"
            assert request.headers["X-WeCom-Platform"] == "wecom_ai_bot"
            canonical = json.dumps(
                [
                    "moyin-bot-v1",
                    request.method,
                    request.url.raw_path.decode("ascii"),
                    hashlib.sha256(request.content).hexdigest(),
                    "test-channel",
                    "test-user",
                    "wecom_ai_bot",
                    request.headers["X-Moyin-Bot-Timestamp"],
                    request.headers["X-Moyin-Bot-Nonce"],
                ],
                separators=(",", ":"),
                ensure_ascii=True,
            ).encode("ascii")
            expected = hmac.new(
                WECOM_CONFIG["bot_api_key"].encode(), canonical, hashlib.sha256
            ).hexdigest()
            assert hmac.compare_digest(
                expected, request.headers["X-Moyin-Bot-Signature"]
            )
            return httpx.Response(200, json={"role": "student"})

        client._client = httpx.AsyncClient(
            base_url=WECOM_CONFIG["moyin_base_url"], transport=httpx.MockTransport(handle)
        )
        try:
            assert await client.me(SENDER) == {"role": "student"}
        finally:
            await client.close()

    asyncio.run(scenario())


def test_wecom_client_reads_stubuddy_context_for_bound_student():
    async def scenario():
        client = MoyinClient(WECOM_CONFIG)
        await client.close()

        def handle(request):
            assert request.url.path == "/api/bot/student/stubuddy-context"
            assert request.url.params["binding_id"] == "binding-1"
            assert request.url.params["binding_generation"] == "generation-1"
            return httpx.Response(200, json=[{"id": "event-1", "text": "网页中的问题"}])

        client._client = httpx.AsyncClient(
            base_url=WECOM_CONFIG["moyin_base_url"], transport=httpx.MockTransport(handle)
        )
        try:
            assert await client.stubuddy_context(SENDER, "binding-1", "generation-1") == [
                {"id": "event-1", "text": "网页中的问题"}
            ]
        finally:
            await client.close()

    asyncio.run(scenario())


def test_network_error_is_safe_and_writes_are_not_retried():
    async def scenario():
        client = MoyinClient(CONFIG)
        await client.close()
        calls = []

        def handle(request):
            calls.append(request)
            raise httpx.ConnectError("sensitive internal URL", request=request)

        client._client = httpx.AsyncClient(
            base_url=CONFIG["moyin_base_url"], transport=httpx.MockTransport(handle)
        )
        try:
            with pytest.raises(MoyinApiError, match="暂时无法连接") as error:
                await client.bind(SENDER, "secret-code")
            assert "sensitive" not in str(error.value)
            assert len(calls) == 1
        finally:
            await client.close()

    asyncio.run(scenario())


def test_notification_claim_sends_bounded_limit_in_signed_body():
    async def scenario():
        client = MoyinClient(CONFIG)
        await client.close()

        def handle(request):
            assert request.url.path == "/api/bot/notifications/claim"
            assert request.url.query == b""
            assert json.loads(request.content) == {"limit": 100}
            assert request.headers["X-Moyin-Bot-User"] == "worker:worker-1"
            return httpx.Response(200, json={"events": [{"id": "evt-1"}]})

        client._client = httpx.AsyncClient(
            base_url=CONFIG["moyin_base_url"], transport=httpx.MockTransport(handle)
        )
        try:
            events = await client.claim_notifications(200)
            assert events == [{"id": "evt-1"}]
        finally:
            await client.close()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "field,value",
    [
        ("bot_api_key", "short"),
        ("channel_id", ""),
        ("moyin_base_url", "https://user:pass@moyin.test"),
        ("moyin_base_url", "https://moyin.test/api"),
    ],
)
def test_invalid_configuration_fails_closed(field, value):
    with pytest.raises(ValueError):
        MoyinClient({**CONFIG, field: value})


def test_wecom_ai_configuration_uses_channel_id_without_corp_id():
    client = MoyinClient(WECOM_CONFIG)
    assert client.channel_id == "test-channel"
    asyncio.run(client.close())


def test_group_draft_upload_signs_exact_full_bytes_and_unicode_request_fields():
    async def scenario():
        client = MoyinClient(WECOM_CONFIG)
        await client.close()
        data = b"PK-full-original" * 6000

        def handle(request):
            assert request.url.query == b""
            assert request.headers["content-type"].startswith("multipart/form-data; boundary=")
            assert 'filename="年鉴表填写注意事项.docx"'.encode() in request.content
            assert "24软件3班".encode() in request.content
            assert "先读通知，再收本人文件".encode() in request.content
            assert data in request.content
            assert len(request.content) > len(data)
            canonical = json.dumps([
                "moyin-bot-v1", "POST", request.url.raw_path.decode("ascii"),
                hashlib.sha256(request.content).hexdigest(), "test-channel", "test-user", "wecom_ai_bot",
                request.headers["X-Moyin-Bot-Timestamp"], request.headers["X-Moyin-Bot-Nonce"],
            ], ensure_ascii=True, separators=(",", ":")).encode()
            expected = hmac.new(CONFIG["bot_api_key"].encode(), canonical, hashlib.sha256).hexdigest()
            assert hmac.compare_digest(expected, request.headers["X-Moyin-Bot-Signature"])
            return httpx.Response(202, json={"id": "task", "status": "queued"})
        client._client = httpx.AsyncClient(base_url=CONFIG["moyin_base_url"], transport=httpx.MockTransport(handle))
        try:
            result = await client.create_group_draft(
                SENDER, adapter="adapter", group="group", message_id="platform-message",
                filename="年鉴表填写注意事项.docx", class_name="24软件3班",
                instruction="先读通知，再收本人文件", data=data,
            )
            assert result["status"] == "queued"
        finally:
            await client.close()
    asyncio.run(scenario())
