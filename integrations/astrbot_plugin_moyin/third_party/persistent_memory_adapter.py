"""Moyin adapter for the pinned Persistent Memory implementation.

Pinned upstream: ``astrbot_plugin_memory_lancedb`` v0.4.2,
commit ``79498f85cf852f2e0f42fb6ac4ae3ee4c1cbbf14`` (MIT).  The vendored
module supplies LanceDB storage, hybrid vector/BM25 retrieval, recency decay,
reranking and access reinforcement.  This adapter changes only the boundary
that is unsafe for Moyin: every operation receives a deterministic student
scope and unscoped/global rows are rejected.

The adapter is optional.  Moyin's SQLite tables remain canonical and the
LanceDB directory is a rebuildable derived index.  Missing LanceDB or embedding
configuration therefore disables the index without breaking chat or privacy
controls.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any


class PersistentMemoryUnavailable(RuntimeError):
    """Raised when the optional third-party index cannot be initialized."""


def student_scope(channel_id: str, adapter_id: str, account_id: int | str) -> str:
    values = [str(channel_id).strip(), str(adapter_id).strip(), str(account_id).strip()]
    if not all(values) or any("\x00" in value for value in values):
        raise ValueError("memory scope components are invalid")
    # Keep the scope opaque to the model and stable across platform sessions.
    return "moyin:" + ":".join(value.replace(":", "%3A") for value in values)


def _load_pinned_module() -> Any:
    source = Path(__file__).with_name("persistent_memory_lancedb.py")
    spec = importlib.util.spec_from_file_location("moyin_persistent_memory_lancedb", source)
    if spec is None or spec.loader is None:
        raise PersistentMemoryUnavailable("无法加载固定版本的 Persistent Memory 代码")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
    except Exception as exc:  # optional dependency/configuration failure
        raise PersistentMemoryUnavailable(f"Persistent Memory 依赖不可用：{type(exc).__name__}") from exc
    return module


def _strict_store_class(module: Any) -> type:
    upstream = module.LanceMemoryStore

    class StrictScopedLanceMemoryStore(upstream):
        @staticmethod
        def _validate_scope(scope: str) -> str:
            value = str(scope or "").strip()
            if not value.startswith("moyin:"):
                raise ValueError("Moyin memory rows must use a student scope")
            return value

        def _scope_where(self, scopes: list[str]) -> str:
            valid = [self._validate_scope(scope) for scope in scopes if scope]
            if not valid:
                return "1 = 0"
            safe = [f"scope = '{self._escape(scope)}'" for scope in valid]
            # Upstream v0.4.2 includes ``OR scope IS NULL`` here.  That is
            # appropriate for a single-user assistant but would cross student
            # boundaries, so the Moyin subclass intentionally removes it.
            return "(" + " OR ".join(safe) + ")"

        def store(self, entry: Any) -> Any:
            entry["scope"] = self._validate_scope(entry.get("scope"))
            return super().store(entry)

    return StrictScopedLanceMemoryStore


class PersistentMemoryAdapter:
    """Lazy wrapper around the pinned plugin's store and retriever classes."""

    def __init__(self, config: dict[str, Any]) -> None:
        self.config = config
        self._module: Any | None = None
        self._store: Any | None = None
        self._retriever: Any | None = None
        self._embedder: Any | None = None
        self._lock = asyncio.Lock()

    @property
    def enabled(self) -> bool:
        return bool(self.config.get("persistent_memory_enabled", False))

    async def _ensure_ready(self) -> None:
        if self._retriever is not None:
            return
        if not self.enabled:
            raise PersistentMemoryUnavailable("Persistent Memory 索引未启用")
        async with self._lock:
            if self._retriever is not None:
                return
            module = _load_pinned_module()
            api_key = str(self.config.get("persistent_memory_embedding_api_key", "")).strip()
            if not api_key:
                raise PersistentMemoryUnavailable("未配置 Persistent Memory embedding API key")
            model = str(self.config.get("persistent_memory_embedding_model", "text-embedding-3-small"))
            dims = int(self.config.get("persistent_memory_embedding_dimensions", 1536) or 1536)
            db_path = Path(str(self.config.get("persistent_memory_db_path", "")).strip())
            if not db_path.is_absolute():
                raise PersistentMemoryUnavailable("persistent_memory_db_path 必须是绝对路径")
            self._module = module
            self._embedder = module.EmbeddingClient(
                api_key=api_key,
                model=model,
                base_url=str(self.config.get("persistent_memory_embedding_base_url", "https://api.openai.com/v1")),
                dimensions=dims,
                timeout_sec=int(self.config.get("persistent_memory_embedding_timeout_seconds", 30) or 30),
            )
            store_cls = _strict_store_class(module)
            self._store = store_cls(db_path, dims)
            self._retriever = module.MemoryRetriever(
                self._store,
                self._embedder,
                mode="hybrid",
                enable_rerank=False,
                min_score=0.2,
                hard_min_score=0.2,
            )

    async def remember(
        self,
        *,
        scope: str,
        text: str,
        canonical_memory_id: str,
        category: str = "preference",
        importance: float = 0.7,
    ) -> str | None:
        await self._ensure_ready()
        assert self._module and self._store and self._embedder
        vector = await self._embedder.embed_passage(text)
        metadata = json.dumps(
            {"canonicalMemoryId": canonical_memory_id, "source": "moyin.student_memory"},
            ensure_ascii=False,
        )
        entry = self._store.store(
            self._module.OmitMemoryEntry(
                text=text.strip(),
                vector=vector,
                category=category if category in self._module.MEMORY_CATEGORIES else "other",
                scope=scope,
                importance=max(0.0, min(float(importance), 1.0)),
                metadata=metadata,
            )
        )
        return str(entry.id)

    async def recall(self, *, scope: str, query: str, limit: int = 5) -> list[dict[str, Any]]:
        await self._ensure_ready()
        assert self._retriever
        results = await self._retriever.retrieve(query=query, limit=limit, scopes=[scope])
        return [
            {
                "id": item.entry.id,
                "text": item.entry.text,
                "score": item.score,
                "scope": item.entry.scope,
                "metadata": self._metadata(item.entry.metadata),
            }
            for item in results
        ]

    @staticmethod
    def _metadata(value: Any) -> dict[str, Any]:
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except (TypeError, ValueError):
                return {}
        return value if isinstance(value, dict) else {}

    async def forget(self, *, scope: str, index_id: str) -> bool:
        await self._ensure_ready()
        assert self._store
        return bool(self._store.delete(index_id, scopes=[scope]))

    async def forget_canonical(self, *, scope: str, canonical_memory_id: str) -> int:
        """Remove all derived rows linked to one canonical Moyin memory."""
        await self._ensure_ready()
        assert self._store
        removed = 0
        for entry in self._store.list_memories(scopes=[scope], limit=10000):
            try:
                metadata = json.loads(entry.metadata or "{}")
            except (TypeError, ValueError):
                metadata = {}
            if str(metadata.get("canonicalMemoryId")) != str(canonical_memory_id):
                continue
            if self._store.delete(entry.id, scopes=[scope]):
                removed += 1
        return removed

    async def purge_scope(self, *, scope: str) -> int:
        """Drop the rebuildable derived scope when a binding is revoked."""
        await self._ensure_ready()
        assert self._store
        removed = 0
        for entry in self._store.list_memories(scopes=[scope], limit=10000):
            if self._store.delete(entry.id, scopes=[scope]):
                removed += 1
        return removed
