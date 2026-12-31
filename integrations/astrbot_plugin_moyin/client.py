"""HTTP transport with signed channel identities and a reusable connection pool."""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import time
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import httpx


@dataclass(frozen=True)
class SenderContext:
    user_id: str
    channel_id: str


class MoyinApiError(RuntimeError):
    def __init__(self, message: str, *, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


def canonical_user_key(identity: Mapping[str, Any]) -> str:
    """Local cache/index owner; never collapse credential namespaces or generations."""
    user_id, generation = identity.get("moyinUserId"), identity.get("moyinUserGeneration")
    if (not isinstance(user_id, str) or not user_id.strip()
            or not isinstance(generation, str) or not generation.strip()):
        raise ValueError("当前账号缺少统一用户代次")
    return hashlib.sha256((user_id.strip() + "\0" + generation.strip()).encode("utf-8")).hexdigest()


class MoyinClient:
    def __init__(self, config: Mapping[str, Any]) -> None:
        self.base_url = str(config.get("moyin_base_url", "")).rstrip("/")
        self.api_key = str(config.get("bot_api_key", "")).strip()
        self.channel_id = str(config.get("channel_id", "")).strip()
        self.adapter_id = str(config.get("adapter_id", "")).strip()
        self.platform = str(config.get("platform", "weixin_oc")).strip()
        if self.platform not in {"weixin_oc", "qq_official", "wecom_ai_bot"}:
            raise ValueError("platform 仅支持 weixin_oc、qq_official 或 wecom_ai_bot")
        if self.platform in {"qq_official", "wecom_ai_bot"} and not self.adapter_id:
            raise ValueError(f"{self.platform} 必须配置 AstrBot 适配器 ID (adapter_id)")
        self.notification_worker_id = str(
            config.get("notification_worker_id", "worker-1")
        ).strip() or "worker-1"
        url = httpx.URL(self.base_url)
        if (
            url.scheme not in {"http", "https"}
            or not url.host
            or url.username
            or url.password
            or url.query
            or url.fragment
            or url.path not in {"", "/"}
        ):
            raise ValueError("moyin_base_url 必须为不带路径和凭据的 HTTP(S) 地址")
        if len(self.api_key.encode("utf-8")) < 32:
            raise ValueError("bot_api_key 至少需要 32 字节")
        if not self.channel_id:
            raise ValueError("请配置 channel_id")
        self._client = httpx.AsyncClient(
            base_url=self.base_url,
            timeout=float(config.get("timeout_seconds", 15)),
            follow_redirects=False,
            limits=httpx.Limits(max_connections=10, max_keepalive_connections=5),
        )

    async def close(self) -> None:
        await self._client.aclose()

    async def check_group_draft(self, sender: SenderContext, adapter: str, group: str, class_name: str) -> Any:
        return await self._request("POST", "/api/bot/group-flow-tasks/check", sender,
                                   json={"adapterId": adapter, "groupId": group, "className": class_name})

    async def create_group_draft(self, sender: SenderContext, *, adapter: str, group: str,
                                 message_id: str, filename: str, class_name: str,
                                 instruction: str, data: bytes) -> Any:
        if not data or len(data) > 50 * 1024 * 1024:
            raise MoyinApiError("文档不能为空且不能超过 50 MB")
        return await self._request(
            "POST", "/api/bot/group-flow-tasks", sender,
            data={"adapter_id": adapter, "group_id": group, "message_id": message_id,
                  "class_name": class_name, "instruction": instruction},
            files={"file": (filename, data, "application/octet-stream")}, timeout=60,
        )

    async def group_draft_status(self, sender: SenderContext, task_id: str, adapter: str, group: str) -> Any:
        return await self._request("GET", "/api/bot/group-flow-tasks/" + task_id, sender,
                                   params={"adapter_id": adapter, "group_id": group})

    async def group_draft_tasks(self, sender: SenderContext, adapter: str, group: str) -> Any:
        return await self._request("GET", "/api/bot/group-flow-tasks", sender,
                                   params={"adapter_id": adapter, "group_id": group})

    async def publish_group_draft(self, sender: SenderContext, task_id: str,
                                  adapter: str, group: str) -> Any:
        return await self._request(
            "POST", "/api/bot/group-flow-tasks/" + task_id + "/publish", sender,
            params={"adapter_id": adapter, "group_id": group},
        )

    async def parse_document(self, sender: SenderContext, filename: str, data: bytes) -> Any:
        """Send bounded document bytes to the existing Moyin parser.

        Args:
            sender: Actual sender on the configured WeCom adapter.
            filename: Attachment display name, never a local path.
            data: Decrypted file bytes obtained by the adapter.

        Returns:
            Extracted evidence blocks and the original byte digest.
        """
        if not data or len(data) > 50 * 1024 * 1024:
            raise MoyinApiError("文档不能为空且不能超过 50 MB")
        return await self._request(
            "POST", "/api/bot/documents/parse", sender,
            params={"filename": filename}, content=data,
            headers={"Content-Type": "application/octet-stream"}, timeout=60,
        )

    async def _request(
        self,
        method: str,
        path: str,
        sender: SenderContext,
        **kwargs: Any,
    ) -> Any:
        request = self._client.build_request(method, path, **kwargs)
        # Multipart uploads are represented by a streaming request in HTTPX.
        # Materialize it before hashing so the signature covers the exact bytes
        # that will be sent, just like JSON and raw document requests.
        request.read()
        timestamp = str(int(time.time()))
        nonce = secrets.token_urlsafe(24)
        # HTTPX raw_path already includes the query string.
        target = request.url.raw_path.decode("ascii")
        if self.platform == "wecom_ai_bot":
            fields = [
                "moyin-bot-v1",
                request.method,
                target,
                hashlib.sha256(request.content).hexdigest(),
                self.channel_id,
                sender.user_id,
                self.platform,
                timestamp,
                nonce,
            ]
        else:
            fields = [
                "moyin-bot-v3" if self.platform == "qq_official" else "moyin-bot-v2",
                request.method,
                target,
                hashlib.sha256(request.content).hexdigest(),
                sender.channel_id,
                sender.user_id,
            ]
            if self.platform == "qq_official":
                fields.append(self.platform)
            fields.extend([timestamp, nonce])
        canonical = json.dumps(
            fields,
            separators=(",", ":"),
            ensure_ascii=True,
        ).encode("ascii")
        signature = hmac.new(
            self.api_key.encode("utf-8"), canonical, hashlib.sha256
        ).hexdigest()
        request.headers.update(
            {
                "X-Moyin-Bot-Timestamp": timestamp,
                "X-Moyin-Bot-Nonce": nonce,
                "X-Moyin-Bot-Signature": signature,
            }
        )
        if self.platform == "wecom_ai_bot":
            request.headers.update(
                {
                    # The backend header/database field keeps its legacy name,
                    # but the value is our stable internal channel namespace.
                    "X-WeCom-Corp-Id": self.channel_id,
                    "X-WeCom-User-Id": sender.user_id,
                    "X-WeCom-Platform": self.platform,
                }
            )
        else:
            request.headers.update(
                {
                    "X-Moyin-Bot-Channel": sender.channel_id,
                    "X-Moyin-Bot-User": sender.user_id,
                }
            )
        if self.platform == "qq_official":
            request.headers["X-Moyin-Bot-Platform"] = self.platform
        try:
            response = await self._client.send(request)
        except httpx.RequestError as exc:
            # Network exception strings may contain request URLs or other credentials.
            raise MoyinApiError(
                "暂时无法连接 Moyin，请稍后查询；操作结果以 Moyin 页面为准。"
            ) from exc
        if response.status_code >= 500:
            raise MoyinApiError("Moyin 服务暂时不可用，请稍后重试。")
        if response.status_code >= 400:
            try:
                detail = response.json().get("detail", "请求被拒绝")
            except (ValueError, AttributeError):
                detail = "请求被拒绝"
            if not isinstance(detail, str):
                detail = "请求参数不正确"
            raise MoyinApiError(
                f"Moyin 请求失败 ({response.status_code})：{detail[:300]}",
                status_code=response.status_code,
            )
        if response.is_redirect:
            raise MoyinApiError("Moyin 地址发生重定向，请联系管理员检查插件配置。")
        try:
            return response.json() if response.content else None
        except ValueError as exc:
            raise MoyinApiError("Moyin 返回了无法识别的数据，请联系管理员。") from exc

    async def bind(
        self, sender: SenderContext, code: str, *, request_id: str | None = None,
        binding_id: str | None = None, bound_at: str | None = None,
        expected_unbound: bool | None = None,
    ) -> Any:
        payload: dict[str, Any] = {"code": code}
        if request_id:
            payload["requestId"] = request_id
        if binding_id is not None:
            payload["expectedBindingId"] = binding_id
        if bound_at is not None:
            payload["expectedBoundAt"] = bound_at
        if expected_unbound is not None:
            payload["expectedUnbound"] = expected_unbound
        return await self._request(
            "POST", "/api/bot/bind/consume", sender, json=payload
        )

    async def unbind(
        self, sender: SenderContext, *, request_id: str | None = None,
        binding_id: str | None = None, bound_at: str | None = None,
    ) -> Any:
        payload: dict[str, Any] = {}
        if request_id:
            payload["requestId"] = request_id
        if binding_id:
            payload["expectedBindingId"] = binding_id
        if bound_at:
            payload["expectedBoundAt"] = bound_at
        return await self._request(
            "POST", "/api/bot/unbind", sender, json=payload or None
        )

    async def me(self, sender: SenderContext) -> Any:
        return await self._request("GET", "/api/bot/me", sender)

    async def business_snapshot(self, sender: SenderContext) -> dict[str, Any]:
        """Adapt a single authorized OA read for the bounded chat context."""
        summary = await self.work_summary(sender, limit=8)
        items = [item for item in summary.get("items", []) if isinstance(item, dict)]
        return {
            **{key: summary.get(key) for key in (
                "accountId", "bindingId", "boundAt", "asOf", "source", "timezone",
                "partial", "offset", "limit", "total", "hasMore",
            )},
            "flows": [{
                "flowId": item["flowId"], "name": item["title"], "status": item["state"],
                "publishedAt": item.get("publishedAt"), "lastActiveAt": item.get("lastActiveAt"),
            } for item in items],
            "instances": [{
                "id": item["flowInstanceId"], "flowId": item["flowId"], "name": item["title"],
                "status": item["state"], "lastActiveAt": item.get("lastActiveAt"),
            } for item in items if item.get("flowInstanceId")],
            "progress": [{
                "flowId": item["flowId"], "flowName": item["title"], "asOf": summary.get("asOf"),
                "progressState": item["state"], "completedRequired": item["approvedCount"],
                "totalRequired": item["requiredTotal"], "remainingRequired": item["remainingCount"],
                "submittedPendingCount": item["submittedPendingCount"], "nodes": item.get("nodes", []),
            } for item in items],
        }

    async def progress(self, sender: SenderContext, *, offset: int = 0, limit: int = 50) -> dict[str, Any]:
        bounded_offset = max(0, min(int(offset), 10000))
        bounded_limit = max(1, min(int(limit), 50))
        payload = await self._request(
            "GET", f"/api/bot/student/progress?offset={bounded_offset}&limit={bounded_limit}", sender,
        )
        return payload if isinstance(payload, dict) else {}

    async def work_summary(
        self, sender: SenderContext, *, flow_id: str | None = None,
        offset: int = 0, limit: int = 20, search: str | None = None,
    ) -> dict[str, Any]:
        bounded_offset = max(0, min(int(offset), 10000))
        bounded_limit = max(1, min(int(limit), 50))
        query = f"offset={bounded_offset}&limit={bounded_limit}"
        if flow_id:
            query += "&" + str(httpx.QueryParams({"flowId": flow_id}))
        if search:
            query += "&" + str(httpx.QueryParams({"search": search[:160]}))
        payload = await self._request(
            "GET", f"/api/bot/student/work-summary?{query}", sender
        )
        return payload if isinstance(payload, dict) else {}

    async def flows(self, sender: SenderContext) -> Any:
        return await self._request("GET", "/api/bot/student/flows", sender)

    async def instances(self, sender: SenderContext) -> Any:
        return await self._request("GET", "/api/bot/student/instances", sender)

    async def memories(
        self,
        sender: SenderContext,
        *,
        include_proposed: bool = False,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        """Read canonical student memories from Moyin's signed API."""
        bounded = max(1, min(int(limit), 100))
        payload = await self._request(
            "GET",
            f"/api/bot/student/memories?includeProposed={'true' if include_proposed else 'false'}&limit={bounded}",
            sender,
        )
        return [item for item in payload if isinstance(item, dict)] if isinstance(payload, list) else []

    async def create_memory(
        self,
        sender: SenderContext,
        content: Any,
        *,
        memory_type: str = "preference",
        source_type: str = "explicit_command",
        status: str = "proposed",
    ) -> dict[str, Any]:
        payload = await self._request(
            "POST",
            "/api/bot/student/memories",
            sender,
            json={
                "content": content,
                "memoryType": memory_type,
                "sourceType": source_type,
                "status": status,
            },
        )
        return payload if isinstance(payload, dict) else {}

    async def confirm_memory(self, sender: SenderContext, memory_id: str) -> dict[str, Any]:
        payload = await self._request(
            "POST", f"/api/bot/student/memories/{memory_id}/confirm", sender
        )
        return payload if isinstance(payload, dict) else {}

    async def update_memory(
        self,
        sender: SenderContext,
        memory_id: str,
        content: Any,
        *,
        confidence: float | None = None,
    ) -> dict[str, Any]:
        payload = await self._request(
            "PATCH",
            f"/api/bot/student/memories/{memory_id}",
            sender,
            json={"content": content, "confidence": confidence},
        )
        return payload if isinstance(payload, dict) else {}

    async def forget_memory(self, sender: SenderContext, memory_id: str) -> bool:
        payload = await self._request(
            "DELETE", f"/api/bot/student/memories/{memory_id}", sender
        )
        return bool(isinstance(payload, dict) and payload.get("deleted"))

    async def companion_context(self, sender: SenderContext) -> dict[str, Any]:
        return await self._request("GET", "/api/bot/student/companion", sender)

    async def stubuddy_context(
        self, sender: SenderContext, binding_id: str, binding_generation: str,
    ) -> list[dict[str, Any]]:
        payload = await self._request("GET", "/api/bot/student/stubuddy-context", sender, params={
            "binding_id": binding_id, "binding_generation": binding_generation,
        })
        return [item for item in payload if isinstance(item, dict)] if isinstance(payload, list) else []

    async def record_companion_turn(
        self, sender: SenderContext, *, source_ref: str, user_text: str,
        assistant_text: str, binding_id: str, bound_at: str,
    ) -> dict[str, Any]:
        return await self._request("POST", "/api/bot/student/companion/turns", sender, json={
            "sourceRef": source_ref, "userText": user_text, "assistantText": assistant_text,
            "expectedBindingId": binding_id, "expectedBoundAt": bound_at,
        })

    async def apply_companion_reflection(
        self, sender: SenderContext, plan: dict[str, Any], *, binding_id: str, bound_at: str,
    ) -> dict[str, Any]:
        return await self._request("POST", "/api/bot/student/companion/reflections", sender, json={
            **plan, "expectedBindingId": binding_id, "expectedBoundAt": bound_at,
        })

    async def set_companion_enabled(
        self, sender: SenderContext, enabled: bool, *, binding_id: str, bound_at: str,
    ) -> dict[str, Any]:
        return await self._request("PUT", "/api/bot/student/companion/preferences", sender, json={
            "enabled": enabled, "expectedBindingId": binding_id, "expectedBoundAt": bound_at,
        })

    async def affect_state(self, sender: SenderContext) -> dict[str, Any]:
        payload = await self._request("GET", "/api/bot/student/affect-state", sender)
        return payload if isinstance(payload, dict) else {}

    async def notification_preferences(self, sender: SenderContext) -> list[dict[str, Any]]:
        payload = await self._request(
            "GET", "/api/bot/student/notification-preferences", sender
        )
        return [item for item in payload if isinstance(item, dict)] if isinstance(payload, list) else []

    async def update_notification_preferences(
        self, sender: SenderContext, payload: dict[str, Any]
    ) -> dict[str, Any]:
        result = await self._request(
            "PUT", "/api/bot/student/notification-preferences", sender, json=payload
        )
        return result if isinstance(result, dict) else {}

    async def set_notifications_enabled(
        self, sender: SenderContext, enabled: bool, *, request_id: str,
        binding_id: str, bound_at: str,
    ) -> dict[str, Any]:
        result = await self._request(
            "PATCH", "/api/bot/student/notification-preferences/enabled", sender,
            json={
                "enabled": bool(enabled), "requestId": request_id,
                "expectedBindingId": binding_id, "expectedBoundAt": bound_at,
            },
        )
        return result if isinstance(result, dict) else {}

    async def record_personality_event(
        self,
        account_id: int | None = None,
        *,
        event_type: str,
        source_ref: str,
        reason: dict[str, Any] | None = None,
        user_id: str | None = None,
        user_generation: str | None = None,
    ) -> dict[str, Any]:
        """Record a verified business event using the restricted worker identity."""
        if user_id is not None or user_generation is not None:
            if not user_id or not user_generation or account_id is not None:
                raise ValueError("请只提供完整规范用户身份")
            target = {"userId": user_id, "userGeneration": user_generation}
        elif account_id is not None:
            target = {"accountId": account_id}
        else:
            raise ValueError("缺少事件目标用户身份")
        result = await self._request(
            "POST",
            "/api/bot/personality-events",
            self.notification_sender(),
            json={
                **target,
                "eventType": event_type,
                "sourceRef": source_ref,
                "reason": reason or {},
            },
        )
        return result if isinstance(result, dict) else {}

    async def enter_flow(self, sender: SenderContext, flow_id: str) -> Any:
        return await self._request(
            "POST", f"/api/bot/student/flows/{flow_id}/enter", sender
        )

    async def sso_url(self, sender: SenderContext, redirect_path: str) -> str:
        payload = await self._request(
            "POST",
            "/api/bot/sso-url",
            sender,
            json={"redirectPath": redirect_path},
        )
        return str(payload["url"])

    def notification_sender(self) -> SenderContext:
        """Return the restricted service identity used by the notification worker."""
        return SenderContext(
            user_id=f"worker:{self.notification_worker_id}",
            channel_id=self.channel_id,
        )

    async def operator_student(self, account_id: int | str) -> dict[str, Any]:
        """Return the minimal student display data for the CLI operator."""
        payload = await self._request(
            "GET",
            f"/api/bot/operator/students/{int(account_id)}",
            self.notification_sender(),
        )
        if not isinstance(payload, dict):
            raise MoyinApiError("Moyin 返回的学生信息格式无效")
        return payload

    async def claim_notifications(self, limit: int = 20) -> list[dict[str, Any]]:
        """Claim a batch of pending notifications for this Bot channel."""
        bounded = max(1, min(int(limit), 100))
        payload = await self._request(
            "POST",
            "/api/bot/notifications/claim",
            self.notification_sender(),
            # The backend validates and clamps this value from the JSON body.
            # Keeping it in the signed body also avoids depending on query
            # parameter ordering when computing the v2 request signature.
            json={"limit": bounded},
        )
        if not isinstance(payload, dict):
            return []
        events = payload.get("events", [])
        return [item for item in events if isinstance(item, dict)]

    async def validate_notification(self, event_id: str) -> Any:
        return await self._request("POST", f"/api/bot/notifications/{event_id}/validate",
            self.notification_sender(), json={})

    async def ack_notification(self, event_id: str) -> Any:
        return await self._request(
            "POST",
            f"/api/bot/notifications/{event_id}/ack",
            self.notification_sender(),
            json={},
        )

    async def fail_notification(
        self,
        event_id: str,
        error: str,
        *,
        retryable: bool = True,
    ) -> Any:
        return await self._request(
            "POST",
            f"/api/bot/notifications/{event_id}/fail",
            self.notification_sender(),
            json={"error": error[:500], "retryable": retryable},
        )
