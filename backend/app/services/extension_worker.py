"""Replay committed OA events and maintain the local JSON state."""
import asyncio
import logging
from app.core.extension_migration import maintenance
from app.repositories.bot_outbox import ingest_business_events

logger = logging.getLogger(__name__)


async def run_extension_worker(stop: asyncio.Event):
    while not stop.is_set():
        try:
            await asyncio.to_thread(ingest_business_events)
            await asyncio.to_thread(maintenance)
        except Exception:
            logger.exception("JSON extension maintenance deferred; committed events remain replayable")
        try:
            await asyncio.wait_for(stop.wait(), timeout=5)
        except TimeoutError:
            pass
