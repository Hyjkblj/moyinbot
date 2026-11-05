"""Hourly logical erasure, including while no student uses the psychology API."""

import asyncio
import logging
import sqlite3
from datetime import UTC, datetime

from app.repositories.psychology import purge_expired

logger = logging.getLogger(__name__)


def cleanup_expired_psychology() -> None:
    purge_expired(datetime.now(UTC).isoformat())


async def run_psychology_retention(stop: asyncio.Event) -> None:
    # Lifespan performs the first sweep before accepting requests.
    while not stop.is_set():
        try:
            await asyncio.wait_for(stop.wait(), timeout=3600)
            return
        except TimeoutError:
            pass
        try:
            await asyncio.to_thread(cleanup_expired_psychology)
        except sqlite3.Error:
            # Do not put database contents, encryption keys or request text in logs.
            logger.error("Psychology retention cleanup failed; retrying next hour")
