"""Bounded, independent OA reconciliation and semantic client event ingestion.

Mutable SQL rows produce observed snapshots, never invented historical changes.
The source cursor is independent of notification delivery and wraps for changes.
"""
from __future__ import annotations

import json
import logging
from datetime import UTC, datetime

from app.core.database import get_connection
from app.core.extension_state import StateConflict, command, current_state, subject_key
from app.domain.sequence_contract import digest, encode, now
from app.repositories.cognitive_sequence import _append, _fragment, prefix, subject_session

logger = logging.getLogger(__name__)


def _operation_snapshot(conn, account_id, node_id):
    if not node_id:
        return None
    node = conn.execute("""SELECT n.*, i.student_account_id, i.flow_version_id FROM node_instances n
        JOIN flow_instances i ON i.id=n.flow_instance_id WHERE n.id=? AND i.student_account_id=?
        AND NOT EXISTS(SELECT 1 FROM flow_preview_sessions p WHERE p.flow_instance_id=i.id)""", (node_id, account_id)).fetchone()
    if node is None:
        return None
    return {"node": dict(node),
        "draft": [dict(r) for r in conn.execute("SELECT * FROM node_drafts WHERE node_instance_id=?", (node_id,))],
        "files": [dict(r) for r in conn.execute("SELECT * FROM student_uploaded_files WHERE node_instance_id=?", (node_id,))]}


@command
def begin_operation(name, operation_id, arguments):
    student_id = arguments.get("student_id")
    if student_id is None:
        return None
    account_id = int(student_id)
    try:
        subject = subject_key("student", account_id)
    except ValueError:
        return None  # Preview and deleting accounts are deliberately excluded.
    with get_connection() as conn:
        before = _operation_snapshot(conn, account_id, arguments.get("node_instance_id"))
        if arguments.get("node_instance_id") and before is None:
            return None
    token = {"subjectKey": subject, "accountId": account_id, "operationId": operation_id,
        "name": name, "nodeInstanceId": arguments.get("node_instance_id"),
        "submissionIdempotencyKey": arguments.get("idempotency_key"), "requestedAt": now()}
    _append(subject, [{"eventId": "operation:" + operation_id + ":requested",
        "eventType": "task." + name + ".requested", "occurredAt": token["requestedAt"],
        "source": {"system": "moyin"}, "actor": {"role": "student"},
        "context": {"operationId": operation_id, "nodeInstanceId": token["nodeInstanceId"]},
        "payload": {"arguments": arguments, "before": before},
        "quality": {"authority": "operation_request", "businessCommit": "unknown"}}])
    current_state().put(prefix(subject) + "operations/" + operation_id, token)
    return token


@command
def finish_operation(token, phase, result, automatic_approval_id=None):
    if subject_key("student", token["accountId"]) != token["subjectKey"]:
        raise StateConflict("操作结束时账号代次变化")
    subject = token["subjectKey"]
    with get_connection() as conn:
        after = _operation_snapshot(conn, token["accountId"], token["nodeInstanceId"])
    _append(subject, [{"eventId": "operation:" + token["operationId"] + ":" + phase,
        "eventType": "task." + token["name"] + "." + phase, "occurredAt": now(),
        "source": {"system": "moyin"}, "actor": {"role": "student"},
        "context": {"operationId": token["operationId"], "nodeInstanceId": token["nodeInstanceId"]},
        "payload": {"result": result, "after": after},
        "quality": {"authority": "operation_result", "businessCommit": "returned_success" if phase == "completed" else "unknown"}}])
    if phase == "completed" and token["name"] in {"enter_flow", "save_node_draft", "submit_node"}:
        try:
            from app.repositories.memory_flow_sessions import _queue_flow_operation
            drafts = after["draft"] if token["name"] == "save_node_draft" and after else []
            _queue_flow_operation(
                token["operationId"], token["name"], token["subjectKey"], token["accountId"],
                token.get("nodeInstanceId"),
                result.get("id") if token["name"] == "enter_flow" and isinstance(result, dict) else None,
                token.get("submissionIdempotencyKey"),
                automatic_approval_id,
                draft_snapshot=drafts[0] if drafts else None,
            )
        except Exception:
            logger.exception("Task committed; Memory Session capture deferred (%s)", token["operationId"])
    current_state().delete(prefix(subject) + "operations/" + token["operationId"])
    return True

SOURCES = {
    "roster": ("flow_roster_entries", "a.id", "NULL", "JOIN student_accounts a ON a.student_no=r.student_no AND a.name=r.name", "updated_at"),
    "flow": ("flow_instances", "r.student_account_id", "r.id", "", "started_at"),
    "node": ("node_instances", "i.student_account_id", "r.flow_instance_id", "JOIN flow_instances i ON i.id=r.flow_instance_id", "opened_at"),
    "draft": ("node_drafts", "i.student_account_id", "n.flow_instance_id", "JOIN node_instances n ON n.id=r.node_instance_id JOIN flow_instances i ON i.id=n.flow_instance_id", "updated_at"),
    "submission": ("node_submissions", "i.student_account_id", "n.flow_instance_id", "JOIN node_instances n ON n.id=r.node_instance_id JOIN flow_instances i ON i.id=n.flow_instance_id", "submitted_at"),
    "material": ("student_uploaded_files", "i.student_account_id", "n.flow_instance_id", "JOIN node_instances n ON n.id=r.node_instance_id JOIN flow_instances i ON i.id=n.flow_instance_id", "created_at"),
    "download": ("node_template_download_events", "i.student_account_id", "n.flow_instance_id", "JOIN node_instances n ON n.id=r.node_instance_id JOIN flow_instances i ON i.id=n.flow_instance_id", "downloaded_at"),
    "audit": ("audit_jobs", "i.student_account_id", "n.flow_instance_id", "JOIN node_instances n ON n.id=r.node_instance_id JOIN flow_instances i ON i.id=n.flow_instance_id", "updated_at"),
    "audit_run": ("audit_runs", "i.student_account_id", "n.flow_instance_id", "JOIN node_submissions s ON s.id=r.submission_id JOIN node_instances n ON n.id=s.node_instance_id JOIN flow_instances i ON i.id=n.flow_instance_id", None),
    "manual_review": ("audit_manual_reviews", "i.student_account_id", "r.flow_instance_id", "JOIN flow_instances i ON i.id=r.flow_instance_id", "created_at"),
    "manual_feedback": ("audit_manual_feedback", "i.student_account_id", "r.flow_instance_id", "JOIN flow_instances i ON i.id=r.flow_instance_id", "created_at"),
    "feedback_context": ("audit_manual_feedback_context", "i.student_account_id", "n.flow_instance_id", "JOIN node_submissions s ON s.id=r.submission_id JOIN node_instances n ON n.id=s.node_instance_id JOIN flow_instances i ON i.id=n.flow_instance_id", None),
    "feedback_draft": ("audit_manual_feedback_drafts", "i.student_account_id", "n.flow_instance_id", "JOIN node_instances n ON n.id=r.node_instance_id JOIN flow_instances i ON i.id=n.flow_instance_id", None),
    "feedback_files": ("audit_manual_feedback_files", "i.student_account_id", "r.flow_instance_id", "JOIN flow_instances i ON i.id=r.flow_instance_id", "created_at"),
    "deadline": ("node_deadline_overrides", "i.student_account_id", "r.flow_instance_id", "JOIN flow_instances i ON i.id=r.flow_instance_id", None),
}


@command
def append_roster_change(flow_id, teacher_id, operation_id, change):
    """Resolve exact current accounts; never place a whole roster in one archive."""
    before, after = change.get("before"), change.get("after")
    identities = {(row["student_no"], row["name"]) for row in (before, after) if row}
    count = 0
    with get_connection() as conn:
        for student_no, name in identities:
            rows = conn.execute("""SELECT id,created_at FROM student_accounts
                WHERE student_no=? AND name=? AND status='active' AND account_kind='normal'""", (student_no, name)).fetchall()
            for row in rows:
                try:
                    subject = subject_key("student", row["id"], conn)
                except ValueError:
                    continue
                def own(record):
                    return record if record and (record["student_no"], record["name"]) == (student_no, name) else None
                _append(subject, [{"eventId": "roster-operation:" + operation_id,
                    "eventType": "task.roster.changed", "occurredAt": now(), "timeBasis": "observed_after_commit",
                    "source": {"system": "moyin", "table": "flow_roster_entries", "backfilled": False},
                    "actor": {"role": "teacher", "sourceActorId": str(teacher_id)},
                    "context": {"flowId": flow_id}, "payload": {"before": own(before), "after": own(after)},
                    "quality": {"authority": "committed_operation", "historyComplete": False}}])
                count += 1
    return count


def source_time(value, observed):
    if not value:
        return observed, "observed", None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            return observed, "observed_source_timezone_unknown", value
        return parsed.astimezone(UTC).isoformat(), "source", value
    except ValueError:
        return observed, "observed_invalid_source_time", value


def row_payload(row):
    result = {}
    for key, value in dict(row).items():
        if key.startswith("_sequence_"):
            continue
        result[key] = value
        if isinstance(value, str) and key in {"payload", "payload_snapshot", "snapshot_json", "result_json", "steps_json", "evidence_snapshot", "files_json", "before_data", "after_data"}:
            try:
                result[key + "Parsed"] = json.loads(value)
            except (ValueError, TypeError):
                pass
    return result


@command
def reconcile_task_sources(batch_size=40):
    """At most 40 rows of one source per tick; full cycles detect mutable rows."""
    tx = current_state()
    control = tx.get("control/cognitiveReconciliation", {"sourceIndex": 0, "rowid": 0})
    names = list(SOURCES)
    kind = names[control["sourceIndex"] % len(names)]
    table, owner, instance, joins, time_field = SOURCES[kind]
    account_join = "" if kind == "roster" else f"JOIN student_accounts a ON a.id={owner}"
    observed = now()
    with get_connection() as conn:
        rows = conn.execute(f"""SELECT r.*, r.rowid AS _sequence_rowid,
            {owner} AS _sequence_student, {instance} AS _sequence_instance
            FROM {table} r {joins}
            {account_join}
            WHERE r.rowid>? AND a.status='active' AND a.account_kind='normal'
            AND NOT EXISTS(SELECT 1 FROM flow_preview_sessions p WHERE p.flow_instance_id={instance})
            ORDER BY r.rowid LIMIT ?""", (control["rowid"], max(1, min(int(batch_size), 40)))).fetchall()
        grouped = {}
        for row in rows:
            account_id = int(row["_sequence_student"])
            try:
                subject = subject_key("student", account_id, conn)
            except ValueError:
                continue  # A deletion fence must never be rebuilt by backfill.
            payload = row_payload(row)
            record_id = str(row["_sequence_rowid"])
            pointer = prefix(subject) + "sources/" + kind + "/" + record_id
            checksum = digest(payload)
            previous = tx.get(pointer)
            if previous and previous["hash"] == checksum:
                continue
            at, basis, original = source_time(payload.get(time_field) if time_field else None, observed)
            # A changed mutable row is observed now; source time alone cannot date all changes.
            if previous:
                at, basis = observed, "observed_snapshot_change"
            revision = int(previous.get("revision", 0)) + 1 if previous else 1
            event = {"eventId": f"oa:{kind}:{record_id}:{revision}:{checksum}",
                "eventType": "task." + kind + ".snapshot", "occurredAt": at,
                "timeBasis": basis, "originalTimestamp": original,
                "source": {"system": "moyin", "table": table, "recordId": record_id, "backfilled": previous is None},
                "actor": {"role": "system"}, "context": {"flowInstanceId": row["_sequence_instance"], "nodeInstanceId": payload.get("node_instance_id") or (payload.get("id") if kind == "node" else None)},
                "payload": payload, "metadata": {"observedAt": observed},
                "quality": {"historyKind": "persisted_snapshot", "historyComplete": False}}
            grouped.setdefault(subject, []).append(event)
            tx.put(pointer, {"hash": checksum, "revision": revision, "observedAt": observed})
            # Preserve the exact flow version and configuration for training interpretation.
            instance_row = conn.execute("""SELECT i.*, v.flow_id, v.version_no, v.config_snapshot, v.published_at
                FROM flow_instances i JOIN flow_versions v ON v.id=i.flow_version_id WHERE i.id=?""", (row["_sequence_instance"],)).fetchone()
            if instance_row:
                config = dict(instance_row)
                config_hash = digest(config)
                context_key = prefix(subject) + "sources/context/" + str(instance_row["id"])
                old_context = tx.get(context_key, {})
                if old_context.get("hash") != config_hash:
                    context_revision = int(old_context.get("revision", 0)) + 1
                    grouped[subject].append({"eventId": "oa:context:" + str(instance_row["id"]) + ":" + str(context_revision) + ":" + config_hash,
                        "eventType": "task.context.snapshot", "occurredAt": observed, "timeBasis": "observed",
                        "source": {"system": "moyin", "backfilled": True}, "payload": config,
                        "context": {"flowInstanceId": instance_row["id"]}, "quality": {"historyComplete": False}})
                    tx.put(context_key, {"hash": config_hash, "revision": context_revision})
        count = 0
        for subject, events in grouped.items():
            count += len(_append(subject, events)["accepted"])
    if rows:
        control["rowid"] = rows[-1]["_sequence_rowid"]
    else:
        control = {"sourceIndex": (control["sourceIndex"] + 1) % len(names), "rowid": 0}
    control["lastObservedAt"] = observed
    coverage_key = "control/cognitiveSourceCoverage/" + kind
    source_coverage = tx.get(coverage_key, {})
    source_coverage.update(lastObservedAt=observed, lastRowId=control["rowid"], status="partial", historyKind="snapshot_plus_existing_audit")
    if not rows:
        source_coverage["completedScanAt"] = observed
    tx.put(coverage_key, source_coverage)
    tx.put("control/cognitiveReconciliation", control)
    return {"source": kind, "examined": len(rows), "accepted": count}


@command
def ingest_client_events(account_id=None, subject_token=None, events=None, *, user_id=None, user_generation=None):
    if user_id is not None or user_generation is not None:
        if not user_id or not user_generation:
            raise ValueError("用户主体无效")
        from app.repositories.users import resolve_account_id_for_user
        account_id = resolve_account_id_for_user(user_id, user_generation)
    if account_id is None:
        raise ValueError("缺少学生账号")
    subject = subject_key("student", account_id)
    if subject_session(account_id)["subjectToken"] != subject_token:
        raise StateConflict("账号代次变化，客户端事件已隔离")
    if not isinstance(events, list) or not 1 <= len(events) <= 50 or len(encode(events)) > 1024 * 1024:
        raise ValueError("填写事件批次过大")
    prepared, fragments = [], []
    with get_connection() as conn:
        def prepare(raw):
            if not isinstance(raw, dict):
                raise ValueError("客户端事件格式无效")
            if raw.get("eventType") not in {"task.field.changed", "task.validation.failed"}:
                raise ValueError("不允许的客户端事件类型")
            if not isinstance(raw.get("context"), dict) or not isinstance(raw.get("metadata", {}), dict):
                raise ValueError("客户端事件上下文格式无效")
            node_id = raw.get("context", {}).get("nodeInstanceId")
            if not isinstance(node_id, str):
                raise ValueError("节点编号格式无效")
            row = conn.execute("""SELECT n.id,n.node_key,n.flow_instance_id,i.flow_version_id
                FROM node_instances n JOIN flow_instances i ON i.id=n.flow_instance_id
                WHERE n.id=? AND i.student_account_id=? AND NOT EXISTS
                (SELECT 1 FROM flow_preview_sessions p WHERE p.flow_instance_id=i.id)""", (node_id, account_id)).fetchone()
            if row is None:
                raise ValueError("节点不属于当前学生的正式流程")
            event = {**raw, "source": {"system": "moyin_client", "backfilled": False},
                "actor": {"role": "student"}, "context": {**dict(row), "nodeInstanceId": node_id},
                "quality": {"authority": "client_claim", "serverReceivedAt": now(), "historyComplete": False}}
            # Don't insert a varying server timestamp into idempotent event content.
            event["quality"].pop("serverReceivedAt")
            event["metadata"] = {**raw.get("metadata", {}), "serverAccepted": True, "isFormalSubmission": False}
            return event
        for raw in events:
            if isinstance(raw, dict) and raw.get("eventType") == "archive.fragment":
                def accept_original(original):
                    _append(subject, [prepare(original)])
                fragments.append(_fragment(subject, raw, "client:" + subject_token, "client", accept_original))
            else:
                prepared.append(prepare(raw))
    result = _append(subject, prepared)
    result["accepted"].extend(fragments)
    return result


@command
def ingest_task_audits(limit=100):
    tx = current_state()
    cursor = int(tx.get("control/cognitiveAuditCursor", 0))
    count, unmapped = 0, 0
    with get_connection() as conn:
        rows = conn.execute("SELECT * FROM audit_logs WHERE id>? ORDER BY id LIMIT ?", (cursor, min(max(int(limit), 1), 100))).fetchall()
        for row in rows:
            payload = row_payload(row)
            data = payload.get("after_dataParsed") or {}
            declared_subject = data.get("subjectKey") if isinstance(data, dict) else None
            identities = []
            if isinstance(declared_subject, str) and declared_subject.startswith("student:"):
                try:
                    account_id = int(declared_subject.split(":")[1])
                    if subject_key("student", account_id, conn) == declared_subject:
                        identities = [(account_id, None)]
                except ValueError:
                    pass
            else:
                entity_id = str(row["entity_id"])
                # Resolve durable IDs without inferring identity from names/message text.
                lookup = {
                    "flow_instance": ("SELECT student_account_id,id FROM flow_instances WHERE id=?", entity_id),
                    "node_instance": ("SELECT i.student_account_id,i.id FROM node_instances n JOIN flow_instances i ON i.id=n.flow_instance_id WHERE n.id=?", entity_id),
                    "node_submission": ("SELECT i.student_account_id,i.id FROM node_submissions s JOIN node_instances n ON n.id=s.node_instance_id JOIN flow_instances i ON i.id=n.flow_instance_id WHERE s.id=?", entity_id),
                    "audit_job": ("SELECT i.student_account_id,i.id FROM audit_jobs j JOIN node_instances n ON n.id=j.node_instance_id JOIN flow_instances i ON i.id=n.flow_instance_id WHERE j.id=?", entity_id),
                }.get(row["entity_type"])
                resolved = conn.execute(lookup[0], (lookup[1],)).fetchall() if lookup else []
                if not resolved and row["entity_type"] == "node_instance" and ":" in entity_id:
                    resolved = conn.execute("SELECT student_account_id,id FROM flow_instances WHERE id=?", (entity_id.split(":", 1)[0],)).fetchall()
                identities = [(r[0], r[1]) for r in resolved]
            if not identities:
                unmapped += 1
            for account_id, instance_id in identities:
                if instance_id and conn.execute("SELECT 1 FROM flow_preview_sessions WHERE flow_instance_id=?", (instance_id,)).fetchone():
                    continue
                try:
                    subject = subject_key("student", account_id, conn)
                except ValueError:
                    continue
                # Do not attach logs older than the current account generation.
                created = conn.execute("SELECT created_at FROM student_accounts WHERE id=?", (account_id,)).fetchone()[0]
                at, basis, original = source_time(row["created_at"], now())
                account_at, account_basis, _ = source_time(created, now())
                if basis != "source" or account_basis != "source" or at < account_at:
                    continue
                count += len(_append(subject, [{"eventId": "oa:audit_log:" + str(row["id"]),
                    "eventType": "task.audit_log.recorded", "occurredAt": at, "timeBasis": basis,
                    "originalTimestamp": original, "source": {"system": "moyin", "table": "audit_logs", "recordId": str(row["id"]), "backfilled": True},
                    "actor": {"role": "system", "sourceActorId": row["actor_id"]},
                    "context": {"flowInstanceId": instance_id}, "payload": payload,
                    "quality": {"historyKind": "persisted_audit"}}])["accepted"])
        if rows:
            tx.put("control/cognitiveAuditCursor", rows[-1]["id"])
        tx.put("control/cognitiveAuditCoverage", {"lastScanAt": now(),
            "unmappedTotal": int(tx.get("control/cognitiveAuditCoverage", {}).get("unmappedTotal", 0)) + unmapped,
            "status": "partial", "reason": "unattributed_logs_are_not_guessed"})
    return {"accepted": count, "examined": len(rows), "unmapped": unmapped}


@command
def reconcile_private_state(limit=20):
    tx = current_state()
    cursor = tx.get("control/cognitivePrivateCursor", "")
    page = tx.scan("", after=cursor or None, limit=100)
    records = [(k, v) for k, v in page if isinstance(v, dict) and (
        (k.startswith("subjects/student:") and ("/memories/" in k or k.endswith(("/profile", "/affect"))))
        or k.startswith(("turns/", "reflections/")))]
    selected = records[:max(1, min(limit, 20))]
    for key, value in selected:
        subject = key.split("/")[1] if key.startswith("subjects/") else value.get("subjectKey")
        if not isinstance(subject, str) or not subject.startswith("student:") or value.get("status") == "deleted":
            continue
        cutoff = tx.get(prefix(subject) + "privateErasureAt")
        if cutoff and (value.get("updatedAt") or value.get("createdAt") or "") <= cutoff:
            continue  # Never baseline pre-erasure evidence under a new observed timestamp.
        try:
            if subject_key("student", int(subject.split(":")[1])) != subject:
                continue
        except ValueError:
            continue
        pointer = prefix(subject) + "privateSource/" + digest(key)
        checksum = digest(value)
        old = tx.get(pointer)
        if old and old["hash"] == checksum:
            continue
        revision = int(old.get("revision", 0)) + 1 if old else 1
        _append(subject, [{"eventId": "private-snapshot:" + digest([key, checksum, revision]),
            "eventType": "assistant.baseline.snapshot", "occurredAt": now(), "timeBasis": "observed",
            "source": {"system": "moyin", "recordId": key, "backfilled": True},
            "payload": value, "quality": {"historyComplete": False,
                "meaning": "historical_available_snapshot_not_original_full_chat_or_student_label"}}])
        tx.put(pointer, {"hash": checksum, "revision": revision})
    tx.put("control/cognitivePrivateCursor", selected[-1][0] if len(records) > len(selected) else page[-1][0] if page else "")
    return len(selected)
