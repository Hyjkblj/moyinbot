"""Deliver committed unified memory events in bounded owner transactions."""

import json
import logging
from contextlib import closing
from datetime import timedelta

from app.core.config import settings
from app.core.database import get_connection
from app.core.extension_state import StateUnavailable
from app.repositories.unified_memory_owner import record_events
from app.services.security import utc_now

logger = logging.getLogger(__name__)


def dispatch_unified_memory(limit=50):
    if not settings.unified_memory_events:
        return 0
    with closing(get_connection()) as db:
        rows = db.execute(
            """SELECT d.audit_id,d.attempts,a.entity_id,a.after_data,f.publisher_user_id
               FROM unified_memory_event_delivery d JOIN audit_logs a ON a.id=d.audit_id
               LEFT JOIN flows f ON f.id=json_extract(a.after_data,'$.taskId')
               WHERE d.session_ref IS NULL AND d.retry_at<=?
               ORDER BY d.retry_at,d.audit_id LIMIT ?""",
            (utc_now().isoformat(), limit),
        ).fetchall()
    if not rows:
        return 0
    try:
        receipts = record_events([
            {"event": json.loads(row["after_data"]), "publisherId": row["publisher_user_id"]}
            for row in rows
        ])
    except StateUnavailable:
        # The dispatcher wakes again and all committed rows are still pending.
        logger.info("Unified memory delivery is waiting for the JSON owner")
        return 0
    return _acknowledge(rows, receipts)


def _acknowledge(rows, receipts):
    now = utc_now()
    delivered = 0
    with closing(get_connection()) as db, db:
        for row in rows:
            session_ref = receipts.get(row["entity_id"])
            retry_at = "" if session_ref else (
                now + timedelta(seconds=min(5 * 2 ** min(row["attempts"], 6), 300))
            ).isoformat()
            result = db.execute(
                """UPDATE unified_memory_event_delivery
                   SET session_ref=?,retry_at=?,attempts=attempts+1
                   WHERE audit_id=? AND session_ref IS NULL AND attempts=?""",
                (session_ref, retry_at, row["audit_id"], row["attempts"]),
            )
            if session_ref:
                delivered += result.rowcount
    return delivered
