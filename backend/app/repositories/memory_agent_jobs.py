"""Durable, reference-only queue for silent MemoryAgent extraction jobs."""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import sqlite3
import uuid
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

from app.core.config import settings
from app.core.database import get_connection
from app.core.extension_state import command, current_state, state_root
from app.domain.memory_entity_graph import taxonomy_snapshot
from app.repositories import memory_agent_queries as queries
from app.repositories import unified_memory_sources

logger = logging.getLogger(__name__)
CHAT_IDLE_SECONDS = 30 * 60
MAX_SESSIONS_PER_JOB = 64
MAX_QUEUED_GLOBAL = 500
MAX_QUEUED_PER_SUBJECT = 8
MAX_ATTEMPTS = 3
LEASE_SECONDS = 900
_REF = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,255}\Z")


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _job_key(subject: str, job_id: str) -> str:
    return f"subjects/{subject}/memoryAgent/jobs/{job_id}"


def _queue_scope(subject: dict, session_refs: list[str], watermarks: dict[str, int], binding_ref=None) -> dict:
    taxonomy = taxonomy_snapshot()
    return {
        "taskId": uuid.uuid4().hex,
        "operationId": uuid.uuid4().hex,
        "taskKind": "extract",
        "purpose": "memory_extraction",
        "subject": {"userId": str(subject["userId"]), "accountGeneration": subject["accountGeneration"]},
        **({"bindingRef": binding_ref} if binding_ref else {}),
        "authorizedSessionRefs": session_refs,
        "sourceWatermarks": watermarks,
        "taxonomyVersion": taxonomy["taxonomyVersion"],
        "taxonomyHash": taxonomy["taxonomyHash"],
        "callBudget": {"maxCalls": 32, "maxReferences": 64, "maxResultBytes": 196608},
    }


def _session_root_candidates():
    flow_root = state_root() / "sessions" / "flow"
    roots = [("moyin_flow_task", flow_root)]
    configured = os.environ.get("MOYIN_MEMORY_CHAT_ROOT", "").strip()
    if configured:
        chat_root = Path(configured).expanduser().resolve() / "chat"
    else:
        project_root = state_root().parent.parent.parent
        chat_root = project_root / "astrbot" / "data" / "memory-sessions" / "chat"
    if chat_root.is_dir() and not chat_root.is_symlink():
        roots.append(("astrbot_chat", chat_root))
    return roots


def _completed_flow_events(connection, meta: dict, events: list[dict]) -> list[dict]:
    flow = meta.get("flow")
    completion_types = {"flow.completed", "task.completed"}
    if not isinstance(flow, dict) or not any(event.get("eventType") in completion_types for event in events):
        return []
    instance_id = flow.get("flowInstanceId")
    if not isinstance(instance_id, str) or not _REF.fullmatch(instance_id):
        return []
    instance = connection.execute(
        "SELECT completed_at FROM flow_instances WHERE id=? AND status='completed'", (instance_id,),
    ).fetchone()
    if instance is None or not instance["completed_at"]:
        return []
    completion_keys = {
        f"flow-completed:{instance_id}:{instance['completed_at']}",
        f"task-completed:{instance_id}:{instance['completed_at']}",
    }
    through = next((
        index for index, event in enumerate(events, 1)
        if event.get("eventType") in completion_types and event.get("idempotencyKey") in completion_keys
        and queries._eligible(event)
    ), 0)
    if not through:
        return []
    # A retry can archive a submission or review after its completion marker.
    # Include those records when they arrive, while a later draft alone leaves the watermark intact.
    for index in range(through, len(events)):
        event = events[index]
        if (event.get("eventType") in {"flow.node_submitted", "flow.node_approved", "attachment.registered"}
                and isinstance(event.get("sourceRef"), dict)
                and event["sourceRef"].get("submissionId") and queries._eligible(event)):
            through = index + 1
    selected = events[:through]
    # Older ledgers used flow.completed while the unified extraction
    # contract consumes task.completed. Adapt the in-memory projection at
    # the discovery boundary instead of rewriting the immutable ledger. Keep
    # the original event type, idempotency key, and source reference available
    # for audit/debugging so a retry cannot create a second completion record.
    for index, event in enumerate(selected):
        if event.get("eventType") != "flow.completed":
            continue
        source = event.get("sourceRef")
        adapted = {**event, "eventType": "task.completed",
                   "legacyEventType": "flow.completed",
                   "legacyIdempotencyKey": event.get("idempotencyKey")}
        if isinstance(source, dict):
            adapted["sourceRef"] = {**source, "legacyEventType": "flow.completed"}
        selected[index] = adapted
        break
    return selected


def _session_candidates(started_after: str, connection):
    candidates = []
    scanned = 0
    started_at = datetime.fromisoformat(started_after.replace("Z", "+00:00"))
    chat_idle_before = datetime.now(UTC) - timedelta(seconds=CHAT_IDLE_SECONDS)
    for session_type, root in _session_root_candidates():
        if not root.is_dir() or root.is_symlink():
            continue
        if session_type == "moyin_flow_task":
            directories = [(None, root)]
        else:
            directories = [(directory.name, directory) for directory in root.iterdir()
                           if directory.is_dir() and not directory.is_symlink()]
        for identity_hash, directory in directories:
            for path in directory.glob("*.jsonl"):
                scanned += 1
                if scanned > 4096:
                    return candidates
                if path.is_symlink() or not path.is_file():
                    continue
                session_ref = path.stem
                if not _REF.fullmatch(session_ref):
                    continue
                try:
                    meta, events, partial = queries._read_records(path)
                    subject = meta.get("subject")
                    if (partial or meta.get("sessionType") != session_type or meta.get("sessionId") != session_ref
                            or meta.get("status") != "active" or not isinstance(subject, dict)
                            or meta.get("purpose") != "student_assistant" or not events):
                        continue
                    created_at = meta.get("createdAt")
                    if (not isinstance(created_at, str)
                            or datetime.fromisoformat(created_at.replace("Z", "+00:00")) < started_at):
                        continue
                    if session_type == "moyin_flow_task":
                        events = _completed_flow_events(connection, meta, events)
                        if not events:
                            continue
                    else:
                        last_recorded = events[-1].get("recordedAt")
                        if (not isinstance(last_recorded, str)
                                or datetime.fromisoformat(last_recorded.replace("Z", "+00:00")) > chat_idle_before
                                or not any(queries._eligible(event) for event in events)):
                            continue
                        chat = meta.get("chat")
                        if (not isinstance(chat, dict)
                                or not isinstance(identity_hash, str) or path.parent.name != identity_hash):
                            continue
                    candidates.append({"sessionRef": session_ref, "sessionType": session_type,
                                       "meta": meta, "events": events, "subject": subject,
                                       "path": path, "identityHash": identity_hash})
                except Exception as error:
                    logger.info("MemoryAgent Session discovery skipped (%s)", type(error).__name__)
    from app.repositories.stubuddy import source_candidates
    return [*candidates, *source_candidates(started_after)]


def _source_groups(candidates):
    by_subject = {}
    for item in candidates:
        subject = item["subject"]
        subject_key = (str(subject.get("userId")), str(subject.get("accountGeneration")))
        by_subject.setdefault(subject_key, []).append(item)
    groups = []
    for items in by_subject.values():
        flows = [item for item in items if item["sessionType"] == "moyin_flow_task"]
        chats = [item for item in items if item["sessionType"] == "astrbot_chat"]
        web_chats = [item for item in items if item["sessionType"] == "stubuddy_chat"]
        for primary in flows:
            groups.append((primary, flows, None))
        for primary in web_chats:
            groups.append((primary, [primary], None))
        bindings = {}
        for item in chats:
            chat = item["meta"]["chat"]
            binding = {"bindingId": chat["bindingId"], "bindingGeneration": chat["bindingGeneration"]}
            bindings.setdefault((binding["bindingId"], binding["bindingGeneration"]), (binding, []))[1].append(item)
        for binding, scoped_chats in bindings.values():
            sources = [*flows, *scoped_chats]
            for primary in scoped_chats:
                groups.append((primary, sources, binding))
    return groups


def _unified_sources(connection, tx, started_after):
    cursor_key = "control/memoryAgentUnifiedAuditCursor"
    try:
        rows = connection.execute(
            """SELECT d.audit_id, a.entity_id, d.user_id, d.user_generation
               FROM unified_memory_event_delivery d JOIN audit_logs a ON a.id=d.audit_id
               WHERE d.audit_id>? AND d.session_ref IS NOT NULL
                 AND a.action='task.completed' AND a.entity_type='unified_task_event'
                 AND a.created_at>=?
               ORDER BY d.audit_id LIMIT 50""",
            (tx.get(cursor_key, 0), started_after),
        ).fetchall()
    except sqlite3.OperationalError as error:
        if "no such table: unified_memory_event_delivery" not in str(error):
            raise
        return
    for row in rows:
        ref = unified_memory_sources.SESSION_PREFIX + row["entity_id"]
        person = {"userId": row["user_id"], "accountGeneration": row["user_generation"]}
        try:
            snapshot = queries.load_session(_queue_scope(person, [ref], {ref: 1}), ref, connection=connection)
        except queries.MemoryAccessError:
            continue
        source = {"subject": person, "subjectKey": snapshot["subjectKey"], "sessionRef": ref,
                  "events": snapshot["events"], "sessionType": unified_memory_sources.SESSION_TYPE,
                  "auditId": row["audit_id"]}
        yield source, [source], None


def _bounded_sources(primary, sources):
    ordered = sorted(sources, key=lambda row: row["events"][-1].get("recordedAt", ""), reverse=True)
    chosen = [primary, *(row for row in ordered if row["sessionRef"] != primary["sessionRef"])][:MAX_SESSIONS_PER_JOB]
    return chosen


def _job_fingerprint(scope, primary):
    snapshot = {
        "subject": scope["subject"], "bindingRef": scope.get("bindingRef"),
        "sessionRef": primary["sessionRef"], "sourceVersion": primary["sourceVersion"],
        "watermarks": scope["sourceWatermarks"],
    }
    raw = json.dumps(snapshot, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


@command
def discover_memory_agent_jobs(limit: int = 50) -> dict:
    """Queue authorized completed flows and quiet chats using their Session references."""
    if not settings.assistant_chat_enabled or not settings.assistant_chat_api_key.strip() or not settings.assistant_chat_model.strip():
        return {"queued": 0, "disabled": True}
    tx = current_state()
    maximum = max(1, min(int(limit), 50))
    queued_total = 0
    started_after = tx.get("control/memoryAgentStartAt")
    if not isinstance(started_after, str):
        started_after = _now()
        tx.put("control/memoryAgentStartAt", started_after)
        return {"queued": 0, "disabled": False, "initialized": True}
    active_jobs = [(key, job) for key, job in tx.scan("subjects/")
                   if "/memoryAgent/jobs/" in key and job.get("status") in {"queued", "leased"}]
    if len(active_jobs) >= MAX_QUEUED_GLOBAL:
        return {"queued": 0, "disabled": False, "capacity": True}
    with closing(get_connection()) as connection:
        candidates = _session_candidates(started_after, connection)
        unified = list(_unified_sources(connection, tx, started_after)) if settings.unified_memory_events else []
    unified_cursor = tx.get("control/memoryAgentUnifiedAuditCursor", 0)
    for primary, sources, binding in [*unified, *_source_groups(candidates)]:
        is_unified = primary.get("sessionType") == unified_memory_sources.SESSION_TYPE
        audit_id = primary.get("auditId") if is_unified else None
        if queued_total >= maximum or len(active_jobs) >= MAX_QUEUED_GLOBAL:
            break
        subject = primary["subject"]
        subject_key = primary.get("subjectKey") or f"student:{subject['userId']}:{subject['accountGeneration']}"
        if tx.get("deletions/" + subject_key) is not None:
            if is_unified:
                unified_cursor = audit_id
            continue
        if any(job.get("subjectKey") == subject_key
               and job.get("sourceSessionRef") == primary["sessionRef"]
               and job.get("status") in {"queued", "leased"} for _, job in active_jobs):
            if is_unified:
                unified_cursor = audit_id
            continue
        if sum(job.get("subjectKey") == subject_key for _, job in active_jobs) >= MAX_QUEUED_PER_SUBJECT:
            continue
        chosen = _bounded_sources(primary, sources)
        refs = [row["sessionRef"] for row in chosen]
        watermarks = {row["sessionRef"]: len(row["events"]) for row in chosen}
        scope = _queue_scope(subject, refs, watermarks, binding)
        valid = True
        primary_snapshot = None
        for row in chosen:
            try:
                snapshot = queries.load_session(scope, row["sessionRef"])
            except queries.MemoryAccessError:
                valid = False
                break
            if row["sessionRef"] == primary["sessionRef"]:
                primary_snapshot = snapshot
        if not valid or primary_snapshot is None:
            continue
        fingerprint = _job_fingerprint({**scope, "sourceWatermarks": watermarks},
                                       {**primary, "sourceVersion": primary_snapshot["sourceVersion"]})
        cursor_key = f"subjects/{subject_key}/memoryAgent/sessionCursors/{hashlib.sha256(primary['sessionRef'].encode()).hexdigest()}"
        cursor = tx.get(cursor_key)
        if isinstance(cursor, dict):
            if cursor.get("sourceFingerprint") == fingerprint:
                continue
            if primary["sessionType"] == "moyin_flow_task" and isinstance(cursor.get("jobId"), str):
                previous = tx.get(_job_key(subject_key, cursor["jobId"]))
                if isinstance(previous, dict) and previous.get("sourceVersion") == primary_snapshot["sourceVersion"]:
                    continue
        job_id = uuid.uuid4().hex
        scope["taskId"] = job_id
        scope["operationId"] = uuid.uuid4().hex
        now = _now()
        job = {
            "subjectKey": subject_key, "jobId": job_id, "operationId": scope["operationId"],
            "sourceSessionRef": primary["sessionRef"], "sourceVersion": primary_snapshot["sourceVersion"],
            "chatSessionRefs": [row["sessionRef"] for row in chosen if row["sessionType"] in {"astrbot_chat", "stubuddy_chat"}],
            "sourceFingerprint": fingerprint, "scope": scope, "status": "queued", "attempts": 0,
            "createdAt": now, "nextAttemptAt": now,
        }
        if (primary["sessionType"] == "moyin_flow_task" and primary_snapshot["coverage"] == "complete"
                and queries.simple_form_submission(primary_snapshot["events"])):
            job["tryStructuredForm"] = True
        tx.put(_job_key(subject_key, job_id), job)
        tx.put(cursor_key, {"subjectKey": subject_key, "sessionRef": primary["sessionRef"],
                            "sessionType": primary["sessionType"],
                            "sourceFingerprint": fingerprint, "scheduledAt": now, "jobId": job_id})
        queued_total += 1
        active_jobs.append((_job_key(subject_key, job_id), job))
        if is_unified:
            unified_cursor = audit_id
    if unified_cursor:
        tx.put("control/memoryAgentUnifiedAuditCursor", unified_cursor)
    return {"queued": queued_total, "disabled": False}


@command
def claim_next_memory_agent_job(worker_id: str) -> dict | None:
    if not _REF.fullmatch(worker_id):
        raise ValueError("Invalid MemoryAgent worker id")
    tx = current_state()
    now = _now()
    candidates = []
    for key, job in tx.scan("subjects/"):
        if "/memoryAgent/jobs/" not in key:
            continue
        expired = job.get("status") == "leased" and job.get("leaseUntil", "") <= now
        due = job.get("status") == "queued" and (
            job.get("pendingCommit") is not None or job.get("nextAttemptAt", "") <= now
        )
        if not (expired or due):
            continue
        if int(job.get("attempts", 0)) >= MAX_ATTEMPTS:
            job.update(status="failed", lastErrorCode="attempt_limit", failedAt=now, updatedAt=now)
            job.pop("leaseToken", None)
            job.pop("leaseUntil", None)
            job.pop("workerId", None)
            _update_backfill_coverage(job, "failed", outcome="attempt_limit", updatedAt=now)
            tx.put(key, job)
            continue
        candidates.append((0 if job.get("pendingCommit") else 1,
                           job.get("nextAttemptAt", ""), key, job))
    for _, _, key, job in sorted(candidates):
        # Upgrade only never-started legacy jobs. Pending commit recovery must
        # retain its exact original scope and validation handle.
        scope = job.get("scope", {})
        if job.get("sourceSessionRef") and not job.get("pendingCommit"):
            try:
                snapshot = queries.load_session(scope, job["sourceSessionRef"])
                if snapshot["sourceVersion"] != job["sourceVersion"]:
                    raise queries.MemoryAccessError("stale_reference")
            except queries.MemoryAccessError as error:
                terminal = error.status in {"forbidden", "stale_reference"}
                outcome = "source_changed" if terminal else "source_unavailable"
                job.update(status="cancelled" if terminal else "queued", outcome=outcome, updatedAt=now)
                if not terminal:
                    job["nextAttemptAt"] = (datetime.now(UTC) + timedelta(seconds=30)).isoformat()
                for field in ("leaseToken", "leaseUntil", "workerId"):
                    job.pop(field, None)
                _update_backfill_coverage(job, "cancelled" if terminal else "deferred",
                                          outcome=outcome, updatedAt=now)
                tx.put(key, job)
                continue
        if (int(job.get("attempts", 0)) == 0 and not job.get("pendingCommit")
                and scope.get("taxonomyVersion") is None and scope.get("taxonomyHash") is None):
            taxonomy = taxonomy_snapshot()
            job["scope"] = {**scope, "taxonomyVersion": taxonomy["taxonomyVersion"],
                            "taxonomyHash": taxonomy["taxonomyHash"]}
        token = uuid.uuid4().hex
        job.update(status="leased", workerId=worker_id, leaseToken=token,
                   leaseUntil=(datetime.now(UTC) + timedelta(seconds=LEASE_SECONDS)).isoformat(),
                   attempts=int(job.get("attempts", 0)) + 1, updatedAt=now)
        _update_backfill_coverage(job, "leased", updatedAt=now)
        tx.put(key, job)
        return job
    return None


@command
def persist_pending_commit(scope: dict, input_value: dict) -> None:
    """Persist the exact owner-issued commit handle before any write can be lost."""
    subject = queries.authorize_scope(scope)
    if (not isinstance(input_value, dict) or input_value.get("operationId") != scope.get("operationId")
            or not _REF.fullmatch(str(input_value.get("validatedPatchRef", "")))
            or not re.fullmatch(r"[a-f0-9]{64}", str(input_value.get("validationHash", "")))):
        raise queries.MemoryAccessError("invalid_request")
    tx = current_state()
    key = _job_key(subject, scope["taskId"])
    job = tx.get(key)
    if job is None:
        # The public Core library can be used by a host-managed ephemeral job.
        # Only the Moyin background host has a durable job row to recover.
        return
    if (not isinstance(job, dict) or job.get("operationId") != scope["operationId"]
            or job.get("status") != "leased"):
        raise queries.MemoryAccessError("stale_reference")
    job["pendingCommit"] = {"input": input_value, "scope": scope}
    tx.put(key, job)


@command
def finish_memory_agent_job(job_id: str, lease_token: str, status: str,
                             validation_hash: str | None = None) -> dict:
    subject_prefix = "subjects/"
    tx = current_state()
    found = next(((key, job) for key, job in tx.scan(subject_prefix)
                  if key.endswith("/memoryAgent/jobs/" + job_id)), None)
    if found is None:
        raise ValueError("MemoryAgent job was not found")
    key, job = found
    if job.get("status") != "leased" or job.get("leaseToken") != lease_token or job.get("leaseUntil", "") <= _now():
        raise ValueError("MemoryAgent lease is stale")
    if status not in {"committed", "no_change"}:
        raise ValueError("Invalid MemoryAgent completion status")
    if status == "committed" and (not isinstance(validation_hash, str)
            or job.get("pendingCommit", {}).get("input", {}).get("validationHash") != validation_hash):
        raise ValueError("MemoryAgent receipt does not match its pending handle")
    source_error = None
    try:
        from app.repositories.memory_document_sources import FORMATS
        snapshot = queries.load_session(job["scope"], job["sourceSessionRef"])
        if snapshot["sourceVersion"] != job["sourceVersion"]:
            raise queries.MemoryAccessError("stale_reference")
        job["sourceCoverage"] = snapshot["coverage"]
        attachments = [event for event in snapshot["events"] if event["eventType"] == "attachment.registered"
                       and Path(event["payload"]["attachment"].get("originalName", "")).suffix.lower().lstrip(".") in FORMATS]
        progress_prefix = f"subjects/{job['subjectKey']}/memoryAgent/documentProgress/{queries.digest(job['scope'])}/"
        job["documentCoverage"] = "complete" if all(
            tx.get(progress_prefix + event["eventId"], {}).get("coverage") == "complete" for event in attachments
        ) else "partial"
        job["documentCount"] = len(attachments)
    except queries.MemoryAccessError as error:
        # A committed operation may already be durable. Preserve its exact handle
        # and outcome, while making the missing source receipt explicit.
        if status != "committed":
            raise
        source_error = error.status
        job["sourceCoverage"] = "unavailable"
        job["documentCoverage"] = "partial"
        job["coverageError"] = source_error
    job.update(status="completed", completedAt=_now(), outcome=status)
    job.pop("leaseToken", None)
    job.pop("leaseUntil", None)
    job.pop("workerId", None)
    if source_error is None:
        job.pop("pendingCommit", None)
    _update_backfill_coverage(
        job, "completed" if job.get("documentCoverage") == "complete"
        and job.get("sourceCoverage") == "complete" else "partial",
        outcome=status, completedAt=job["completedAt"],
        documentCoverage=job.get("documentCoverage", "partial"),
        sourceCoverage=job.get("sourceCoverage", "partial"), documentCount=job.get("documentCount", 0),
        **({"coverageError": source_error} if source_error else {}),
    )
    tx.put(key, job)
    return {"status": status}


@command
def fail_memory_agent_job(job_id: str, lease_token: str, error_code: str) -> dict:
    if error_code not in {"provider_unavailable", "runner_unavailable", "job_incomplete", "recovery_unresolved"}:
        raise ValueError("Invalid MemoryAgent error code")
    tx = current_state()
    found = next(((key, job) for key, job in tx.scan("subjects/")
                  if key.endswith("/memoryAgent/jobs/" + job_id)), None)
    if found is None:
        raise ValueError("MemoryAgent job was not found")
    key, job = found
    if job.get("status") != "leased" or job.get("leaseToken") != lease_token:
        raise ValueError("MemoryAgent lease is stale")
    attempts = int(job.get("attempts", 0))
    terminal = attempts >= MAX_ATTEMPTS
    job.update(status="failed" if terminal else "queued", lastErrorCode=error_code,
               updatedAt=_now())
    if not terminal:
        job["nextAttemptAt"] = (datetime.now(UTC) + timedelta(seconds=min(300, 30 * 2 ** max(0, attempts - 1)))).isoformat()
    else:
        job["failedAt"] = _now()
    job.pop("leaseToken", None)
    job.pop("leaseUntil", None)
    job.pop("workerId", None)
    _update_backfill_coverage(job, job["status"], outcome=error_code, updatedAt=job["updatedAt"])
    tx.put(key, job)
    return {"status": job["status"], "attempts": attempts}


def cancel_erased_chat_jobs(subject: str) -> int:
    """Fence queued/in-flight work whose source includes erased private chat."""
    tx = current_state()
    canceled = 0
    for key, job in tx.scan(_base_prefix(subject) + "jobs/"):
        if job.get("status") not in {"queued", "leased"} or not job.get("chatSessionRefs"):
            continue
        job.update(status="cancelled", outcome="private_chat_erased", cancelledAt=_now())
        job.pop("leaseToken", None)
        job.pop("leaseUntil", None)
        job.pop("workerId", None)
        job.pop("pendingCommit", None)
        tx.put(key, job)
        canceled += 1
    for key, cursor in tx.scan(_base_prefix(subject) + "sessionCursors/"):
        if cursor.get("sessionType") in {"astrbot_chat", "stubuddy_chat"}:
            tx.delete(key)
    return canceled


def _base_prefix(subject: str) -> str:
    return f"subjects/{subject}/memoryAgent/"


def _update_backfill_coverage(job: dict, status: str, **extra) -> None:
    """Keep historical backfill coverage aligned with the durable job state."""
    session_ref = job.get("sourceSessionRef", "")
    if isinstance(job.get("flowInstanceId"), str) and job["flowInstanceId"]:
        source_id = job["flowInstanceId"]
        suffix = source_id
        source_field = "flowInstanceId"
    elif isinstance(session_ref, str) and session_ref.startswith(unified_memory_sources.SESSION_PREFIX):
        source_id = session_ref.removeprefix(unified_memory_sources.SESSION_PREFIX)
        suffix = "unified-" + source_id
        source_field = "eventId"
    else:
        return
    key = _base_prefix(job["subjectKey"]) + "backfillCoverage/" + suffix
    tx = current_state()
    receipt = tx.get(key, {})
    if not isinstance(receipt, dict):
        receipt = {}
    tx.put(key, {**receipt, source_field: source_id, "jobId": job.get("jobId"),
                 "runId": job.get("backfillRunId"), "status": status, **extra})


@command
def release_memory_agent_job(job_id: str, lease_token: str) -> bool:
    tx = current_state()
    found = next(((key, job) for key, job in tx.scan("subjects/")
                  if key.endswith("/memoryAgent/jobs/" + job_id)), None)
    if found is None:
        return False
    key, job = found
    if job.get("status") != "leased" or job.get("leaseToken") != lease_token:
        return False
    job.update(status="queued", nextAttemptAt=_now(), updatedAt=_now())
    _update_backfill_coverage(job, "queued", updatedAt=job["updatedAt"])
    job.pop("leaseToken", None)
    job.pop("leaseUntil", None)
    job.pop("workerId", None)
    tx.put(key, job)
    return True
