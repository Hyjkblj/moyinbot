"""Replay committed OA events and maintain the local JSON state."""
import asyncio
import logging

from app.core.extension_migration import maintenance
from app.domain.assessment_signals import extract_emotion_signals
from app.repositories.bot_outbox import ingest_business_events
from app.repositories.cognitive_sequence import maintain_archive
from app.repositories.learning_analysis import collect_learning_analysis
from app.repositories.memory_document_sources import reconcile_source_memories
from app.repositories.memory_flow_event_outbox import (
    dispatch_pending as dispatch_memory_flow_events,
)
from app.repositories.memory_flow_sessions import drain_flow_session_outbox
from app.repositories.sequence_sources import (
    ingest_task_audits,
    reconcile_private_state,
    reconcile_task_sources,
)
from app.repositories.student_assessment import (
    assessment_preference_projection,
    next_assessment_account,
    prepare_assessment,
    save_assessment,
)
from app.services.local_semantic_model import ModelUnavailable, published_model, release_status
from app.services.unified_memory_delivery import dispatch_unified_memory

logger = logging.getLogger(__name__)


def run_student_assessment():
    release = release_status()
    identity = next_assessment_account()
    if identity is None:
        return
    snapshot = prepare_assessment(None, release["fingerprint"], **identity)
    if snapshot is None:
        return
    learning = collect_learning_analysis(None, expected_subject=snapshot["subjectKey"], **identity)
    preference = assessment_preference_projection(None, **identity)
    if release["status"] == "approved" and preference["emotionEnabled"]:
        try:
            emotion = extract_emotion_signals(snapshot, published_model())
        except ModelUnavailable:
            emotion = {"status": "not_available", "signals": [], "dimensions": [],
                "excluded": {"model_unavailable": 1}, "calibrated": False, "conflict": False}
    else:
        emotion = {"status": "not_available", "signals": [], "dimensions": [],
            "excluded": {"model_not_released" if release["status"] != "approved" else "user_disabled": 1},
            "calibrated": False, "conflict": False}
    save_assessment(snapshot, emotion, release["fingerprint"], learning["objectiveSignals"])


def _discover_history_backfill():
    from app.repositories.memory_history_backfill import discover_backfill_subjects
    return discover_backfill_subjects()


async def run_extension_worker(stop: asyncio.Event):
    from app.services.content_template_worker import run_content_template_worker
    from app.services.excel_memory_worker import run_excel_memory_worker
    from app.services.memory_agent_fill_worker import run_memory_fill_worker
    from app.services.memory_agent_worker import run_memory_agent_worker
    from app.services.memory_fill_application_worker import run_memory_fill_application_worker
    from app.services.memory_prefill_worker import PREFILL_WORKERS, run_memory_prefill_worker
    from app.services.student_memory_graph_worker import run_student_memory_graph_worker

    async def assessment_loop():
        while not stop.is_set():
            try:
                await asyncio.to_thread(run_student_assessment)
            except Exception:
                logger.exception("Personal assessment job deferred; other collectors continue")
            try:
                await asyncio.wait_for(stop.wait(), timeout=5)
            except TimeoutError:
                pass

    assessment_task = asyncio.create_task(assessment_loop(), name="student-assessment-worker")
    memory_task = asyncio.create_task(run_memory_agent_worker(stop), name="memory-agent-worker")
    fill_task = asyncio.create_task(run_memory_fill_worker(stop), name="memory-agent-fill-worker")
    fill_apply_task = asyncio.create_task(
        run_memory_fill_application_worker(stop), name="memory-fill-application-worker",
    )
    memory_prefill_tasks = [
        asyncio.create_task(
            run_memory_prefill_worker(stop), name=f"memory-prefill-worker-{index}",
        )
        for index in range(PREFILL_WORKERS)
    ]
    content_template_task = asyncio.create_task(
        run_content_template_worker(stop), name="content-template-worker",
    )
    excel_memory_task = asyncio.create_task(run_excel_memory_worker(stop), name="excel-memory-worker")
    graph_projection_task = asyncio.create_task(
        run_student_memory_graph_worker(stop), name="student-memory-graph-worker",
    )
    try:
        while not stop.is_set():
            for operation in (dispatch_unified_memory, ingest_business_events, maintenance, ingest_task_audits,
                              reconcile_task_sources, reconcile_private_state,
                              drain_flow_session_outbox, dispatch_memory_flow_events,
                              drain_flow_session_outbox,
                              reconcile_source_memories, maintain_archive,
                              _discover_history_backfill):
                try:
                    await asyncio.to_thread(operation)
                except Exception:
                    logger.exception("JSON extension job deferred (%s); other collectors continue", operation.__name__)
            try:
                await asyncio.wait_for(stop.wait(), timeout=5)
            except TimeoutError:
                pass
    finally:
        graph_projection_task.cancel()
        try:
            await graph_projection_task
        except asyncio.CancelledError:
            pass
        excel_memory_task.cancel()
        await asyncio.gather(excel_memory_task, return_exceptions=True)
        memory_task.cancel()
        try:
            await memory_task
        except asyncio.CancelledError:
            pass
        fill_task.cancel()
        try:
            await fill_task
        except asyncio.CancelledError:
            pass
        fill_apply_task.cancel()
        try:
            await fill_apply_task
        except asyncio.CancelledError:
            pass
        for task in memory_prefill_tasks:
            task.cancel()
        await asyncio.gather(*memory_prefill_tasks, return_exceptions=True)
        content_template_task.cancel()
        try:
            await content_template_task
        except asyncio.CancelledError:
            pass
        assessment_task.cancel()
        try:
            await assessment_task
        except asyncio.CancelledError:
            pass
