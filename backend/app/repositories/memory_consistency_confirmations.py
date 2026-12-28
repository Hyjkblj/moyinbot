"""Idempotent, content-bound student confirmation followed by a fresh audit."""
import json
import re

from app.core.database import get_connection
from app.core.extension_state import command, current_state, subject_key
from app.domain.sequence_contract import digest
from app.services.security import utc_now_iso

_REF = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,255}\Z")


class ConfirmationConflict(ValueError):
    pass


def _row(connection, node_instance_id, account_id=None, user_id=None, user_generation=None):
    if user_id is not None and user_generation is not None:
        return connection.execute(
            """SELECT n.id, n.node_key, n.attempt_no, n.attempt_reset_no, n.status, n.flow_instance_id,
                      i.student_account_id, i.receiver_user_id, i.receiver_user_generation,
                      r.assignment_revision, i.flow_version_id, v.flow_id,
                      s.id AS submission_id, s.attempt_no AS submission_attempt, s.status AS submission_status
               FROM node_instances n JOIN flow_instances i ON i.id=n.flow_instance_id
               JOIN flow_versions v ON v.id=i.flow_version_id
               JOIN flow_roster_entries r ON r.id=i.assignment_id AND r.flow_id=v.flow_id
               LEFT JOIN node_submissions s ON s.node_instance_id=n.id AND s.attempt_no=n.attempt_no
               WHERE n.id=? AND (i.student_account_id IS NULL OR EXISTS (
                       SELECT 1 FROM student_accounts a WHERE a.id=i.student_account_id
                         AND a.user_id=i.receiver_user_id AND a.user_generation=i.receiver_user_generation
                         AND a.status='active' AND a.account_kind='normal'))
                 AND i.receiver_user_id=? AND i.receiver_user_generation=?
                 AND r.receiver_user_id=i.receiver_user_id AND r.receiver_user_generation=i.receiver_user_generation
                 AND r.status='active' AND r.binding_state='bound'""",
            (node_instance_id, user_id, user_generation),
        ).fetchone()
    return connection.execute(
        """SELECT n.id, n.node_key, n.attempt_no, n.attempt_reset_no, n.status, n.flow_instance_id,
                  i.student_account_id, i.flow_version_id, v.flow_id,
                  s.id AS submission_id, s.attempt_no AS submission_attempt, s.status AS submission_status
           FROM node_instances n JOIN flow_instances i ON i.id=n.flow_instance_id
           JOIN flow_versions v ON v.id=i.flow_version_id
           LEFT JOIN node_submissions s ON s.node_instance_id=n.id AND s.attempt_no=n.attempt_no
           WHERE n.id=? AND i.student_account_id=?""", (node_instance_id, int(account_id))).fetchone()


@command
def confirm(submission_id, node_instance_id, account_id, operation_id, target_fingerprint,
            conflict_fingerprint, items, *, user_id=None, user_generation=None):
    canonical = user_id is not None and user_generation is not None
    if not isinstance(operation_id, str) or not _REF.fullmatch(operation_id):
        raise ConfirmationConflict("确认请求标识无效")
    if (not isinstance(items, list) or not items or len(items) > 20000
            or not all(isinstance(item, dict) and set(item) == {"itemRef"}
                       and isinstance(item["itemRef"], str) for item in items)):
        raise ConfirmationConflict("确认内容无效")
    refs = sorted(item["itemRef"] for item in items)
    if len(set(refs)) != len(refs):
        raise ConfirmationConflict("确认内容重复")
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = (_row(connection, node_instance_id, user_id=user_id, user_generation=user_generation)
               if canonical else _row(connection, node_instance_id, account_id))
        if row is None or row["submission_id"] != submission_id:
            raise ConfirmationConflict("当前提交不存在或已变化")
        request_hash = digest([submission_id, node_instance_id, target_fingerprint, conflict_fingerprint, refs])
        if canonical:
            existing = connection.execute(
                """SELECT request_hash, receipt_json FROM memory_consistency_confirmations
                   WHERE student_account_id IS NULL AND user_id=? AND user_generation=?
                     AND node_instance_id=? AND operation_id=?""",
                (user_id, user_generation, node_instance_id, operation_id),
            ).fetchone()
        else:
            existing = connection.execute(
                """SELECT request_hash, receipt_json FROM memory_consistency_confirmations
                   WHERE student_account_id=? AND node_instance_id=? AND operation_id=?""",
                (int(account_id), node_instance_id, operation_id)).fetchone()
        if existing is not None:
            if existing["request_hash"] != request_hash:
                raise ConfirmationConflict("同一确认请求的内容不一致")
            return json.loads(existing["receipt_json"])
        if (row["status"] != "rejected" or row["submission_status"] != "rejected"
                or row["submission_attempt"] != row["attempt_no"] or row["attempt_no"] <= row["attempt_reset_no"]):
            raise ConfirmationConflict("当前提交不在可确认状态")
        job = connection.execute(
            """SELECT id, result_json, snapshot_json FROM audit_jobs WHERE submission_id=?
               AND script_id='memory-consistency' AND status='succeeded'""", (submission_id,)).fetchone()
        if job is None or json.loads(job["snapshot_json"]).get("policy", {}).get("schemaVersion") != 3:
            raise ConfirmationConflict("当前提交没有待确认的一致性差异")
        from app.repositories.memory_consistency import snapshot
        data = snapshot(connection, job["id"])
        result = json.loads(job["result_json"] or "{}")
        if (data is None or result.get("scopeFingerprint") != target_fingerprint
                or result.get("outcome") != "conflict"
                or digest(result.get("conflicts")) != conflict_fingerprint):
            raise ConfirmationConflict("当前提交或差异已经变化，请刷新后重试")
        context_version = data["policy"].get("alignmentContextVersion")
        if context_version != 1 and data["fingerprint"] != target_fingerprint:
            raise ConfirmationConflict("当前提交或差异已经变化，请刷新后重试")
        pending = {item["itemRef"] for item in result.get("conflicts", [])}
        if not set(refs) <= pending:
            raise ConfirmationConflict("确认内容与当前差异不一致")
        accepted = refs
        if context_version == 1:
            from app.repositories.memory_candidate_supports import candidate_epoch
            from app.repositories.memory_variable_projection import read_candidate_fingerprint

            current_epoch = candidate_epoch(data["subject"])
            current_candidates = read_candidate_fingerprint(connection, data)
            if (data["fingerprint"] != target_fingerprint or current_epoch != result.get("candidateEpoch")
                    or current_candidates != result.get("candidateFingerprint")):
                accepted = []
        if canonical:
            from app.repositories.users import resolve_user_subject
            mapping = resolve_user_subject(user_id, user_generation)
            identity = mapping["subjectKey"]
        else:
            identity = subject_key("student", int(account_id), connection)
        assignment_revision = row["assignment_revision"] if canonical else None
        created_at = utc_now_iso()
        receipt = {"operationId": operation_id, "status": "confirmed" if accepted else "rechecking",
                   "submissionId": submission_id, "confirmedItems": len(accepted), "instance": row["flow_instance_id"]}
        connection.execute(
            """INSERT INTO memory_consistency_confirmations
               (id, student_account_id, user_id, user_generation, assignment_revision,
                subject_generation, node_instance_id, submission_id, attempt_no,
                operation_id, request_hash, target_fingerprint, conflict_fingerprint, items_json,
                receipt_json, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (digest([identity, node_instance_id, operation_id]), None if canonical else int(account_id),
             user_id if canonical else None, user_generation if canonical else None, assignment_revision,
             identity.rsplit(":", 1)[-1],
             node_instance_id, submission_id, int(row["attempt_no"]), operation_id, request_hash,
             target_fingerprint, conflict_fingerprint, json.dumps([{"itemRef": ref} for ref in accepted]),
             json.dumps(receipt, ensure_ascii=False, sort_keys=True), created_at))
        # Confirmation is never approval: rerun against the current authorized candidates.
        connection.execute("UPDATE node_submissions SET status='reviewing' WHERE id=?", (submission_id,))
        connection.execute("UPDATE node_instances SET status='reviewing', approved_at=NULL WHERE id=?", (node_instance_id,))
        connection.execute(
            """UPDATE audit_jobs SET status='pending', claimed_at=NULL, finished_at=NULL,
               next_attempt_at=?, updated_at=?, error_message=NULL, result_json=NULL,
               snapshot_json=json_set(snapshot_json, '$.v3.phase', 'retry_wait') WHERE id=?""",
            (created_at, created_at, job["id"]))
        current_state().put(f"subjects/{identity}/memoryAgent/confirmations/{operation_id}", {
            **receipt, "targetFingerprint": target_fingerprint, "conflictFingerprint": conflict_fingerprint,
            "itemRefs": accepted, "createdAt": created_at})
    return receipt


def _confirmed_items(connection, submission_id, node_instance_id, target_fingerprint=None):
    rows = connection.execute(
        """SELECT items_json FROM memory_consistency_confirmations
           WHERE submission_id=? AND node_instance_id=? AND (? IS NULL OR target_fingerprint=?)""",
        (submission_id, node_instance_id, target_fingerprint, target_fingerprint)).fetchall()
    return [item["itemRef"] for row in rows for item in json.loads(row["items_json"])]


@command(read_only=True)
def confirmed_items(submission_id, node_instance_id):
    with get_connection() as connection:
        return _confirmed_items(connection, submission_id, node_instance_id)
