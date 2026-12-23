"""Asynchronously rebuild private student graph snapshots after source changes."""
from __future__ import annotations

import asyncio
import logging

from app.repositories.memory_graph_projection import (
    acknowledge_graph_projection_dirty,
    acknowledge_sql_graph_projection_dirty,
    claim_sql_graph_projection_dirty,
    defer_graph_projection_dirty,
    discover_graph_projection_subjects,
    list_graph_projection_dirty,
    queue_expired_graph_projection_refresh,
    read_graph_bootstrap,
)
from app.repositories.student_memory_graph_cache import remove_abandoned_temporary_files

logger = logging.getLogger(__name__)
POLL_SECONDS = 1.0
REFRESH_SCAN_SECONDS = 5.0


def _account_id(subject: str) -> int:
    role, account, _generation = subject.split(":", 2)
    if role != "student":
        raise ValueError("graph projection marker is not a student")
    return int(account)


async def run_student_memory_graph_worker(stop: asyncio.Event) -> None:
    try:
        await asyncio.to_thread(remove_abandoned_temporary_files)
    except Exception:
        logger.exception("student graph cache cleanup deferred")
    try:
        await asyncio.to_thread(discover_graph_projection_subjects)
    except Exception:
        logger.exception("existing student graph snapshot discovery deferred")
    next_refresh_scan = asyncio.get_running_loop().time()
    sql_retry_after: dict[int, tuple[int, float]] = {}
    while not stop.is_set():
        try:
            now = asyncio.get_running_loop().time()
            if now >= next_refresh_scan:
                await asyncio.to_thread(queue_expired_graph_projection_refresh, 200)
                next_refresh_scan = now + REFRESH_SCAN_SECONDS
            dirty = await asyncio.to_thread(list_graph_projection_dirty, 20)
            sql_candidates = await asyncio.to_thread(claim_sql_graph_projection_dirty, 100)
            sql_dirty = [item for item in sql_candidates
                         if sql_retry_after.get(item["accountId"], (0, 0))[1] <= now][:20]
            sql_pending_subjects = {item["subjectKey"] for item in sql_candidates}
            for marker in sql_dirty:
                if stop.is_set():
                    break
                try:
                    result = await asyncio.to_thread(read_graph_bootstrap, marker["accountId"], True)
                    if (result.get("status") == "ready"
                            and result.get("sourceRevision", {}).get("sqlSourceRevision") == marker["sqlRevision"]):
                        await asyncio.to_thread(
                            acknowledge_sql_graph_projection_dirty,
                            marker["accountId"], marker["sqlRevision"],
                        )
                        source = result["sourceRevision"]
                        await asyncio.to_thread(
                            acknowledge_graph_projection_dirty, marker["subjectKey"],
                            source["ownerSourceRevision"], source["ownerPrivacyFenceRevision"],
                        )
                        sql_retry_after.pop(marker["accountId"], None)
                except Exception:
                    attempts = sql_retry_after.get(marker["accountId"], (0, 0))[0] + 1
                    sql_retry_after[marker["accountId"]] = (
                        min(attempts, 8), asyncio.get_running_loop().time() + min(2 ** min(attempts, 8), 60))
                    logger.warning("student graph SQL snapshot rebuild deferred", exc_info=True)
            for marker in dirty:
                if stop.is_set():
                    break
                if marker["subjectKey"] in sql_pending_subjects:
                    continue
                try:
                    result = await asyncio.to_thread(read_graph_bootstrap, _account_id(marker["subjectKey"]), True)
                    if result.get("status") == "ready":
                        await asyncio.to_thread(
                            acknowledge_graph_projection_dirty,
                            marker["subjectKey"],
                            marker["sourceRevision"],
                            marker["privacyFenceRevision"],
                        )
                except Exception:
                    await asyncio.to_thread(defer_graph_projection_dirty, marker["subjectKey"])
                    logger.warning("student graph snapshot rebuild deferred", exc_info=True)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning("student graph projection worker pass deferred", exc_info=True)
        try:
            await asyncio.wait_for(stop.wait(), timeout=POLL_SECONDS)
        except TimeoutError:
            pass
