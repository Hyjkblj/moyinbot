"""Capture top-level operations outside SQL locks; never wrap connection helpers."""
from __future__ import annotations

import functools
import inspect
import logging
import uuid
from contextvars import ContextVar

logger = logging.getLogger(__name__)
_auto_approved_submission: ContextVar[str | None] = ContextVar("auto_approved_submission", default=None)


def _resolve_student_id(arguments: dict[str, object]) -> int | None:
    """Resolve the student subject behind legacy and unified task arguments."""
    explicit = arguments.get("student_id")
    if explicit is not None:
        return int(explicit)

    user_id = arguments.get("user_id")
    user_generation = arguments.get("user_generation")
    if not isinstance(user_id, str) or not user_id or not isinstance(user_generation, str) or not user_generation:
        return None

    from app.core.database import get_connection

    node_instance_id = arguments.get("node_instance_id")
    with get_connection() as connection:
        if isinstance(node_instance_id, str) and node_instance_id:
            row = connection.execute(
                """
                SELECT i.student_account_id
                FROM node_instances n
                JOIN flow_instances i ON i.id = n.flow_instance_id
                JOIN flow_roster_entries r ON r.id = i.assignment_id
                JOIN student_accounts a ON a.id = i.student_account_id
                WHERE n.id = ?
                  AND i.receiver_user_id = ? AND i.receiver_user_generation = ?
                  AND r.status = 'active' AND r.binding_state = 'bound'
                  AND r.receiver_user_id = i.receiver_user_id
                  AND r.receiver_user_generation = i.receiver_user_generation
                  AND a.status = 'active' AND a.account_kind = 'normal'
                  AND a.user_id = ? AND a.user_generation = ?
                """,
                (node_instance_id, user_id, user_generation, user_id, user_generation),
            ).fetchone()
        else:
            row = connection.execute(
                """
                SELECT id AS student_account_id
                FROM student_accounts
                WHERE user_id = ? AND user_generation = ?
                  AND status = 'active' AND account_kind = 'normal'
                """,
                (user_id, user_generation),
            ).fetchone()
    return int(row["student_account_id"]) if row is not None else None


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
        student_id = _resolve_student_id(arguments)
        if student_id is None:
            # Unified teacher receivers have no student Memory Session.
            return function(*args, **kwargs)
        arguments["student_id"] = student_id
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
