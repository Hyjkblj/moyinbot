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


def _user_identity(user_id, user_generation):
    if not isinstance(user_id, str) or not user_id or not isinstance(user_generation, str) or not user_generation:
        raise ValueError("Invalid user-generation identity")
    from app.repositories import users

    return users.resolve_user_subject(user_id, user_generation)["subjectKey"]


@command
def start_backfill(student_account_id, cutoff, *, dry_run=True):
    """Record a stable range plan without touching live extraction watermarks."""
    identity = subject_key("student", int(student_account_id))
    run_id = digest([identity, cutoff])
    tx = current_state()
    existing = tx.get(_run_key(identity, run_id))
    if existing is not None:
        if existing.get("subjectKey") != identity:
            raise ValueError("Backfill run identity does not match")
        if existing.get("userId") is None and existing.get("userGeneration") is None:
            existing = {**existing, "userId": user_id, "userGeneration": user_generation}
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
def start_user_backfill(user_id, user_generation, cutoff, *, dry_run=True):
    """Plan historical extraction for the current server-resolved user generation."""
    identity = _user_identity(user_id, user_generation)
    run_id = digest([identity, cutoff])
    tx = current_state()
    existing = tx.get(_run_key(identity, run_id))
    if existing is not None:
        if not dry_run and existing.get("dryRun") is True:
            existing = {**existing, "dryRun": False, "status": "ready", "applyEnabledAt": _now()}
            tx.put(_run_key(identity, run_id), existing)
        return existing
    record = {"runId": run_id, "subjectKey": identity, "userId": user_id,
              "userGeneration": user_generation, "cutoff": cutoff, "dryRun": bool(dry_run),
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


@command
def discover_user_backfill_page(user_id, user_generation, run_id, limit=MAX_PAGE):
    """Return one stable page of completed flows owned by the active user generation."""
    identity = _user_identity(user_id, user_generation)
    run = current_state().get(_run_key(identity, run_id))
    if run is None or (run.get("userId"), run.get("userGeneration")) != (user_id, user_generation):
        raise ValueError("User backfill run does not exist")
    page = _read_user_backfill_page(user_id, user_generation, run, limit)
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


def _read_user_backfill_page(user_id, user_generation, run, limit=MAX_PAGE):
    """Read legacy-backed and unified assignments through one canonical user pair."""
    eligible_user_flow = """(
        EXISTS (
            SELECT 1 FROM student_accounts a
             WHERE a.id=i.student_account_id AND a.user_id=? AND a.user_generation=?
               AND a.status='active' AND a.account_kind='normal'
        ) OR (
            i.student_account_id IS NULL AND i.receiver_user_id=? AND i.receiver_user_generation=?
            AND EXISTS (
                SELECT 1 FROM flow_roster_entries r
                 WHERE r.id=i.assignment_id AND r.flow_id=f.id AND r.status='active'
                   AND r.binding_state='bound' AND r.receiver_user_id=i.receiver_user_id
                   AND r.receiver_user_generation=i.receiver_user_generation
            )
        )
    )"""
    base = f"""FROM flow_instances i JOIN flow_versions v ON v.id=i.flow_version_id
                JOIN flows f ON f.id=v.flow_id
                WHERE i.status='completed' AND i.completed_at IS NOT NULL AND i.completed_at<?
                  AND f.kind='normal' AND NOT EXISTS (
                      SELECT 1 FROM flow_preview_sessions p WHERE p.flow_instance_id=i.id
                  ) AND {eligible_user_flow}"""
    params = (run["cutoff"], user_id, user_generation, user_id, user_generation)
    cursor = run.get("cursor") or ""
    last_completed_at = run.get("lastCompletedAt") or ""
    with get_connection() as connection:
        rows = connection.execute(
            "SELECT i.id,i.completed_at " + base
            + " AND (?='' OR (i.completed_at,i.id)>(?,?)) ORDER BY i.completed_at,i.id LIMIT ?",
            (*params, cursor, last_completed_at, cursor, max(1, min(int(limit), MAX_PAGE))),
        ).fetchall()
        if not rows:
            return {"items": [], "cursor": "", "coverage": "complete"}
        last = rows[-1]
        remaining = connection.execute(
            "SELECT 1 " + base + " AND (i.completed_at,i.id)>(?,?) LIMIT 1",
            (*params, last["completed_at"], last["id"]),
        ).fetchone()
    return {"items": [{"flowInstanceId": row["id"], "completedAt": row["completed_at"]} for row in rows],
            "cursor": last["id"], "lastCompletedAt": last["completed_at"],
            "coverage": "partial" if remaining else "complete"}


def _advance_backfill_run(identity, run_id, run, page, processed):
    if not processed and page.get("coverage") != "complete":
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
def enqueue_user_backfill_extraction(
    user_id, user_generation, run_id, limit=10, worker_id="memory-history-backfill",
):
    """Explicitly queue one authorized page for the current user generation."""
    from app.repositories import memory_agent_jobs as jobs
    from app.repositories import memory_flow_sessions as sessions

    identity = _user_identity(user_id, user_generation)
    tx = current_state()
    run = tx.get(_run_key(identity, run_id))
    if run is None or (run.get("userId"), run.get("userGeneration")) != (user_id, user_generation):
        raise ValueError("User backfill run does not exist")
    if run.get("dryRun") is True:
        raise ValueError("dry-run backfill cannot enqueue extraction")
    page = _read_user_backfill_page(user_id, user_generation, run, limit)
    queued = []
    processed = 0
    with get_connection() as connection:
        for item in page["items"]:
            flow_instance_id = item["flowInstanceId"]
            scope = sessions._session_scope(
                connection, None, flow_instance_id,
                user_id=user_id, user_generation=user_generation,
            )
            coverage_key = f"subjects/{identity}/memoryAgent/backfillCoverage/{flow_instance_id}"
            if scope is None:
                tx.put(coverage_key, {
                    "flowInstanceId": flow_instance_id, "runId": run_id,
                    "status": "skipped", "reason": "authorization_changed", "updatedAt": _now(),
                })
                processed += 1
                continue

            subject, flow, _subject_identity = scope
            session_id, path = sessions._session_path(flow, subject)
            meta = sessions._meta(session_id, subject, flow)
            if not path.is_file():
                sessions._append_flow_event(
                    path, meta, flow, event_type="flow.entered",
                    key="backfill-entered:" + flow_instance_id, actor="system",
                    occurred_at=item["completedAt"], source={"entityType": "flow_instance"},
                    payload={"status": "completed", "flowVersionId": flow["flowVersionId"]},
                )
            submissions = connection.execute(
                """SELECT n.id AS node_instance_id,s.idempotency_key
                   FROM node_instances n JOIN node_submissions s ON s.node_instance_id=n.id
                   WHERE n.flow_instance_id=? ORDER BY s.submitted_at,s.attempt_no,s.id""",
                (flow_instance_id,),
            ).fetchall()
            for submission in submissions:
                sessions._capture_flow_operation(
                    "submit_node", None, str(submission["node_instance_id"]),
                    submission_idempotency_key=str(submission["idempotency_key"]),
                    user_id=user_id, user_generation=user_generation,
                )
            sessions._record_flow_completion(
                path, meta, flow, {"status": "completed", "completed_at": item["completedAt"]},
            )

            existing_receipt = tx.get(coverage_key)
            if isinstance(existing_receipt, dict) and existing_receipt.get("status") in {
                "queued", "leased", "completed", "skipped",
            }:
                processed += 1
                continue
            source_version = digest(["backfill", flow_instance_id, item["completedAt"]])
            source_scope = jobs._queue_scope(subject, [session_id], {session_id: 1})
            fingerprint = jobs._job_fingerprint(
                source_scope, {"sessionRef": session_id, "sourceVersion": source_version},
            )
            job_id = digest(["memory-history-backfill", run_id, flow_instance_id])
            operation_id = digest(["memory-history-backfill-operation", run_id, flow_instance_id])
            source_scope["taskId"] = job_id
            source_scope["operationId"] = operation_id
            now = _now()
            tx.put(jobs._job_key(identity, job_id), {
                "subjectKey": identity, "jobId": job_id, "operationId": operation_id,
                "sourceSessionRef": session_id, "sourceVersion": source_version,
                "chatSessionRefs": [], "sourceFingerprint": fingerprint, "scope": source_scope,
                "status": "queued", "attempts": 0, "createdAt": now, "nextAttemptAt": now,
                "backfillRunId": run_id, "flowInstanceId": flow_instance_id, "workerId": worker_id,
            })
            tx.put(coverage_key, {
                "flowInstanceId": flow_instance_id, "jobId": job_id,
                "runId": run_id, "queuedAt": now, "status": "queued",
            })
            queued.append(flow_instance_id)
            processed += 1
    updated = _advance_backfill_run(identity, run_id, run, page, processed)
    return {"runId": run_id, "queued": len(queued), "items": queued,
            "coverage": updated.get("status", page["coverage"]),
            "cursor": updated.get("cursor", run.get("cursor", ""))}


def _discover_unified_backfill_subjects(cutoff, limit):
    with get_connection() as connection:
        rows = connection.execute(
            """SELECT DISTINCT i.receiver_user_id,i.receiver_user_generation
                 FROM flow_instances i JOIN flow_roster_entries r ON r.id=i.assignment_id
                 JOIN flow_versions v ON v.id=i.flow_version_id JOIN flows f ON f.id=v.flow_id
                WHERE i.student_account_id IS NULL AND i.receiver_user_id IS NOT NULL
                  AND i.receiver_user_generation IS NOT NULL AND i.status='completed'
                  AND i.completed_at IS NOT NULL AND i.completed_at<? AND f.kind='normal'
                  AND r.status='active' AND r.binding_state='bound'
                  AND r.receiver_user_id=i.receiver_user_id
                  AND r.receiver_user_generation=i.receiver_user_generation
                ORDER BY i.receiver_user_id,i.receiver_user_generation LIMIT ?""",
            (cutoff, max(1, min(limit, 100))),
        ).fetchall()
    started = deferred = 0
    for row in rows:
        try:
            start_user_backfill(row["receiver_user_id"], row["receiver_user_generation"], cutoff)
            started += 1
        except (ValueError, KeyError):
            deferred += 1
    return started, deferred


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
    unified_started, deferred = _discover_unified_backfill_subjects(cutoff, limit)
    return {"disabled": False, "started": started + unified_started, "deferred": deferred}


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
