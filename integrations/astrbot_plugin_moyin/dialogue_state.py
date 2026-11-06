from __future__ import annotations

import copy
import hashlib
import json
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping


def binding_version(identity: Mapping[str, Any] | None) -> str:
    """Derive an opaque version from signed identity data, never user text."""
    if not identity:
        return "unbound"
    values = [str(identity.get(key) or "") for key in ("accountId", "bindingId", "boundAt")]
    return hashlib.sha256(json.dumps(values, separators=(",", ":")).encode()).hexdigest()


@dataclass
class DialogueState:
    binding_version: str = "unbound"
    revision: int = 0
    active_intent: str = ""
    focus_flow_id: str = ""
    candidate_flows: list[dict[str, Any]] = field(default_factory=list)
    pending_slots: dict[str, Any] = field(default_factory=dict)
    pending_confirmation: dict[str, Any] | None = None
    last_business_turn: int = 0
    source_message_id: str = ""
    updated_at: float = 0.0
    expires_at: float = 0.0

    @property
    def candidates(self) -> list[dict[str, Any]]:
        return self.candidate_flows


class DialogueStateStore:
    """Bounded process-local snapshots with synchronous compare-and-swap.

    Call get() before awaiting a model, then commit() with that revision.  The
    lock only protects copying/committing state; it is never held by callers.
    clear() advances the generation so an in-flight classification cannot
    recreate a cancelled or unbound state with its old revision.
    """

    def __init__(
        self,
        *,
        capacity: int = 512,
        ttl_seconds: float = 600,
        max_candidates: int = 8,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if not 1 <= capacity <= 100_000 or not 1 <= ttl_seconds <= 86_400:
            raise ValueError("invalid state capacity or TTL")
        if not 1 <= max_candidates <= 100:
            raise ValueError("invalid candidate limit")
        self.capacity = int(capacity)
        self.ttl_seconds = float(ttl_seconds)
        self.max_candidates = int(max_candidates)
        self._clock = clock
        self._states: OrderedDict[str, DialogueState] = OrderedDict()
        self._revision = 0
        self._lock = threading.Lock()

    def _next_revision(self) -> int:
        self._revision += 1
        return self._revision

    def _prune(self, now: float) -> None:
        for scope, state in tuple(self._states.items()):
            if state.expires_at <= now:
                self._states.pop(scope, None)
        while len(self._states) > self.capacity:
            self._states.popitem(last=False)

    def get(self, scope: str, binding_version: str | None = None) -> DialogueState | None:
        with self._lock:
            now = self._clock()
            self._prune(now)
            state = self._states.get(str(scope))
            if state is None:
                return None
            if binding_version is not None and state.binding_version != binding_version:
                self._states.pop(str(scope), None)
                return None
            self._states.move_to_end(str(scope))
            result = copy.deepcopy(state)
            pending = result.pending_confirmation
            if pending and float(pending.get("expires_at", 0)) <= now:
                result.pending_confirmation = None
            return result

    def begin(self, scope: str, binding_version: str = "unbound") -> DialogueState:
        """Create a versioned reservation, invalidating older in-flight work.

        Begin is called for each incoming user turn, including cancellation.
        A new binding clears old focus and confirmation before returning.
        """
        with self._lock:
            now = self._clock()
            self._prune(now)
            previous = self._states.get(str(scope))
            state = copy.deepcopy(previous) if previous and previous.binding_version == binding_version else DialogueState(binding_version=binding_version)
            state.revision = self._next_revision()
            state.updated_at = now
            # Starting an ordinary turn does not extend an existing business
            # focus or confirmation. A later explicit commit may refresh it.
            if state.expires_at <= now:
                state.expires_at = now + self.ttl_seconds
            if state.pending_confirmation and float(state.pending_confirmation.get("expires_at", 0)) <= now:
                state.pending_confirmation = None
            self._states[str(scope)] = state
            self._states.move_to_end(str(scope))
            self._prune(now)
            return copy.deepcopy(state)

    def commit(self, scope: str, state: DialogueState, expected_revision: int, *, refresh: bool = True) -> DialogueState | None:
        with self._lock:
            now = self._clock()
            self._prune(now)
            current = self._states.get(str(scope))
            if current is None or current.revision != expected_revision or current.binding_version != state.binding_version:
                return None
            result = copy.deepcopy(state)
            result.candidate_flows = result.candidate_flows[: self.max_candidates]
            result.revision = self._next_revision()
            result.updated_at = now
            result.expires_at = now + self.ttl_seconds if refresh else current.expires_at
            if result.pending_confirmation and float(result.pending_confirmation.get("expires_at", 0)) <= now:
                result.pending_confirmation = None
            self._states[str(scope)] = result
            self._states.move_to_end(str(scope))
            return copy.deepcopy(result)

    def put(self, scope: str, state: DialogueState) -> DialogueState:
        """Unconditional synchronous update for deterministic event handlers."""
        with self._lock:
            now = self._clock()
            self._prune(now)
            result = copy.deepcopy(state)
            result.candidate_flows = result.candidate_flows[: self.max_candidates]
            result.revision = self._next_revision()
            result.updated_at = now
            result.expires_at = now + self.ttl_seconds
            self._states[str(scope)] = result
            self._states.move_to_end(str(scope))
            self._prune(now)
            return copy.deepcopy(result)

    def clear(self, scope: str) -> None:
        with self._lock:
            self._states.pop(str(scope), None)
            self._next_revision()

    def clear_all(self) -> None:
        with self._lock:
            self._states.clear()
            self._next_revision()

    def is_current(self, scope: str, revision: int, binding_version: str | None = None) -> bool:
        current = self.get(scope, binding_version)
        return current is not None and current.revision == revision

    def __len__(self) -> int:
        with self._lock:
            self._prune(self._clock())
            return len(self._states)
