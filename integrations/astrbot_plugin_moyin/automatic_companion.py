"""Non-blocking, bounded reflection over canonical student conversation turns."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

from .client import MoyinApiError, MoyinClient, SenderContext, canonical_user_key
from .companion_reflection import parse_reflection, reflection_prompt
from .student_state import _contains_sensitive
from .third_party.persistent_memory_adapter import PersistentMemoryUnavailable


class AutomaticCompanion:
    def __init__(
        self,
        client: MoyinClient,
        generate: Callable[[str, str], Awaitable[str]],
        *,
        memory_index: Any = None,
        report_error: Callable[[str], None] | None = None,
    ) -> None:
        self.client, self.generate, self.memory_index = client, generate, memory_index
        self.report_error = report_error or (lambda _: None)
        self._tasks: set[asyncio.Task] = set()
        self._owners: dict[asyncio.Task, str] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._semaphore = asyncio.Semaphore(4)
        self._closed = False

    def schedule(
        self, sender: SenderContext, identity: dict[str, Any], *,
        source_ref: str, user_text: str, assistant_text: str, umo: str,
    ) -> None:
        if self._closed or not user_text.strip() or _contains_sensitive(user_text):
            return
        if not all(identity.get(field) for field in ("bindingId", "boundAt", "bindingGeneration")):
            return
        try:
            owner = canonical_user_key(identity)
        except ValueError:
            return
        if len(self._tasks) >= 64:
            self.report_error("自动整理队列已满")
            return
        task = asyncio.create_task(self._capture(
            sender, dict(identity), source_ref, user_text[:4000],
            "" if _contains_sensitive(assistant_text) else assistant_text[:4000], umo,
        ))
        self._tasks.add(task)
        self._owners[task] = owner
        task.add_done_callback(self._complete)

    def _complete(self, task: asyncio.Task) -> None:
        self._tasks.discard(task)
        self._owners.pop(task, None)
        if not task.cancelled() and (exc := task.exception()) is not None:
            # Never log personal text, model output, HTTP payloads or secrets.
            self.report_error(type(exc).__name__)

    async def _capture(
        self, sender: SenderContext, identity: dict[str, Any], source_ref: str,
        user_text: str, assistant_text: str, umo: str,
    ) -> None:
        key = canonical_user_key(identity) + ":" + str(identity["bindingId"]) + ":" + str(identity["bindingGeneration"])
        lock = self._locks.setdefault(key, asyncio.Lock())
        try:
            async with lock, self._semaphore:
                current = await self.client.me(sender)
                if not isinstance(current, dict) or any(current.get(k) != identity.get(k) for k in (
                        "moyinUserId", "moyinUserGeneration", "role", "accountId",
                        "bindingId", "boundAt", "bindingGeneration")):
                    return
                context = await self.client.record_companion_turn(
                    sender, source_ref=source_ref, user_text=user_text,
                    assistant_text=assistant_text, binding_id=str(identity["bindingId"]),
                    bound_at=str(identity["boundAt"]),
                )
                if any(context.get(field) != identity.get(field) for field in (
                        "moyinUserId", "moyinUserGeneration", "bindingId", "boundAt", "bindingGeneration")):
                    return
                if not context.get("profile", {}).get("enabled", True):
                    return
                for attempt in range(2):
                    if not context.get("pendingTurnIds"):
                        return
                    text = await asyncio.wait_for(self.generate(reflection_prompt(context), umo), timeout=45)
                    plan = parse_reflection(text, context)
                    try:
                        result = await self.client.apply_companion_reflection(
                            sender, plan, binding_id=str(identity["bindingId"]),
                            bound_at=str(identity["boundAt"]),
                        )
                    except MoyinApiError:
                        if attempt:
                            raise
                        # A concurrent replica or a preference change may have
                        # advanced the version. Re-read canonical state once.
                        context = await self.client.companion_context(sender)
                        if (
                            str(context.get("bindingId")) != str(identity["bindingId"])
                            or str(context.get("boundAt")) != str(identity["boundAt"])
                            or context.get("bindingGeneration") != identity["bindingGeneration"]
                            or not context.get("profile", {}).get("enabled", True)
                        ):
                            return
                        continue
                    await self._sync_index(identity, result)
                    return
        finally:
            # No unbounded registry of students/locks in a long-running bot.
            if not lock.locked() and not getattr(lock, "_waiters", None):
                self._locks.pop(key, None)

    async def _sync_index(self, identity: dict[str, Any], result: dict[str, Any]) -> None:
        index = self.memory_index
        if index is None or not index.enabled:
            return
        from .third_party.persistent_memory_adapter import student_scope

        scope = student_scope(
            self.client.channel_id, self.client.adapter_id or self.client.platform,
            canonical_user_key(identity),
        )
        changed = result.get("changedMemories", [])
        invalidated = set(result.get("invalidatedMemoryIds", [])) | {str(m["id"]) for m in changed}
        try:
            for memory_id in invalidated:
                await index.forget_canonical(scope=scope, canonical_memory_id=memory_id)
            for memory in changed:
                if (memory.get("status") == "active"
                        and memory.get("consentScope", "assistant_context") == "assistant_context"):
                    await index.remember(
                        scope=scope, text=str(memory["content"]),
                        canonical_memory_id=str(memory["id"]),
                        category=str(memory.get("memoryType", "other")),
                    )
        except (PersistentMemoryUnavailable, ValueError, OSError):
            self.report_error("可选派生索引同步失败，主库已提交")

    async def drain(self) -> None:
        """Wait for queued work (used by offline validation, never by chat)."""
        while self._tasks:
            await asyncio.gather(*tuple(self._tasks), return_exceptions=True)

    async def cancel_account(self, account_id: str) -> None:
        """Discard queued text as soon as this student pauses or forgets."""
        tasks = tuple(task for task in self._tasks if self._owners.get(task) == account_id)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def close(self) -> None:
        self._closed = True
        tasks = tuple(self._tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._locks.clear()
