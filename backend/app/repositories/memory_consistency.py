"""OA submission state and receipts for semantic Memory audits."""

import hashlib
import json
import re
from contextlib import closing

from app.core.database import get_connection
from app.core.extension_state import command, subject_key
from app.domain.form_fields import normalize_form_fields
from app.domain.memory_consistency import CONSISTENCY_STEP, PROTOCOL_VERSION, SCRIPT_ID, SEMANTIC_VERSION
from app.domain.sequence_contract import digest, encode
from app.domain.workflow_runtime import node_by_key
from app.repositories.branch_state import resolve_routes
from app.repositories.flow_roster import RosterAccessError, assert_student_roster_access
from app.repositories.flow_runtime_state import (
    advance_downstream,
    complete_flow_if_ready,
    version_config,
)
from app.repositories.memory_consistency_sources import audit_memories
from app.services.notification_events import enqueue_review_event
from app.services.security import utc_now_iso

MAX_FIELDS = 100
MAX_REQUEST_BYTES = 65_536
_AUDIT_CANDIDATE_FIELDS = (
    "ref", "label", "value", "fieldLabel", "entityType", "subjectRef", "aliases",
    "context", "qualifiers", "validFrom", "validUntil",
)


def enqueue(connection, *, submission_id, node_instance_id, flow_id, node_key, now, policy):
    from app.repositories.audit_jobs import create_audit_job

    create_audit_job(connection, submission_id=submission_id, node_instance_id=node_instance_id,
                     flow_id=flow_id, node_key=node_key, script_id=SCRIPT_ID, script_generation=1,
                     script_content_hash=digest(SCRIPT_ID), policy_generation=1, policy_hash=digest(policy),
                     script_params={}, script_settings={}, now=now, step_index=CONSISTENCY_STEP,
                     snapshot={"policy": policy})


def _context(connection, job_id):
    return connection.execute(
        """SELECT j.*, s.payload_snapshot, s.memory_fill_json, s.attempt_no,
                  s.status AS submission_status, n.attempt_no AS current_attempt, n.attempt_reset_no,
                  n.status AS node_status, i.id AS instance_id, i.student_account_id,
                  i.receiver_user_id, i.receiver_user_generation, i.flow_version_id,
                  i.status AS instance_status, v.status AS version_status, f.owner_id,
                  f.publisher_user_id, f.publisher_user_generation, f.kind,
                  f.status AS flow_status, f.name AS flow_title,
                  r.status AS assignment_status, r.binding_state, r.assignment_revision,
                  a.status AS account_status, a.account_kind,
                  COALESCE(a.student_no, t.employee_no, r.student_no, '') AS student_no,
                  COALESCE(a.name, t.name, r.name) AS student_name
           FROM audit_jobs j JOIN node_submissions s ON s.id=j.submission_id
           JOIN node_instances n ON n.id=s.node_instance_id
           JOIN flow_instances i ON i.id=n.flow_instance_id
           JOIN flow_versions v ON v.id=i.flow_version_id JOIN flows f ON f.id=v.flow_id
           LEFT JOIN flow_roster_entries r ON r.id=i.assignment_id AND r.flow_id=f.id
           LEFT JOIN student_accounts a ON a.id=i.student_account_id
           LEFT JOIN teacher_accounts t ON t.user_id=i.receiver_user_id
                AND t.user_generation=i.receiver_user_generation AND t.status='active'
           WHERE j.id=? AND j.script_id=?""", (job_id, SCRIPT_ID),
    ).fetchone()


def _is_current(connection, row):
    if (row is None or row["attempt_no"] != row["current_attempt"] or row["attempt_no"] <= row["attempt_reset_no"]
            or row["instance_status"] not in {"in_progress", "completed"}
            or row["node_status"] not in {"reviewing", "approved", "audit_error", "rejected"}
            or row["submission_status"] not in {"reviewing", "approved", "audit_error", "rejected"}
            or row["version_status"] != "published" or row["kind"] != "normal" or row["flow_status"] != "published"):
        return False
    if row["student_account_id"] is not None:
        if row["account_status"] != "active" or row["account_kind"] != "normal":
            return False
        try:
            assert_student_roster_access(connection, row["flow_id"], row["student_account_id"])
        except RosterAccessError:
            return False
    else:
        if (not row["receiver_user_id"] or not row["receiver_user_generation"]
                or row["assignment_status"] != "active" or row["binding_state"] != "bound"):
            return False
        assigned = connection.execute(
            """SELECT 1 FROM flow_instances i JOIN flow_roster_entries r ON r.id=i.assignment_id
                WHERE i.id=? AND i.receiver_user_id=? AND i.receiver_user_generation=?
                  AND r.receiver_user_id=i.receiver_user_id
                  AND r.receiver_user_generation=i.receiver_user_generation
                  AND r.status='active' AND r.binding_state='bound'
                  AND r.assignment_revision=?""",
            (row["instance_id"], row["receiver_user_id"], row["receiver_user_generation"],
             row["assignment_revision"]),
        ).fetchone()
        if assigned is None:
            return False
        try:
            from app.repositories.users import resolve_user_subject
            resolve_user_subject(row["receiver_user_id"], row["receiver_user_generation"])
        except (KeyError, ValueError):
            return False
    _, skipped, ready = resolve_routes(connection, row["instance_id"], version_config(connection, row["flow_version_id"]))
    return row["node_key"] not in skipped and row["node_key"] in ready


def _files(connection, submission_id):
    from app.repositories.submission_files import rows as submission_file_rows

    rows = submission_file_rows(connection, submission_id, order="created_at, id")
    return [dict(row) for row in rows]


def snapshot(connection, job_id):
    row = _context(connection, job_id)
    if not _is_current(connection, row):
        return None
    state = json.loads(row["snapshot_json"])
    policy = state["policy"]
    if policy.get("schemaVersion") == 1:
        # Already-queued jobs retain their published rule and use the new protocol.
        variables = policy["variables"]
        policy = {
            "schemaVersion": SEMANTIC_VERSION, "mode": policy["mode"], "ruleText": variables[0]["rule"],
            "variables": [{"ref": item["ref"], "expression": item["expression"]} for item in variables],
            "cells": policy["cells"],
        }
    if policy.get("mode") in {"observe", "enforce"}:
        policy = {**policy, "mode": "enforce"}
    node = node_by_key(version_config(connection, row["flow_version_id"]), row["node_key"])
    if node.get("kind") == "file" and node.get("fileIdentityRule"):
        from app.domain.file_identity import normalize_file_identity_rule
        policy = {**policy, "documentIdentityRule": normalize_file_identity_rule(node["fileIdentityRule"])}
    try:
        if row["student_account_id"] is not None:
            subject = subject_key("student", row["student_account_id"], connection)
        else:
            from app.repositories.users import resolve_user_subject
            subject = resolve_user_subject(
                row["receiver_user_id"], row["receiver_user_generation"],
            )["subjectKey"]
    except (ValueError, KeyError):
        return None
    files = _files(connection, row["submission_id"])
    template = None
    if node["kind"] == "file" and not policy["cells"]:
        from app.domain.excel_memory import fixed_excel_node
        if fixed_excel_node(node):
            template_row = connection.execute(
                """SELECT storage_key, sha256, size_bytes FROM flow_assets WHERE id=? AND asset_kind='template'
                   AND flow_id=? AND node_key=?""",
                (node["templateAsset"]["assetId"], row["flow_id"], row["node_key"]),
            ).fetchone()
            if template_row:
                template = dict(template_row)
    inputs = [subject, row["submission_id"], policy, node, row["payload_snapshot"], files, template,
              row["assignment_revision"]]
    if policy.get("alignmentContextVersion") == 1:
        inputs.append([row["flow_id"], row["flow_title"], row["flow_version_id"]])
    fingerprint = digest(inputs)
    return {"row": dict(row), "policy": policy, "node": node, "files": files,
            "fingerprint": fingerprint, "subject": subject, "state": state, "template": template}


def _active_attempt(data, attempt):  # noqa: C901 - explicit v3 phases remain readable

    if not data or data["row"]["status"] != "running" or data["row"]["attempt_count"] != attempt:
        return False
    status = data["row"]["node_status"]
    if status in {"reviewing", "audit_error"}:
        return True
    receipt_only = data["policy"]["mode"] == "observe" or data["state"].get("recheckingAmendment")
    return bool(receipt_only and status in {"approved", "rejected"})


@command(read_only=True)
def read_audit_input(job_id, attempt):
    with closing(get_connection()) as connection, connection:
        connection.execute("BEGIN")
        data = snapshot(connection, job_id)
        if not _active_attempt(data, attempt):
            return None
        from app.repositories import memory_consistency_confirmations as confirmations
        confirmed = None
        if data["policy"].get("schemaVersion") == 3:
            confirmed = confirmations.confirmed_items(data["row"]["submission_id"], data["row"]["node_instance_id"])
        return {
            "payload": data["row"]["payload_snapshot"], "node": data["node"],
            "policy": data["policy"], "files": data["files"], "fingerprint": data["fingerprint"],
            "template": data["template"],
            "memory": audit_memories(connection, data),
            "confirmations": confirmed,
        }


def _form_values(node, payload):
    for field in normalize_form_fields(node.get("infoFields", [])):
        value = payload.get(field["answerKey"])
        if isinstance(value, dict):
            options = {item["id"]: item["label"] for item in field.get("options", [])}
            selected = value.get("selectedOptionIds", [value.get("selectedOptionId")])
            labels = [options.get(item) if item != "other" else value.get("otherText") for item in selected]
            valid = labels and all(isinstance(item, str) and item.strip() for item in labels)
            value = (labels if field["type"] == "checkbox" else labels[0]) if valid else None
        elif isinstance(value, str) and not value.strip():
            value = None
        yield field["id"], field["label"], value


def _workbook_values(files, cells):
    from app.services.memory_document_parser import read_attachment
    from app.services.object_storage import get_object_storage

    if len(files) != 1 or not cells:
        return None
    file = files[0]
    if not file["original_name"].lower().endswith(".xlsx") or not file["sha256"] or not 0 < file["size_bytes"] <= 25 * 1024 * 1024:
        return None
    data = get_object_storage().read_object_bounded(file["storage_key"], file["size_bytes"])
    if hashlib.sha256(data).hexdigest() != file["sha256"]:
        return None
    result = []
    for cell in cells:
        parsed = read_attachment(data, file["original_name"],
                                 {"format": "xlsx", "sheet": cell["sheet"],
                                  "range": cell["cell"] + ":" + cell["cell"]})
        fragments = parsed.get("fragments", [])
        if parsed.get("status") != "ok" or parsed.get("coverage") != "complete" or len(fragments) > 1 or any(
            item.get("valueType") in {"formula", "error"} or "formula" in item for item in fragments
        ):
            return None
        value = fragments[0].get("value") if fragments else None
        if fragments and "displayValue" in fragments[0]:
            value = fragments[0]["displayValue"]
        result.append((f"{cell['sheet']}!{cell['cell']}", cell["label"], value))
    return result
# Labels that carry no comparable fact and would only add noise to the audit.
_NON_FACT_LABEL = re.compile(
    r"(?:备注|说明|其它|其他|附件|补充|意见|建议|留言|评语|签名|签字|日期|时间|序号|编号)$"
)


def _derived_variables(fields):
    """Build one comparison target per submitted field that carries a real value."""
    seen = set()
    variables = []
    for field in fields.values():
        label, value = field.get("label"), field.get("value")
        if not isinstance(label, str) or not label.strip() or label in seen:
            continue
        if value is None or (isinstance(value, str) and not value.strip()):
            continue
        if _NON_FACT_LABEL.search(label.strip()):
            continue
        seen.add(label)
        variables.append({"ref": f"v{len(variables) + 1}", "expression": label})
        if len(variables) >= 8:
            break
    return variables

def project(data):
    node, policy = data["node"], data["policy"]
    if node["kind"] == "form":
        values = list(_form_values(node, json.loads(data["payload"])))
    elif policy["cells"]:
        values = _workbook_values(data["files"], policy["cells"])
    else:
        values = _infer_workbook_values(data)
    memory = data["memory"]
    fields = {f"f{index}": {"id": field_id, "label": label, "value": value}
              for index, (field_id, label, value) in enumerate((values or [])[:MAX_FIELDS], 1)}
    # A rule written without {{variable}} references still has to say what to
    # compare, so fall back to the submitted field labels.
    variables = policy["variables"] or _derived_variables(fields)
    import logging
    logging.getLogger(__name__).warning(
        "memory-consistency project: kind=%s policy_vars=%d fields=%d derived=%d",
        node["kind"], len(policy["variables"]), len(fields), len(variables))
    task = {
        "ruleText": policy["ruleText"], "variables": variables, "context": node["title"],
        "fields": [{"ref": ref, "label": field["label"], "value": field["value"]}
                   for ref, field in fields.items()],
        "memories": [{key: item[key] for key in _AUDIT_CANDIDATE_FIELDS if key in item and item[key] is not None}
                     for item in memory["items"]],
    }
    complete = (
        values is not None and len(values) <= MAX_FIELDS and memory["coverage"] == "complete"
        and len(encode(task)) <= MAX_REQUEST_BYTES
    )
    return task, fields, complete


def _infer_workbook_values(data):
    from app.services.excel_memory_layout import fields_for_template, relocate_fields
    from app.services.memory_fill_artifacts import _verified_template
    from app.services.object_storage import get_object_storage

    template, files = data.get("template"), data["files"]
    if not template or len(files) != 1:
        return None
    node = data["node"]
    expected = node["templateAsset"]
    file = files[0]
    if ((template["sha256"], template["size_bytes"]) != (expected["sha256"], expected["sizeBytes"])
            or not file["original_name"].lower().endswith(".xlsx")):
        return None
    try:
        fields = fields_for_template(template["storage_key"], node)
        uploaded = _verified_template(get_object_storage(), file["storage_key"],
                                      {"sha256": file["sha256"], "sizeBytes": file["size_bytes"]})
        return relocate_fields(uploaded, fields)
    except ValueError:
        return None


def evaluate(task, fields, decisions, *, complete):
    if any(not isinstance(item, dict) or set(item) != {"variableRef", "status", "fieldRef", "memoryRefs"}
           or not isinstance(item["variableRef"], str) for item in decisions):
        raise ValueError("Invalid decision in consistency result")
    by_variable = {item["variableRef"]: item for item in decisions}
    if len(by_variable) != len(decisions) or not by_variable.keys() <= {item["ref"] for item in task["variables"]}:
        raise ValueError("Invalid variable in consistency result")
    memories = {item["ref"] for item in task["memories"]}
    items = []
    for variable in task["variables"]:
        item = {"variableRef": variable["ref"], "status": "unresolved"}
        decision = by_variable.get(variable["ref"])
        if complete and decision:
            status, field_ref, refs = decision["status"], decision["fieldRef"], decision["memoryRefs"]
            if (status not in {"consistent", "conflict", "unresolved"}
                    or (field_ref is not None and (not isinstance(field_ref, str) or field_ref not in fields))
                    or not isinstance(refs, list) or not all(isinstance(ref, str) and ref in memories for ref in refs)
                    or len(refs) != len(set(refs))
                    or (status != "unresolved" and (field_ref is None or not refs))):
                raise ValueError("Invalid semantic comparison")
            if field_ref is not None:
                field = fields[field_ref]
                item.update(fieldId=field["id"], fieldLabel=field["label"])
                if field["value"] is not None and field["value"] != "":
                    item["status"] = status
        items.append(item)
    if not task["variables"]:
        # A rule without variable references has nothing to compare.
        return {"outcome": "step_passed", "coverage": "complete" if complete else "partial", "items": []}
    statuses = {item["status"] for item in items}
    outcome = "inconclusive"
    if "conflict" in statuses:
        outcome = "conflict"
    elif statuses == {"consistent"}:
        outcome = "step_passed"
    return {"outcome": outcome, "coverage": "complete" if complete else "partial", "items": items}


@command
def finish_audit(job_id, attempt, target_fingerprint, memory_fingerprint, result):
    # Serialize Memory changes with the short business transaction. The worker
    # calls the model and reads the target workbook before asking for this commit.
    with closing(get_connection()) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        return complete(connection, job_id, attempt, target_fingerprint, memory_fingerprint, result)


def complete(connection, job_id, attempt, target_fingerprint, memory_fingerprint, result):
    data = snapshot(connection, job_id)
    now = utc_now_iso()
    if not _active_attempt(data, attempt):
        connection.execute(
            """UPDATE audit_jobs SET status='cancelled', cancellation_reason='context_changed',
               finished_at=?, updated_at=? WHERE id=? AND status='running' AND attempt_count=?""",
            (now, now, job_id, attempt),
        )
        return None
    row = data["row"]
    if (data["fingerprint"] != target_fingerprint
            or audit_memories(connection, data)["snapshotFingerprint"] != memory_fingerprint):
        attempts = row["attempt_count"] - data["state"].get("retryFromAttempt", 0)
        if attempts >= row["max_retries"] + 1:
            connection.execute(
                """UPDATE audit_jobs SET status='failed', error_message='一致性证据反复变化',
                   finished_at=?, updated_at=? WHERE id=?""", (now, now, job_id),
            )
            if data["policy"]["mode"] == "enforce" and not data["state"].get("recheckingAmendment"):
                connection.execute("UPDATE node_submissions SET status='audit_error' WHERE id=?",
                                   (row["submission_id"],))
                connection.execute("UPDATE node_instances SET status='audit_error', approved_at=NULL WHERE id=?",
                                   (row["node_instance_id"],))
        else:
            connection.execute(
                """UPDATE audit_jobs SET status='pending', claimed_at=NULL, next_attempt_at=?, updated_at=? WHERE id=?""",
                (now, now, job_id),
            )
        return None
    outcome = result["outcome"]
    amending = data["state"].get("recheckingAmendment", False)
    details = {
        "schemaVersion": SEMANTIC_VERSION, "mode": data["policy"]["mode"],
        "scopeFingerprint": target_fingerprint, "memoryFingerprint": memory_fingerprint,
        "submissionId": row["submission_id"], "claimAttempt": attempt, "policyHash": row["policy_hash"],
        "outcome": outcome, "items": result["items"],
    }
    reason = "暂时无法核对，请稍后重新审核"
    if outcome == "conflict":
        labels = list(dict.fromkeys(item["fieldLabel"] for item in result["items"] if item["status"] == "conflict"))
        if data["node"]["kind"] == "file":
            labels = list(dict.fromkeys(
                f"{item['fieldLabel']}（{item['fieldId']}）" for item in result["items"] if item["status"] == "conflict"
            ))
        reason = f"以下字段与本人记忆中的对应信息不一致，请核对并重新提交：{'、'.join(labels)}"
    elif outcome == "step_passed":
        reason = "记忆一致性审核通过"
    receipt = {"schemaVersion": "1.0", "reason": reason, "consistency": details}
    if outcome != "inconclusive":
        receipt["passed"] = outcome == "step_passed"
    cannot_verify = outcome == "inconclusive" and data["policy"]["mode"] == "enforce"
    connection.execute(
        """UPDATE audit_jobs SET status=?, result_json=?, error_message=?, finished_at=?, updated_at=?
           WHERE id=?""",
        ("failed" if cannot_verify else "succeeded", encode(receipt).decode(), reason if cannot_verify else None,
         now, now, job_id),
    )
    if data["policy"]["mode"] == "observe" or amending:
        return None
    if cannot_verify:
        connection.execute("UPDATE node_submissions SET status='audit_error' WHERE id=?", (row["submission_id"],))
        connection.execute("UPDATE node_instances SET status='audit_error', approved_at=NULL WHERE id=?",
                           (row["node_instance_id"],))
        return None
    return apply_outcome(connection, data, job_id, outcome, now)


def apply_outcome(connection, data, job_id, outcome, now):
    row = data["row"]
    if outcome == "step_passed" and data["state"].get("hasReview"):
        return None
    status = "approved" if outcome == "step_passed" else "rejected"
    if status == "rejected":
        connection.execute("UPDATE audit_runs SET status='rejected' WHERE submission_id=? AND status='active'",
                           (row["submission_id"],))
        connection.execute(
            """UPDATE audit_jobs SET status='cancelled', cancellation_reason='memory_consistency',
               finished_at=?, updated_at=? WHERE submission_id=? AND id!=? AND status IN ('pending', 'running')""",
            (now, now, row["submission_id"], job_id),
        )
        if data["node"]["kind"] == "form":
            connection.execute(
                """INSERT INTO node_drafts (node_instance_id, payload, memory_fill_json, revision, updated_at)
                   VALUES (?, ?, ?, 1, ?) ON CONFLICT(node_instance_id) DO NOTHING""",
                (row["node_instance_id"], row["payload_snapshot"], row["memory_fill_json"], now),
            )
    connection.execute("UPDATE node_submissions SET status=? WHERE id=?", (status, row["submission_id"]))
    connection.execute("UPDATE node_instances SET status=?, approved_at=? WHERE id=?",
                       (status, now if status == "approved" else None, row["node_instance_id"]))
    enqueue_review_event(connection, submission_id=row["submission_id"], status=status)
    if status == "approved":
        config = version_config(connection, row["flow_version_id"])
        advance_downstream(connection, row["instance_id"], row["flow_version_id"], config)
        complete_flow_if_ready(connection, row["instance_id"], now)
    if row["student_account_id"] is not None:
        return row["student_account_id"], row["node_instance_id"], row["submission_id"], job_id, "system", status, now
    return {
        "accountId": row["student_account_id"],
        "userId": row["receiver_user_id"] if row["student_account_id"] is None else None,
        "userGeneration": row["receiver_user_generation"] if row["student_account_id"] is None else None,
        "nodeInstanceId": row["node_instance_id"], "submissionId": row["submission_id"],
        "reviewId": job_id, "actor": "system", "status": status, "occurredAt": now,
    }


def allow_finalization(connection, submission_id, *, amending=False):
    job = connection.execute("SELECT id, snapshot_json, result_json, status FROM audit_jobs WHERE submission_id=? AND script_id=?",
                             (submission_id, SCRIPT_ID)).fetchone()
    if job is None or json.loads(job["snapshot_json"])["policy"]["mode"] == "observe":
        return True
    result = json.loads(job["result_json"] or "{}")
    receipt = result.get("consistency", {})
    current = snapshot(connection, job["id"])
    if current is None:
        return False
    passed = job["status"] == "succeeded" and receipt.get("outcome") == "step_passed"
    # The consistency step already validated its Memory snapshot at commit. A
    # later file review uses that verdict while the submitted input is unchanged.
    if (current["policy"].get("alignmentContextVersion") == 1 and passed
            and receipt.get("schemaVersion") == PROTOCOL_VERSION
            and result.get("scopeFingerprint") == current["fingerprint"]):
        return True
    if passed and receipt.get("schemaVersion") == SEMANTIC_VERSION and current["fingerprint"] == receipt.get("scopeFingerprint"):
        return True
    if (passed or (job["status"] == "succeeded" and receipt.get("schemaVersion") != SEMANTIC_VERSION)
            or (amending and (job["status"] in {"failed", "cancelled"} or receipt.get("outcome") == "conflict"))):
        state = current["state"]
        if amending:
            state["recheckingAmendment"] = True
        _requeue(connection, job["id"], state)
    return False


def _requeue(connection, job_id, state):
    now = utc_now_iso()
    state = {**state, "retryFromAttempt": connection.execute(
        "SELECT attempt_count FROM audit_jobs WHERE id=?", (job_id,),
    ).fetchone()["attempt_count"]}
    connection.execute(
        """UPDATE audit_jobs SET status='pending', snapshot_json=?, result_json=NULL, next_attempt_at=?,
           error_message=NULL, cancellation_reason=NULL, claimed_at=NULL,
           finished_at=NULL, updated_at=? WHERE id=?""",
        (json.dumps(state, ensure_ascii=False), now, now, job_id),
    )


def _v3_audit_view(connection, submission_id, status, job, state, result):
    outcome = result.get("outcome")
    phase = state.get("v3", {}).get("phase")
    confirmed = connection.execute(
        """SELECT COUNT(*) AS count FROM memory_consistency_confirmations
           WHERE submission_id=? AND node_instance_id=?""",
        (submission_id, connection.execute("SELECT node_instance_id FROM node_submissions WHERE id=?",
                                            (submission_id,)).fetchone()["node_instance_id"])).fetchone()["count"]
    reason = None
    can_confirm = outcome == "conflict" and (state["policy"].get("alignmentContextVersion") == 1 or not confirmed)
    if can_confirm:
        reason = "本次填写与本人已有信息存在差异，请修改后重新提交，或确认本次填写正确"
    elif job["status"] == "failed":
        reason = "暂时无法完成核对，请稍后重新审核"
    elif job["status"] in {"pending", "running"}:
        reason = "正在核对本次填写与本人记忆"
    items = (result.get("conflicts") or []) if can_confirm else []
    return {"status": status, "reason": reason, "attemptCount": job["attempt_count"], "details": None,
            "consistencyOutcome": outcome, "protocolVersion": 3, "processingState": phase,
            "fieldResults": result.get("fieldResults", []) if job["status"] == "succeeded" else [],
            "canRetry": job["status"] == "failed",
            "confirmation": ({"submissionId": submission_id, "targetFingerprint": result.get("scopeFingerprint"),
                              "conflictFingerprint": digest(result.get("conflicts")),
                              "items": [{"itemRef": item["itemRef"], "locator": item["locator"]} for item in items]}
                             if items else None)}


def audit_view(connection, submission_id, status):
    job = connection.execute(
        "SELECT status, snapshot_json, result_json, attempt_count FROM audit_jobs WHERE submission_id=? AND script_id=?",
        (submission_id, SCRIPT_ID),
    ).fetchone()
    if job is None:
        return None
    state = json.loads(job["snapshot_json"])
    if state["policy"]["mode"] != "enforce" or state.get("recheckingAmendment") or job["status"] == "cancelled":
        return None
    result = json.loads(job["result_json"] or "{}")
    if state["policy"].get("schemaVersion") == 3:
        return _v3_audit_view(connection, submission_id, status, job, state, result)
    outcome = result.get("consistency", {}).get("outcome")
    if outcome == "needs_review":
        outcome = "inconclusive"
    field_results = []
    if job["status"] == "succeeded":
        files = _files(connection, submission_id)
        fields = {}
        priority = {"unaligned": 0, "matched": 1, "conflict": 2}
        for item in result.get("consistency", {}).get("items", []):
            field_id = item.get("fieldId")
            if not field_id:
                continue
            sheet, separator, cell = field_id.rpartition("!")
            if separator and len(files) == 1:
                locator = {"fileId": files[0]["id"], "sheet": sheet, "cell": cell}
            else:
                locator = {"fieldId": field_id}
            field_status = {"consistent": "matched", "conflict": "conflict", "unresolved": "unaligned"}.get(item.get("status"))
            existing = fields.get(field_id)
            if field_status and (existing is None or priority[field_status] > priority[existing["status"]]):
                fields[field_id] = {"locator": locator, "label": item.get("fieldLabel", ""), "status": field_status}
        field_results = list(fields.values())
    if job["status"] == "succeeded" and outcome == "step_passed" and not field_results:
        return None
    reason = result.get("reason")
    if job["status"] == "failed" and not reason:
        reason = "记忆一致性审核暂时不可用，请重新审核"
    elif job["status"] in {"pending", "running"}:
        reason = "正在核对本次填写与本人记忆"
        outcome = "pending"
    return {"status": status, "reason": reason, "attemptCount": job["attempt_count"], "details": None,
            "consistencyOutcome": outcome, "fieldResults": field_results,
            "canRetry": status == "audit_error" and job["status"] == "failed"}
