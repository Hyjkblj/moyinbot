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
    "corp_id": "ww-test-corp",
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
            assert request.headers["X-WeCom-Corp-Id"] == "ww-test-corp"
            assert request.headers["X-WeCom-User-Id"] == "test-user"
            assert request.headers["X-WeCom-Platform"] == "wecom_ai_bot"
            canonical = json.dumps(
                [
                    "moyin-bot-v1",
                    request.method,
                    request.url.raw_path.decode("ascii"),
                    hashlib.sha256(request.content).hexdigest(),
                    "ww-test-corp",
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


def test_wecom_ai_configuration_requires_corp_id():
    with pytest.raises(ValueError, match="corp_id"):
        MoyinClient({**WECOM_CONFIG, "corp_id": ""})
