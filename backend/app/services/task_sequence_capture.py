"""Capture top-level operations outside SQL locks; never wrap connection helpers."""
from __future__ import annotations

import functools
import inspect
import logging
import uuid
from contextvars import ContextVar

logger = logging.getLogger(__name__)
_auto_approved_submission: ContextVar[str | None] = ContextVar("auto_approved_submission", default=None)


def note_automatic_approval(submission_id: str) -> None:
    _auto_approved_submission.set(submission_id)


def capture_roster_changes(flow_id, teacher_id, operation_id, changes):
    """Run after SQL commit. Each IPC call contains one roster row, never a class."""
    from app.repositories.sequence_sources import append_roster_change
    for index, change in enumerate(changes):
        try:
            append_roster_change(flow_id, teacher_id, operation_id + ":" + str(index), change)
        except Exception:
            logger.exception("Roster SQL committed; JSON change unavailable (%s:%s)", operation_id, index)


def capture_task_operation(function):
    signature = inspect.signature(function)

    @functools.wraps(function)
    def wrapped(*args, **kwargs):
        from app.repositories.sequence_sources import begin_operation, finish_operation
        arguments = dict(signature.bind(*args, **kwargs).arguments)
        token = None
        operation_id = uuid.uuid4().hex
        try:
            token = begin_operation(function.__name__, operation_id, arguments)
        except Exception:
            # Don't log arguments, private contents or credentials.
            logger.exception("Task archive request unavailable; reconciliation required (%s)", operation_id)
        capture_token = _auto_approved_submission.set(None)
        try:
            try:
                result = function(*args, **kwargs)
            except BaseException as exc:
                if token:
                    try:
                        finish_operation(token, "failed", {"errorType": type(exc).__name__,
                            "fieldErrors": getattr(exc, "field_errors", None)})
                    except Exception:
                        logger.exception("Task archive outcome unknown (%s)", operation_id)
                raise
            if token:
                try:
                    submission_id = _auto_approved_submission.get()
                    finish_operation(token, "completed", result, automatic_approval_id=submission_id)
                except Exception:
                    logger.exception("Task SQL committed; JSON outcome unknown (%s)", operation_id)
            return result
        finally:
            _auto_approved_submission.reset(capture_token)
    return wrapped
