"""Durable worker for applying selected Excel memory-fill previews."""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
import sqlite3
from datetime import UTC, datetime, timedelta

from app.core.database import get_connection
from app.core.extension_state import StateUnavailable
from app.services.object_storage import ObjectStorageError
from app.services.security import utc_now_iso

logger = logging.getLogger(__name__)
LEASE_SECONDS = 130
RETRY_LIMIT = 3
POLL_SECONDS = 2


def _claim() -> dict | None:
    now = datetime.now(UTC)
    now_text = now.isoformat()
    lease_until = (now + timedelta(seconds=LEASE_SECONDS)).isoformat()
    token = secrets.token_urlsafe(24)
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            """SELECT * FROM memory_fill_apply_jobs
               WHERE status='queued' OR (status='running' AND lease_until <= ?)
               ORDER BY created_at LIMIT 1""",
            (now_text,),
        ).fetchone()
        if row is None:
            return None
        connection.execute(
            """UPDATE memory_fill_apply_jobs
               SET status='running',lease_token=?,lease_until=?,attempts=attempts+1,updated_at=?
               WHERE id=?""",
            (token, lease_until, now_text, row["id"]),
        )
        job = dict(row)
        job.update(leaseToken=token, attempts=int(row["attempts"]) + 1)
        job["request"] = json.loads(job.pop("request_json"))
        return job


def _finish(job: dict, status: str) -> bool:
    now = utc_now_iso()
    with get_connection() as connection:
        result = connection.execute(
            """UPDATE memory_fill_apply_jobs SET status=?,lease_token=NULL,lease_until=NULL,updated_at=?
               WHERE id=? AND status='running' AND lease_token=?""",
            (status, now, job["id"], job["leaseToken"]),
        )
        return result.rowcount == 1


async def run_one_memory_fill_application(*, stop: asyncio.Event | None = None) -> bool:
    job = await asyncio.to_thread(_claim)
    if job is None:
        return False
    request = job["request"]
    try:
        if stop is not None and stop.is_set():
            await asyncio.to_thread(_finish, job, "queued")
            return True
        from app.services.memory_fill_artifacts import apply_workbook_fill, apply_workbook_fill_user

        if job.get("user_id") and job.get("user_generation"):
            await asyncio.to_thread(
                apply_workbook_fill_user,
                job["node_instance_id"], job["user_id"], job["user_generation"],
                job["operation_id"], request["fillPlanRef"], request["itemRefs"],
            )
        else:
            await asyncio.to_thread(
                apply_workbook_fill,
                job["node_instance_id"], int(job["student_account_id"]),
                job["operation_id"], request["fillPlanRef"], request["itemRefs"],
            )
        await asyncio.to_thread(_finish, job, "completed")
    except Exception as error:
        retryable = isinstance(error, (OSError, ObjectStorageError, StateUnavailable, sqlite3.OperationalError))
        status = "queued" if retryable and job["attempts"] < RETRY_LIMIT else "failed"
        await asyncio.to_thread(_finish, job, status)
        logger.warning("Memory-fill Excel apply deferred (%s)", type(error).__name__)
    return True


async def run_memory_fill_application_worker(stop: asyncio.Event) -> None:
    while not stop.is_set():
        try:
            did_work = await run_one_memory_fill_application(stop=stop)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            logger.warning("Memory-fill Excel apply pass deferred (%s)", type(error).__name__)
            did_work = False
        if not did_work:
            try:
                await asyncio.wait_for(stop.wait(), timeout=POLL_SECONDS)
            except TimeoutError:
                pass
