"""Authenticate the complete Bot request and reject persisted nonce replays."""

import hashlib
import hmac
import json
import re
import time

from fastapi import HTTPException, Request

from app.core.config import settings


def create_bot_signature(
    method: str,
    target: str,
    body: bytes,
    corp_id: str,
    user_id: str,
    platform: str,
    timestamp: str,
    nonce: str,
    key: str,
) -> str:
    """Sign method, raw target, body digest and the asserted channel identity.

    Args:
        method: HTTP method.
        target: Exact URL path, including the query string when present.
        body: Exact bytes sent as the HTTP request body.
        corp_id: Bot channel namespace. The legacy parameter/header name is
            retained for compatibility; WeCom AI adapters supply channel_id here.
        user_id: Sender identifier obtained from that adapter.
        platform: Adapter type.
        timestamp: Unix timestamp in seconds, represented as a string.
        nonce: Unique cryptographically random request identifier.
        key: Shared server-side secret.

    Returns:
        A hexadecimal HMAC-SHA256 signature.
    """
    canonical = json.dumps(
        [
            "moyin-bot-v1",
            method.upper(),
            target,
            hashlib.sha256(body).hexdigest(),
            corp_id,
            user_id,
            platform,
            timestamp,
            nonce,
        ],
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode("ascii")
    return hmac.new(key.encode("utf-8"), canonical, hashlib.sha256).hexdigest()


def create_bot_signature_v2(
    method: str,
    target: str,
    body: bytes,
    channel_id: str,
    user_id: str,
    timestamp: str,
    nonce: str,
    key: str,
) -> str:
    """Create the compact signature used by personal WeChat integrations.

    Args:
        method: HTTP method.
        target: Exact URL path, including the query string when present.
        body: Exact bytes sent as the HTTP request body.
        channel_id: Stable Moyin channel identifier for the Bot instance.
        user_id: External user identifier supplied by AstrBot.
        timestamp: Unix timestamp in seconds, represented as a string.
        nonce: Unique cryptographically random request identifier.
        key: Shared server-side secret.

    Returns:
        A hexadecimal HMAC-SHA256 signature.
    """
    canonical = json.dumps(
        [
            "moyin-bot-v2",
            method.upper(),
            target,
            hashlib.sha256(body).hexdigest(),
            channel_id,
            user_id,
            timestamp,
            nonce,
        ],
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode("ascii")
    return hmac.new(key.encode("utf-8"), canonical, hashlib.sha256).hexdigest()


def create_bot_signature_v3(
    method: str,
    target: str,
    body: bytes,
    channel_id: str,
    user_id: str,
    platform: str,
    timestamp: str,
    nonce: str,
    key: str,
) -> str:
    """Sign the compact channel identity including its platform namespace."""
    canonical = json.dumps(
        [
            "moyin-bot-v3",
            method.upper(),
            target,
            hashlib.sha256(body).hexdigest(),
            channel_id,
            user_id,
            platform,
            timestamp,
            nonce,
        ],
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode("ascii")
    return hmac.new(key.encode("utf-8"), canonical, hashlib.sha256).hexdigest()


async def verify_bot_request(request: Request) -> dict[str, str]:
    """Verify identity, freshness and body integrity before recording a nonce.

    Args:
        request: Incoming service request.

    Returns:
        The authenticated channel and sender identifiers. Legacy enterprise
        fields are also returned internally so existing routes remain compatible.

    Raises:
        HTTPException: When integration is unconfigured, invalid or replayed.
    """
    key = settings.bot_api_key.strip()
    if len(key.encode("utf-8")) < 32:
        raise HTTPException(status_code=503, detail="Moyin Bot 需配置至少 32 字节的服务密钥")
    channel_id = request.headers.get("X-Moyin-Bot-Channel", "")
    v2_user_id = request.headers.get("X-Moyin-Bot-User", "")
    timestamp = request.headers.get("X-Moyin-Bot-Timestamp", "")
    nonce = request.headers.get("X-Moyin-Bot-Nonce", "")
    signature = request.headers.get("X-Moyin-Bot-Signature", "")
    signed_platform = request.headers.get("X-Moyin-Bot-Platform")
    use_v3 = signed_platform is not None
    use_compact = bool(channel_id or v2_user_id or use_v3)
    if use_compact:
        user_id = v2_user_id
        platform = signed_platform if use_v3 else "weixin_oc"
        if (
            not channel_id
            or not user_id
            or platform not in {"weixin_oc", "qq_official"}
            or len(channel_id) > 256
            or len(user_id) > 256
            or any(ord(char) < 32 for char in channel_id + user_id)
            or not re.fullmatch(r"[0-9]{1,12}", timestamp)
            or not re.fullmatch(r"[A-Za-z0-9_-]{16,128}", nonce)
            or not re.fullmatch(r"[a-f0-9]{64}", signature)
        ):
            raise HTTPException(status_code=401, detail="Bot 签名或身份标识无效")
    else:
        corp_id = request.headers.get("X-WeCom-Corp-Id", "")
        user_id = request.headers.get("X-WeCom-User-Id", "")
        platform = request.headers.get("X-WeCom-Platform", "")
        if (
            not corp_id
            or not user_id
            or len(corp_id) > 256
            or len(user_id) > 256
            or platform not in {"wecom", "wecom_ai_bot"}
            or any(ord(char) < 32 for char in corp_id + user_id)
            or not re.fullmatch(r"[0-9]{1,12}", timestamp)
            or not re.fullmatch(r"[A-Za-z0-9_-]{16,128}", nonce)
            or not re.fullmatch(r"[a-f0-9]{64}", signature)
        ):
            raise HTTPException(status_code=401, detail="Bot 签名或身份标识无效")
    now = int(time.time())
    skew = settings.bot_request_clock_skew_seconds
    if abs(now - int(timestamp)) > skew:
        raise HTTPException(status_code=401, detail="Bot 请求已过期，请检查服务器时间")
    limit = 1_048_576 if request.url.path == "/api/bot/student/sequence-events" else settings.bot_request_max_bytes
    if request.url.path in {"/api/bot/documents/parse", "/api/bot/group-flow-tasks"}:
        # This raw-body endpoint has no FastAPI body model that preloads bytes.
        # Bound both declared and streamed length before buffering an upload.
        limit = 50 * 1024 * 1024
        if request.url.path == "/api/bot/group-flow-tasks":
            # The signed multipart envelope adds bounded metadata around the
            # 50 MiB file. The route independently enforces the exact file cap.
            limit += 64 * 1024
        declared = request.headers.get("content-length")
        if declared is not None and (not declared.isdecimal() or int(declared) > limit):
            raise HTTPException(status_code=413, detail="Bot 请求内容过大")
        buffered = bytearray()
        async for chunk in request.stream():
            if len(buffered) + len(chunk) > limit:
                raise HTTPException(status_code=413, detail="Bot 请求内容过大")
            buffered.extend(chunk)
        body = bytes(buffered)
        request._body = body
    else:
        body = await request.body()
        if len(body) > limit:
            raise HTTPException(status_code=413, detail="Bot 请求内容过大")
    try:
        raw_path = request.scope.get("raw_path") or request.url.path.encode("ascii")
        target = raw_path.decode("ascii")
        query = request.scope.get("query_string", b"")
        if query:
            target += "?" + query.decode("ascii")
    except UnicodeError as exc:
        raise HTTPException(status_code=400, detail="Bot 请求路径编码无效") from exc
    if use_v3:
        expected = create_bot_signature_v3(
            request.method,
            target,
            body,
            channel_id,
            user_id,
            platform,
            timestamp,
            nonce,
            key,
        )
    elif use_compact:
        expected = create_bot_signature_v2(
            request.method,
            target,
            body,
            channel_id,
            user_id,
            timestamp,
            nonce,
            key,
        )
    else:
        expected = create_bot_signature(
            request.method,
            target,
            body,
            corp_id,
            user_id,
            platform,
            timestamp,
            nonce,
            key,
        )
    if not hmac.compare_digest(signature, expected):
        raise HTTPException(status_code=401, detail="Bot 请求签名无效")
    nonce_hash = hashlib.sha256(nonce.encode("ascii")).hexdigest()
    from app.core.extension_state import reserve_nonce
    if not reserve_nonce(nonce_hash, int(timestamp) + skew, now):
        raise HTTPException(status_code=409, detail="Bot 请求已处理，请勿重复发送")
    if use_compact:
        # Keep the internal binding route compatible while the database migrates
        # away from enterprise-WeChat-specific column names.
        return {
            "channelId": channel_id,
            "corpId": channel_id,
            "userId": user_id,
            "platform": platform,
            "protocolVersion": "v3" if use_v3 else "v2",
        }
    return {"corpId": corp_id, "userId": user_id, "platform": platform, "protocolVersion": "v1"}
