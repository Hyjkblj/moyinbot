"""A bounded, restartable projection job independent of notification delivery."""

import asyncio
import logging

from app.repositories.student_progress import refresh_progress_batch

logger = logging.getLogger(__name__)


async def run_progress_scheduler(stop: asyncio.Event, interval_seconds: float = 1.0) -> None:
    while not stop.is_set():
        try:
            await asyncio.to_thread(refresh_progress_batch)
        except Exception:
            logger.exception("Student progress batch failed; cursor will be retried")
        try:
            await asyncio.wait_for(stop.wait(), timeout=interval_seconds)
        except TimeoutError:
            pass
