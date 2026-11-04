"""Check a WeCom AI Bot plugin config and v1 Moyin access without sending a message.

Run inside the AstrBot container with:
    python - < deploy/check_wecom_ai_trial.py
"""

from __future__ import annotations

import asyncio
import json
import sys
import uuid
from pathlib import Path


async def main() -> None:
    data = Path("/AstrBot/data")
    config = json.loads(
        (data / "config/astrbot_plugin_moyin_config.json").read_text("utf-8-sig")
    )
    platforms = json.loads((data / "cmd_config.json").read_text("utf-8-sig")).get(
        "platform", []
    )
    for key in (
        "platform",
        "adapter_id",
        "channel_id",
        "moyin_base_url",
        "notification_worker_enabled",
    ):
        value = config.get(key)
        print(f"{key}: {value}")
    if config.get("platform") != "wecom_ai_bot":
        raise ValueError("Moyin 插件的 platform 必须为 wecom_ai_bot")
    if not config.get("channel_id"):
        raise ValueError("Moyin 插件必须配置 channel_id")
    adapter_id = config.get("adapter_id")
    adapter = next((item for item in platforms if item.get("id") == adapter_id), None)
    if not adapter or adapter.get("type") != "wecom_ai_bot" or not adapter.get("enable"):
        raise ValueError("没有找到已启用的企业微信智能机器人实例，请核对 adapter_id")
    if not adapter.get("unified_webhook_mode", False):
        raise ValueError("企业微信智能机器人必须开启统一 Webhook 模式")
    if config.get("notification_worker_enabled") and config.get("notification_transport") != "wecom_cli":
        raise ValueError("企业微信主动通知必须使用 notification_transport=wecom_cli")
    if config.get("notification_transport") == "wecom_cli":
        for key in ("wecom_cli_path", "wecom_cli_config_dir", "wecom_cli_bot_id"):
            if not config.get(key):
                raise ValueError(f"notification_transport=wecom_cli 时必须配置 {key}")

    sys.path.insert(0, str(data / "plugins"))
    from astrbot_plugin_moyin.client import MoyinApiError, MoyinClient, SenderContext

    client = MoyinClient(config)
    try:
        try:
            await client.me(
                SenderContext(f"preflight-{uuid.uuid4().hex}", client.channel_id)
            )
        except MoyinApiError as exc:
            if not str(exc).startswith("Moyin 请求失败 (403)：聊天账号尚未绑定"):
                raise
            print("WECOM_AI_V1_AUTH_OK: 后端接受企业微信 v1 签名并正确拒绝未绑定身份")
        else:
            raise RuntimeError("随机探测身份意外存在绑定，请检查测试环境")
    finally:
        await client.close()
    print("PREFLIGHT_OK: 企业微信插件配置和服务认证通过；私聊命令仍需真机验证")


if __name__ == "__main__":
    asyncio.run(main())
