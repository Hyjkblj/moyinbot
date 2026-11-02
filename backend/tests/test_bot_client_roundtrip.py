"""Exercise the plugin HTTP client against Moyin's real ASGI routes offline."""

import asyncio
import importlib.util
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx

from app.core.config import SuperAdminConfig, settings
from app.core.database import get_connection, initialize_database
from app.main import app
from app.services.bot_integration import create_bind_code
from app.services.security import hash_password


def test_plugin_client_binding_query_and_sso_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "database_path", str(tmp_path / "roundtrip.db"))
    monkeypatch.setattr(settings, "bot_api_key", "roundtrip-key-with-at-least-thirty-two-bytes")
    monkeypatch.setattr(settings, "bot_public_base_url", "https://moyin.test")
    monkeypatch.setattr(
        settings,
        "super_admins",
        [SuperAdminConfig(name="admin", account="00001", password="Pass1234")],
    )
    initialize_database()
    with get_connection() as connection:
        connection.execute(
            "INSERT INTO student_accounts (id,student_no,name,password_hash,phone,created_at,updated_at) "
            "VALUES (1,'20260001','student',?,'13800138000','2026-10-31','2026-10-31')",
            (hash_password("Pass1234"),),
        )
    code, _ = create_bind_code(account_role="student", account_id=1, created_by_teacher_id=1)
    source = Path(__file__).resolve().parents[2] / "integrations/astrbot_plugin_moyin/client.py"
    spec = importlib.util.spec_from_file_location("moyin_roundtrip_client", source)
    module = importlib.util.module_from_spec(spec)
    # Dataclasses inspect sys.modules when resolving postponed annotations.
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)

    async def scenario():
        client = module.MoyinClient(
            {
                "moyin_base_url": "https://moyin.test",
                "bot_api_key": settings.bot_api_key,
                "channel_id": "roundtrip-channel",
            }
        )
        await client.close()
        client._client = httpx.AsyncClient(
            base_url="https://moyin.test",
            transport=httpx.ASGITransport(app=app),
        )
        sender = module.SenderContext("roundtrip-user", "roundtrip-channel")
        try:
            assert (await client.bind(sender, code))["accountId"] == 1
            assert (await client.me(sender))["role"] == "student"
            assert (await client._request("GET", "/api/bot/me?view=student", sender))[
                "accountId"
            ] == 1
            assert await client.flows(sender) == []
            url = await client.sso_url(sender, "/student")
            token = parse_qs(urlsplit(url).query)["token"][0]
            landing = await client._client.get(url)
            assert landing.status_code == 200
            assert "oa_session" not in landing.cookies
            response = await client._client.post(
                "/api/bot/sso/consume",
                data={"token": token},
                headers={"Origin": "https://moyin.test"},
            )
            assert response.status_code == 303
            assert "oa_session=" in response.headers["set-cookie"]
            assert response.headers["location"] == "/student"
            await client.unbind(sender)
            with get_connection() as connection:
                assert (
                    connection.execute("SELECT status FROM wecom_identity_bindings").fetchone()[0]
                    == "revoked"
                )
        finally:
            await client.close()

    asyncio.run(scenario())
