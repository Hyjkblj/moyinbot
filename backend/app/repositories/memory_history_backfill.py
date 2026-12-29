"""Bounded, resumable discovery of eligible completed flows that predate live extraction."""
import json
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
    run_id = digest([identity, user_id, user_generation, cutoff])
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
                 AND f.kind='normal' AND v.status!='preview'
                 AND NOT EXISTS (SELECT 1 FROM flow_preview_sessions p WHERE p.flow_instance_id=i.id)
                 AND (? = '' OR (i.completed_at, i.id) > (?, ?))
               ORDER BY i.completed_at, i.id LIMIT ?""",
            (int(student_account_id), run["cutoff"], run.get("cursor") or "", run.get("lastCompletedAt") or "",
             run.get("cursor") or "", max(1, min(limit, MAX_PAGE))),
        ).fetchall()
    if not rows:
        return {"items": [], "cursor": run.get("cursor", ""),
                "lastCompletedAt": run.get("lastCompletedAt", ""), "coverage": "complete"}
    last = rows[-1]
    with get_connection() as connection:
        remaining = connection.execute(
            """SELECT 1 FROM flow_instances i JOIN student_accounts a ON a.id=i.student_account_id
               JOIN flow_versions v ON v.id=i.flow_version_id JOIN flows f ON f.id=v.flow_id
               WHERE i.student_account_id=? AND i.status='completed' AND i.completed_at IS NOT NULL
                 AND i.completed_at<=? AND a.status='active' AND a.account_kind='normal'
                 AND f.kind='normal' AND v.status!='preview'
                 AND NOT EXISTS (SELECT 1 FROM flow_preview_sessions p WHERE p.flow_instance_id=i.id)
                 AND (i.completed_at, i.id) > (?, ?) LIMIT 1""",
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
               AND ((i.assignment_id IS NULL AND f.authoring_mode='legacy' AND EXISTS (
                       SELECT 1 FROM flow_roster_entries legacy WHERE legacy.flow_id=f.id AND legacy.status='active'
                         AND ((legacy.binding_state='legacy' AND legacy.student_no=a.student_no AND legacy.name=a.name)
                              OR (legacy.binding_state='bound' AND legacy.receiver_user_id=a.user_id
                                  AND legacy.receiver_user_generation=a.user_generation))
                   )) OR EXISTS (
                   SELECT 1 FROM flow_roster_entries r
                    WHERE r.id=i.assignment_id AND r.flow_id=f.id AND r.status='active'
                      AND r.binding_state='bound' AND r.receiver_user_id=a.user_id
                      AND r.receiver_user_generation=a.user_generation
               ))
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
                WHERE i.status='completed' AND i.completed_at IS NOT NULL AND i.completed_at<=?
                  AND f.kind='normal' AND v.status!='preview' AND NOT EXISTS (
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
            return {"items": [], "cursor": run.get("cursor", ""),
                "lastCompletedAt": run.get("lastCompletedAt", ""), "coverage": "complete"}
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
               "status": "running" if page["coverage"] == "partial" else "complete",
               "enumerationComplete": page["coverage"] == "complete"}
    if updated["status"] == "complete":
        updated["finishedAt"] = _now()
    current_state().put(_run_key(identity, run_id), updated)
    return updated


def _queue_has_capacity(identity):
    from app.repositories import memory_agent_jobs as jobs

    active = [job for key, job in current_state().scan("subjects/")
              if "/memoryAgent/jobs/" in key and job.get("status") in {"queued", "leased"}]
    return (len(active) < jobs.MAX_QUEUED_GLOBAL
            and sum(job.get("subjectKey") == identity for job in active) < jobs.MAX_QUEUED_PER_SUBJECT)


def _archive_flow_reviews(connection, account_id, instance_id, kwargs):
    """Replay only review records linked to an immutable submission."""
    from app.repositories import memory_agent_queries as queries
    from app.repositories import memory_flow_sessions as sessions

    reviews = []
    for row in connection.execute(
        """SELECT m.* FROM audit_manual_reviews m WHERE m.flow_instance_id=?
           ORDER BY m.created_at,m.id""", (instance_id,),
    ).fetchall():
        evidence = json.loads(row["evidence_snapshot"])
        sources = evidence.get("sources", [])
        if not sources or not isinstance(sources[0], dict) or type(evidence.get("passed")) is not bool:
            raise queries.MemoryAccessError("unavailable")
        reviews.append((row["node_instance_id"], sources[0].get("submissionId"), row["id"],
                        "teacher", "approved" if evidence["passed"] else "rejected", row["created_at"]))
    if connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='audit_jobs'").fetchone():
        for row in connection.execute(
            """SELECT j.*,s.status AS submission_status FROM audit_jobs j
               JOIN node_submissions s ON s.id=j.submission_id
               JOIN node_instances n ON n.id=s.node_instance_id
               WHERE n.flow_instance_id=? AND j.status='succeeded'
                 AND ((s.status='approved' AND j.finished_at=n.approved_at)
                      OR (s.status='rejected' AND json_valid(j.result_json)
                          AND json_type(j.result_json,'$.passed')='false')) ORDER BY j.finished_at,j.id""", (instance_id,),
        ).fetchall():
            # A successful intermediate step is not a final review transition.
            if not row["finished_at"]:
                raise queries.MemoryAccessError("unavailable")
            reviews.append((row["node_instance_id"], row["submission_id"], row["id"],
                            "system", row["submission_status"], row["finished_at"]))
    for node_id, submission_id, review_id, actor, status, occurred_at in reviews:
        if not submission_id or not sessions._append_review_transition(
            account_id, node_id, submission_id, review_id, actor, status, occurred_at, **kwargs,
        ):
            raise queries.MemoryAccessError("unavailable")


def _archive_flow_source(connection, account_id, item, *, user_id=None, user_generation=None):
    """Replay real immutable submissions, then pin the authorized completed ledger."""
    from app.repositories import memory_agent_jobs as jobs
    from app.repositories import memory_agent_queries as queries
    from app.repositories import memory_flow_sessions as sessions

    instance_id = item["flowInstanceId"]
    kwargs = {"user_id": user_id, "user_generation": user_generation} if user_id is not None else {}
    resolved = sessions._session_scope(connection, account_id, instance_id, **kwargs)
    if resolved is None:
        raise queries.MemoryAccessError("forbidden")
    subject, flow, _ = resolved
    session_id, path = sessions._session_path(flow, subject)
    if not sessions._capture_flow_operation("enter_flow", account_id, flow_instance_id=instance_id, **kwargs):
        raise queries.MemoryAccessError("unavailable")
    submissions = connection.execute(
        """SELECT n.id AS node_instance_id,s.idempotency_key
           FROM node_instances n JOIN node_submissions s ON s.node_instance_id=n.id
           WHERE n.flow_instance_id=? ORDER BY s.submitted_at,s.attempt_no,s.id""", (instance_id,),
    ).fetchall()
    for submission in submissions:
        if not sessions._capture_flow_operation(
            "submit_node", account_id, str(submission["node_instance_id"]),
            submission_idempotency_key=str(submission["idempotency_key"]), **kwargs,
        ):
            raise queries.MemoryAccessError("unavailable")
    _archive_flow_reviews(connection, account_id, instance_id, kwargs)
    sessions._record_flow_completion(
        path, sessions._meta(session_id, subject, flow), flow,
        {"status": "completed", "completed_at": item["completedAt"]},
    )
    meta, events, partial = queries._read_records(path)
    completed_events = jobs._completed_flow_events(connection, meta, events)
    if partial or not completed_events:
        raise queries.MemoryAccessError("unavailable")
    scope = jobs._queue_scope(subject, [session_id], {session_id: len(completed_events)})
    snapshot = queries.load_session(scope, session_id, connection=connection)
    return scope, snapshot


def _enqueue_flow_page(identity, run_id, run, page, account_id, worker_id, *,
                       user_id=None, user_generation=None):
    from app.repositories import memory_agent_jobs as jobs
    from app.repositories import memory_agent_queries as queries

    tx = current_state()
    queued, processed = [], 0
    blocked = False
    last = run
    with get_connection() as connection:
        for item in page["items"]:
            instance_id = item["flowInstanceId"]
            coverage_key = f"subjects/{identity}/memoryAgent/backfillCoverage/{instance_id}"
            membership_key = _run_key(identity, run_id) + "/items/" + instance_id
            receipt = tx.get(coverage_key)
            # Never replace a failed job or its possibly committed recovery handle.
            if isinstance(receipt, dict) and receipt.get("jobId"):
                tx.put(membership_key, {"flowInstanceId": instance_id})
                processed += 1
                last = {"cursor": instance_id, "lastCompletedAt": item["completedAt"]}
                continue
            if not _queue_has_capacity(identity):
                blocked = True
                break
            try:
                scope, snapshot = _archive_flow_source(
                    connection, account_id, item, user_id=user_id, user_generation=user_generation,
                )
            except queries.MemoryAccessError as error:
                reason = getattr(error, "status", "unavailable")
                terminal = reason in {"forbidden", "stale_reference"}
                tx.put(coverage_key, {"flowInstanceId": instance_id, "runId": run_id,
                                     "status": "skipped" if terminal else "deferred",
                                     "reason": reason, "updatedAt": _now()})
                if not terminal:
                    blocked = True
                    break
                tx.put(membership_key, {"flowInstanceId": instance_id})
                processed += 1
                last = {"cursor": instance_id, "lastCompletedAt": item["completedAt"]}
                continue
            if snapshot["subjectKey"] != identity:
                raise ValueError("Backfill source identity does not match")
            session_id = scope["authorizedSessionRefs"][0]
            source_version = snapshot["sourceVersion"]
            job_id = digest(["memory-history-backfill", run_id, instance_id])
            operation_id = digest(["memory-history-backfill-operation", run_id, instance_id])
            scope.update(taskId=job_id, operationId=operation_id)
            now = _now()
            tx.put(jobs._job_key(identity, job_id), {
                "subjectKey": identity, "jobId": job_id, "operationId": operation_id,
                "sourceSessionRef": session_id, "sourceVersion": source_version,
                "chatSessionRefs": [], "sourceFingerprint": jobs._job_fingerprint(
                    scope, {"sessionRef": session_id, "sourceVersion": source_version}),
                "scope": scope, "status": "queued", "attempts": 0, "createdAt": now,
                "nextAttemptAt": now, "backfillRunId": run_id, "flowInstanceId": instance_id,
                "workerId": worker_id,
            })
            tx.put(coverage_key, {"flowInstanceId": instance_id, "jobId": job_id,
                                  "runId": run_id, "queuedAt": now, "status": "queued",
                                  "sourceVersion": source_version, "sourceCoverage": snapshot["coverage"]})
            tx.put(membership_key, {"flowInstanceId": instance_id})
            queued.append(instance_id)
            processed += 1
            last = {"cursor": instance_id, "lastCompletedAt": item["completedAt"]}
    advanced_page = {**page, **{k: last.get(k, "") for k in ("cursor", "lastCompletedAt")},
                     "coverage": "partial" if blocked else page["coverage"]}
    updated = _advance_backfill_run(identity, run_id, run, advanced_page, processed)
    return {"runId": run_id, "queued": len(queued), "items": queued,
            "coverage": "pending", "enumerationComplete": updated.get("status") == "complete",
            "cursor": updated.get("cursor", ""), "blocked": blocked}


@command
def enqueue_backfill_extraction(student_account_id, run_id, limit=10, worker_id="memory-history-backfill"):
    """Internal legacy adapter for an explicitly enabled range."""
    identity = subject_key("student", int(student_account_id))
    run = current_state().get(_run_key(identity, run_id))
    if run is None:
        raise ValueError("Backfill run does not exist")
    if run.get("dryRun") is True:
        raise ValueError("dry-run backfill cannot enqueue extraction")
    return _enqueue_flow_page(identity, run_id, run, _read_backfill_page(int(student_account_id), run, limit),
                              int(student_account_id), worker_id)


@command
def enqueue_user_backfill_extraction(
    user_id, user_generation, run_id, limit=10, worker_id="memory-history-backfill",
):
    """Explicitly queue one authorized page for the current user generation."""
    identity = _user_identity(user_id, user_generation)
    run = current_state().get(_run_key(identity, run_id))
    if run is None or (run.get("userId"), run.get("userGeneration")) != (user_id, user_generation):
        raise ValueError("User backfill run does not exist")
    if run.get("dryRun") is True:
        raise ValueError("dry-run backfill cannot enqueue extraction")
    return _enqueue_flow_page(identity, run_id, run, _read_user_backfill_page(user_id, user_generation, run, limit),
                              None, worker_id, user_id=user_id, user_generation=user_generation)


@command
def _discover_unified_backfill_subjects(cutoff, limit):
    """Rotate through distinct canonical pairs, including mapped historical rows."""
    tx = current_state()
    cursor_key = "control/memoryHistoryBackfill/users/" + digest(cutoff)
    cursor = tx.get(cursor_key, ["", ""])
    with get_connection() as connection:
        rows = connection.execute(
            """WITH candidates(user_id,user_generation) AS (
                 SELECT a.user_id,a.user_generation FROM flow_instances i
                 JOIN student_accounts a ON a.id=i.student_account_id
                 JOIN flow_versions v ON v.id=i.flow_version_id JOIN flows f ON f.id=v.flow_id
                 WHERE i.status='completed' AND i.completed_at<=? AND f.kind='normal'
                   AND v.status!='preview' AND a.status='active' AND a.account_kind='normal'
                   AND a.user_id IS NOT NULL AND a.user_generation IS NOT NULL
                   AND NOT EXISTS (SELECT 1 FROM flow_preview_sessions p WHERE p.flow_instance_id=i.id)
                   AND ((i.assignment_id IS NULL AND f.authoring_mode='legacy' AND EXISTS (
                       SELECT 1 FROM flow_roster_entries legacy WHERE legacy.flow_id=f.id AND legacy.status='active'
                         AND ((legacy.binding_state='legacy' AND legacy.student_no=a.student_no AND legacy.name=a.name)
                              OR (legacy.binding_state='bound' AND legacy.receiver_user_id=a.user_id
                                  AND legacy.receiver_user_generation=a.user_generation))
                   )) OR EXISTS (
                       SELECT 1 FROM flow_roster_entries r WHERE r.id=i.assignment_id AND r.flow_id=f.id
                         AND r.status='active' AND r.binding_state='bound' AND r.receiver_user_id=a.user_id
                         AND r.receiver_user_generation=a.user_generation))
                 UNION
                 SELECT i.receiver_user_id,i.receiver_user_generation FROM flow_instances i
                 JOIN flow_roster_entries r ON r.id=i.assignment_id
                 JOIN flow_versions v ON v.id=i.flow_version_id JOIN flows f ON f.id=v.flow_id
                 WHERE i.student_account_id IS NULL AND i.receiver_user_id IS NOT NULL
                   AND i.receiver_user_generation IS NOT NULL AND i.status='completed'
                   AND i.completed_at<=? AND f.kind='normal' AND v.status!='preview'
                   AND r.flow_id=f.id AND r.status='active' AND r.binding_state='bound'
                   AND r.receiver_user_id=i.receiver_user_id
                   AND r.receiver_user_generation=i.receiver_user_generation
                   AND NOT EXISTS (SELECT 1 FROM flow_preview_sessions p WHERE p.flow_instance_id=i.id)
               ) SELECT * FROM candidates WHERE (user_id,user_generation)>(?,?)
                 ORDER BY user_id,user_generation LIMIT ?""",
            (cutoff, cutoff, *cursor, max(1, min(int(limit), 100)) + 1),
        ).fetchall()
    maximum = max(1, min(int(limit), 100))
    started = deferred = 0
    for row in rows[:maximum]:
        try:
            start_user_backfill(row["user_id"], row["user_generation"], cutoff)
            started += 1
        except (ValueError, KeyError):
            deferred += 1
            tx.put("control/memoryHistoryBackfill/deferred/" + digest([row["user_id"], row["user_generation"]]),
                   {"userId": row["user_id"], "userGeneration": row["user_generation"],
                    "reason": "invalid_mapping_or_generation", "updatedAt": _now()})
    tx.put(cursor_key, [rows[maximum-1]["user_id"], rows[maximum-1]["user_generation"]]
           if len(rows) > maximum else ["", ""])
    return started, deferred


@command
def discover_backfill_subjects(limit=10, cutoff=None):
    """Rotate bounded preview discovery; never enable historical extraction."""
    from app.core.config import settings
    if not settings.memory_history_backfill_enabled:
        return {"disabled": True, "started": 0}
    tx = current_state()
    cutoff = cutoff or tx.get("control/memoryHistoryBackfillCutoff")
    if not isinstance(cutoff, str):
        cutoff = _now()
        tx.put("control/memoryHistoryBackfillCutoff", cutoff)
    maximum = max(1, min(int(limit), 100))
    cursor_key = "control/memoryHistoryBackfill/legacy/" + digest(cutoff)
    cursor = int(tx.get(cursor_key, 0))
    with get_connection() as connection:
        rows = connection.execute(
            """SELECT DISTINCT a.id FROM flow_instances i
               JOIN student_accounts a ON a.id=i.student_account_id
               JOIN flow_versions v ON v.id=i.flow_version_id JOIN flows f ON f.id=v.flow_id
               WHERE i.status='completed' AND i.completed_at<=? AND a.id>?
                 AND (a.user_id IS NULL OR a.user_generation IS NULL)
                 AND a.status='active' AND a.account_kind='normal' AND f.kind='normal'
                 AND v.status!='preview'
                 AND NOT EXISTS (SELECT 1 FROM flow_preview_sessions p WHERE p.flow_instance_id=i.id)
               ORDER BY a.id LIMIT ?""", (cutoff, cursor, maximum + 1),
        ).fetchall()
    started, deferred = 0, 0
    for row in rows[:maximum]:
        account_id = int(row["id"])
        tx.put("control/memoryHistoryBackfill/deferred/student-" + str(account_id),
               {"adapter": "student", "accountId": account_id, "reason": "missing_user_mapping",
                "updatedAt": _now()})
        deferred += 1
        # Keep the old read-only range available to migration operators.
        try:
            start_backfill(account_id, cutoff)
            started += 1
        except (ValueError, KeyError):
            continue
    tx.put(cursor_key, int(rows[maximum-1]["id"]) if len(rows) > maximum else 0)
    canonical_started, canonical_deferred = _discover_unified_backfill_subjects(cutoff, maximum)
    return {"disabled": False, "started": started + canonical_started,
            "deferred": deferred + canonical_deferred}


def _read_unified_items(cutoff, ceiling, after, limit):
    with get_connection() as connection:
        rows = connection.execute(
            """SELECT d.audit_id,d.user_id,d.user_generation,a.entity_id,a.created_at
               FROM unified_memory_event_delivery d JOIN audit_logs a ON a.id=d.audit_id
               WHERE d.session_ref IS NOT NULL AND a.action='task.completed'
                 AND a.entity_type='unified_task_event' AND a.created_at<=?
                 AND d.audit_id>? AND d.audit_id<=? ORDER BY d.audit_id LIMIT ?""",
            (cutoff, after, ceiling, limit + 1),
        ).fetchall()
    return ([{"auditId": row["audit_id"], "eventId": row["entity_id"],
              "userId": row["user_id"], "accountGeneration": row["user_generation"],
              "createdAt": row["created_at"]} for row in rows[:limit]], len(rows) > limit)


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
    page_size = max(1, min(int(limit), 500))
    with get_connection() as connection:
        ceiling = connection.execute("SELECT COALESCE(MAX(audit_id),0) FROM unified_memory_event_delivery").fetchone()[0]
    items, has_more = _read_unified_items(cutoff, ceiling, 0, page_size)
    record = {"runId": run_id, "cutoff": cutoff, "dryRun": True, "status": "preview",
              "cursor": 0, "processed": 0, "retryable": 0, "ceilingAuditId": ceiling,
              "pageSize": page_size, "hasMore": has_more,
              "createdAt": _now(), "items": items}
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
        return {"runId": run_id, "queued": 0, "items": [], "status": "applied", "enumerationComplete": True, "coverage": "pending"}
    if not isinstance(plan, dict) or plan.get("status") not in {"preview", "running"}:
        raise ValueError("Unified backfill preview does not exist")
    queued = []
    processed = 0
    items = plan.get("items", [])
    cursor = max(0, int(plan.get("cursor", 0)))
    if cursor >= len(items) and plan.get("hasMore"):
        after = items[-1]["auditId"] if items else plan.get("afterAuditId", 0)
        items, has_more = _read_unified_items(plan["cutoff"], plan["ceilingAuditId"], after, plan["pageSize"])
        plan = {**plan, "items": items, "hasMore": has_more, "afterAuditId": after}
        cursor = 0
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
                tx.put(key + "/receipts/skipped-" + str(item["auditId"]),
                       {"eventId": item["eventId"], "status": "skipped", "reason": item["skipReason"]})
                processed += 1
                continue
            blocked = True
            break
        subject_key_value = snapshot["subjectKey"]
        coverage_key = ("subjects/" + subject_key_value + "/memoryAgent/backfillCoverage/unified-" + item["eventId"])
        existing = tx.get(coverage_key)
        membership_key = key + "/receipts/" + str(item["auditId"])
        if isinstance(existing, dict) and existing.get("jobId"):
            tx.put(membership_key, {"coverageKey": coverage_key})
            processed += 1
            continue
        if not _queue_has_capacity(subject_key_value):
            blocked = True
            break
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
                              "jobId": job_id, "queuedAt": now, "status": "queued",
                              "sourceVersion": source_version, "sourceCoverage": snapshot["coverage"]})
        tx.put(membership_key, {"coverageKey": coverage_key})
        queued.append(item["eventId"])
        processed += 1
    next_cursor = cursor + processed
    complete = next_cursor >= len(items) and not plan.get("hasMore", False) and not blocked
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
            "status": plan["status"], "retryable": int(blocked),
            "enumerationComplete": complete, "coverage": "pending"}


def _coverage(identity):
    tx = current_state()
    runs = [value for _, value in tx.scan(f"subjects/{identity}{RUN_KEY}") if isinstance(value, dict) and "runId" in value]
    receipts = [value for _, value in tx.scan(f"subjects/{identity}/memoryAgent/backfillCoverage/")
                if isinstance(value, dict) and value.get("flowInstanceId")]
    def run_coverage(run):
        members = {value["flowInstanceId"] for _, value in tx.scan(_run_key(identity, run["runId"]) + "/items/")}
        matching = [receipt for receipt in receipts if receipt.get("flowInstanceId") in members
                    or (not members and receipt.get("runId") == run["runId"])]
        completed = sum(receipt.get("status") == "completed"
                        and receipt.get("documentCoverage") == "complete"
                        and receipt.get("sourceCoverage") == "complete" for receipt in matching)
        enumeration_complete = run.get("status") == "complete"
        return {"runId": run["runId"], "cutoff": run["cutoff"], "processed": run["processed"],
                "status": run.get("status", "running"), "enumerationComplete": enumeration_complete,
                "completed": completed,
                "complete": enumeration_complete and completed == int(run["processed"])}
    summaries = [run_coverage(run) for run in runs]
    return {"subjectKey": identity, "complete": bool(summaries) and all(run["complete"] for run in summaries),
            "runs": summaries, "receipts": receipts}


@command(read_only=True)
def coverage(student_account_id):
    return _coverage(subject_key("student", int(student_account_id)))


@command(read_only=True)
def user_coverage(user_id, user_generation):
    return _coverage(_user_identity(user_id, user_generation))


@command(read_only=True)
def unified_task_backfill_coverage(run_id):
    """Separate enumeration progress from actual extraction receipts."""
    tx = current_state()
    key = UNIFIED_BACKFILL_PREFIX + str(run_id)
    plan = tx.get(key)
    if not isinstance(plan, dict):
        raise ValueError("Unified backfill preview does not exist")
    members = [value for _, value in tx.scan(key + "/receipts/")]
    receipts = [tx.get(member["coverageKey"], {}) if member.get("coverageKey") else member for member in members]
    completed = sum(receipt.get("status") == "completed"
                    and receipt.get("documentCoverage") == "complete"
                    and receipt.get("sourceCoverage") == "complete" for receipt in receipts)
    enumeration_complete = plan.get("status") == "complete"
    return {"runId": run_id, "processed": plan.get("processed", 0), "completed": completed,
            "enumerationComplete": enumeration_complete,
            "complete": enumeration_complete and completed == int(plan.get("processed", 0)),
            "receipts": receipts}
