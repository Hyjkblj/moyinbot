"""Independent, bounded DeepSeek-compatible Chat transport; no business tools."""
import asyncio
import json
from urllib.parse import urlsplit

import httpx

from app.core.config import settings


class AssistantProviderError(RuntimeError):
    def __init__(self, message: str, status: int = 502):
        super().__init__(message)
        self.status = status


def configured() -> bool:
    return bool(settings.assistant_chat_enabled and settings.assistant_chat_api_key.strip()
                and settings.assistant_chat_model.strip())


async def complete(messages: list[dict]) -> dict:
    base = settings.assistant_chat_base_url.strip().rstrip("/")
    parsed = urlsplit(base)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
            or parsed.query or parsed.fragment or len(settings.assistant_chat_model) > 200):
        raise AssistantProviderError("Chat 模型配置无效，请联系管理员", 503)
    try:
        async with asyncio.timeout(settings.assistant_chat_timeout_seconds):
            async with httpx.AsyncClient(
                timeout=settings.assistant_chat_timeout_seconds, follow_redirects=False,
            ) as client, client.stream(
                "POST", base + "/chat/completions",
                headers={"Authorization": "Bearer " + settings.assistant_chat_api_key,
                         "Content-Type": "application/json"},
                json={"model": settings.assistant_chat_model, "messages": messages,
                      "max_tokens": settings.assistant_chat_max_output_tokens,
                      "thinking": {"type": "disabled"},
                      "stream": False},
            ) as response:
                if response.status_code == 429:
                    raise AssistantProviderError("模型服务繁忙，请稍后重试", 429)
                if response.status_code != 200:
                    raise AssistantProviderError("模型服务暂不可用，请稍后重试")
                data = bytearray()
                async for chunk in response.aiter_bytes():
                    data.extend(chunk)
                    if len(data) > 262144:
                        raise AssistantProviderError("模型响应超出大小限制")
        text = json.loads(data)["choices"][0]["message"]["content"]
        if not isinstance(text, str) or len(text) > 12000:
            raise ValueError()
        text = text.strip()
        if text.startswith("```json") and text.endswith("```"):
            text = text[7:-3].strip()
        result = json.loads(text)
        if (not isinstance(result, dict) or set(result) - {"answer", "citationIds", "actionIds"}
                or not isinstance(result.get("answer"), str) or not result["answer"].strip()
                or len(result["answer"]) > 4000):
            raise ValueError()
        for name in ("citationIds", "actionIds"):
            if (not isinstance(result.get(name), list) or len(result[name]) > 24
                    or any(not isinstance(value, str) for value in result[name])):
                raise ValueError()
        return result
    except (TimeoutError, httpx.TimeoutException):
        raise AssistantProviderError("模型请求超时，请稍后重试", 504) from None
    except httpx.HTTPError:
        raise AssistantProviderError("模型连接失败，请稍后重试") from None
    except (ValueError, KeyError, TypeError, IndexError, UnicodeDecodeError):
        raise AssistantProviderError("模型返回格式无效，请稍后重试") from None
