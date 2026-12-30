from app.services.task_sequence_capture import capture_task_operation
import json
import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from app.core.database import get_connection
from app.domain.memory_consistency import SCRIPT_ID as CONSISTENCY_SCRIPT_ID, SEMANTIC_VERSION
from app.repositories.audit_policies import AuditPolicyConflictError, resolve_effective_audit_binding, resolve_effective_audit_policy
from app.repositories.flow_roster import assert_student_roster_access
from app.repositories.flow_runtime_state import advance_downstream, complete_flow_if_ready, version_config
from app.repositories.workflows import canonical_json
from app.services.audit_script_executor import AuditMaterial
from app.services.audit_script_catalog import AuditScriptCatalogError
from app.services.audit_script_parameters import AuditScriptParameterError
from app.services.notification_events import enqueue_review_event
from app.services.security import utc_now_iso

logger = logging.getLogger(__name__)


def _review_capture(job, review_id, status, occurred_at):
    if status not in {"approved", "rejected"}:
        return None
    if job["student_account_id"] is not None:
        return (
            int(job["student_account_id"]), str(job["node_instance_id"]), str(job["submission_id"]),
            str(review_id), "system", status, occurred_at,
        )
    if job["receiver_user_id"] and job["receiver_user_generation"]:
        return {
            "accountId": None, "nodeInstanceId": str(job["node_instance_id"]),
            "submissionId": str(job["submission_id"]), "reviewId": str(review_id),
            "actor": "system", "status": status, "occurredAt": occurred_at,
            "userId": str(job["receiver_user_id"]),
            "userGeneration": str(job["receiver_user_generation"]),
        }
    return None


def _persist_review_capture(capture):
    from app.repositories.memory_flow_sessions import capture_review_transition

    if isinstance(capture, dict):
        return capture_review_transition(
            capture["accountId"], capture["nodeInstanceId"], capture["submissionId"],
            capture["reviewId"], capture["actor"], capture["status"], capture["occurredAt"],
            user_id=capture["userId"], user_generation=capture["userGeneration"],
        )
    return capture_review_transition(*capture)

RETRY_DELAYS_SECONDS = (1, 5, 15)


class AuditJobConflictError(ValueError):
    pass


class ManualApprovalValidationError(ValueError):
    pass


def _publisher_scope(connection, owner: int | str | dict[str, object]) -> tuple[str, tuple[object, ...]]:
    """Authorize manual approval by the flow publisher's canonical user pair."""
    if isinstance(owner, dict):
        from app.repositories.flow_authorization import current_flow_reviewer

        actor = current_flow_reviewer(connection, owner)
        if actor is None:
            return "0=1", ()
        user_id, generation = actor.get("userId"), actor.get("userGeneration")
        if not isinstance(user_id, str) or not user_id or not isinstance(generation, str) or not generation:
            return "0=1", ()
        legacy = actor.get("accountId", actor.get("id"))
        return (
            "((f.publisher_user_id=? AND f.publisher_user_generation=?) "
            "OR (f.publisher_user_id IS NULL AND f.owner_id=?))",
            (user_id, generation, str(legacy)),
        )
    return "f.owner_id=?", (str(owner),)


def _actor_id(owner: int | str | dict[str, object]) -> str:
    if isinstance(owner, dict) and owner.get("userId"):
        return str(owner["userId"])
    return str(owner)


@dataclass(frozen=True)
class ClaimedAuditJob:
    id: str
    script_id: str
    script_generation: int
    script_content_hash: str
    policy_generation: int
    policy_hash: str
    script_params: dict[str, object]
    script_settings: dict[str, object]
    materials: list[AuditMaterial]
    context: dict[str, object]


def create_audit_job(
    connection,
    *,
    submission_id: str,
    node_instance_id: str,
    flow_id: str,
    node_key: str,
    script_id: str,
    script_generation: int,
    script_content_hash: str,
    policy_generation: int,
    policy_hash: str,
    script_params: dict[str, object],
    script_settings: dict[str, object],
    now: str,
    step_index: int | None = None,
    snapshot: dict | None = None,
) -> str:
    job_id = str(uuid.uuid4())
    connection.execute(
        """
        INSERT INTO audit_jobs
            (id, submission_id, node_instance_id, flow_id, node_key, script_id,
             script_generation, script_content_hash, policy_generation, policy_hash,
             effective_params_json, effective_settings_json, step_index, snapshot_json, max_retries, status,
             next_attempt_at, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?)
        """,
        (
            job_id, submission_id, node_instance_id, flow_id, node_key, script_id,
            script_generation, script_content_hash, policy_generation, policy_hash,
            canonical_json(script_params), canonical_json(script_settings), step_index, canonical_json(snapshot or {}),
            3, now, now, now,
        ),
    )
    return job_id


def _uses_live_review_parameters(connection, job):
    if job['script_id'] == CONSISTENCY_SCRIPT_ID:
        return False
    row = connection.execute("SELECT config_snapshot FROM flow_versions WHERE id = ?", (job['flow_version_id'],)).fetchone()
    return bool(row and any(n['id'] == job['node_key'] and n.get('kind') in {'file', 'confirmation'}
                           for n in json.loads(row['config_snapshot'])['nodes']))


def _record_execution(connection, entity_type, entity_id, record, now):
    connection.execute("""INSERT INTO audit_logs (action, entity_type, entity_id, after_data, created_at)
        VALUES ('file_audit_execution', ?, ?, ?, ?)""",
        (entity_type, entity_id, canonical_json(record), now))


def claim_next_audit_job() -> ClaimedAuditJob | None:
    now = utc_now_iso()
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            """
            SELECT j.id FROM audit_jobs j
            LEFT JOIN audit_script_runtime_states r ON r.script_id = j.script_id
            JOIN node_submissions s ON s.id = j.submission_id
            JOIN node_instances n ON n.id = j.node_instance_id
            JOIN flow_instances i ON i.id = n.flow_instance_id
            JOIN flow_versions v ON v.id = i.flow_version_id
            LEFT JOIN audit_runs run ON run.submission_id = j.submission_id
            WHERE j.status = 'pending' AND j.next_attempt_at <= :now
              AND n.attempt_no = s.attempt_no
              AND ((j.script_id = :consistency AND v.status = 'published'
                    AND (n.status = 'reviewing' OR
                         (json_extract(j.snapshot_json, '$.policy.mode') = 'observe'
                          AND n.status IN ('approved', 'rejected', 'audit_error')) OR
                         (json_extract(j.snapshot_json, '$.recheckingAmendment') = 1
                          AND n.status IN ('approved', 'rejected'))))
                OR (j.script_id != :consistency AND n.status = 'reviewing'
              AND ((j.step_index IS NULL AND (run.submission_id IS NULL OR
                    (run.status = 'active' AND json_extract(run.steps_json, '$[' || run.step_index || ']') = 'ai')))
                OR (j.step_index IS NOT NULL AND run.status = 'active' AND run.step_index = j.step_index))
              AND r.status = 'ready' AND r.generation = j.script_generation
              AND r.content_hash = j.script_content_hash
              AND (SELECT COUNT(*) FROM audit_jobs active
                   WHERE active.script_id = j.script_id AND active.status = 'running') < r.max_concurrency
              AND NOT EXISTS (SELECT 1 FROM audit_jobs c WHERE c.submission_id=j.submission_id
                  AND c.script_id=:consistency AND json_extract(c.snapshot_json, '$.policy.mode')='enforce'
                  AND (c.status != 'succeeded' OR COALESCE(json_extract(c.result_json, '$.consistency.outcome'), '') != 'step_passed'))))
              AND (v.status != 'preview' OR EXISTS (SELECT 1 FROM flow_preview_sessions p
                   WHERE p.flow_instance_id = i.id AND p.status = 'active' AND p.expires_at > :now))
            ORDER BY j.step_index IS NULL, j.next_attempt_at, j.created_at, j.step_index
            LIMIT 1
            """,
            {"now": now, "consistency": CONSISTENCY_SCRIPT_ID},
        ).fetchone()
        if row is None:
            return None
        job_id = str(row["id"])
        updated = connection.execute(
            """
            UPDATE audit_jobs SET status = 'running', attempt_count = attempt_count + 1,
                claimed_at = ?, updated_at = ?
            WHERE id = ? AND status = 'pending'
            """,
            (now, now, job_id),
        ).rowcount
        if updated != 1:
            return None
        job = connection.execute(
            """
            SELECT j.*, s.attempt_no, n.flow_instance_id, i.flow_version_id
            FROM audit_jobs j
            JOIN node_submissions s ON s.id = j.submission_id
            JOIN node_instances n ON n.id = j.node_instance_id
            JOIN flow_instances i ON i.id = n.flow_instance_id
            WHERE j.id = ?
            """,
            (job_id,),
        ).fetchone()
        model_id = None
        if _uses_live_review_parameters(connection, job):
            binding = _resolve_job_binding(connection, job)
            model_id = binding['modelCardId']
            connection.execute("""UPDATE audit_jobs SET policy_generation = ?, policy_hash = ?,
                effective_params_json = ?, effective_settings_json = ?, snapshot_json = ? WHERE id = ?""",
                (binding['policyGeneration'], binding['policyHash'], canonical_json(binding['params']),
                 canonical_json(binding['settings']), canonical_json(binding.get('snapshot', {})), job_id))
            job = {**dict(job), 'policy_generation': binding['policyGeneration'], 'policy_hash': binding['policyHash'],
                   'effective_params_json': canonical_json(binding['params']), 'effective_settings_json': canonical_json(binding['settings']),
                   'snapshot_json': canonical_json(binding.get('snapshot', {}))}
            _record_execution(connection, 'audit_job', job_id,
                              {**dict(job), 'modelCardId': model_id}, now)
        from app.repositories.submission_files import rows as submission_file_rows

        file_rows = submission_file_rows(
            connection, str(job["submission_id"]), order="display_order, created_at, id",
        )
        materials = [
            AuditMaterial(
                id=file["id"], name=file["original_name"], storage_key=file["storage_key"],
                content_type=file["content_type"], size=int(file["size_bytes"]),
                sha256=file["sha256"], page_count=int(file["page_count"]),
            )
            for file in file_rows
        ]
        return ClaimedAuditJob(
            id=job_id,
            script_id=job["script_id"],
            script_generation=int(job["script_generation"]),
            script_content_hash=job["script_content_hash"],
            policy_generation=int(job["policy_generation"]),
            policy_hash=job["policy_hash"],
            script_params=json.loads(job["effective_params_json"]),
            script_settings=json.loads(job["effective_settings_json"]),
            materials=materials,
            context={
                "flowId": job["flow_id"], "flowVersionId": job["flow_version_id"],
                "flowInstanceId": job["flow_instance_id"],
                "nodeInstanceId": job["node_instance_id"], "nodeKey": job["node_key"],
                "submissionId": job["submission_id"], "attemptNo": int(job["attempt_no"]),
                "claimAttempt": int(job["attempt_count"]),
                "policyVersion": int(json.loads(job["snapshot_json"]).get("policy", {}).get("schemaVersion", 0)),
                **({"stepModelCardId": model_id} if model_id else {}),
            },
        )


def audit_job_execution_allowed(job_id: str) -> bool:
    with get_connection() as connection:
        job = _current_job_context(connection, job_id)
        return bool(job and job["job_status"] == "running" and _audit_write_allowed(connection, job) and _generation_matches(connection, job))


def complete_audit_job(job_id: str, result: dict[str, object]) -> None:
    now = utc_now_iso()
    review_capture = None
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        job = _current_job_context(connection, job_id)
        if job is None or job["job_status"] != "running":
            return
        if not _audit_write_allowed(connection, job) or not _generation_matches(connection, job):
            return
        from app.repositories.memory_consistency import allow_finalization
        if not allow_finalization(connection, job["submission_id"]):
            connection.execute(
                "UPDATE audit_jobs SET status='pending', claimed_at=NULL, next_attempt_at=?, updated_at=? WHERE id=?",
                (now, now, job_id),
            )
            return
        connection.execute(
            """UPDATE audit_jobs SET status = 'succeeded', result_json = ?, error_message = NULL,
               finished_at = ?, updated_at = ? WHERE id = ? AND status = 'running'""",
            (canonical_json(result), now, now, job_id),
        )
        if not _is_current_attempt(job) or job["node_status"] not in {"reviewing", "audit_error"}:
            return
        if _uses_live_review_parameters(connection, job):
            _record_execution(connection, 'audit_job', job_id,
                              {'attempt': job['attempt_count'], 'result': result, 'status': 'succeeded'}, now)
        passed = result.get("passed") is True
        from app.repositories.file_reviews import finish_step
        if finish_step(connection, job["submission_id"], "ai", passed, now):
            state = connection.execute(
                "SELECT status FROM node_submissions WHERE id = ?", (job["submission_id"],)
            ).fetchone()
            if state is not None and state["status"] in {"approved", "rejected"}:
                review_capture = _review_capture(job, job_id, str(state["status"]), now)
        else:
            next_status = "approved" if passed else "rejected"
            connection.execute("UPDATE node_submissions SET status = ? WHERE id = ?", (next_status, job["submission_id"]))
            updated = connection.execute(
                """UPDATE node_instances SET status = ?, approved_at = ?
                   WHERE id = ? AND status IN ('reviewing', 'audit_error')""",
                (next_status, now if passed else None, job["node_instance_id"]),
            ).rowcount
            if updated == 1:
                enqueue_review_event(
                    connection,
                    submission_id=str(job["submission_id"]),
                    status=next_status,
                )
            if passed and updated == 1:
                config = version_config(connection, job["flow_version_id"])
                advance_downstream(connection, job["flow_instance_id"], job["flow_version_id"], config)
                complete_flow_if_ready(connection, job["flow_instance_id"], now)
                from app.repositories.unified_task_completion import record_task_completed
                record_task_completed(connection, job["flow_instance_id"], now)
            if updated == 1:
                review_capture = _review_capture(job, job_id, next_status, now)
    if review_capture is not None:
        try:
            _persist_review_capture(review_capture)
        except Exception:
            logger.exception("Audit result committed; Memory Session review capture deferred (%s)", job_id)


def manual_approve_audit_job(
    node_instance_id: str,
    submission_id: str,
    teacher_id: int | str | dict[str, object],
    reason: str,
) -> list[str]:
    clean_reason = reason.strip()
    if not clean_reason or len(clean_reason) > 500:
        raise ManualApprovalValidationError("人工审核备注长度必须为 1–500 个字符")
    now = utc_now_iso()
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        owner_predicate, owner_args = _publisher_scope(connection, teacher_id)
        row = connection.execute(
            f"""
            SELECT n.id AS node_instance_id, n.node_key, n.status AS node_status,
                   n.attempt_no AS node_attempt, n.flow_instance_id,
                   i.student_account_id, i.receiver_user_id, i.receiver_user_generation,
                   s.id AS submission_id, s.attempt_no AS submission_attempt,
                   s.status AS submission_status,
                   j.id AS job_id, j.status AS job_status,
                   i.flow_version_id, v.flow_id
            FROM node_instances n
            JOIN flow_instances i ON i.id = n.flow_instance_id
            JOIN flow_versions v ON v.id = i.flow_version_id
            JOIN flows f ON f.id = v.flow_id
            LEFT JOIN node_submissions s
              ON s.node_instance_id = n.id AND s.attempt_no = n.attempt_no
            LEFT JOIN audit_jobs j ON j.submission_id = s.id AND j.step_index IS NULL
            WHERE n.id = ? AND {owner_predicate} AND v.status = 'published'
            """,
            (node_instance_id, *owner_args),
        ).fetchone()
        if row is None:
            raise KeyError(node_instance_id)
        if connection.execute("SELECT 1 FROM audit_runs WHERE submission_id = ?", (submission_id,)).fetchone():
            raise AuditJobConflictError("该文件使用顺序审核，请在文件节点的人工审核入口处理")
        if row["submission_id"] != submission_id:
            raise AuditJobConflictError("学生提交已变化，请刷新后重新审核")
        from app.repositories.memory_consistency import allow_finalization
        if not allow_finalization(connection, submission_id):
            connection.commit()
            raise AuditJobConflictError("记忆一致性证据已变化，等待重新核对")
        if row["job_id"] is None:
            raise AuditJobConflictError("当前提交不需要人工审核")
        if row["node_status"] not in {"reviewing", "rejected", "audit_error"}:
            raise AuditJobConflictError("当前节点状态不可人工通过")
        if row["submission_status"] not in {"reviewing", "rejected", "audit_error"}:
            raise AuditJobConflictError("当前提交状态不可人工通过")
        if int(row["submission_attempt"]) != int(row["node_attempt"]):
            raise AuditJobConflictError("学生提交已变化，请刷新后重新审核")
        from app.repositories.submission_files import rows as submission_file_rows

        file_count = len(submission_file_rows(connection, submission_id))
        if int(file_count) == 0:
            raise AuditJobConflictError("当前提交没有可审核材料")

        result = {
            "schemaVersion": "1.0",
            "passed": True,
            "reason": "经由人工审核通过",
            "details": {
                "reviewSource": "manual",
                "reviewerId": _actor_id(teacher_id),
                "reviewedAt": now,
            },
        }
        running_job_ids = [str(row["job_id"])] if row["job_status"] == "running" else []
        connection.execute(
            """
            UPDATE audit_jobs
            SET status = 'succeeded', result_json = ?, error_message = NULL,
                cancellation_reason = NULL, finished_at = ?, updated_at = ?
            WHERE id = ?
            """,
            (canonical_json(result), now, now, row["job_id"]),
        )
        connection.execute(
            "UPDATE node_submissions SET status = 'approved' WHERE id = ?",
            (submission_id,),
        )
        connection.execute(
            """
            UPDATE node_instances
            SET status = 'approved', approved_at = ?
            WHERE id = ?
            """,
            (now, node_instance_id),
        )
        enqueue_review_event(
            connection,
            submission_id=str(submission_id),
            status="approved",
        )
        config = version_config(connection, str(row["flow_version_id"]))
        advance_downstream(
            connection,
            str(row["flow_instance_id"]),
            str(row["flow_version_id"]),
            config,
        )
        complete_flow_if_ready(connection, str(row["flow_instance_id"]), now)
        from app.repositories.unified_task_completion import record_task_completed
        record_task_completed(connection, str(row["flow_instance_id"]), now)
        connection.execute(
            """
            INSERT INTO audit_logs
                (actor_id, action, entity_type, entity_id, after_data, reason, created_at)
            VALUES (?, 'manual_audit_approved', 'node_instance', ?, ?, ?, ?)
            """,
            (
                str(teacher_id),
                node_instance_id,
                canonical_json({"submissionId": submission_id, "result": result}),
                clean_reason,
                now,
            ),
        )
        review_capture = None
        if row["student_account_id"] is not None:
            review_capture = (
                int(row["student_account_id"]), str(node_instance_id), str(submission_id),
                "manual-audit-approval:" + str(submission_id) + ":" + now, "teacher", "approved", now,
            )
        elif row["receiver_user_id"] and row["receiver_user_generation"]:
            review_capture = {
                "accountId": None, "nodeInstanceId": str(node_instance_id),
                "submissionId": str(submission_id),
                "reviewId": "manual-audit-approval:" + str(submission_id) + ":" + now,
                "actor": "teacher", "status": "approved", "occurredAt": now,
                "userId": str(row["receiver_user_id"]),
                "userGeneration": str(row["receiver_user_generation"]),
            }
        result = running_job_ids
    if review_capture is not None:
        try:
            _persist_review_capture(review_capture)
        except Exception:
            logger.exception("Manual approval committed; Memory Session review capture deferred (%s)", submission_id)
    return result


def fail_audit_job(job_id: str, message: str, *, retry: bool = True) -> None:
    now = datetime.now(UTC)
    now_iso = now.isoformat()
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        job = _current_job_context(connection, job_id)
        if job is None or job["job_status"] != "running":
            return
        if not _audit_write_allowed(connection, job) or not _generation_matches(connection, job):
            return
        if _uses_live_review_parameters(connection, job):
            _record_execution(connection, 'audit_job', job_id,
                              {'attempt': job['attempt_count'], 'status': 'failed', 'error': message}, now_iso)
        state = json.loads(job["snapshot_json"])
        if job["script_id"] == CONSISTENCY_SCRIPT_ID and state.get("policy", {}).get("schemaVersion") == 3:
            # Retry transient verification failures without turning them into content verdicts.
            delay = min(300, 5 * 2 ** min(int(job["attempt_count"]), 6))
            state["v3"] = {**state.get("v3", {}), "phase": "retry_wait"}
            connection.execute(
                """UPDATE audit_jobs SET status='pending', next_attempt_at=?, error_message=?,
                   claimed_at=NULL, updated_at=?, snapshot_json=? WHERE id=?""",
                ((now + timedelta(seconds=delay)).isoformat(), message, now_iso, canonical_json(state), job_id))
            return
        attempt_count = int(job["attempt_count"])
        if job["script_id"] == CONSISTENCY_SCRIPT_ID:
            attempt_count -= json.loads(job["snapshot_json"]).get("retryFromAttempt", 0)
        if retry and attempt_count <= min(job["max_retries"], len(RETRY_DELAYS_SECONDS)):
            next_attempt = now + timedelta(seconds=RETRY_DELAYS_SECONDS[attempt_count - 1])
            connection.execute(
                """UPDATE audit_jobs SET status = 'pending', next_attempt_at = ?,
                   error_message = ?, claimed_at = NULL, updated_at = ? WHERE id = ?""",
                (next_attempt.isoformat(), message, now_iso, job_id),
            )
            return
        connection.execute(
            """UPDATE audit_jobs SET status = 'failed', error_message = ?,
               finished_at = ?, updated_at = ? WHERE id = ?""",
            (message, now_iso, now_iso, job_id),
        )
        if _is_current_attempt(job) and not _consistency_job_is_non_mutating(job):
            connection.execute("UPDATE node_submissions SET status = 'audit_error' WHERE id = ?", (job["submission_id"],))
            connection.execute(
                """UPDATE node_instances SET status = 'audit_error', approved_at = NULL
                   WHERE id = ? AND status = 'reviewing'""",
                (job["node_instance_id"],),
            )


def cancel_audit_jobs_for_script(script_id: str, reason: str) -> list[str]:
    return _cancel_jobs("j.script_id = ?", (script_id,), reason)


def cancel_audit_jobs_for_policy(flow_id: str, node_key: str, reason: str) -> list[str]:
    return _cancel_jobs("j.flow_id = ? AND j.node_key = ?", (flow_id, node_key), reason)


def cancel_audit_job(job_id: str, reason: str) -> list[str]:
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        changed = connection.execute(
            """UPDATE audit_jobs SET status='cancelled', cancellation_reason=?, finished_at=?, updated_at=?
               WHERE id=? AND script_id=? AND status IN ('pending','running')
                 AND (json_extract(snapshot_json, '$.policy.mode')='observe'
                      OR json_extract(snapshot_json, '$.recheckingAmendment')=1)""",
            (reason, utc_now_iso(), utc_now_iso(), job_id, CONSISTENCY_SCRIPT_ID),
        ).rowcount
        if changed:
            return [job_id]
    return _cancel_jobs("j.id = ?", (job_id,), reason)


def _v3_job(connection, job_id):
    job = _current_job_context(connection, job_id)
    if job is None or json.loads(job["snapshot_json"]).get("policy", {}).get("schemaVersion") != 3:
        return None
    return job


def finish_v3_audit(
    job_id: str,
    attempt: int,
    target_fingerprint: str,
    expected_epoch: str,
    candidate_fingerprint: str,
    evaluation: dict,
    *,
    context_version: int = 0,
) -> tuple | None:
    """Persist a complete v3 evaluation without treating technical failure as a conflict."""
    now = utc_now_iso()
    if context_version == 1:
        from app.repositories.memory_variable_projection import finish_context_audit
        return finish_context_audit(job_id, attempt, target_fingerprint, expected_epoch,
                                    candidate_fingerprint, evaluation)
    from app.repositories.memory_consistency_progress import candidate_epoch_for
    live_epoch = candidate_epoch_for(job_id)
    if live_epoch is None or live_epoch != expected_epoch:
        # Stale candidates go back to the queue; the student keeps reviewing.
        resume_v3_claim(job_id, attempt)
        with get_connection() as connection:
            job = _v3_job(connection, job_id)
            if job is not None:
                connection.execute(
                    "UPDATE node_submissions SET status='reviewing' WHERE id=? AND status IN ('reviewing','audit_error')",
                    (job["submission_id"],))
                connection.execute(
                    "UPDATE node_instances SET status='reviewing', approved_at=NULL WHERE id=? AND status IN ('reviewing','audit_error')",
                    (job["node_instance_id"],))
                connection.commit()
        return None
    return _persist_v3_audit(job_id, attempt, target_fingerprint, expected_epoch, candidate_fingerprint, evaluation, now)


def _persist_v3_audit(job_id, attempt, target_fingerprint, expected_epoch, candidate_fingerprint,
                      evaluation, now, *, verify_context=False):
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        job = _v3_job(connection, job_id)
        if job is None or job["job_status"] != "running" or int(job["attempt_count"]) != attempt:
            return None
        from app.repositories.memory_consistency import snapshot
        data = snapshot(connection, job_id)
        stored = (json.loads(job["snapshot_json"]).get("v3") or {}).get("epoch")
        current = data is not None and data["fingerprint"] == target_fingerprint and stored == expected_epoch
        if current and verify_context:
            from app.repositories.memory_candidate_supports import candidate_epoch
            from app.repositories.memory_variable_projection import read_candidate_fingerprint
            current = (data["policy"].get("alignmentContextVersion") == 1
                       and candidate_epoch(data["subject"]) == expected_epoch)
            if current:
                live_candidates = read_candidate_fingerprint(connection, data)
                if live_candidates is None:
                    raise ValueError("Candidate projection incomplete before finalization")
                current = live_candidates == candidate_fingerprint
        if not current:
            connection.execute(
                """UPDATE audit_jobs SET status='pending', claimed_at=NULL, next_attempt_at=?, updated_at=?,
                   snapshot_json=json_set(snapshot_json, '$.v3.phase', 'retry_wait') WHERE id=?
                   AND status='running'""", (now, now, job_id))
            return None
        receipt = {"schemaVersion": 3, "outcome": evaluation["outcome"], "reasonCodes": evaluation["reasonCodes"],
                   "conflicts": evaluation["conflicts"], "matchedRefs": evaluation["matchedRefs"],
                   "fieldResults": evaluation.get("fieldResults", []),
                   "coverage": evaluation["coverage"], "scopeFingerprint": target_fingerprint,
                   "candidateFingerprint": candidate_fingerprint, "claimAttempt": attempt,
                   "consistency": {"schemaVersion": 3,
                                   "outcome": "step_passed" if evaluation["outcome"] == "passed" else evaluation["outcome"]}}
        if verify_context:
            receipt["candidateEpoch"] = expected_epoch
        connection.execute(
            """UPDATE audit_jobs SET status='succeeded', result_json=?, error_message=NULL, finished_at=?,
               updated_at=?, snapshot_json=json_set(snapshot_json, '$.v3.phase', ?) WHERE id=?""",
            (canonical_json(receipt), now, now, "awaiting_confirmation" if evaluation["outcome"] == "conflict" else "complete", job_id))
        if not _is_current_attempt(job) or job["node_status"] not in {"reviewing", "audit_error"}:
            return None
        if evaluation["outcome"] == "conflict":
            # A current content disagreement waits for the student. It never rejects other
            # review material or marks a technical failure as a conflict.
            connection.execute("UPDATE node_submissions SET status='rejected' WHERE id=?", (job["submission_id"],))
            connection.execute("UPDATE node_instances SET status='rejected', approved_at=NULL WHERE id=?",
                               (job["node_instance_id"],))
            if data["node"]["kind"] == "form":
                connection.execute(
                    """INSERT INTO node_drafts (node_instance_id, payload, memory_fill_json, revision, updated_at)
                       VALUES (?, ?, ?, 1, ?) ON CONFLICT(node_instance_id) DO NOTHING""",
                    (job["node_instance_id"], data["row"]["payload_snapshot"], data["row"]["memory_fill_json"], now))
            status, capture = "rejected", None
        elif evaluation["outcome"] == "passed":
            # Unlock, but never complete an independent visual/score/manual step.
            has_review = connection.execute("SELECT 1 FROM audit_runs WHERE submission_id=?",
                                            (job["submission_id"],)).fetchone()
            has_other_job = connection.execute(
                "SELECT 1 FROM audit_jobs WHERE submission_id=? AND id!=?",
                (job["submission_id"], job_id)).fetchone()
            if has_review or has_other_job:
                state = connection.execute("SELECT status FROM node_submissions WHERE id=?",
                                           (job["submission_id"],)).fetchone()
                status = state["status"] if state and state["status"] in {"approved", "rejected"} else None
                capture = ((job["student_account_id"], job["node_instance_id"], job["submission_id"], job_id,
                            "system", status, now) if status else None)
            else:
                connection.execute("UPDATE node_submissions SET status='approved' WHERE id=?", (job["submission_id"],))
                updated = connection.execute(
                    """UPDATE node_instances SET status='approved', approved_at=? WHERE id=? AND status IN ('reviewing','audit_error')""",
                    (now, job["node_instance_id"])).rowcount
                status = "approved"
                capture = ((job["student_account_id"], job["node_instance_id"], job["submission_id"], job_id,
                            "system", status, now) if updated == 1 else None)
                if updated == 1:
                    from app.repositories.flow_runtime_state import advance_downstream, complete_flow_if_ready, version_config
                    from app.services.notification_events import enqueue_review_event
                    enqueue_review_event(connection, submission_id=job["submission_id"], status="approved")
                    config = version_config(connection, job["flow_version_id"])
                    advance_downstream(connection, job["flow_instance_id"], job["flow_version_id"], config)
                    complete_flow_if_ready(connection, job["flow_instance_id"], now)
        else:
            connection.execute(
                """UPDATE audit_jobs SET status='failed', error_message='一致性检查未完成', finished_at=?,
                   updated_at=?, snapshot_json=json_set(snapshot_json, '$.v3.phase', 'paused_error') WHERE id=?""",
                (now, now, job_id))
            # Keep reviewing: unfinished verification is not conflict or approval.
            status, capture = None, None
        return capture


def resume_v3_claim(job_id: str, attempt: int) -> None:
    now = utc_now_iso()
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        job = _v3_job(connection, job_id)
        if job is None or job["job_status"] != "running" or int(job["attempt_count"]) != attempt:
            return
        connection.execute(
            """UPDATE audit_jobs SET status='pending', claimed_at=NULL, next_attempt_at=?,
               updated_at=?, snapshot_json=json_set(snapshot_json, '$.v3.phase', 'retry_wait') WHERE id=?""",
            (now, now, job_id))


def cancel_v3_claim(job_id: str, attempt: int) -> None:
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        job = _v3_job(connection, job_id)
        if job is None or job["job_status"] != "running" or int(job["attempt_count"]) != attempt:
            return
        connection.execute(
            """UPDATE audit_jobs SET status='cancelled', cancellation_reason='claim_mismatch',
               finished_at=?, updated_at=? WHERE id=?""", (utc_now_iso(), utc_now_iso(), job_id))


def capture_v3_result(capture) -> None:
    try:
        _persist_review_capture(capture)
    except Exception:
        import logging
        submission_id = (
            capture.get("submissionId", "?")
            if isinstance(capture, dict)
            else capture[2] if isinstance(capture, (tuple, list)) and len(capture) > 2 else "?"
        )
        logging.getLogger(__name__).exception(
            "Consistency v3 committed; Session capture deferred (%s)", submission_id,
        )


def _cancel_jobs(condition: str, values: tuple[object, ...], reason: str) -> list[str]:
    now = utc_now_iso()
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        rows = connection.execute(
            f"""SELECT j.id, j.status, j.submission_id, j.node_instance_id, j.script_id, j.snapshot_json,
                       s.attempt_no AS submission_attempt, n.attempt_no AS node_attempt
                FROM audit_jobs j
                JOIN node_submissions s ON s.id = j.submission_id
                JOIN node_instances n ON n.id = j.node_instance_id
                WHERE j.status IN ('pending', 'running') AND j.submission_id IN (
                    SELECT j.submission_id FROM audit_jobs j
                    WHERE ({condition}) AND j.status IN ('pending', 'running')
                )""",
            values,
        ).fetchall()
        running_ids = [str(row["id"]) for row in rows if row["status"] == "running"]
        for row in rows:
            connection.execute(
                """UPDATE audit_jobs SET status = 'cancelled', cancellation_reason = ?,
                   finished_at = ?, updated_at = ? WHERE id = ?""",
                (reason, now, now, row["id"]),
            )
            if _consistency_job_is_non_mutating(row):
                continue
            connection.execute("UPDATE audit_runs SET status = 'cancelled' WHERE submission_id = ? AND status = 'active'", (row["submission_id"],))
            connection.execute("UPDATE node_submissions SET status = 'cancelled' WHERE id = ? AND status IN ('reviewing', 'audit_error')", (row["submission_id"],))
            if int(row["submission_attempt"]) == int(row["node_attempt"]):
                connection.execute(
                    """UPDATE node_instances SET status = 'available', approved_at = NULL
                       WHERE id = ? AND status = 'reviewing'""",
                    (row["node_instance_id"],),
                )
        return running_ids


def recover_audit_jobs() -> None:
    now = utc_now_iso()
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        stale_scripts = connection.execute(
            """
            SELECT j.id FROM audit_jobs j
            LEFT JOIN audit_script_runtime_states r ON r.script_id = j.script_id
            WHERE j.status IN ('pending', 'running') AND j.script_id != ?
              AND (r.script_id IS NULL OR r.status != 'ready'
                   OR r.generation != j.script_generation
                   OR r.content_hash != j.script_content_hash)
            """, (CONSISTENCY_SCRIPT_ID,)
        ).fetchall()
        pending = connection.execute("""SELECT j.*, i.flow_version_id FROM audit_jobs j
            JOIN node_instances n ON n.id = j.node_instance_id
            JOIN flow_instances i ON i.id = n.flow_instance_id
            WHERE j.status IN ('pending', 'running')""").fetchall()
        stale_policies = [job for job in pending if not _policy_matches(connection, job)]
        expired_previews = connection.execute(
            """
            SELECT j.id FROM audit_jobs j
            JOIN node_instances n ON n.id = j.node_instance_id
            JOIN flow_instances i ON i.id = n.flow_instance_id
            JOIN flow_versions v ON v.id = i.flow_version_id
            WHERE j.status IN ('pending', 'running') AND v.status = 'preview'
              AND NOT EXISTS (
                SELECT 1 FROM flow_preview_sessions p
                WHERE p.flow_instance_id = i.id AND p.status = 'active' AND p.expires_at > ?
              )
            """,
            (now,),
        ).fetchall()
    for row in stale_scripts:
        _cancel_jobs("j.id = ?", (row["id"],), "script_updated")
    for row in stale_policies:
        _cancel_jobs("j.id = ?", (row["id"],), "policy_updated")
    for row in expired_previews:
        _cancel_jobs("j.id = ?", (row["id"],), "preview_expired")
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute(
            """UPDATE audit_jobs SET status = 'pending', claimed_at = NULL,
               next_attempt_at = ?, updated_at = ? WHERE status = 'running'""",
            (now, now),
        )
        # Resume submissions that were waiting for the old teacher confirmation.
        connection.execute(
            """UPDATE audit_jobs AS j SET status='pending', claimed_at=NULL, finished_at=NULL,
               result_json=NULL, error_message=NULL, next_attempt_at=?, updated_at=?,
               snapshot_json=json_set(snapshot_json, '$.retryFromAttempt', attempt_count)
               WHERE script_id=? AND status='succeeded'
                 AND json_extract(snapshot_json, '$.policy.mode')='enforce'
                 AND json_extract(result_json, '$.consistency.outcome') IN ('needs_review', 'step_passed')
                 AND COALESCE(json_extract(result_json, '$.consistency.schemaVersion'), 0) != ?
                 AND EXISTS (
                    SELECT 1 FROM node_submissions s JOIN node_instances n ON n.id=s.node_instance_id
                    WHERE s.id=j.submission_id AND s.attempt_no=n.attempt_no AND s.attempt_no>n.attempt_reset_no
                      AND s.status='reviewing' AND n.status='reviewing'
                 )""", (now, now, CONSISTENCY_SCRIPT_ID, SEMANTIC_VERSION),
        )
        missing = connection.execute(
            """
            SELECT n.id AS node_instance_id, s.id AS submission_id
            FROM node_instances n
            JOIN node_submissions s ON s.node_instance_id = n.id AND s.attempt_no = n.attempt_no
            WHERE n.status = 'reviewing'
              AND NOT EXISTS (SELECT 1 FROM audit_jobs j WHERE j.submission_id = s.id)
              AND NOT EXISTS (SELECT 1 FROM audit_runs r WHERE r.submission_id = s.id AND r.status = 'active')
            """
        ).fetchall()
        for row in missing:
            connection.execute("UPDATE audit_runs SET status = 'cancelled' WHERE submission_id = ?", (row["submission_id"],))
            connection.execute("UPDATE node_submissions SET status = 'cancelled' WHERE id = ?", (row["submission_id"],))
            connection.execute("UPDATE node_instances SET status = 'available' WHERE id = ?", (row["node_instance_id"],))


@capture_task_operation
def retry_audit_job(
    node_instance_id: str, student_id: int | None = None, *,
    user_id: str | None = None, user_generation: str | None = None,
    receiver: dict | None = None,
) -> str:
    if student_id is None and (user_id is None or user_generation is None):
        raise KeyError(node_instance_id)
    now = utc_now_iso()
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        if receiver is not None:
            from app.services.user_identity import recheck_user_session

            recheck_user_session(connection, receiver)
            if (user_id, user_generation) != (receiver["userId"], receiver["userGeneration"]):
                raise AuditJobConflictError("接收用户主体已变化")
        row = connection.execute(
            """
            SELECT n.id, n.status, n.flow_instance_id, i.student_account_id, i.flow_version_id, v.flow_id,
                   s.id AS submission_id, j.id AS job_id, j.status AS job_status,
                   j.script_id, j.node_key, j.step_index
            FROM node_instances n
            JOIN flow_instances i ON i.id = n.flow_instance_id
            JOIN flow_versions v ON v.id = i.flow_version_id
            JOIN node_submissions s ON s.node_instance_id = n.id AND s.attempt_no = n.attempt_no
            JOIN audit_jobs j ON j.submission_id = s.id
            LEFT JOIN audit_runs r ON r.submission_id = s.id
            WHERE n.id = ? AND (
                i.student_account_id = ?
                OR ((i.student_account_id IS NULL OR EXISTS (
                         SELECT 1 FROM student_accounts aa WHERE aa.id=i.student_account_id
                           AND aa.user_id=i.receiver_user_id AND aa.user_generation=i.receiver_user_generation
                           AND aa.status='active' AND aa.account_kind='normal'))
                    AND i.receiver_user_id = ? AND i.receiver_user_generation = ?
                    AND EXISTS (SELECT 1 FROM flow_roster_entries rr
                        WHERE rr.id = i.assignment_id AND rr.status = 'active'
                          AND rr.receiver_user_id = i.receiver_user_id
                          AND rr.receiver_user_generation = i.receiver_user_generation))
            )
              AND (j.step_index IS NULL OR (r.status = 'active' AND r.step_index = j.step_index)
                   OR (j.script_id = ? AND json_extract(j.snapshot_json, '$.policy.mode') = 'enforce'))
            ORDER BY (j.status = 'failed') DESC, (j.script_id = ?) DESC
            """,
            (node_instance_id, student_id, user_id, user_generation, CONSISTENCY_SCRIPT_ID, CONSISTENCY_SCRIPT_ID),
        ).fetchone()
        if row is None:
            raise KeyError(node_instance_id)
        if student_id is not None:
            assert_student_roster_access(connection, row["flow_id"], student_id)
        else:
            from app.repositories.receiver_files import assert_receiver_assignment

            assert_receiver_assignment(connection, node_instance_id, str(user_id), str(user_generation))
        if row["status"] != "audit_error" or row["job_status"] != "failed":
            raise AuditJobConflictError("当前节点不可重新审核")
        previous = connection.execute('SELECT * FROM audit_jobs WHERE id = ?', (row['job_id'],)).fetchone()
        _record_execution(connection, 'audit_job', row['job_id'], dict(previous), now)
        try:
            binding = _resolve_job_binding(connection, {**dict(previous), 'flow_version_id': row['flow_version_id']})
        except (AuditPolicyConflictError, AuditScriptCatalogError, AuditScriptParameterError) as exc:
            raise AuditJobConflictError(str(exc)) from exc
        if previous["script_id"] == CONSISTENCY_SCRIPT_ID:
            binding["snapshot"]["retryFromAttempt"] = previous["attempt_count"]
        connection.execute(
            """UPDATE audit_jobs SET status = 'pending', attempt_count = CASE WHEN step_index IS NULL THEN 0 ELSE attempt_count END,
               next_attempt_at = ?, result_json = NULL, error_message = NULL,
               cancellation_reason = NULL, claimed_at = NULL, finished_at = NULL,
               script_generation = ?, script_content_hash = ?,
               policy_generation = ?, policy_hash = ?,
               effective_params_json = ?, effective_settings_json = ?, snapshot_json = ?,
               updated_at = ? WHERE id = ?""",
            (now, binding["scriptGeneration"], binding["scriptContentHash"],
             binding["policyGeneration"], binding["policyHash"],
             canonical_json(binding["params"]), canonical_json(binding["settings"]), canonical_json(binding.get("snapshot", {})),
             now, row["job_id"]),
        )
        connection.execute("UPDATE node_submissions SET status = 'reviewing' WHERE id = ?", (row["submission_id"],))
        connection.execute("UPDATE node_instances SET status = 'reviewing', approved_at = NULL WHERE id = ?", (node_instance_id,))
        return str(row["flow_instance_id"])


def _current_job_context(connection, job_id: str):
    return connection.execute(
        """
        SELECT j.status AS job_status, j.attempt_count, j.submission_id, j.step_index, j.snapshot_json, j.max_retries,
               j.node_instance_id, j.flow_id, j.node_key, j.script_id,
               j.script_generation, j.script_content_hash, j.policy_generation, j.policy_hash,
               s.attempt_no AS submission_attempt, n.attempt_no AS node_attempt,
                n.status AS node_status, n.flow_instance_id, i.flow_version_id,
                i.student_account_id, i.receiver_user_id, i.receiver_user_generation,
               v.status AS version_status
        FROM audit_jobs j
        JOIN node_submissions s ON s.id = j.submission_id
        JOIN node_instances n ON n.id = j.node_instance_id
        JOIN flow_instances i ON i.id = n.flow_instance_id
        JOIN flow_versions v ON v.id = i.flow_version_id
        WHERE j.id = ?
        """,
        (job_id,),
    ).fetchone()


def _generation_matches(connection, job) -> bool:
    if job["script_id"] == CONSISTENCY_SCRIPT_ID:
        return _policy_matches(connection, job)
    state = connection.execute(
        "SELECT generation, content_hash, status FROM audit_script_runtime_states WHERE script_id = ?",
        (job["script_id"],),
    ).fetchone()
    return bool(
        state and state["status"] == "ready"
        and int(state["generation"]) == int(job["script_generation"])
        and state["content_hash"] == job["script_content_hash"]
        and _policy_matches(connection, job)
    )


def _policy_matches(connection, job):
    if job["script_id"] == CONSISTENCY_SCRIPT_ID:
        return isinstance(json.loads(job["snapshot_json"]).get("policy"), dict)
    if job['step_index'] is not None:
        try:
            _review_step(connection, job)
        except (KeyError, AuditPolicyConflictError):
            return False
        return True
    try:
        policy = resolve_effective_audit_policy(connection, job['flow_id'], job['node_key'], job['flow_version_id'])
    except KeyError:
        return False
    return policy['scriptId'] == job['script_id'] and (
        _uses_live_review_parameters(connection, job)
        or (int(policy['generation']) == int(job['policy_generation'])
            and policy['policyHash'] == job['policy_hash'])
    )


def _is_current_attempt(job) -> bool:
    return int(job["submission_attempt"]) == int(job["node_attempt"])


def _consistency_job_is_non_mutating(job) -> bool:
    if job["script_id"] != CONSISTENCY_SCRIPT_ID:
        return False
    snapshot = json.loads(job["snapshot_json"])
    return snapshot["policy"]["mode"] == "observe" or snapshot.get("recheckingAmendment", False)


def _audit_write_allowed(connection, job) -> bool:
    if job["script_id"] == CONSISTENCY_SCRIPT_ID:
        return (_is_current_attempt(job) and job["version_status"] == "published"
                and (job["node_status"] in {"reviewing", "audit_error"} or
                     _consistency_job_is_non_mutating(job) and job["node_status"] in {"approved", "rejected"}))
    if not _is_current_attempt(job) or job['node_status'] not in {'reviewing', 'audit_error'}:
        return False
    run = connection.execute('SELECT * FROM audit_runs WHERE submission_id = ?', (job['submission_id'],)).fetchone()
    if job['step_index'] is not None:
        if run is None or run['status'] != 'active' or run['step_index'] != job['step_index']:
            return False
    elif run and (run['status'] != 'active' or json.loads(run['steps_json'])[run['step_index']] != 'ai'):
        return False
    if job["version_status"] != "preview":
        return True
    return connection.execute(
        """SELECT 1 FROM flow_preview_sessions WHERE flow_instance_id = ?
           AND status = 'active' AND expires_at > ?""",
        (job["flow_instance_id"], utc_now_iso()),
    ).fetchone() is not None


def _review_step(connection, job):
    config = version_config(connection, job['flow_version_id'])
    node = next((n for n in config['nodes'] if n['id'] == job['node_key']), None)
    if node is None:
        raise KeyError(job['node_key'])
    steps = node.get('fileReviewSteps') or []
    index = job['step_index']
    snapshot = json.loads(job['snapshot_json'])
    if index >= len(steps) or not isinstance(steps[index], dict):
        raise AuditPolicyConflictError('审核步骤结构已变化，请重新提交')
    step = steps[index]
    if step.get('id') != snapshot.get('id') or step.get('auditScriptId') != job['script_id']:
        raise AuditPolicyConflictError('审核步骤结构已变化，请重新提交')
    return node, step


def _resolve_job_binding(connection, job):
    if job["script_id"] == CONSISTENCY_SCRIPT_ID:
        return {"scriptGeneration": job["script_generation"], "scriptContentHash": job["script_content_hash"],
                "policyGeneration": job["policy_generation"], "policyHash": job["policy_hash"],
                "params": {}, "settings": {}, "snapshot": json.loads(job["snapshot_json"])}
    if job['step_index'] is None:
        return resolve_effective_audit_binding(connection, job['flow_id'], job['node_key'],
                                               job['script_id'], job['flow_version_id'])
    from app.repositories.audit_policies import policy_hash
    from app.repositories.node_configuration import node_metadata
    from app.services.audit_script_catalog import find_audit_script
    from app.services.audit_script_parameters import default_script_settings, validate_script_params, validate_script_settings
    node, step = _review_step(connection, job)
    record = find_audit_script(job['script_id'])
    state = connection.execute(
        'SELECT * FROM audit_script_runtime_states WHERE script_id = ?', (record.id,),
    ).fetchone()
    if state is None or state['status'] != 'ready' or state['content_hash'] != record.content_hash:
        raise AuditPolicyConflictError('审核程序正在更新，请稍后重试')
    params = validate_script_params(record.config, step.get('auditScriptParams') or {})
    settings = validate_script_settings(record.config, default_script_settings(record.config))
    snapshot = {**json.loads(job['snapshot_json']), 'params': params, 'auditScriptParams': params,
                'auditModelCardId': step.get('auditModelCardId'), 'settings': settings,
                'generation': state['generation'], 'hash': state['content_hash']}
    return {'scriptId': job['script_id'], 'scriptGeneration': int(state['generation']),
            'scriptContentHash': state['content_hash'],
            'policyGeneration': node_metadata(node, 'review')['generation'],
            'policyHash': policy_hash(job['script_id'], params, step.get('auditModelCardId')),
            'modelCardId': step.get('auditModelCardId'), 'params': params,
            'settings': snapshot['settings'], 'snapshot': snapshot}


def release_audit_job(job_id: str) -> None:
    now = utc_now_iso()
    with get_connection() as connection:
        connection.execute("""UPDATE audit_jobs SET status = 'pending', claimed_at = NULL,
            next_attempt_at = ?, updated_at = ? WHERE id = ? AND status = 'running'""", (now, now, job_id))

def retry_audit_job_for_user(node_instance_id: str, user_id: str, user_generation: str, *, receiver: dict | None = None) -> str:
    """Retry a failed audit for either a mapped student or a teacher receiver."""
    return retry_audit_job(
        node_instance_id, user_id=user_id, user_generation=user_generation, receiver=receiver,
    )
