"""Bounded, resumable discovery of eligible completed flows that predate live extraction."""
import hashlib
import json
import uuid
from datetime import UTC, datetime

from app.core.database import get_connection
from app.core.extension_state import command, current_state, subject_key
from app.domain.sequence_contract import digest

MAX_PAGE = 100
RUN_KEY = "/memoryAgent/memoryBackfill/"


def _now():
    return datetime.now(UTC).isoformat()


def _run_key(identity, run_id):
    return f"subjects/{identity}{RUN_KEY}{run_id}"


@command
def start_backfill(student_account_id, cutoff, *, dry_run=True):
    """Record a stable range plan without touching live extraction watermarks."""
    from app.repositories.memory_consistency_sources import audit_memories
    identity = subject_key("student", int(student_account_id))
    run_id = digest([identity, cutoff, dry_run])
    tx = current_state()
    existing = tx.get(_run_key(identity, run_id))
    if existing is not None:
        return existing
    record = {"runId": run_id, "subjectKey": identity, "cutoff": cutoff, "dryRun": bool(dry_run),
              "cursor": "", "processed": 0, "createdAt": _now()}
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
        run.update(status="complete", finishedAt=_now(), cursor="")
        tx.put(_run_key(identity, run_id), run)
        return {"items": [], "cursor": "", "coverage": "complete", "run": run}
    last = rows[-1]
    # A short page still means more may follow; only an empty page proves the range ended.
    with get_connection() as connection:
        remaining = connection.execute(
            """SELECT 1 FROM flow_instances i JOIN student_accounts a ON a.id=i.student_account_id
               JOIN flow_versions v ON v.id=i.flow_version_id JOIN flows f ON f.id=v.flow_id
               WHERE i.student_account_id=? AND i.status='completed' AND i.completed_at IS NOT NULL
                 AND i.completed_at<=? AND a.status='active' AND a.account_kind='normal'
                 AND f.kind='normal' AND (i.completed_at, i.id) > (?, ?) LIMIT 1""",
            (int(student_account_id), run["cutoff"], last["completed_at"], last["id"])).fetchone()
    run.update(cursor=last["id"], processed=int(run["processed"]) + len(rows),
               lastCompletedAt=last["completed_at"], status="running" if remaining else "complete")
    tx.put(_run_key(identity, run_id), run)
    return {"items": [{"flowInstanceId": row["id"], "completedAt": row["completed_at"]} for row in rows],
            "cursor": last["id"], "coverage": "partial" if remaining else "complete", "run": run}


@command
def enqueue_backfill_extraction(student_account_id, run_id, limit=10, worker_id="memory-history-backfill"):
    """Queue silent extraction for one recorded page, idempotent per flow."""
    import uuid as local_uuid
    from app.repositories import memory_agent_jobs as jobs
    from app.repositories import memory_flow_sessions as sessions

    identity = subject_key("student", int(student_account_id))
    tx = current_state()
    run = tx.get(_run_key(identity, run_id))
    if run is None:
        raise ValueError("Backfill run does not exist")
    page = discover_backfill_page(int(student_account_id), run_id, limit)
    queued = []
    with get_connection() as connection:
        for item in page["items"]:
            scope = sessions._session_scope(connection, int(student_account_id), item["flowInstanceId"])
            if scope is None:
                continue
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
            if isinstance(existing_receipt, dict) and existing_receipt.get("status") == "completed":
                continue
            job_id = local_uuid.uuid4().hex
            source_scope["taskId"] = job_id
            source_scope["operationId"] = local_uuid.uuid4().hex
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
    return {"queued": len(queued), "items": queued, "coverage": page["coverage"], "cursor": page["cursor"]}


@command
def discover_backfill_subjects(limit=10, cutoff=None):
    """Start one range for each eligible student, bounded and idempotent by range."""
    from app.core.config import settings
    if not settings.memory_history_backfill_enabled:
        return {"disabled": True, "started": 0}
    cutoff = cutoff or _now()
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
            discover_backfill_page(int(row["student_account_id"]), run["runId"])
            started += 1
        except (ValueError, KeyError):
            continue
    return {"disabled": False, "started": started}


@command(read_only=True)
def coverage(student_account_id):
    identity = subject_key("student", int(student_account_id))
    runs = [value for key, value in current_state().scan(f"subjects/{identity}{RUN_KEY}")
            if isinstance(value, dict)]
    complete = bool(runs) and all(run.get("status") == "complete" for run in runs)
    return {"subjectKey": identity, "complete": complete,
            "runs": [{"runId": run["runId"], "cutoff": run["cutoff"], "processed": run["processed"],
                      "status": run.get("status", "running")} for run in runs]}
