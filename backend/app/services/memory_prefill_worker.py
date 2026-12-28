"""Background worker that prepares memory-backed forms without client requests."""

from __future__ import annotations

import asyncio
import logging

from app.repositories import memory_prefill_jobs

logger = logging.getLogger(__name__)
POLL_SECONDS = 1
RETRY_LIMIT = 3
PREFILL_WORKERS = 4


async def run_one_memory_prefill_job(*, stop: asyncio.Event | None = None) -> bool:
    job = await asyncio.to_thread(memory_prefill_jobs.claim_next)
    if job is None:
        return False
    if stop is not None and stop.is_set():
        await asyncio.to_thread(memory_prefill_jobs.finish, job, "queued")
        return True

    try:
        from app.services.memory_consistency_runner import prefill_form

        if job.get("user_id") and job.get("user_generation"):
            from app.services.memory_consistency_runner import prefill_form_user

            await prefill_form_user(
                job["node_instance_id"], job["user_id"], job["user_generation"],
                job.get("assignment_revision"),
            )
        else:
            await prefill_form(job["node_instance_id"], int(job["student_account_id"]))
        await asyncio.to_thread(memory_prefill_jobs.finish, job, "completed")
    except asyncio.CancelledError:
        await asyncio.to_thread(memory_prefill_jobs.finish, job, "queued")
        raise
    except Exception as error:
        status = "queued" if int(job["attempts"]) < RETRY_LIMIT else "failed"
        await asyncio.to_thread(memory_prefill_jobs.finish, job, status)
        logger.warning("Student memory prefill job deferred (%s)", type(error).__name__)
    return True


async def run_memory_prefill_worker(stop: asyncio.Event) -> None:
    while not stop.is_set():
        try:
            did_work = await run_one_memory_prefill_job(stop=stop)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            logger.warning("Student memory prefill pass deferred (%s)", type(error).__name__)
            did_work = False
        if not did_work:
            try:
                await asyncio.wait_for(stop.wait(), timeout=POLL_SECONDS)
            except TimeoutError:
                pass
