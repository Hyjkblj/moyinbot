import asyncio
import importlib
import json
from pathlib import Path

import pytest


def test_schema_upgrade_and_plugin_initialization(tmp_path, monkeypatch):
    moyin_root = Path(__file__).resolve().parents[2]
    monkeypatch.syspath_prepend(str(moyin_root))
    monkeypatch.syspath_prepend(str(moyin_root.parent / "AstrBot"))
    monkeypatch.setenv("ASTRBOT_ROOT", str(tmp_path / "astrbot"))
    config_module = importlib.import_module("astrbot.core.config.astrbot_config")
    schema_path = moyin_root / "integrations/astrbot_plugin_moyin/_conf_schema.json"
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    assert "corp_id" not in schema
    config_path = tmp_path / "moyin_config.json"
    existing = {
        "moyin_base_url": "http://backend:8000",
        "bot_api_key": "test-key-with-at-least-thirty-two-bytes",
        "channel_id": "test-channel",
        "adapter_id": "test-adapter",
    }
    config_path.write_text(json.dumps(existing), encoding="utf-8")

    config = config_module.AstrBotConfig(config_path=str(config_path), schema=schema)

    for key, value in existing.items():
        assert config[key] == value
    assert config["max_memories"] == 24
    assert config["platform"] == "weixin_oc"
    assert config["notification_worker_enabled"] is True
    assert config["notification_worker_id"] == "worker-1"
    assert config["notification_poll_seconds"] == 15
    assert config["notification_claim_limit"] == 20
    assert config["memory_session_enabled"] is True
    assert json.loads(config_path.read_text(encoding="utf-8-sig")) == dict(config)

    plugin_module = importlib.import_module("integrations.astrbot_plugin_moyin.main")

    async def initialize_and_close():
        plugin = plugin_module.Main(context=None, config=config)
        try:
            await plugin.initialize()
            assert plugin.client.channel_id == existing["channel_id"]
            assert plugin.state.path.parent.is_dir()
            assert plugin.notification_worker._task is not None
        finally:
            await plugin.terminate()

    asyncio.run(initialize_and_close())


def test_qq_config_requires_instance_and_initializes_notification_route(tmp_path, monkeypatch):
    moyin_root = Path(__file__).resolve().parents[2]
    monkeypatch.syspath_prepend(str(moyin_root))
    monkeypatch.syspath_prepend(str(moyin_root.parent / "AstrBot"))
    monkeypatch.setenv("ASTRBOT_ROOT", str(tmp_path / "astrbot"))
    module = importlib.import_module("integrations.astrbot_plugin_moyin.main")
    config = {
        "moyin_base_url": "http://backend:8000",
        "bot_api_key": "test-key-with-at-least-thirty-two-bytes",
        "channel_id": "qq-main-01",
        "platform": "qq_official",
    }
    with pytest.raises(ValueError, match="adapter_id"):
        module.Main(context=None, config=config)
    config["adapter_id"] = "moyin-qq-01"

    async def scenario():
        plugin = module.Main(context=None, config=config)
        try:
            await plugin.initialize()
            assert plugin.notification_worker.adapter_id == "moyin-qq-01"
            assert plugin.notification_worker._task is not None
        finally:
            await plugin.terminate()

    asyncio.run(scenario())
