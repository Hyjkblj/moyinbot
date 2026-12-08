from app.core.extension_state import subject_key
from app.repositories import stubuddy
from app.repositories.memory_agent_queries import chat_directory_key, chat_peer
from app.services.bot_request_auth import create_bot_signature
from app.services.security import create_session
from test_bot_integration import TEST_BOT_KEY, _issue, _login, bot_client
import secrets
import time
import pytest


@pytest.fixture(autouse=True)
def memory_session_adapter(monkeypatch, tmp_path):
    monkeypatch.setenv("MOYIN_MEMORY_CHAT_PLATFORM_ID", "wecom-adapter")
    monkeypatch.setenv("MOYIN_MEMORY_CHAT_ROOT", str(tmp_path / "astrbot-sessions"))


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


def test_web_continuation_requires_student_consent_and_current_wecom_binding(bot_client, monkeypatch, tmp_path):
    import json
    from datetime import UTC, datetime

    root = tmp_path / "astrbot-sessions"
    _login(bot_client)
    code = _issue(bot_client)
    binding_response = _wecom_ai_request(
        bot_client, "POST", "/api/bot/bind/consume", {"code": code})
    assert binding_response.status_code == 200, binding_response.text
    binding = binding_response.json()
    subject = subject_key("student", 1)
    conversation = stubuddy.read_conversation(1)
    started = stubuddy.begin_turn(
        1, conversation["conversationId"], conversation["revision"], "web-origin",
        "我今天有点担心材料流程。", {"kind": "general"}, "",
    )
    stubuddy.finish_turn(
        1, subject, conversation["conversationId"], conversation["revision"], started["lease"],
        {"requestId": "web-origin", "answer": "可以一起看看。", "historyMode": "ordinary"},
        "verification", {},
    )
    bot_client.cookies.set("oa_session", create_session(1))

    path = "/api/bot/student/stubuddy-context?adapter_id=wecom-adapter&binding_id=" + binding["bindingId"] + "&binding_generation=" + binding["bindingGeneration"]
    disabled = _wecom_ai_request(bot_client, "GET", path)
    assert disabled.status_code == 200 and disabled.json() == []

    current = stubuddy.read_conversation(1)
    assert current["continuationAllowed"], current
    stubuddy.reset_conversation(
        1, current["conversationId"], current["revision"], "continuation",
        continuation_enabled=True,
    )
    enabled_conversation = stubuddy.read_conversation(1)
    assert enabled_conversation["continuationEnabled"] is True
    owner = {"userId": "1", "accountGeneration": binding["accountGeneration"]}
    chat = {
        "bindingId": binding["bindingId"], "bindingGeneration": binding["bindingGeneration"],
        "platformId": "wecom-adapter", "messageType": "FriendMessage",
        "peerKey": chat_peer("wecom-adapter", "student-1"),
    }
    directory = root / "chat" / chat_directory_key(owner, chat)
    directory.mkdir(parents=True)
    occurred = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    session_id = "a" * 64
    meta = {
        "recordType": "session_meta", "schemaVersion": 1, "sessionType": "astrbot_chat",
        "sessionId": session_id, "subject": owner, "purpose": "student_assistant",
        "status": "active", "createdAt": occurred, "allowedUses": ["memory_extraction", "student_assistant"],
        "chat": chat,
    }
    event = {
        "recordType": "session_event", "schemaVersion": 1, "sessionType": "astrbot_chat",
        "sessionId": session_id, "sessionSeq": 1, "eventId": "wecom-event-1",
        "eventType": "chat.user_message", "actor": "student", "occurredAt": occurred,
        "allowedUses": ["memory_extraction", "student_assistant"],
        "quality": {"sourceConfirmed": True, "time": "source"},
        "sourceRef": {"system": "astrbot", **chat, "messageId": "wecom-message-1"},
        "payload": {"text": "企微中讨论的实验报告"},
    }
    (directory / f"{session_id}.jsonl").write_text(
        json.dumps(meta, ensure_ascii=False) + "\n" + json.dumps(event, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    assert stubuddy._astrbot_events(subject, {
        "bindingId": binding["bindingId"], "bindingGeneration": binding["bindingGeneration"],
        "adapterId": "wecom-adapter",
    }, {"externalUserId": "student-1"})
    direct_context = stubuddy.continuation_context(1, "web")
    assert [item["text"] for item in direct_context] == ["企微中讨论的实验报告"]
    wecom_first = _wecom_ai_request(bot_client, "GET", path)
    assert wecom_first.status_code == 200 and wecom_first.json() == []
    enabled_turn = stubuddy.begin_turn(
        1, enabled_conversation["conversationId"], enabled_conversation["revision"], "web-after-consent",
        "这个流程现在到哪一步了？", {"kind": "general"}, "",
    )
    stubuddy.finish_turn(
        1, subject, enabled_conversation["conversationId"], enabled_conversation["revision"],
        enabled_turn["lease"],
        {"requestId": "web-after-consent", "answer": "可以查一下。", "historyMode": "ordinary"},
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

    wrong_adapter = _wecom_ai_request(
        bot_client, "GET", "/api/bot/student/stubuddy-context?adapter_id=another-adapter&binding_id=" + binding["bindingId"] + "&binding_generation=" + binding["bindingGeneration"])
    assert wrong_adapter.status_code == 200 and wrong_adapter.json() == []

    disable = stubuddy.read_conversation(1)
    stubuddy.reset_conversation(1, disable["conversationId"], disable["revision"], "clear")
    cleared = _wecom_ai_request(bot_client, "GET", path)
    assert cleared.status_code == 200 and cleared.json() == []

    disable = stubuddy.read_conversation(1)
    stubuddy.reset_conversation(
        1, disable["conversationId"], disable["revision"], "continuation",
        continuation_enabled=False,
    )
    disabled_again = _wecom_ai_request(bot_client, "GET", path)
    assert disabled_again.status_code == 200 and disabled_again.json() == []

    bot_client.cookies.delete("oa_session")
    no_student_cookie = bot_client.get("/api/ai/assist/conversation")
    assert no_student_cookie.status_code == 401
    assert binding["bindingGeneration"]

