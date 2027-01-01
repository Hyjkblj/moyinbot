"""Run the real plugin Worker against the isolated API over a Unix socket.

Only the final transport is captured. Nothing is sent to an external user.
Run with the existing AstrBot interpreter and its source on PYTHONPATH.
"""
import argparse
import asyncio
import json
import os
import time
from pathlib import Path


async def run(root, report):
    import httpx

    from integrations.astrbot_plugin_moyin.client import MoyinClient
    from integrations.astrbot_plugin_moyin.notification_worker import NotificationWorker

    deadline = time.monotonic() + 120
    config_path = root / "private-bot-config.json"
    while not config_path.exists() and time.monotonic() < deadline:
        await asyncio.sleep(0.5)
    private = json.loads(config_path.read_text())
    assert Path(private["socket"]).parent == root
    client = MoyinClient({"moyin_base_url": "http://acceptance.invalid", "bot_api_key": private["key"],
                          "channel_id": "qa-acceptance", "platform": "wecom_ai_bot", "adapter_id": "qa",
                          "notification_worker_id": "qa-real-worker"})
    await client._client.aclose()
    requests = []

    async def observed(response):
        requests.append({"action": response.request.url.path.rsplit("/", 1)[-1], "status": response.status_code})

    client._client = httpx.AsyncClient(base_url=client.base_url, transport=httpx.AsyncHTTPTransport(uds=private["socket"]),
                                       event_hooks={"response": [observed]}, timeout=20)
    sent = []

    async def capture(event, text):
        assert event["userId"] == "synthetic-receiver" and event["platform"] == "wecom_ai_bot"
        assert event["eventType"] == "published" and event["moyinUserId"] and event["moyinUserGeneration"]
        assert "模拟个人信息收集" in text
        sent.append(True)
        return True

    worker = NotificationWorker(client, send_event=capture)
    try:
        events = []
        while not events and time.monotonic() < deadline:
            events = await client.claim_notifications()
            if not events:
                await asyncio.sleep(1)
        assert len(events) == 1, "Publication did not reach signed claim API"
        await worker.deliver(events[0])
        assert len(sent) == 1
        assert {"action": "validate", "status": 200} in requests
        assert {"action": "ack", "status": 200} in requests
        assert not await client.claim_notifications(), "Acknowledged event was claimed twice"
        report.update(passed=True, businessEvent="published", signedClaimValidateAck=True,
                      deliveryCount=len(sent), realPluginWorker=True, externalDelivery=False,
                      transport="captured synthetic recipient; no external send", requests=requests)
    finally:
        await client.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    args = parser.parse_args()
    os.umask(0o077)
    root = args.root.resolve(strict=True)
    report = {"passed": False, "externalDelivery": False}
    try:
        asyncio.run(run(root, report))
    except Exception as error:
        report["errorType"] = type(error).__name__
        raise
    finally:
        fd = os.open(root / "notification-report.json", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as stream:
            json.dump(report, stream, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    main()
