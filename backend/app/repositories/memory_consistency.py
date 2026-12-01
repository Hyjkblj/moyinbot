"""OA audit scope, original evidence and durable result for MemoryAgent."""

import hashlib
import json
import unicodedata
from decimal import Decimal

from app.core.extension_state import command, current_state, subject_key
from app.domain.form_fields import normalize_form_fields
from app.domain.memory_consistency import OBSERVE_STEP, SCRIPT_ID, compile_consistency
from app.domain.workflow_runtime import node_by_key
from app.repositories.branch_state import resolve_routes
from app.repositories.flow_roster import RosterAccessError, assert_student_roster_access
from app.repositories.flow_runtime_state import advance_downstream, complete_flow_if_ready, version_config
from app.services.notification_events import enqueue_review_event
from app.services.security import utc_now_iso

MAX_HISTORY = 40
MAX_FIELDS = 100
MAX_MEMORY_SCAN = 256


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def enqueue(connection, *, node, submission_id, node_instance_id, flow_id, node_key, now, policy, has_review):
    from app.repositories.audit_jobs import create_audit_job

    create_audit_job(connection, submission_id=submission_id, node_instance_id=node_instance_id,
                     flow_id=flow_id, node_key=node_key, script_id=SCRIPT_ID, script_generation=1,
                     script_content_hash=digest(SCRIPT_ID), policy_generation=1, policy_hash=digest(policy),
                     script_params={}, script_settings={}, now=now, step_index=OBSERVE_STEP,
                     snapshot={"policy": policy, "hasReview": has_review,
                               "manualRequired": node.get("autoApprove") is False and not has_review})


def _context(connection, job_id):
    lineage_column = _submission_lineage_column(connection)
    return connection.execute(
        f"""SELECT j.*, s.payload_snapshot, {lineage_column} AS memory_fill_json, s.attempt_no, s.submitted_at,
                  s.status AS submission_status, n.attempt_no AS current_attempt, n.attempt_reset_no,
                  n.status AS node_status, i.id AS instance_id, i.student_account_id, i.flow_version_id,
                  i.status AS instance_status, v.status AS version_status, f.owner_id, f.kind,
                  f.status AS flow_status, a.status AS account_status, a.account_kind
           FROM audit_jobs j JOIN node_submissions s ON s.id=j.submission_id
           JOIN node_instances n ON n.id=s.node_instance_id
           JOIN flow_instances i ON i.id=n.flow_instance_id
           JOIN flow_versions v ON v.id=i.flow_version_id JOIN flows f ON f.id=v.flow_id
           JOIN student_accounts a ON a.id=i.student_account_id
           WHERE j.id=? AND j.script_id=?""", (job_id, SCRIPT_ID),
    ).fetchone()


def _submission_lineage_column(connection):
    columns = connection.execute("PRAGMA table_info(node_submissions)").fetchall()
    return "s.memory_fill_json" if any(column["name"] == "memory_fill_json" for column in columns) else "'{}'"


def _is_current(connection, row):
    if (row is None or row["attempt_no"] != row["current_attempt"] or row["attempt_no"] <= row["attempt_reset_no"]
            or row["instance_status"] not in {"in_progress", "completed"}
            or row["node_status"] not in {"reviewing", "approved", "audit_error", "rejected"}
            or row["submission_status"] not in {"reviewing", "approved", "audit_error", "rejected"}
            or row["account_status"] != "active" or row["account_kind"] != "normal"
            or row["version_status"] != "published" or row["kind"] != "normal" or row["flow_status"] != "published"):
        return False
    try:
        assert_student_roster_access(connection, row["flow_id"], row["student_account_id"])
    except RosterAccessError:
        return False
    _, skipped, ready = resolve_routes(connection, row["instance_id"], version_config(connection, row["flow_version_id"]))
    return row["node_key"] not in skipped and row["node_key"] in ready


def _files(connection, submission_id):
    from app.repositories.effective_files import effective_files

    rows = connection.execute(
        """SELECT id, original_name, storage_key, sha256, size_bytes FROM student_uploaded_files
           WHERE submission_id=? ORDER BY id""", (submission_id,),
    ).fetchall()
    return effective_files(connection, rows)


def _history(connection, row):
    lineage_column = _submission_lineage_column(connection)
    return connection.execute(
        f"""SELECT s.id, s.attempt_no, s.payload_snapshot, {lineage_column} AS memory_fill_json, s.submitted_at,
                  n.id AS node_id, n.node_key, i.id AS instance_id, i.flow_version_id,
                  f.name AS flow_name
           FROM node_submissions s JOIN node_instances n ON n.id=s.node_instance_id
           JOIN flow_instances i ON i.id=n.flow_instance_id
           JOIN flow_versions v ON v.id=i.flow_version_id JOIN flows f ON f.id=v.flow_id
           JOIN student_accounts a ON a.id=i.student_account_id
           WHERE i.student_account_id=? AND f.owner_id=? AND f.kind='normal'
             AND f.status='published' AND v.status='published' AND i.status IN ('in_progress','completed')
             AND n.status='approved' AND s.status='approved'
             AND s.attempt_no=n.attempt_no AND s.attempt_no>n.attempt_reset_no
             AND s.id!=? AND n.id!=?
             AND EXISTS (SELECT 1 FROM flow_roster_entries r WHERE r.flow_id=f.id AND r.status='active'
                         AND r.student_no=a.student_no AND r.name=a.name)
           ORDER BY s.id LIMIT ?""",
        (row["student_account_id"], row["owner_id"], row["submission_id"], row["node_instance_id"], MAX_HISTORY + 1),
    ).fetchall()


def snapshot(connection, job_id):
    row = _context(connection, job_id)
    if not _is_current(connection, row):
        return None
    state = json.loads(row["snapshot_json"])
    policy = state["policy"]
    node = node_by_key(version_config(connection, row["flow_version_id"]), row["node_key"])
    history = []
    history_rows = _history(connection, row)
    for source in history_rows[:MAX_HISTORY]:
        config = version_config(connection, source["flow_version_id"])
        _, skipped, ready = resolve_routes(connection, source["instance_id"], config)
        if source["node_key"] not in skipped and source["node_key"] in ready:
            source_node = node_by_key(config, source["node_key"])
            if source_node["kind"] in {"form", "file"}:
                history.append({**dict(source), "node": source_node, "files": _files(connection, source["id"])})
    config_card = connection.execute(
        "SELECT revision FROM audit_model_cards WHERE id=? AND CAST(owner_teacher_id AS TEXT)=?",
        (policy["modelCardId"], str(row["owner_id"])),
    ).fetchone()
    subject = subject_key("student", row["student_account_id"], connection)
    files = _files(connection, row["submission_id"])
    history_complete = len(history_rows) <= MAX_HISTORY
    fingerprint = digest([subject, row["submission_id"], row["policy_hash"], digest(node), row["payload_snapshot"],
                          row["memory_fill_json"], files, history, history_complete,
                          config_card["revision"] if config_card else None])
    return {"row": dict(row), "policy": policy, "node": node, "files": files, "history": history,
            "fingerprint": fingerprint, "subject": subject, "state": state, "historyComplete": history_complete}


@command
def get_audit_memory_hints(subject: str, source_ids: list[str]) -> dict:
    """Return hints with verified event provenance for already authorized submissions."""
    from app.core.extension_state import validate_subject
    from app.repositories.memory_agent_queries import MemoryAccessError, collect_evidence, _time

    role, account_id = validate_subject(subject)
    if role != "student":
        return {"items": [], "complete": False}
    hints = []
    checked_at = _time(utc_now_iso())
    allowed_sources = set(source_ids)
    records = current_state().scan(f"subjects/{subject}/memories/", limit=MAX_MEMORY_SCAN + 1)
    for key, record in records[:MAX_MEMORY_SCAN]:
        if not isinstance(record, dict):
            continue
        content = record.get("content")
        if (record.get("sourceType") != "business_event"
                or record.get("status") not in {"active", "proposed"}
                or not isinstance(content, dict) or content.get("category") not in {"entity", "fact"}):
            continue
        sessions = record.get("sourceSessionRefs", [])
        if not isinstance(sessions, list) or not sessions or len(sessions) > 12:
            continue
        scope = {"taskId": "oa-audit-evidence", "operationId": "oa-audit-evidence",
                 "taskKind": "extract", "purpose": "memory_extraction",
                 "subject": {"userId": str(account_id), "accountGeneration": subject.rsplit(":", 1)[-1]},
                 "authorizedSessionRefs": sessions, "sourceWatermarks": record.get("sourceWatermarks", {}),
                 "callBudget": {"maxCalls": 1, "maxReferences": 64, "maxResultBytes": 32768}}
        try:
            if ((record.get("validFrom") and _time(record["validFrom"]) > checked_at)
                    or (record.get("validUntil") and _time(record["validUntil"]) <= checked_at)):
                continue
            evidence = collect_evidence(scope, record.get("evidenceRefs", []), sessions)
        except (MemoryAccessError, ValueError, PermissionError, KeyError):
            continue
        if not evidence or any(
            item["event"].get("sourceRef", {}).get("submissionId") not in allowed_sources
            or item["event"].get("sessionType") != "moyin_flow_task"
            or item["eventHash"] != record.get("evidenceDigests", {}).get(ref)
            for ref, item in evidence.items()
        ):
            continue
        hints.append({"ref": key.rsplit("/", 1)[-1], "revision": record.get("version", 1),
                      "status": record["status"],
                      "sourceIds": sorted({item["event"]["sourceRef"]["submissionId"] for item in evidence.values()}),
                      "content": content})
        if len(hints) > 48:
            return {"items": hints[:48], "complete": False}
    return {"items": hints, "complete": len(records) <= MAX_MEMORY_SCAN}


def _form_values(node, payload):
    for field in normalize_form_fields(node.get("infoFields", [])):
        value = payload.get(field["answerKey"])
        if isinstance(value, dict):
            options = {item["id"]: item["label"] for item in field.get("options", [])}
            selected = value.get("selectedOptionIds") or [value.get("selectedOptionId")]
            labels = [options.get(item) if item != "other" else value.get("otherText") for item in selected]
            value = sorted(labels) if labels and all(isinstance(item, str) for item in labels) else None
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


def project(snapshot_data):
    row = snapshot_data["row"]
    node = snapshot_data["node"]
    policy = snapshot_data["policy"]
    if node["kind"] == "form":
        values = list(_form_values(node, json.loads(row["payload_snapshot"])))
    else:
        values = _workbook_values(snapshot_data["files"], policy["cells"])
    complete = values is not None and len(values) <= MAX_FIELDS and snapshot_data["historyComplete"]
    fields = {
        f"f{index}": {"id": field_id, "label": label, "value": value, "node": node["id"]}
        for index, (field_id, label, value) in enumerate((values or [])[:MAX_FIELDS], 1)
    }
    sources = {}
    for source in snapshot_data["history"][:MAX_HISTORY]:
        source_node = source["node"]
        metadata = json.loads(source["memory_fill_json"])
        if source_node["kind"] == "form":
            historical = list(_form_values(source_node, json.loads(source["payload_snapshot"])))
        else:
            source_policy = compile_consistency(source_node)
            if not source_policy:
                if any(file["original_name"].lower().endswith(".xlsx") for file in source["files"]):
                    complete = False
                continue
            historical = _workbook_values(source["files"], source_policy["cells"])
        if historical is None:
            complete = False
            continue
        for field_id, label, value in historical:
            is_derived = field_id in metadata if source_node["kind"] == "form" else "file" in metadata
            if is_derived or value is None or value == "":
                continue
            if len(sources) >= MAX_FIELDS:
                complete = False
                break
            sources[f"h{len(sources) + 1}"] = {
                "id": field_id, "label": label, "value": value, "submissionId": source["id"],
                "context": f"{source['flow_name']} / {source_node.get('title', '')}",
            }
    memory = get_audit_memory_hints(snapshot_data["subject"], sorted({item["submissionId"] for item in sources.values()})) if sources else {"items": [], "complete": True}
    hints = memory["items"]
    complete = complete and memory["complete"]
    attributes = {}
    verified_attributes = {}
    value_by_ref = {hint["ref"]: hint["content"] for hint in hints}
    for hint in hints:
        content = hint["content"]
        semantic = content.get("predicate") or content.get("entityType")
        if not isinstance(semantic, str):
            continue
        value = content.get("name") if content["category"] == "entity" else content.get("value")
        if isinstance(value, dict):
            value = value.get("normalized", value.get("value"))
        normalized = _normalized(value)
        if normalized is None:
            continue
        entity = value_by_ref.get(content.get("subjectMemoryRef"), {})
        entity_type = entity.get("entityType")
        labels = [semantic[:160]]
        aliases = content.get("aliases")
        if isinstance(aliases, list):
            labels.extend(alias[:160] for alias in aliases if isinstance(alias, str)
                          and _normalized(alias) not in (normalized, _normalized(entity.get("name"))))
        if isinstance(entity_type, str):
            labels.append(entity_type[:160])
        for source_id in hint["sourceIds"]:
            matching = [(ref, source) for ref, source in sources.items()
                        if source["submissionId"] == source_id and _normalized(source["value"]) == normalized]
            if len(matching) == 1:
                ref, source = matching[0]
                attributes.setdefault(ref, []).extend(labels)
                source.setdefault("memoryRefs", []).append({"ref": hint["ref"], "revision": hint["revision"]})
                if hint["status"] == "active":
                    verified_attributes.setdefault(ref, []).extend(labels)
    task = {"variables": policy["variables"],
            "fields": [{"ref": ref, "label": field["label"], "context": node.get("title", "")}
                       for ref, field in fields.items()],
            "candidates": [{"ref": ref, "label": item["label"], "context": item["context"],
                            "attributes": sorted(set(attributes.get(ref, [])))[:12]}
                           for ref, item in sources.items()]}
    for ref, source in sources.items():
        source["semantics"] = verified_attributes.get(ref, [])
    return task, fields, sources, complete


def _normalized(value):
    if type(value) is bool:
        return "boolean", value
    if type(value) in {int, float}:
        return "number", Decimal(str(value))
    if isinstance(value, str) and value.strip():
        return "text", unicodedata.normalize("NFC", value.strip())
    if isinstance(value, list) and value:
        return "options", tuple(value)
    return None


def _semantic_key(value):
    return "".join(char for char in unicodedata.normalize("NFKC", value).casefold() if char.isalnum())


def _verified_sources(variable, field, sources):
    """Evidence for automatic comparison must be reproducible from the host projection."""
    expression = _semantic_key(variable["expression"])
    current = _semantic_key(field["label"])
    if not expression or not current:
        return set()
    verified = set()
    for ref, source in sources.items():
        historical_label = _semantic_key(source.get("label", ""))
        semantics = {_semantic_key(label) for label in source.get("semantics", [])}
        if current == historical_label and current == expression:
            verified.add(ref)
        elif {current, expression} <= (semantics | {historical_label}) and source.get("memoryRefs"):
            verified.add(ref)
    return verified


def evaluate(task, fields, sources, mappings, *, complete):
    by_ref = {item["variableRef"]: item for item in mappings}
    items = []
    for variable in task["variables"]:
        item = {"variableRef": variable["ref"], "expression": variable["expression"], "status": "ambiguous"}
        mapping = by_ref.get(variable["ref"])
        if mapping and mapping["fieldRef"] in fields:
            field = fields[mapping["fieldRef"]]
            item.update(fieldId=field.get("id"), fieldLabel=field["label"])
            refs = mapping["candidateRefs"]
            current = _normalized(field["value"])
            if complete and mapping["coverage"] == "complete" and refs and all(ref in sources for ref in refs):
                historical = {_normalized(sources[ref]["value"]) for ref in refs}
                historical.discard(None)
                item["sourceRefs"] = [{"submissionId": sources[ref].get("submissionId"), "fieldId": sources[ref].get("id"),
                                       "memoryRefs": sources[ref].get("memoryRefs", [])}
                                      for ref in refs]
                if not historical or current is None:
                    item["status"] = "insufficient_evidence"
                elif len(historical) > 1:
                    item["status"] = "conflicted"
                elif (set(refs) == _verified_sources(variable, field, sources)
                      and sum(_semantic_key(other["label"]) == _semantic_key(field["label"])
                              for other in fields.values()) == 1):
                    expected = next(iter(historical))
                    if current[0] == expected[0]:
                        item["status"] = "consistent" if current == expected else "conflict"
                else:
                    item["status"] = "unverified_alignment"
                    expected = next(iter(historical))
                    if current[0] == expected[0]:
                        item["suggestedComparison"] = "consistent" if current == expected else "conflict"
        items.append(item)
    statuses = {item["status"] for item in items}
    outcome = "needs_review"
    if statuses and statuses <= {"consistent", "conflict"}:
        outcome = "conflict" if "conflict" in statuses else "step_passed"
    return {"outcome": outcome, "items": items}


def complete(connection, job_id, attempt, fingerprint, result):
    data = snapshot(connection, job_id)
    if data is None:
        connection.execute("UPDATE audit_jobs SET status='cancelled' WHERE id=? AND status='running' AND attempt_count=?",
                           (job_id, attempt))
        return None
    row = data["row"]
    if row["status"] != "running" or row["attempt_count"] != attempt:
        return None
    now = utc_now_iso()
    if data["fingerprint"] != fingerprint:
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
    if (amending and outcome != "step_passed") or (outcome == "step_passed" and data["state"]["manualRequired"]):
        outcome = "needs_review"
    details = {"schemaVersion": 1, "mode": data["policy"]["mode"], "scopeFingerprint": fingerprint,
               "submissionId": row["submission_id"], "claimAttempt": attempt, "policyHash": row["policy_hash"],
               "outcome": outcome, "items": result["items"]}
    reason = "记忆一致性审核需要核对"
    if outcome == "conflict":
        labels = [item["fieldLabel"] for item in result["items"] if item["status"] == "conflict"]
        reason = f"请核对以下字段与本人已通过记录是否一致：{'、'.join(labels)}"
    elif outcome == "step_passed":
        reason = "记忆一致性审核通过"
    receipt = {"schemaVersion": "1.0", "reason": reason, "consistency": details}
    if outcome != "needs_review":
        receipt["passed"] = outcome == "step_passed"
    connection.execute(
        "UPDATE audit_jobs SET status='succeeded', result_json=?, error_message=NULL, finished_at=?, updated_at=? WHERE id=?",
        (json.dumps(receipt, ensure_ascii=False), now, now, job_id),
    )
    if data["policy"]["mode"] == "observe" or amending:
        return None
    return apply_outcome(connection, data, job_id, outcome, now)


def apply_outcome(connection, data, job_id, outcome, now, *, actor="system"):
    row = data["row"]
    if (data["state"].get("recheckingAmendment") or outcome == "needs_review"
            or (outcome == "step_passed" and data["state"]["hasReview"])):
        return None
    status = "approved" if outcome == "step_passed" else "rejected"
    if status == "rejected":
        connection.execute("UPDATE audit_runs SET status='rejected' WHERE submission_id=? AND status='active'",
                           (row["submission_id"],))
        connection.execute(
            """UPDATE audit_jobs SET status='cancelled', cancellation_reason='memory_consistency',
               finished_at=?, updated_at=? WHERE submission_id=? AND id!=? AND status='pending'""",
            (now, now, row["submission_id"], job_id),
        )
    connection.execute("UPDATE node_submissions SET status=? WHERE id=?", (status, row["submission_id"]))
    connection.execute("UPDATE node_instances SET status=?, approved_at=? WHERE id=?",
                       (status, now if status == "approved" else None, row["node_instance_id"]))
    enqueue_review_event(connection, submission_id=row["submission_id"], status=status)
    if status == "approved":
        config = version_config(connection, row["flow_version_id"])
        advance_downstream(connection, row["instance_id"], row["flow_version_id"], config)
        complete_flow_if_ready(connection, row["instance_id"], now)
    return row["student_account_id"], row["node_instance_id"], row["submission_id"], job_id, actor, status, now


def allow_finalization(connection, submission_id, *, amending=False):
    job = connection.execute("SELECT id, snapshot_json, result_json, status FROM audit_jobs WHERE submission_id=? AND script_id=?",
                             (submission_id, SCRIPT_ID)).fetchone()
    if job is None or json.loads(job["snapshot_json"])["policy"]["mode"] == "observe":
        return True
    receipt = json.loads(job["result_json"] or "{}").get("consistency", {})
    current = snapshot(connection, job["id"])
    if current is None:
        return False
    passed = job["status"] == "succeeded" and receipt.get("outcome") == "step_passed"
    if passed and current["fingerprint"] == receipt.get("scopeFingerprint"):
        return True
    if passed or (amending and job["status"] in {"failed", "cancelled"}):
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


def audit_view(connection, submission_id, status):
    job = connection.execute(
        "SELECT status, snapshot_json, result_json, attempt_count FROM audit_jobs WHERE submission_id=? AND script_id=?",
        (submission_id, SCRIPT_ID),
    ).fetchone()
    if job is None:
        return None
    state = json.loads(job["snapshot_json"])
    if state["policy"]["mode"] != "enforce" or state.get("recheckingAmendment"):
        return None
    result = json.loads(job["result_json"] or "{}")
    outcome = result.get("consistency", {}).get("outcome")
    if job["status"] == "succeeded" and outcome == "step_passed":
        return None
    reason = result.get("reason")
    if job["status"] == "failed":
        reason = "记忆一致性审核暂时不可用，请重新审核"
    elif job["status"] in {"pending", "running"}:
        reason = "正在核对本次填写与本人历史记录"
    return {"status": status, "reason": reason, "attemptCount": job["attempt_count"], "details": None,
            "consistencyOutcome": outcome,
            "canRetry": status == "audit_error" and job["status"] == "failed"}


def review(connection, node_id, submission_id, teacher_id, fingerprint, *, action="recheck", reason=""):
    row = connection.execute(
        """SELECT j.id, j.status, j.result_json FROM audit_jobs j
           JOIN flows f ON f.id=j.flow_id
           WHERE j.node_instance_id=? AND j.submission_id=? AND j.script_id=? AND f.owner_id=?""",
        (node_id, submission_id, SCRIPT_ID, str(teacher_id)),
    ).fetchone()
    if row is None:
        raise KeyError(node_id)
    result = json.loads(row["result_json"] or "{}").get("consistency", {})
    data = snapshot(connection, row["id"])
    if (row["status"] != "succeeded" or result.get("outcome") != "needs_review"
            or result.get("scopeFingerprint") != fingerprint or data is None
            or data["policy"]["mode"] != "enforce"
            or (data["row"]["node_status"] != "reviewing" and not data["state"].get("recheckingAmendment"))):
        raise ValueError("审核任务或提交已变化，请刷新")
    now = utc_now_iso()
    if action == "confirm":
        if not reason.strip() or data["fingerprint"] != fingerprint:
            raise ValueError("请填写核对理由，证据变化后需先重新核对")
        receipt = json.loads(row["result_json"])
        receipt.update(passed=True, reason="经教师核对通过")
        receipt["consistency"].update(outcome="step_passed", reviewerId=teacher_id, reviewReason=reason.strip())
        connection.execute("UPDATE audit_jobs SET result_json=?, updated_at=? WHERE id=?",
                           (json.dumps(receipt, ensure_ascii=False), now, row["id"]))
        connection.execute(
            """INSERT INTO audit_logs(actor_id, action, entity_type, entity_id, after_data, reason, created_at)
               VALUES (?, 'memory_consistency_confirmed', 'node_submission', ?, ?, ?, ?)""",
            (str(teacher_id), submission_id, json.dumps({"jobId": row["id"], "scopeFingerprint": fingerprint}),
             reason.strip(), now),
        )
        return apply_outcome(connection, data, row["id"], "step_passed", now, actor="teacher")
    _requeue(connection, row["id"], data["state"])
    return None


def teacher_view(connection, submission_id):
    row = connection.execute(
        "SELECT j.result_json, j.snapshot_json FROM audit_jobs j WHERE j.submission_id=? AND j.script_id=?",
        (submission_id, SCRIPT_ID),
    ).fetchone()
    result = json.loads(row["result_json"] or "{}").get("consistency") if row else None
    if not result:
        return None
    return {"outcome": result["outcome"], "scopeFingerprint": result["scopeFingerprint"],
            "mode": result["mode"], "recheckingAmendment": json.loads(row["snapshot_json"]).get("recheckingAmendment", False),
            "items": [{key: item[key] for key in ("fieldLabel", "expression", "status", "suggestedComparison") if key in item}
                      for item in result["items"]]}
