"""Per-node-instance cache of rendered answer sheet questions."""

from __future__ import annotations

from app.core.extension_state import command, current_state


def _key(node_instance_id: str) -> str:
    return "answerSheetRender/" + node_instance_id


@command
def read_render(node_instance_id: str) -> dict | None:
    """Return the cached render result for one node instance, or None."""
    tx = current_state()
    value = tx.get(_key(node_instance_id))
    if not isinstance(value, dict):
        return None
    return value


@command
def store_render(node_instance_id: str, status: str, questions: list[dict],
                 unresolved: list[dict] | None = None) -> dict:
    """Persist the computed question set. Idempotent once status is ready."""
    tx = current_state()
    key = _key(node_instance_id)
    existing = tx.get(key)
    if isinstance(existing, dict) and existing.get("status") == "ready":
        return existing
    value = {"status": status, "questions": questions, "unresolved": unresolved or []}
    tx.put(key, value)
    return value
