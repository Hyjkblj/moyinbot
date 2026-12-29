"""Write Moyin business events in the Core Memory Session JSONL format."""
from __future__ import annotations

import copy
import hashlib
import json
import logging
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.core.database import get_connection
from app.core.extension_state import command, current_state, state_root, subject_key
from app.domain.file_review_steps import structured_steps
from app.domain.node_assets import node_asset_references
from app.domain.node_configuration import ANSWER_KEY, META_KEY

_PURPOSES = ["memory_extraction"]
_GRAPH_PURPOSES = ["memory_extraction", "student_assistant"]
_ACTORS = {"user", "student", "assistant", "teacher", "system"}
_OUTBOX_PREFIX = "memorySessions/flowOutbox/"
logger = logging.getLogger(__name__)


def _json_bytes(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")


def _digest_parts(*parts: str) -> str:
    return hashlib.sha256(_json_bytes(list(parts))).hexdigest()


def _iso_now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _source_time(value: object) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _canonical(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _exclude_memory_filled_answers(snapshot: dict, raw_metadata: object) -> list[dict[str, object]]:
    if not isinstance(raw_metadata, str):
        return []
    try:
        metadata = json.loads(raw_metadata)
    except (TypeError, ValueError):
        return []
    if not isinstance(metadata, dict):
        return []
    excluded = []
    for field_id, item in metadata.items():
        if not isinstance(item, dict) or not isinstance(item.get("answerKey"), str):
            continue
        answer_key = item["answerKey"]
        if answer_key not in snapshot:
            continue
        value = snapshot[answer_key]
        if (answer_key == "file" and isinstance(item.get("fileId"), str)
                and isinstance(value, dict) and value.get("fileId") == item["fileId"]):
            snapshot.pop(answer_key)
            excluded.append({"fileId": item["fileId"]})
            continue
        value_hash = hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()
        if value_hash != item.get("valueHash") or item.get("memoryStatus") not in {"active", "proposed"}:
            continue
        snapshot.pop(answer_key, None)
        excluded.append({
            "fieldId": field_id,
            "memoryStatus": item["memoryStatus"],
            "sourceDescription": item.get("sourceDescription"),
        })
    return excluded


def _is_id(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip()) and len(value) <= 512 and "\0" not in value


def _canonical_time(value: object) -> bool:
    return isinstance(value, str) and _source_time(value) == value


def _safe_node_context(node: dict[str, Any]) -> dict[str, Any]:
    result = copy.deepcopy(node)
    for key in (META_KEY, ANSWER_KEY, "auditScriptParams", "auditModelCardId",
                "fileReviewConfigHistory", "auditScriptVersion", "auditScriptHash",
                "auditScriptConfigHash", "auditScriptSettings"):
        result.pop(key, None)
    if node.get("kind") == "confirmation":
        for key in ("scanAuditMode", "scanAuditPrompt", "scanAuditThreshold", "auditScriptId",
                    "auditScriptAcceptedExtensions", "auditScriptParams"):
            result.pop(key, None)
    if structured_steps(node):
        result["fileReviewSteps"] = [
            {key: step[key] for key in ("id", "kind") if key in step}
            for step in node.get("fileReviewSteps", []) if isinstance(step, dict)
        ]
    return result


def _session_scope(connection, account_id: int | None, instance_id: str, *,
                   user_id: str | None = None, user_generation: str | None = None):
    """Resolve a flow session by the current user anchor and task assignment.

    Legacy callers still pass a student FK. Unified task callers pass the
    server-resolved user pair; the nullable legacy FK is intentionally not used
    as the authorization key for those rows.
    """
    account = None
    identity = None
    if user_id is not None or user_generation is not None:
        if not isinstance(user_id, str) or not user_id or not isinstance(user_generation, str) or not user_generation:
            return None
        candidates = connection.execute(
            """SELECT 'student' AS account_type, id, created_at
               FROM student_accounts
               WHERE user_id=? AND user_generation=? AND status='active' AND account_kind='normal'
               UNION ALL
               SELECT 'teacher' AS account_type, id, created_at
               FROM teacher_accounts
               WHERE user_id=? AND user_generation=? AND status='active'""",
            (user_id, user_generation, user_id, user_generation),
        ).fetchall()
        if len(candidates) != 1:
            return None
        candidate = candidates[0]
        try:
            identity = subject_key(candidate["account_type"], int(candidate["id"]), connection)
        except (KeyError, TypeError, ValueError):
            return None
        account_id = int(candidate["id"]) if candidate["account_type"] == "student" else None
        subject = {"userId": user_id, "accountGeneration": user_generation}
    else:
        if account_id is None:
            return None
        account = connection.execute(
            "SELECT id, created_at, user_id, user_generation FROM student_accounts "
            "WHERE id = ? AND status = 'active' AND account_kind = 'normal'",
            (account_id,),
        ).fetchone()
        if account is None:
            return None
        try:
            identity = subject_key("student", account_id, connection)
        except ValueError:
            return None
        subject = {
            "userId": str(account_id),
            "accountGeneration": hashlib.sha256(str(account["created_at"]).encode("utf-8")).hexdigest()[:24],
        }
    if user_id is not None and user_generation is not None:
        instance_predicate = """(
             (
                 i.student_account_id = ?
                 AND (
                     i.assignment_id IS NULL
                     OR EXISTS (
                         SELECT 1 FROM flow_roster_entries r
                         WHERE r.id=i.assignment_id AND r.flow_id=v.flow_id
                           AND r.status='active' AND r.binding_state='bound'
                           AND r.receiver_user_id=? AND r.receiver_user_generation=?
                     )
                 )
             ) OR (
                 i.student_account_id IS NULL
                 AND i.receiver_user_id = ? AND i.receiver_user_generation = ?
                 AND EXISTS (
                     SELECT 1 FROM flow_roster_entries r
                     WHERE r.id=i.assignment_id AND r.flow_id=v.flow_id
                       AND r.status='active' AND r.binding_state='bound'
                       AND r.receiver_user_id=i.receiver_user_id
                       AND r.receiver_user_generation=i.receiver_user_generation
                 )
             )
        )"""
        instance_params = (instance_id, account_id, user_id, user_generation, user_id, user_generation)
    elif account_id is not None:
        instance_predicate = "i.student_account_id = ?"
        instance_params = (instance_id, account_id)
    else:
        instance_predicate = """i.student_account_id IS NULL
             AND i.receiver_user_id = ? AND i.receiver_user_generation = ?
             AND EXISTS (
                 SELECT 1 FROM flow_roster_entries r
                 WHERE r.id=i.assignment_id AND r.status='active'
                   AND r.binding_state='bound'
                   AND r.receiver_user_id=i.receiver_user_id
                   AND r.receiver_user_generation=i.receiver_user_generation
             )"""
        instance_params = (instance_id, user_id, user_generation)
    instance = connection.execute(
        f"""SELECT i.id AS flow_instance_id, i.flow_version_id, i.started_at, i.status, i.assignment_id,
                  v.flow_id, v.config_snapshot, v.config_hash
           FROM flow_instances i JOIN flow_versions v ON v.id = i.flow_version_id
           WHERE i.id = ? AND {instance_predicate}
             AND v.status != 'preview'
             AND NOT EXISTS (SELECT 1 FROM flow_preview_sessions p WHERE p.flow_instance_id = i.id)""",
        instance_params,
    ).fetchone()
    if instance is None:
        return None
    if user_id is not None and account_id is not None and instance["assignment_id"] is None:
        from app.repositories.flow_roster import RosterAccessError, assert_student_roster_access
        try:
            assert_student_roster_access(connection, str(instance["flow_id"]), account_id)
        except RosterAccessError:
            return None
    flow = {
        "flowId": str(instance["flow_id"]),
        "flowVersionId": str(instance["flow_version_id"]),
        "flowInstanceId": str(instance["flow_instance_id"]),
    }
    return subject, flow, identity


def _session_path(flow: dict[str, str], subject: dict[str, str]) -> tuple[str, Path]:
    session_id = _digest_parts(
        "moyin_flow_task", subject["userId"], subject["accountGeneration"], flow["flowInstanceId"]
    )
    return session_id, state_root() / "sessions" / "flow" / (session_id + ".jsonl")


def _flow_version_ids(connection, flow: dict[str, str]) -> set[str]:
    return {row["id"] for row in connection.execute(
        """SELECT previous.id FROM flow_versions current
           JOIN flows f ON f.id=current.flow_id
           JOIN flow_versions previous ON previous.flow_id=f.id AND previous.version_no<=current.version_no
           WHERE current.id=? AND f.id=? AND current.status='published'
             AND f.status='published' AND f.kind='normal' AND previous.status IN ('published','disabled')""",
        (flow["flowVersionId"], flow["flowId"]),
    )}


def _meta(session_id: str, subject: dict[str, str], flow: dict[str, str]) -> dict[str, Any]:
    return {
        "recordType": "session_meta",
        "schemaVersion": 1,
        "sessionType": "moyin_flow_task",
        "sessionId": session_id,
        "subject": subject,
        "flow": flow,
        "purpose": "student_assistant",
        "createdAt": _iso_now(),
        "status": "active",
    }


def _read_ledger(path: Path, expected_meta: dict[str, Any], *,
                 version_ids: set[str] | None = None) -> tuple[list[dict[str, Any]], int | None]:
    records, partial_tail = _load_ledger(path, expected_meta, version_ids=version_ids)
    return records[1:], partial_tail


def _load_ledger(path: Path, expected_meta: dict[str, Any], *,
                 version_ids: set[str] | None = None) -> tuple[list[dict[str, Any]], int | None]:
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return [], None
    committed_bytes = data.rfind(b"\n") + 1
    try:
        text = data[:committed_bytes].decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        raise ValueError("Invalid Memory Session UTF-8") from exc
    records: list[dict[str, Any]] = []
    # Only the literal LF commits a record. Unicode separators can be JSON text.
    for line in text.split("\n")[:-1]:
        value = json.loads(line)
        if not isinstance(value, dict):
            raise ValueError("Invalid Memory Session record")
        records.append(value)
    if not records or not _same_scope(records[0], expected_meta, version_ids=version_ids):
        raise ValueError("Moyin flow Session scope mismatch")
    idempotency_keys = set()
    for sequence, event in enumerate(records[1:], 1):
        key = event.get("idempotencyKey")
        if not _valid_event(event, records[0], sequence, version_ids=version_ids) or key in idempotency_keys:
            raise ValueError("Invalid Memory Session event at sequence " + str(sequence))
        idempotency_keys.add(key)
    partial_tail = committed_bytes if committed_bytes < len(data) else None
    return records, partial_tail


def _same_scope(existing: object, expected: dict[str, Any], *, version_ids: set[str] | None = None) -> bool:
    if not isinstance(existing, dict):
        return False
    flow = existing.get("flow")
    return (existing.get("recordType") == "session_meta" and existing.get("schemaVersion") == 1
            and existing.get("sessionType") == "moyin_flow_task"
            and existing.get("sessionId") == expected["sessionId"]
            and existing.get("subject") == expected["subject"]
            and isinstance(flow, dict) and flow.keys() == expected["flow"].keys()
            and all(flow[key] == expected["flow"][key] for key in ("flowId", "flowInstanceId"))
            and _is_id(flow.get("flowVersionId"))
            and (version_ids is None or flow["flowVersionId"] in version_ids)
            and existing.get("purpose") == "student_assistant"
            and existing.get("status") == "active"
            and _canonical_time(existing.get("createdAt"))
            and _is_id(expected["subject"].get("userId"))
            and _is_id(expected["subject"].get("accountGeneration"))
            and all(_is_id(value) for value in expected["flow"].values()))


def _valid_event(event: dict[str, Any], meta: dict[str, Any], sequence: int, *,
                 version_ids: set[str] | None = None) -> bool:
    source = event.get("sourceRef")
    source_version = source.get("publishedFlowVersionId", source.get("flowVersionId")) if isinstance(source, dict) else None
    event_type = event.get("eventType")
    actor = event.get("actor")
    at_node = isinstance(event_type, str) and event_type.startswith("flow.node_")
    at_node = at_node or event_type == "attachment.registered" or (
        isinstance(source, dict) and ("nodeKey" in source or "nodeInstanceId" in source)
    )
    at_submission = event_type == "flow.node_submitted" or (
        isinstance(source, dict) and source.get("entityType") == "node_submission"
    )
    expected_uses = _GRAPH_PURPOSES if isinstance(event_type, str) and event_type.startswith("memory.") else _PURPOSES
    return (
        event.get("recordType") == "session_event"
        and event.get("schemaVersion") == 1
        and event.get("payloadVersion") == 1
        and event.get("sessionId") == meta["sessionId"]
        and event.get("sessionType") == "moyin_flow_task"
        and type(event.get("sessionSeq")) is int and event.get("sessionSeq") == sequence
        and event.get("eventId") == _digest_parts(meta["sessionId"], str(event.get("idempotencyKey", "")))
        and _is_id(event.get("idempotencyKey"))
        and _canonical_time(event.get("recordedAt"))
        and (event.get("occurredAt") is None or _canonical_time(event.get("occurredAt")))
        and isinstance(actor, str) and actor in _ACTORS
        and isinstance(source, dict)
        and source.get("system") == "moyin"
        and _is_id(source.get("entityType"))
        and source.get("flowId") == meta["flow"]["flowId"]
        and source.get("flowVersionId") == meta["flow"]["flowVersionId"]
        and _is_id(source_version)
        and (version_ids is None or source_version in version_ids)
        and source.get("flowInstanceId") == meta["flow"]["flowInstanceId"]
        and (not at_node or (_is_id(source.get("nodeKey")) and _is_id(source.get("nodeInstanceId"))))
        and (not at_submission or (_is_id(source.get("nodeKey")) and _is_id(source.get("nodeInstanceId"))
             and _is_id(source.get("submissionId")) and isinstance(source.get("attemptNo"), int)
             and not isinstance(source.get("attemptNo"), bool) and source["attemptNo"] > 0))
        and isinstance(event.get("payload"), dict)
        and (event_type != "attachment.registered"
             or not isinstance(event["payload"].get("attachment"), dict)
             or event["payload"]["attachment"].get("resourceType") != "user_upload"
             or source.get("receiverUserId") == meta["subject"].get("userId")
             and source.get("receiverUserGeneration") == meta["subject"].get("accountGeneration"))
        and event.get("allowedUses") == expected_uses
        and isinstance(event.get("quality"), dict)
        and event["quality"].get("sourceConfirmed") is True
        and event["quality"].get("time") == ("source" if event.get("occurredAt") else "unknown")
        and (event_type == "attachment.registered"
             or isinstance(event_type, str) and event_type.startswith(("flow.", "task.", "memory.")))
    )


def _append_event(path: Path, meta: dict[str, Any], input_event: dict[str, Any]) -> dict[str, Any]:
    if not _same_scope(meta, meta, version_ids={meta["flow"]["flowVersionId"]}):
        raise ValueError("Invalid Moyin flow Session metadata")
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    records, partial_tail = _load_ledger(path, meta)
    ledger_meta = records[0] if records else meta
    existing = records[1:]
    current_version = meta["flow"]["flowVersionId"]
    original_version = ledger_meta["flow"]["flowVersionId"]
    if current_version != original_version:
        # Keep the original Session scope readable by existing JSONL consumers.
        input_event = {**input_event, "sourceRef": {
            **input_event["sourceRef"], "flowVersionId": original_version, "publishedFlowVersionId": current_version,
        }}
    idempotency_key = input_event["idempotencyKey"]
    event = {
        **input_event,
        "recordType": "session_event",
        "schemaVersion": 1,
        "payloadVersion": 1,
        "sessionSeq": len(existing) + 1,
        "sessionId": meta["sessionId"],
        "sessionType": "moyin_flow_task",
        "eventId": _digest_parts(meta["sessionId"], idempotency_key),
        "recordedAt": _iso_now(),
    }
    previous = next((row for row in existing if row.get("idempotencyKey") == idempotency_key), None)
    if partial_tail is not None:
        with path.open("r+b") as stream:
            stream.truncate(partial_tail)
            stream.flush()
            os.fsync(stream.fileno())
    if previous is not None:
        comparable = {key: value for key, value in event.items() if key not in {"sessionSeq", "recordedAt"}}
        old_comparable = {key: value for key, value in previous.items() if key not in {"sessionSeq", "recordedAt"}}
        # Republishing retains the instance and the IDs of committed operations.
        # A replay can run under its current version while the archived event remains intact.
        prior_version = previous["sourceRef"].get("publishedFlowVersionId", original_version)
        if current_version != prior_version:
            prior_source = dict(old_comparable["sourceRef"])
            prior_source.pop("publishedFlowVersionId", None)
            if current_version != original_version:
                prior_source["publishedFlowVersionId"] = current_version
            old_comparable["sourceRef"] = prior_source
            if previous["eventType"] == "flow.entered":
                old_comparable["payload"] = {**previous["payload"], "flowVersionId": current_version}
            if (previous["eventType"] == "attachment.registered"
                    and previous["payload"]["attachment"]["resourceType"] == "flow_asset"):
                old_comparable["payload"] = {
                    **previous["payload"], "attachment": {
                        **previous["payload"]["attachment"], "sourceVersion": current_version,
                    },
                }
        if previous["eventType"] == "flow.node_submitted":
            old_comparable["payload"] = {
                key: value for key, value in previous["payload"].items() if key != "statusAtSubmission"
            }
        if previous["eventType"] == "flow.node_context":
            # Earlier records used an opening time that can change on workflow reset.
            old_comparable["occurredAt"] = comparable["occurredAt"]
            old_comparable["quality"] = comparable["quality"]
        if comparable != old_comparable:
            raise ValueError("Session idempotency key conflicts with a previous event")
        return previous
    if not _valid_event(event, ledger_meta, len(existing) + 1, version_ids={current_version}):
        raise ValueError("Invalid Memory Session event")
    line = _json_bytes(event) + b"\n"
    if existing or path.exists():
        with path.open("ab") as stream:
            stream.write(line)
            stream.flush()
            os.fsync(stream.fileno())
    else:
        temp = path.with_name(path.name + "." + os.urandom(8).hex() + ".tmp")
        try:
            descriptor = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(_json_bytes(meta) + b"\n" + line)
                stream.flush()
                os.fsync(stream.fileno())
            os.link(temp, path)
        finally:
            temp.unlink(missing_ok=True)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return event


def _append_flow_event(path: Path, meta: dict[str, Any], flow: dict[str, str], *,
                       event_type: str, key: str, actor: str, occurred_at: object,
                       source: dict[str, Any], payload: dict[str, Any],
                       allowed_uses: list[str] | None = None) -> dict[str, Any]:
    timestamp = _source_time(occurred_at)
    source_ref = {
        "system": "moyin",
        "entityType": source["entityType"],
        **flow,
        **{key: source[key] for key in (
            "nodeKey", "nodeInstanceId", "submissionId", "attemptNo", "sourceRevision", "contentHash",
            "receiverUserId", "receiverUserGeneration"
        ) if key in source and source[key] is not None},
    }
    return _append_event(path, meta, {
        "eventType": event_type,
        "idempotencyKey": key,
        "occurredAt": timestamp,
        "actor": actor,
        "sourceRef": source_ref,
        "payload": payload,
        "allowedUses": allowed_uses or _PURPOSES,
        "quality": {"sourceConfirmed": True, "time": "source" if timestamp else "unknown"},
    })


def _record_node_context(connection, session_id: str, path: Path, meta: dict[str, Any],
                         flow: dict[str, str], instance, node_instance) -> None:
    config = json.loads(instance["config_snapshot"])
    node = next((item for item in config.get("nodes", []) if item.get("id") == node_instance["node_key"]), None)
    if not isinstance(node, dict):
        return
    safe_node = _safe_node_context(node)
    config_hash = str(instance["config_hash"])
    source = {"entityType": "node_instance", "nodeKey": str(node_instance["node_key"]),
              "nodeInstanceId": str(node_instance["id"]), "sourceRevision": config_hash}
    _append_flow_event(path, meta, flow, event_type="flow.node_context",
                       key="node-context:" + str(node_instance["id"]) + ":" + config_hash,
                       actor="system", occurred_at=instance["started_at"], source=source,
                       payload={"snapshot": safe_node, "configHash": config_hash})
    try:
        references = sorted(node_asset_references(node))
    except ValueError:
        logger.exception("Published node asset references could not be indexed")
        return
    for asset_kind, asset_id in references:
        asset = connection.execute(
            """SELECT id, original_name, content_type, size_bytes, sha256
               FROM flow_assets WHERE id = ? AND flow_id = ? AND node_key = ?""",
            (asset_id, flow["flowId"], node["id"]),
        ).fetchone()
        if asset is None:
            continue
        _append_flow_event(path, meta, flow, event_type="attachment.registered",
                           key="flow-asset:" + str(node_instance["id"]) + ":" + str(asset["id"]),
                           actor="system", occurred_at=instance["started_at"], source=source,
                           payload={"attachment": {
                               "resourceType": "flow_asset", "resourceId": str(asset["id"]),
                               "role": "template" if asset_kind == "template" else "reference",
                               "originalName": str(asset["original_name"]),
                               "contentType": str(asset["content_type"]),
                               "sizeBytes": int(asset["size_bytes"]),
                               "sha256": str(asset["sha256"]),
                               "sourceVersion": flow["flowVersionId"],
                           }, "downloadRef": {
                               "system": "moyin", "resourceId": str(asset["id"]),
                               "authorization": "resolve_at_read_time",
                           }})


def _flow_rows(connection, account_id: int | None, instance_id: str, *,
               user_id: str | None = None, user_generation: str | None = None):
    scope = _session_scope(
        connection, account_id, instance_id,
        user_id=user_id, user_generation=user_generation,
    )
    if scope is None:
        return None
    subject, flow, identity = scope
    if account_id is not None:
        instance = connection.execute(
            """SELECT i.started_at, i.status, i.completed_at, v.config_snapshot, v.config_hash
               FROM flow_instances i JOIN flow_versions v ON v.id = i.flow_version_id
               WHERE i.id = ? AND i.student_account_id = ?""",
            (instance_id, account_id),
        ).fetchone()
    else:
        instance = connection.execute(
            """SELECT i.started_at, i.status, i.completed_at, v.config_snapshot, v.config_hash
               FROM flow_instances i JOIN flow_versions v ON v.id = i.flow_version_id
               WHERE i.id = ? AND i.student_account_id IS NULL
                 AND i.receiver_user_id = ? AND i.receiver_user_generation = ?""",
            (instance_id, user_id, user_generation),
        ).fetchone()
        if instance is None:
            instance = connection.execute(
                """SELECT i.started_at, i.status, i.completed_at, v.config_snapshot, v.config_hash
                   FROM flow_instances i JOIN flow_versions v ON v.id = i.flow_version_id
                   JOIN student_accounts a ON a.id=i.student_account_id
                   WHERE i.id = ? AND a.user_id = ? AND a.user_generation = ?
                     AND a.status='active' AND a.account_kind='normal'""",
                (instance_id, user_id, user_generation),
            ).fetchone()
    nodes = connection.execute(
        "SELECT id, node_key, opened_at FROM node_instances WHERE flow_instance_id = ? ORDER BY rowid",
        (instance_id,),
    ).fetchall()
    return subject, flow, identity, instance, nodes


def _record_flow_completion(path: Path, meta: dict[str, Any], flow: dict[str, str], instance) -> None:
    if instance["status"] != "completed":
        return
    completed_key = flow["flowInstanceId"] + ":" + str(instance["completed_at"])
    _append_flow_event(
        path, meta, flow, event_type="task.completed",
        key="task-completed:" + completed_key,
        actor="system",
        occurred_at=instance["completed_at"], source={"entityType": "flow_instance"},
        payload={"status": "completed"},
    )


def _queue_flow_operation(operation_id: str, operation_name: str, subject_identity: str, account_id: int,
                          node_instance_id: str | None = None, flow_instance_id: str | None = None,
                          submission_idempotency_key: str | None = None,
                          automatic_approval_id: str | None = None, *,
                          draft_snapshot: dict[str, str] | None = None) -> None:
    if operation_name not in {"enter_flow", "save_node_draft", "submit_node"}:
        return
    key = _OUTBOX_PREFIX + "operation/" + operation_id
    current_state().put(key, _queued_outbox_record(key, {
        "kind": "operation", "subjectKey": subject_identity,
        "operationName": operation_name, "accountId": int(account_id),
        "nodeInstanceId": node_instance_id, "flowInstanceId": flow_instance_id,
        "submissionIdempotencyKey": submission_idempotency_key,
        "automaticApprovalId": automatic_approval_id,
        "draftSnapshot": {key: draft_snapshot[key] for key in ("payload", "updated_at", "memory_fill_json")
                          if key in draft_snapshot}
        if draft_snapshot is not None else None,
    }))


def _queued_outbox_record(key: str, record: dict[str, Any]) -> dict[str, Any]:
    tx = current_state()
    existing = tx.get(key)
    # Business SQL has already committed, so rejecting a pending archive item here loses it.
    sequence = existing.get("queuedSeq") if isinstance(existing, dict) else None
    if not isinstance(sequence, int):
        sequence = tx.next_seq("memory_flow_session_outbox")
    return {**record, "queuedSeq": sequence}


def queue_memory_graph_event(subject_identity: str, session_refs: list[str], event_type: str,
                             operation_id: str, occurred_at: str, payload: dict[str, Any]) -> int:
    """Persist graph lifecycle events alongside their source's storage."""
    from app.repositories.unified_memory_sources import SESSION_PREFIX

    if (not isinstance(subject_identity, str) or not subject_identity.startswith(("student:", "teacher:"))
            or event_type not in {"memory.revision_committed", "memory.prefill_applied",
                                  "memory.prefill_replaced", "memory.reference_accepted",
                                  "memory.source_invalidated"}
            or not isinstance(operation_id, str) or not operation_id
            or not isinstance(payload, dict) or not session_refs):
        raise ValueError("Invalid Memory graph event")
    tx = current_state()
    queued = 0
    for session_ref in sorted(set(session_refs)):
        if not _is_id(session_ref):
            raise ValueError("Invalid Memory graph Session reference")
        if session_ref.startswith(SESSION_PREFIX):
            _store_owner_graph_event(subject_identity, session_ref, operation_id, event_type, occurred_at, payload)
            queued += 1
            continue
        if not subject_identity.startswith("student:"):
            raise ValueError("Invalid legacy Memory graph subject")
        key = _OUTBOX_PREFIX + "graph/" + _digest_parts(subject_identity, session_ref, operation_id, event_type)
        tx.put(key, _queued_outbox_record(key, {
            "kind": "memory_graph", "subjectKey": subject_identity, "sessionRef": session_ref,
            "eventType": event_type, "operationId": operation_id, "occurredAt": occurred_at,
            "payload": copy.deepcopy(payload),
        }))
        queued += 1
    return queued


def _store_owner_graph_event(subject, session_ref, operation_id, event_type, occurred_at, payload):
    event_key = _digest_parts(session_ref, operation_id, event_type)
    current_state().put(f"subjects/{subject}/memoryAgent/graphEvents/{event_key}", {
        "eventId": "memory-graph-" + event_key, "eventType": event_type, "sessionRef": session_ref,
        "actor": "system", "occurredAt": occurred_at, "recordedAt": occurred_at, "payload": payload,
    })


def graph_relation_refs_for_memories(account_id: int, memory_refs: list[str]) -> list[str]:
    """Return only relation records whose two endpoints are in the adopted Memory set."""
    identity = subject_key("student", int(account_id))
    selected = set(memory_refs)
    if len(selected) < 2:
        return []
    refs = []
    for key, relation in current_state().scan(f"subjects/{identity}/memoryAgent/relations/"):
        if (isinstance(relation, dict) and relation.get("leftMemoryRef") in selected
                and relation.get("rightMemoryRef") in selected
                and isinstance(relation.get("entityGraph"), dict)):
            refs.append(key.rsplit("/", 1)[-1])
    return sorted(refs)


def graph_relation_refs_for_user(user_id: str, user_generation: str, memory_refs: list[str]) -> list[str]:
    from app.repositories.users import resolve_user_subject

    identity = resolve_user_subject(user_id, user_generation)["subjectKey"]
    selected = set(memory_refs)
    if len(selected) < 2:
        return []
    refs = []
    for key, relation in current_state().scan(f"subjects/{identity}/memoryAgent/relations/"):
        if (isinstance(relation, dict) and relation.get("leftMemoryRef") in selected
                and relation.get("rightMemoryRef") in selected
                and isinstance(relation.get("entityGraph"), dict)):
            refs.append(key.rsplit("/", 1)[-1])
    return sorted(refs)


def _capture_memory_graph_event(item):
    subject_identity = item["subjectKey"]
    try:
        kind, user_id, generation = subject_identity.split(":", 2)
        account_id = int(user_id)
    except (AttributeError, TypeError, ValueError):
        raise ValueError("Invalid Memory graph subject")
    if kind != "student" or subject_key("student", account_id) != subject_identity:
        return False
    if str(item["sessionRef"]).startswith("stubuddy-"):
        from app.repositories import stubuddy
        meta, _, _ = stubuddy.source_records(subject_identity, item["sessionRef"])
        # Keep lifecycle events separate from the immutable chat evidence stream.
        _store_owner_graph_event(subject_identity, meta["sessionId"], item["operationId"],
                                 item["eventType"], item["occurredAt"], item["payload"])
        return True
    with get_connection() as connection:
        instances = connection.execute(
            "SELECT id FROM flow_instances WHERE student_account_id=? ORDER BY id", (account_id,),
        ).fetchall()
        for row in instances:
            resolved = _session_scope(connection, account_id, str(row["id"]))
            if resolved is None or resolved[0] != {
                "userId": user_id, "accountGeneration": generation,
            }:
                continue
            subject, flow, _identity = resolved
            session_id, path = _session_path(flow, subject)
            if session_id != item["sessionRef"]:
                continue
            meta = _meta(session_id, subject, flow)
            _append_flow_event(
                path, meta, flow,
                event_type=item["eventType"],
                key="memory-graph:" + item["operationId"] + ":" + item["eventType"],
                actor="system", occurred_at=item.get("occurredAt"),
                source={"entityType": "memory_graph_transition", "sourceRevision": item["operationId"]},
                payload=item["payload"], allowed_uses=_GRAPH_PURPOSES,
            )
            return True
    return False


@command
def enqueue_memory_graph_event(account_id: int, expected_subject_identity: str, session_ref: str,
                               event_id: str, event_type: str, occurred_at: str,
                               payload: dict[str, Any]) -> bool:
    """Idempotently transfer a SQL outbox event into the durable owner outbox."""
    identity = subject_key("student", int(account_id))
    if identity != expected_subject_identity:
        raise ValueError("Student identity generation changed")
    if not isinstance(event_id, str) or len(event_id) != 64:
        raise ValueError("Invalid durable Memory event id")
    return bool(queue_memory_graph_event(identity, [session_ref], event_type, event_id,
                                         occurred_at, payload))


@command
def enqueue_memory_graph_event_for_user(user_id: str, user_generation: str, session_ref: str,
                                        event_id: str, event_type: str, occurred_at: str,
                                        payload: dict[str, Any]) -> bool:
    """Transfer a canonical user's memory event without an account FK."""
    from app.repositories.users import resolve_user_subject

    if not isinstance(event_id, str) or len(event_id) != 64:
        raise ValueError("Invalid durable Memory event id")
    identity = resolve_user_subject(user_id, user_generation)["subjectKey"]
    return bool(queue_memory_graph_event(identity, [session_ref], event_type, event_id,
                                         occurred_at, payload))


def _capture_flow_operation(operation_name: str, account_id: int | None,
                            node_instance_id: str | None = None, flow_instance_id: str | None = None,
                            submission_idempotency_key: str | None = None,
                            expected_subject_identity: str | None = None,
                            automatic_approval_id: str | None = None, *,
                            draft_snapshot: dict[str, str] | None = None,
                            user_id: str | None = None,
                            user_generation: str | None = None) -> bool:
    """Capture committed user operations; called after the SQL transaction exits."""
    if operation_name not in {"enter_flow", "save_node_draft", "submit_node"}:
        return False
    instance_id = flow_instance_id if operation_name == "enter_flow" else None
    with get_connection() as connection:
        if operation_name != "enter_flow":
            if not node_instance_id:
                return False
            row = connection.execute(
                "SELECT flow_instance_id FROM node_instances WHERE id = ?",
                (node_instance_id,),
            ).fetchone()
            if row is None:
                return False
            instance_id = str(row["flow_instance_id"])
        if not instance_id:
            return False
        if user_id is None and user_generation is None:
            rows = _flow_rows(connection, int(account_id), str(instance_id))
        else:
            rows = _flow_rows(
                connection, int(account_id) if account_id is not None else None, str(instance_id),
                user_id=user_id, user_generation=user_generation,
            )
        if rows is None:
            return False
        subject, flow, identity, instance, node_rows = rows
        if expected_subject_identity is not None and identity != expected_subject_identity:
            return False
        unified_user = user_id is not None and user_generation is not None
        session_id, path = _session_path(flow, subject)
        meta = _meta(session_id, subject, flow)

        if operation_name == "enter_flow":
            _append_flow_event(
                path, meta, flow, event_type="flow.entered",
                key="flow-entered:" + flow["flowInstanceId"], actor="user" if unified_user else "student",
                occurred_at=instance["started_at"], source={"entityType": "flow_instance"},
                payload={"flowVersionId": flow["flowVersionId"]},
            )
            for node_row in node_rows:
                _record_node_context(connection, session_id, path, meta, flow, instance, node_row)
            return True

        node = next((row for row in node_rows if str(row["id"]) == str(node_instance_id)), None)
        if node is None:
            return False
        _record_node_context(connection, session_id, path, meta, flow, instance, node)
        node_key = str(node["node_key"])
        source_base = {"entityType": "node_instance", "nodeKey": node_key,
                       "nodeInstanceId": str(node["id"])}
        if unified_user:
            source_base.update({"receiverUserId": user_id,
                                "receiverUserGeneration": user_generation})
        if operation_name == "save_node_draft":
            draft = draft_snapshot
            if draft is None:
                # Older queued operations may carry only the node identifier.
                draft = connection.execute(
                    "SELECT payload, memory_fill_json, updated_at FROM node_drafts WHERE node_instance_id = ?",
                    (node_instance_id,),
                ).fetchone()
            if draft is None:
                return False
            snapshot = json.loads(draft["payload"])
            metadata = dict(draft).get("memory_fill_json")
            memory_derived = _exclude_memory_filled_answers(snapshot, metadata)
            content_hash = hashlib.sha256(_canonical(snapshot).encode("utf-8")).hexdigest()
            _append_flow_event(
                path, meta, flow, event_type="flow.node_draft_saved",
                key="node-draft:" + str(node_instance_id) + ":" + str(draft["updated_at"]) + ":" + content_hash,
                actor="user" if unified_user else "student", occurred_at=draft["updated_at"],
                source={**source_base, "entityType": "node_draft", "sourceRevision": str(draft["updated_at"]),
                        "contentHash": "sha256:" + content_hash},
                payload={"snapshot": snapshot, **({"memoryDerivedFields": memory_derived} if memory_derived else {}),
                         "historyCoverage": "latest_persisted_snapshot_only"},
            )
            return True

        if not submission_idempotency_key:
            return False
        submission = connection.execute(
            """SELECT id, attempt_no, payload_snapshot, memory_fill_json, submitted_at
               FROM node_submissions WHERE node_instance_id = ? AND idempotency_key = ?""",
            (node_instance_id, submission_idempotency_key),
        ).fetchone()
        if submission is None:
            return False
        submission_id = str(submission["id"])
        attempt_no = int(submission["attempt_no"])
        source = {**source_base, "entityType": "node_submission", "submissionId": submission_id,
                  "attemptNo": attempt_no, "sourceRevision": attempt_no}
        submitted_snapshot = json.loads(submission["payload_snapshot"])
        memory_derived = _exclude_memory_filled_answers(submitted_snapshot, submission["memory_fill_json"])
        _append_flow_event(
            path, meta, flow, event_type="flow.node_submitted",
            key="node-submission:" + submission_id, actor="user" if unified_user else "student",
            occurred_at=submission["submitted_at"], source=source,
            payload={"payloadSnapshot": submitted_snapshot,
                     **({"memoryDerivedFields": memory_derived} if memory_derived else {})},
        )
        # Physical upload tables are storage adapters. A canonical user can own
        # both historical student uploads and current receiver uploads.
        files = connection.execute(
            """SELECT f.id,f.original_name,f.content_type,f.size_bytes,f.sha256,f.created_at,
                      'student_upload' AS resource_type
               FROM student_uploaded_files f
               JOIN node_submissions s ON s.id=f.submission_id
               JOIN node_instances n ON n.id=s.node_instance_id
               JOIN flow_instances i ON i.id=n.flow_instance_id
               WHERE f.submission_id=? AND f.node_instance_id=n.id
                 AND f.student_account_id=i.student_account_id
               ORDER BY f.display_order,f.created_at,f.id""", (submission_id,),
        ).fetchall()
        if unified_user:
            files += connection.execute(
                """SELECT id,original_name,content_type,size_bytes,sha256,created_at,
                          'user_upload' AS resource_type FROM receiver_uploaded_files
                   WHERE submission_id=? AND receiver_user_id=? AND receiver_user_generation=?
                     AND node_instance_id=?
                   ORDER BY display_order,created_at,id""", (submission_id, user_id, user_generation, node_instance_id),
            ).fetchall()
        derived_file_ids = {item["fileId"] for item in memory_derived if "fileId" in item}
        for file in files:
            if file["id"] in derived_file_ids:
                continue
            _append_flow_event(
                path, meta, flow, event_type="attachment.registered",
                key="submission-file:" + submission_id + ":" + str(file["id"]),
                actor="user" if unified_user else "student", occurred_at=file["created_at"], source=source,
                payload={"attachment": {
                    "resourceType": file["resource_type"],
                    "resourceId": str(file["id"]),
                    "role": "submission", "originalName": str(file["original_name"]),
                    "contentType": str(file["content_type"]), "sizeBytes": int(file["size_bytes"]),
                    "sha256": str(file["sha256"]), "sourceVersion": attempt_no,
                }, "downloadRef": {
                    "system": "moyin", "resourceId": str(file["id"]),
                    "authorization": "resolve_at_read_time",
                }},
            )
        if automatic_approval_id == submission_id:
            _append_flow_event(
                path, meta, flow, event_type="flow.node_approved",
                key="auto-approval:" + submission_id, actor="system",
                occurred_at=submission["submitted_at"], source=source,
                payload={"status": "approved", "reviewSource": "automatic"},
            )
        _record_flow_completion(path, meta, flow, instance)
        return True


def capture_user_operation(operation_name: str, *, user_id: str, user_generation: str,
                           node_instance_id: str | None = None,
                           flow_instance_id: str | None = None,
                           operation_id: str | None = None) -> bool:
    """Archive a committed unified-user operation that has no legacy capture shape.

    This is deliberately metadata-only. Submission and draft operations use the
    richer immutable snapshot path above; auxiliary actions still leave a
    durable, authorized audit event instead of silently disappearing.
    """
    if not isinstance(operation_name, str) or not _is_id(operation_name):
        return False
    if not isinstance(user_id, str) or not isinstance(user_generation, str):
        return False
    with get_connection() as connection:
        instance_id = flow_instance_id
        if instance_id is None and node_instance_id:
            row = connection.execute(
                "SELECT flow_instance_id FROM node_instances WHERE id=?", (node_instance_id,),
            ).fetchone()
            instance_id = str(row["flow_instance_id"]) if row else None
        if not instance_id:
            return False
        rows = _flow_rows(
            connection, None, str(instance_id),
            user_id=user_id, user_generation=user_generation,
        )
        if rows is None:
            return False
        subject, flow, _identity, _instance, node_rows = rows
        node = next((row for row in node_rows if str(row["id"]) == str(node_instance_id)), None)
        source = {"entityType": "user_operation", "operationName": operation_name}
        if node is not None:
            source.update(nodeKey=str(node["node_key"]), nodeInstanceId=str(node["id"]))
        key = "user-operation:" + str(operation_id or _digest_parts(
            operation_name, str(instance_id), user_id, user_generation,
        ))
        session_id, path = _session_path(flow, subject)
        _append_flow_event(
            path, _meta(session_id, subject, flow), flow,
            event_type="task.user_operation.completed", key=key, actor="system",
            occurred_at=_iso_now(), source=source,
            payload={"operationName": operation_name},
        )
        return True


@command
def capture_review_transition(account_id: int | None, node_instance_id: str, submission_id: str,
                              review_id: str, actor: str, status: str,
                              occurred_at: str | None = None, *,
                              user_id: str | None = None,
                              user_generation: str | None = None) -> bool:
    """Queue a committed final review transition for silent background persistence."""
    if actor not in {"teacher", "system"}:
        raise ValueError("Invalid review actor")
    if status not in {"approved", "rejected"}:
        return False
    if user_id is not None or user_generation is not None:
        if not isinstance(user_id, str) or not isinstance(user_generation, str):
            return False
        with get_connection() as connection:
            row = connection.execute(
                "SELECT flow_instance_id FROM node_instances WHERE id=?", (node_instance_id,),
            ).fetchone()
            if row is None:
                return False
            scope = _session_scope(
                connection, None, str(row["flow_instance_id"]),
                user_id=user_id, user_generation=user_generation,
            )
            if scope is None:
                return False
            identity = scope[2]
    else:
        if account_id is None:
            return False
        identity = subject_key("student", int(account_id))
    key = _OUTBOX_PREFIX + "review/" + _digest_parts(str(submission_id), str(review_id))
    record = {
        "kind": "review", "subjectKey": identity,
        "nodeInstanceId": str(node_instance_id), "submissionId": str(submission_id),
        "reviewId": str(review_id), "actor": actor, "status": status, "occurredAt": occurred_at,
    }
    if user_id is not None:
        record.update(userId=user_id, userGeneration=user_generation)
    else:
        record["accountId"] = int(account_id)
    current_state().put(key, _queued_outbox_record(key, record))
    return True


def _append_review_transition(account_id: int | None, node_instance_id: str, submission_id: str,
                              review_id: str, actor: str, status: str,
                              occurred_at: str | None = None,
                              expected_subject_identity: str | None = None, *,
                              user_id: str | None = None,
                              user_generation: str | None = None) -> bool:
    with get_connection() as connection:
        if user_id is not None and user_generation is not None:
            submission = connection.execute(
                """SELECT s.id, s.attempt_no, s.status, s.submitted_at,
                          n.id AS node_instance_id, n.node_key, n.flow_instance_id,
                          i.student_account_id, i.receiver_user_id, i.receiver_user_generation
                   FROM node_submissions s JOIN node_instances n ON n.id = s.node_instance_id
                   JOIN flow_instances i ON i.id = n.flow_instance_id
                   WHERE s.id = ? AND n.id = ? AND (
                       (i.student_account_id IS NULL AND i.receiver_user_id=? AND i.receiver_user_generation=?)
                       OR EXISTS (SELECT 1 FROM student_accounts a WHERE a.id=i.student_account_id
                           AND a.user_id=? AND a.user_generation=? AND a.status='active'
                           AND a.account_kind='normal')
                     )""",
                (submission_id, node_instance_id, user_id, user_generation, user_id, user_generation),
            ).fetchone()
        elif account_id is not None:
            submission = connection.execute(
                """SELECT s.id, s.attempt_no, s.status, s.submitted_at,
                          n.id AS node_instance_id, n.node_key, n.flow_instance_id,
                          i.student_account_id, i.receiver_user_id, i.receiver_user_generation
                   FROM node_submissions s JOIN node_instances n ON n.id = s.node_instance_id
                   JOIN flow_instances i ON i.id = n.flow_instance_id
                   WHERE s.id = ? AND n.id = ? AND i.student_account_id = ?""",
                (submission_id, node_instance_id, int(account_id)),
            ).fetchone()
        else:
            return False
        if submission is None:
            return False
        scope = (_session_scope(
            connection, None, str(submission["flow_instance_id"]),
            user_id=user_id, user_generation=user_generation,
        ) if user_id is not None else
            _session_scope(connection, int(account_id), str(submission["flow_instance_id"])))
        if scope is None:
            return False
        subject, flow, identity = scope
        if expected_subject_identity is not None and identity != expected_subject_identity:
            return False
        session_id, path = _session_path(flow, subject)
        meta = _meta(session_id, subject, flow)
        instance = connection.execute(
            "SELECT status, completed_at FROM flow_instances WHERE id = ?",
            (submission["flow_instance_id"],),
        ).fetchone()
        if occurred_at is None:
            if actor == "teacher":
                review = connection.execute(
                    "SELECT created_at FROM audit_manual_reviews WHERE id = ? AND node_instance_id = ?",
                    (review_id, node_instance_id),
                ).fetchone()
            else:
                review = connection.execute(
                    "SELECT finished_at AS created_at FROM audit_jobs WHERE id = ? AND submission_id = ?",
                    (review_id, submission_id),
                ).fetchone()
            occurred_at = review["created_at"] if review is not None else None
        source = {
            "entityType": "node_submission", "nodeKey": str(submission["node_key"]),
            "nodeInstanceId": str(submission["node_instance_id"]),
            "submissionId": str(submission["id"]), "attemptNo": int(submission["attempt_no"]),
            "sourceRevision": str(review_id),
        }
        if user_id is not None:
            source.update(receiverUserId=user_id, receiverUserGeneration=user_generation)
        event = _append_flow_event(
            path, meta, flow,
            event_type="flow.node_approved" if status == "approved" else "flow.node_rejected",
            key="node-review:" + str(submission_id) + ":" + str(review_id),
            actor="user" if actor == "teacher" else actor,
            occurred_at=occurred_at, source=source,
            payload={"status": status, "reviewId": str(review_id)},
        )
        _record_flow_completion(path, meta, flow, instance)
        return bool(event)


@command
def drain_flow_session_outbox(limit: int = 50) -> dict[str, int]:
    """Persist queued flow events from the single JSON-state owner process."""
    tx = current_state()
    processed = 0
    deferred = 0
    batch = max(1, min(int(limit), 200))
    queued = sorted(tx.scan(_OUTBOX_PREFIX), key=lambda entry: entry[1].get("queuedSeq", 0))[:batch]
    for key, item in queued:
        try:
            if item.get("kind") == "operation":
                _capture_flow_operation(
                    str(item["operationName"]), int(item["accountId"]),
                    item.get("nodeInstanceId"), item.get("flowInstanceId"),
                    item.get("submissionIdempotencyKey"), item.get("subjectKey"),
                    item.get("automaticApprovalId"),
                    draft_snapshot=item.get("draftSnapshot"),
                )
            elif item.get("kind") == "review":
                if item.get("userId") is not None:
                    _append_review_transition(
                        None, str(item["nodeInstanceId"]), str(item["submissionId"]),
                        str(item["reviewId"]), str(item["actor"]), str(item["status"]),
                        item.get("occurredAt"), item.get("subjectKey"),
                        user_id=str(item["userId"]), user_generation=str(item["userGeneration"]),
                    )
                else:
                    _append_review_transition(
                        int(item["accountId"]), str(item["nodeInstanceId"]),
                        str(item["submissionId"]), str(item["reviewId"]), str(item["actor"]),
                        str(item["status"]), item.get("occurredAt"), item.get("subjectKey"),
                    )
            elif item.get("kind") == "memory_graph":
                captured = _capture_memory_graph_event(item)
                if not captured and tx.get("deletions/" + str(item.get("subjectKey"))) is None:
                    raise ValueError("Memory graph target Session is unavailable")
            else:
                raise ValueError("Unknown Memory Session outbox record")
        except Exception:
            deferred += 1
            logger.exception("Memory Session event deferred to a later worker pass")
            continue
        tx.delete(key)
        processed += 1
    return {"processed": processed, "deferred": deferred}


def cleanup_deleted_flow_sessions(owner) -> int:
    """Erase flow ledgers belonging to durable account-deletion tombstones."""
    directory = Path(owner.root) / "sessions" / "flow"
    if not directory.exists():
        return 0
    if directory.is_symlink():
        raise ValueError("Memory Session directory cannot be a symlink")
    removed = 0
    # Unpublished temporary files are never part of a Session ledger.
    for path in directory.glob("*.tmp"):
        if path.is_symlink():
            path.unlink(missing_ok=True)
        else:
            path.unlink(missing_ok=True)
        removed += 1
    deleted = set()
    for key in owner.data:
        if not key.startswith("deletions/"):
            continue
        parts = key[10:].split(":", 2)
        if len(parts) == 3 and parts[0] == "student":
            deleted.add((parts[1], parts[2]))
    if not deleted:
        return removed
    for path in directory.glob("*.jsonl"):
        if path.is_symlink():
            raise ValueError("Memory Session ledger cannot be a symlink")
        with path.open("rb") as stream:
            first_line = stream.readline(1024 * 1024)
        if not first_line.endswith(b"\n"):
            raise ValueError("Memory Session metadata is incomplete during account deletion")
        meta = json.loads(first_line.decode("utf-8", errors="strict"))
        subject = meta.get("subject") if isinstance(meta, dict) else None
        if not isinstance(subject, dict):
            raise ValueError("Memory Session metadata is invalid during account deletion")
        if (str(subject.get("userId")), str(subject.get("accountGeneration"))) in deleted:
            path.unlink()
            removed += 1
    if removed and os.name != "nt":
        descriptor = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
    return removed
