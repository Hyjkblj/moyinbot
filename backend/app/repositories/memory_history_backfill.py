"""Bounded, resumable discovery of eligible completed flows that predate live extraction."""
from datetime import UTC, datetime

from app.core.database import get_connection
from app.core.extension_state import command, current_state, subject_key
from app.domain.sequence_contract import digest

MAX_PAGE = 100
RUN_KEY = "/memoryAgent/memoryBackfill/"
UNIFIED_RUN_KEY = "unified:all"
UNIFIED_BACKFILL_PREFIX = "control/memoryHistoryBackfill/unified/"


def _now():
    return datetime.now(UTC).isoformat()


def _run_key(identity, run_id):
    return f"subjects/{identity}{RUN_KEY}{run_id}"


@command
def start_backfill(student_account_id, cutoff, *, dry_run=True):
    """Record a stable range plan without touching live extraction watermarks."""
    identity = subject_key("student", int(student_account_id))
    run_id = digest([identity, cutoff])
    tx = current_state()
    existing = tx.get(_run_key(identity, run_id))
    if existing is not None:
        if not dry_run and existing.get("dryRun") is True:
            existing = {**existing, "dryRun": False, "status": "ready", "applyEnabledAt": _now()}
            tx.put(_run_key(identity, run_id), existing)
        return existing
    record = {"runId": run_id, "subjectKey": identity, "cutoff": cutoff, "dryRun": bool(dry_run),
              "status": "preview" if dry_run else "ready", "cursor": "", "processed": 0,
              "createdAt": _now()}
    tx.put(_run_key(identity, run_id), record)
    return record


@command
def discover_backfill_page(student_account_id, run_id, limit=MAX_PAGE):
    """Return the next stable flow instances for the recorded range."""
    identity = subject_key("student", int(student_account_id))
    tx = current_state()
    run = tx.get(_run_key(identity, run_id))
    if run is None:
        raise ValueError("Backfill run does not exist")
    page = _read_backfill_page(int(student_account_id), run, limit)
    return {"items": page["items"], "cursor": page["cursor"],
            "coverage": page["coverage"], "run": run}


def _read_backfill_page(student_account_id, run, limit=MAX_PAGE):
    """Read a page without changing the plan or its cursor."""
    with get_connection() as connection:
        rows = connection.execute(
            """SELECT i.id, i.completed_at, i.flow_version_id
               FROM flow_instances i JOIN student_accounts a ON a.id=i.student_account_id
               JOIN flow_versions v ON v.id=i.flow_version_id JOIN flows f ON f.id=v.flow_id
               WHERE i.student_account_id=? AND i.status='completed' AND i.completed_at IS NOT NULL
                 AND i.completed_at<=? AND a.status='active' AND a.account_kind='normal'
                 AND f.kind='normal'
                 AND (? = '' OR (i.completed_at, i.id) > (?, ?))
               ORDER BY i.completed_at, i.id LIMIT ?""",
            (int(student_account_id), run["cutoff"], run.get("cursor") or "", run.get("lastCompletedAt") or "",
             run.get("cursor") or "", max(1, min(limit, MAX_PAGE))),
        ).fetchall()
    if not rows:
        return {"items": [], "cursor": "", "coverage": "complete"}
    last = rows[-1]
    with get_connection() as connection:
        remaining = connection.execute(
            """SELECT 1 FROM flow_instances i JOIN student_accounts a ON a.id=i.student_account_id
               JOIN flow_versions v ON v.id=i.flow_version_id JOIN flows f ON f.id=v.flow_id
               WHERE i.student_account_id=? AND i.status='completed' AND i.completed_at IS NOT NULL
                 AND i.completed_at<=? AND a.status='active' AND a.account_kind='normal'
                 AND f.kind='normal' AND (i.completed_at, i.id) > (?, ?) LIMIT 1""",
            (int(student_account_id), run["cutoff"], last["completed_at"], last["id"])).fetchone()
    return {"items": [{"flowInstanceId": row["id"], "completedAt": row["completed_at"]} for row in rows],
            "cursor": last["id"], "lastCompletedAt": last["completed_at"],
            "coverage": "partial" if remaining else "complete"}


def _advance_backfill_run(identity, run_id, run, page, processed):
    if not processed:
        return run
    updated = {**run, "cursor": page["cursor"], "lastCompletedAt": page["lastCompletedAt"],
               "processed": int(run.get("processed", 0)) + processed,
               "status": "running" if page["coverage"] == "partial" else "complete"}
    if updated["status"] == "complete":
        updated["finishedAt"] = _now()
    current_state().put(_run_key(identity, run_id), updated)
    return updated


@command
def enqueue_backfill_extraction(student_account_id, run_id, limit=10, worker_id="memory-history-backfill"):
    """Queue silent extraction for one recorded page, idempotent per flow."""
    from app.repositories import memory_agent_jobs as jobs
    from app.repositories import memory_flow_sessions as sessions

    identity = subject_key("student", int(student_account_id))
    tx = current_state()
    run = tx.get(_run_key(identity, run_id))
    if run is None:
        raise ValueError("Backfill run does not exist")
    if run.get("dryRun") is True:
        raise ValueError("dry-run backfill cannot enqueue extraction")
    page = _read_backfill_page(int(student_account_id), run, limit)
    queued = []
    processed = 0
    with get_connection() as connection:
        for item in page["items"]:
            scope = sessions._session_scope(connection, int(student_account_id), item["flowInstanceId"])
            if scope is None:
                break
            subject, flow, _ = scope
            session_id, _path = sessions._session_path(flow, subject)
            # A historical flow may predate this deployment, so its ledger can be
            # absent. Commit the meta header through the real append path.
            if not _path.is_file():
                sessions._append_flow_event(
                    _path, sessions._meta(session_id, subject, flow), flow,
                    event_type="flow.entered", key="backfill-entered:" + item["flowInstanceId"],
                    actor="system", occurred_at=item["completedAt"],
                    source={"entityType": "flow_instance"}, payload={"status": "completed"},
                )
            # Historical ledgers may predate the completion bridge. Recreate
            # the authoritative completion marker so normal extraction
            # validation accepts the session and the job is replayable.
            sessions._record_flow_completion(
                _path, sessions._meta(session_id, subject, flow), flow,
                {"status": "completed", "completed_at": item["completedAt"]},
            )
            source_version = digest(["backfill", item["flowInstanceId"], item["completedAt"]])
            source_scope = jobs._queue_scope(subject, [session_id], {session_id: 1})
            fingerprint = jobs._job_fingerprint(
                source_scope, {"sessionRef": session_id, "sourceVersion": source_version},
            )
            coverage_key = "subjects/" + identity + "/memoryAgent/backfillCoverage/" + item["flowInstanceId"]
            existing_receipt = tx.get(coverage_key)
            if isinstance(existing_receipt, dict) and existing_receipt.get("status") in {"queued", "leased", "completed"}:
                processed += 1
                continue
            job_id = digest(["memory-history-backfill", run_id, item["flowInstanceId"]])
            operation_id = digest(["memory-history-backfill-operation", run_id, item["flowInstanceId"]])
            source_scope["taskId"] = job_id
            source_scope["operationId"] = operation_id
            now = _now()
            tx.put(jobs._job_key(identity, job_id), {
                "subjectKey": identity, "jobId": job_id, "operationId": source_scope["operationId"],
                "sourceSessionRef": session_id, "sourceVersion": source_version,
                "chatSessionRefs": [], "sourceFingerprint": fingerprint, "scope": source_scope,
                "status": "queued", "attempts": 0, "createdAt": now, "nextAttemptAt": now,
                "backfillRunId": run_id, "flowInstanceId": item["flowInstanceId"], "workerId": worker_id,
            })
            tx.put(coverage_key, {"flowInstanceId": item["flowInstanceId"], "jobId": job_id,
                                  "runId": run_id, "queuedAt": now, "status": "queued"})
            queued.append(item["flowInstanceId"])
            processed += 1
    updated = _advance_backfill_run(identity, run_id, run, page, processed)
    return {"queued": len(queued), "items": queued,
            "coverage": "complete" if updated.get("status") == "complete" else page["coverage"],
            "cursor": updated.get("cursor", run.get("cursor", ""))}


@command
def discover_backfill_subjects(limit=10, cutoff=None):
    """Start one range for each eligible student, bounded and idempotent by range."""
    from app.core.config import settings
    if not settings.memory_history_backfill_enabled:
        return {"disabled": True, "started": 0}
    tx = current_state()
    cutoff = cutoff or tx.get("control/memoryHistoryBackfillCutoff")
    if not isinstance(cutoff, str):
        cutoff = _now()
        tx.put("control/memoryHistoryBackfillCutoff", cutoff)
    with get_connection() as connection:
        rows = connection.execute(
            """SELECT DISTINCT i.student_account_id FROM flow_instances i
               JOIN student_accounts a ON a.id=i.student_account_id
               JOIN flow_versions v ON v.id=i.flow_version_id JOIN flows f ON f.id=v.flow_id
               WHERE i.status='completed' AND i.completed_at IS NOT NULL AND i.completed_at<=?
                 AND a.status='active' AND a.account_kind='normal' AND f.kind='normal'
               ORDER BY i.student_account_id LIMIT ?""",
            (cutoff, max(1, min(limit, 100)))).fetchall()
    started = 0
    for row in rows:
        try:
            run = start_backfill(int(row["student_account_id"]), cutoff)
            started += 1
        except (ValueError, KeyError):
            continue
    return {"disabled": False, "started": started}


@command
def preview_unified_task_backfill(cutoff=None, limit=500):
    """Create a stable, read-only plan for completed unified-task events."""
    from app.core.config import settings
    if not settings.memory_history_backfill_enabled:
        return {"disabled": True, "runId": None, "items": []}
    tx = current_state()
    cutoff = cutoff or tx.get("control/memoryHistoryBackfillCutoff") or _now()
    run_id = digest(["unified-task-backfill", cutoff])
    key = UNIFIED_BACKFILL_PREFIX + run_id
    existing = tx.get(key)
    if existing is not None:
        return existing
    with get_connection() as connection:
        rows = connection.execute(
            """SELECT d.audit_id, d.user_id, d.user_generation, a.entity_id, a.created_at
               FROM unified_memory_event_delivery d JOIN audit_logs a ON a.id=d.audit_id
               WHERE d.session_ref IS NOT NULL
                 AND a.action='task.completed' AND a.entity_type='unified_task_event'
                 AND a.created_at<=? ORDER BY d.audit_id LIMIT ?""",
            (cutoff, max(1, min(int(limit), 5000))),
        ).fetchall()
    record = {"runId": run_id, "cutoff": cutoff, "dryRun": True, "status": "preview",
              "cursor": 0, "processed": 0, "retryable": 0,
              "createdAt": _now(), "items": [
                  {"auditId": row["audit_id"], "eventId": row["entity_id"],
                   "userId": row["user_id"], "accountGeneration": row["user_generation"],
                   "createdAt": row["created_at"]} for row in rows
              ]}
    tx.put(key, record)
    return record


@command
def apply_unified_task_backfill(run_id, limit=50, worker_id="memory-history-backfill"):
    """Explicitly enqueue a previously previewed unified-task plan."""
    from app.repositories import memory_agent_jobs as jobs
    from app.repositories import memory_agent_queries as queries
    tx = current_state()
    key = UNIFIED_BACKFILL_PREFIX + str(run_id)
    plan = tx.get(key)
    if isinstance(plan, dict) and plan.get("status") == "complete":
        return {"runId": run_id, "queued": 0, "items": [], "status": "applied"}
    if not isinstance(plan, dict) or plan.get("dryRun") is not True:
        raise ValueError("Unified backfill preview does not exist")
    queued = []
    processed = 0
    items = plan.get("items", [])
    cursor = max(0, int(plan.get("cursor", 0)))
    batch_end = min(len(items), cursor + max(1, min(int(limit), 500)))
    blocked = False
    for item in items[cursor:batch_end]:
        if item.get("status") == "skipped":
            processed += 1
            continue
        subject = {"userId": item["userId"], "accountGeneration": item["accountGeneration"]}
        session_ref = "unified-task-" + item["eventId"]
        scope = jobs._queue_scope(subject, [session_ref], {session_ref: 1})
        try:
            snapshot = queries.load_session(scope, session_ref)
        except queries.MemoryAccessError as error:
            if getattr(error, "status", None) in {"forbidden", "stale_reference"}:
                item["status"] = "skipped"
                item["skipReason"] = getattr(error, "status", "stale_reference")
                processed += 1
                continue
            blocked = True
            break
        subject_key_value = snapshot["subjectKey"]
        coverage_key = ("subjects/" + subject_key_value + "/memoryAgent/backfillCoverage/unified-" + item["eventId"])
        existing = tx.get(coverage_key)
        if isinstance(existing, dict) and existing.get("status") in {"queued", "leased", "completed", "skipped"}:
            processed += 1
            continue
        job_id = digest(["unified-task-backfill", run_id, item["eventId"]])
        operation_id = digest(["unified-task-backfill-operation", run_id, item["eventId"]])
        scope["taskId"] = job_id
        scope["operationId"] = operation_id
        source_version = snapshot["sourceVersion"]
        now = _now()
        tx.put(jobs._job_key(subject_key_value, job_id), {
            "subjectKey": subject_key_value, "jobId": job_id, "operationId": operation_id,
            "sourceSessionRef": session_ref, "sourceVersion": source_version,
            "chatSessionRefs": [], "sourceFingerprint": jobs._job_fingerprint(
                scope, {"sessionRef": session_ref, "sourceVersion": source_version}),
            "scope": scope, "status": "queued", "attempts": 0, "createdAt": now,
            "nextAttemptAt": now, "backfillRunId": run_id, "workerId": worker_id,
        })
        tx.put(coverage_key, {"eventId": item["eventId"], "runId": run_id,
                              "jobId": job_id, "queuedAt": now, "status": "queued"})
        queued.append(item["eventId"])
        processed += 1
    next_cursor = cursor + processed
    complete = next_cursor >= len(items) and not blocked
    plan = {**plan, "dryRun": False,
            "status": "complete" if complete else "running",
            "cursor": next_cursor,
            "processed": int(plan.get("processed", 0)) + processed,
            "retryable": int(plan.get("retryable", 0)) + int(blocked),
            "queued": int(plan.get("queued", 0)) + len(queued)}
    if complete:
        plan["appliedAt"] = _now()
    tx.put(key, plan)
    return {"runId": run_id, "queued": len(queued), "items": queued,
            "status": plan["status"], "retryable": int(blocked)}


@command(read_only=True)
def coverage(student_account_id):
    identity = subject_key("student", int(student_account_id))
    runs = [value for key, value in current_state().scan(f"subjects/{identity}{RUN_KEY}")
            if isinstance(value, dict)]
    complete = bool(runs) and all(run.get("status") == "complete" for run in runs)
    return {"subjectKey": identity, "complete": complete,
            "runs": [{"runId": run["runId"], "cutoff": run["cutoff"], "processed": run["processed"],
                      "status": run.get("status", "running")} for run in runs]}
