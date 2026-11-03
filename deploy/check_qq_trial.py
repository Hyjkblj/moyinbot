"""Check a QQ trial config and signed Moyin access without sending QQ messages.

Run inside the AstrBot container: python - < deploy/check_qq_trial.py
"""

import asyncio
import json
import sys
import uuid
from pathlib import Path


async def main() -> None:
    data = Path("/AstrBot/data")
    config = json.loads((data / "config/astrbot_plugin_moyin_config.json").read_text("utf-8-sig"))
    platforms = json.loads((data / "cmd_config.json").read_text("utf-8-sig")).get("platform", [])
    for key in ("platform", "adapter_id", "channel_id", "moyin_base_url", "notification_worker_enabled"):
        print(f"{key}: {config.get(key)}")
    if config.get("platform") != "qq_official":
        raise ValueError("Moyin 插件的 platform 必须为 qq_official")
    adapter_id = config.get("adapter_id")
    adapter = next((item for item in platforms if item.get("id") == adapter_id), None)
    if not adapter or adapter.get("type") != "qq_official" or not adapter.get("enable"):
        raise ValueError("没有找到已启用的 QQ 官方 WebSocket 实例，请核对 adapter_id")
    if not adapter.get("enable_group_c2c") or adapter.get("enable_guild_direct_message", True):
        raise ValueError("首轮必须开启消息列表单聊并关闭频道私聊")

    sys.path.insert(0, str(data / "plugins"))
    from astrbot_plugin_moyin.client import MoyinApiError, MoyinClient, SenderContext

    client = MoyinClient(config)
    try:
        try:
            await client.me(SenderContext(f"preflight-{uuid.uuid4().hex}", client.channel_id))
        except MoyinApiError as exc:
            if not str(exc).startswith("Moyin 请求失败 (403)：聊天账号尚未绑定"):
                raise
            print("QQ_V3_AUTH_OK: 后端接受签名并正确拒绝未绑定身份")
        else:
            raise RuntimeError("随机探测身份意外存在绑定，请检查测试环境")
    finally:
        await client.close()
    print("PREFLIGHT_OK: 配置和服务间认证通过；QQ 连接、收发与 H5 仍需真机验证")


if __name__ == "__main__":
    asyncio.run(main())
