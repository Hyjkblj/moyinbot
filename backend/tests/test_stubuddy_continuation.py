import secrets
import time

from test_bot_integration import TEST_BOT_KEY, _issue, _login, bot_client as _bot_client_fixture

bot_client = _bot_client_fixture

from app.core.extension_state import subject_key
from app.repositories import stubuddy
from app.services.bot_request_auth import create_bot_signature
from app.services.security import create_session


def _wecom_ai_request(client, method, path, payload=None, channel="wecom-main-01", sender="student-1"):
    import json
    body = b"" if payload is None else json.dumps(payload, separators=(",", ":")).encode()
    timestamp = str(int(time.time()))
    nonce = secrets.token_urlsafe(24)
    headers = {
        "X-WeCom-Corp-Id": channel, "X-WeCom-User-Id": sender,
        "X-WeCom-Platform": "wecom_ai_bot", "X-Moyin-Bot-Timestamp": timestamp,
        "X-Moyin-Bot-Nonce": nonce,
        "X-Moyin-Bot-Signature": create_bot_signature(
            method, path, body, channel, sender, "wecom_ai_bot", timestamp, nonce, TEST_BOT_KEY),
    }
    if payload is not None:
        headers["Content-Type"] = "application/json"
    return client.request(method, path, content=body, headers=headers)


def test_web_continuation_requires_opt_in_for_the_current_wecom_binding(bot_client):
    from datetime import UTC, datetime

    _login(bot_client)
    subject = subject_key("student", 1)
    conversation = stubuddy.read_conversation(1)
    bot_client.cookies.set("oa_session", create_session(1))
    assert conversation["continuationEnabled"] is False
    denied = bot_client.post("/api/ai/assist/conversation/control", json={
        "conversationId": conversation["conversationId"], "revision": conversation["revision"],
        "action": "continuation", "continuationEnabled": True,
    })
    assert denied.status_code == 409
    assert denied.json()["detail"] == "请先绑定企业微信并启用个人化"
    started = stubuddy.begin_turn(
        1, conversation["conversationId"], conversation["revision"], "web-origin",
        "我今天有点担心材料流程。", {"kind": "general"}, "",
    )
    stubuddy.finish_turn(
        1, subject, conversation["conversationId"], conversation["revision"], started["lease"],
        {"requestId": "web-origin", "answer": "可以一起看看。", "historyMode": "ordinary"},
        "verification", {},
    )
    bot_client.cookies.delete("oa_session")
    bot_client.cookies.delete("moyin_user_session")
    code = _issue(bot_client)
    binding_response = _wecom_ai_request(
        bot_client, "POST", "/api/bot/bind/consume", {"code": code})
    assert binding_response.status_code == 200, binding_response.text
    binding = binding_response.json()
    bot_client.cookies.set("oa_session", create_session(1))

    path = "/api/bot/student/stubuddy-context?binding_id=" + binding["bindingId"] + "&binding_generation=" + binding["bindingGeneration"]
    bound_conversation = stubuddy.read_conversation(1)
    assert bound_conversation["continuationAllowed"] is True
    assert bound_conversation["continuationEnabled"] is False
    assert stubuddy.continuation_context(1, "web") == []
    assert _wecom_ai_request(bot_client, "GET", path).json() == []
    enabled_response = bot_client.post("/api/ai/assist/conversation/control", json={
        "conversationId": bound_conversation["conversationId"], "revision": bound_conversation["revision"],
        "action": "continuation", "continuationEnabled": True,
    })
    assert enabled_response.status_code == 200, enabled_response.text
    enabled_conversation = enabled_response.json()
    assert enabled_conversation["continuationAllowed"] is True
    assert enabled_conversation["continuationEnabled"] is True
    occurred = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    event = {
        "eventId": "wecom-event-1", "eventType": "chat.preprocessed", "occurredAt": occurred,
        "timeBasis": "collector_observed",
        "source": {"system": "astrbot", "recordId": "receipt-1", "collectorVersion": "moyin-sequence-1", "backfilled": False},
        "actor": {"role": "student"},
        "context": {"receiptId": "receipt-1", "receivedAt": occurred,
                    "messageId": "wecom-message-1", "adapterId": "wecom-adapter"},
        "payload": {"message_str": "企微中讨论的实验报告"},
        "sourceMetadata": {"platform": "wecom_ai_bot", "adapterId": "wecom-adapter", "channelId": "wecom-main-01"},
        "quality": {"coverage": "unverified", "deliveryGuarantee": "adapter_return_is_not_recipient_receipt"},
    }
    sequence_response = _wecom_ai_request(bot_client, "POST", "/api/bot/student/sequence-events", {
        "bindingId": binding["bindingId"], "expectedBoundAt": binding["boundAt"],
        "bindingGeneration": binding["bindingGeneration"], "events": [event],
    })
    assert sequence_response.status_code == 200, sequence_response.text
    assert sequence_response.json()["accepted"] == ["wecom-event-1"]
    direct_context = stubuddy.continuation_context(1, "web")
    assert [item["text"] for item in direct_context] == ["企微中讨论的实验报告"]

    wrong_binding = _wecom_ai_request(
        bot_client, "GET", "/api/bot/student/stubuddy-context?binding_id=other&binding_generation=" + binding["bindingGeneration"],
    )
    assert wrong_binding.status_code == 409
    wecom_first = _wecom_ai_request(bot_client, "GET", path)
    assert wecom_first.status_code == 200 and wecom_first.json() == []
    enabled_turn = stubuddy.begin_turn(
        1, enabled_conversation["conversationId"], enabled_conversation["revision"], "web-after-binding",
        "这个流程现在到哪一步了？", {"kind": "general"}, "",
    )
    stubuddy.finish_turn(
        1, subject, enabled_conversation["conversationId"], enabled_conversation["revision"],
        enabled_turn["lease"],
        {"requestId": "web-after-binding", "answer": "可以查一下。", "historyMode": "ordinary"},
        "verification", {},
    )
    enabled = _wecom_ai_request(bot_client, "GET", path)
    assert enabled.status_code == 200, enabled.text
    assert [item["text"] for item in enabled.json()] == ["这个流程现在到哪一步了？"]

    current = stubuddy.read_conversation(1)
    stubuddy.reset_conversation(
        1, current["conversationId"], current["revision"], "capture", capture_enabled=False,
    )
    capture_disabled = _wecom_ai_request(bot_client, "GET", path)
    assert capture_disabled.status_code == 200
    assert [item["text"] for item in capture_disabled.json()] == ["这个流程现在到哪一步了？"]

    disable = stubuddy.read_conversation(1)
    disabled_response = bot_client.post("/api/ai/assist/conversation/control", json={
        "conversationId": disable["conversationId"], "revision": disable["revision"],
        "action": "continuation", "continuationEnabled": False,
    })
    assert disabled_response.status_code == 200, disabled_response.text
    disabled_again = _wecom_ai_request(bot_client, "GET", path)
    assert disabled_again.status_code == 200 and disabled_again.json() == []
    disabled_conversation = disabled_response.json()
    assert disabled_conversation["continuationAllowed"] is True
    assert disabled_conversation["continuationEnabled"] is False
    assert stubuddy.continuation_context(1, "web") == []

    reopen_response = bot_client.post("/api/ai/assist/conversation/control", json={
        "conversationId": disabled_conversation["conversationId"], "revision": disabled_conversation["revision"],
        "action": "continuation", "continuationEnabled": True,
    })
    assert reopen_response.status_code == 200, reopen_response.text
    reopened = reopen_response.json()
    assert reopened["continuationEnabled"] is True
    assert _wecom_ai_request(bot_client, "GET", path).json() == []
    assert stubuddy.continuation_context(1, "web") == []

    bot_client.cookies.delete("oa_session")
    no_student_cookie = bot_client.get("/api/ai/assist/conversation")
    assert no_student_cookie.status_code == 401
    assert binding["bindingGeneration"]

