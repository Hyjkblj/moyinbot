"""Replay committed OA events and maintain the local JSON state."""
import asyncio
import logging
from app.core.extension_migration import maintenance
from app.repositories.bot_outbox import ingest_business_events
from app.repositories.sequence_sources import reconcile_task_sources, ingest_task_audits, reconcile_private_state
from app.repositories.cognitive_sequence import maintain_archive

logger = logging.getLogger(__name__)


async def run_extension_worker(stop: asyncio.Event):
    while not stop.is_set():
        for operation in (ingest_business_events, maintenance, ingest_task_audits,
                          reconcile_task_sources, reconcile_private_state, maintain_archive):
            try:
                await asyncio.to_thread(operation)
            except Exception:
                logger.exception("JSON extension job deferred (%s); other collectors continue", operation.__name__)
        try:
            await asyncio.wait_for(stop.wait(), timeout=5)
        except TimeoutError:
            pass
