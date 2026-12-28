"""Host-owned scopes, source checks and atomic adoption for student memory fill."""
from __future__ import annotations

import json
import math
import re
import unicodedata
import uuid
from contextlib import closing
from datetime import UTC, date, datetime, timedelta

from app.core.database import get_connection
from app.core.extension_state import command, current_state, subject_key
from app.domain.form_fields import normalize_form_answers, normalize_form_fields
from app.domain.memory_fill_form import form_fill_mappings
from app.domain.memory_semantic_parts import normalize_predicate, requires_component_extraction
from app.domain.workflow_runtime import node_by_key, pending_node_status
from app.repositories import memory_agent_queries as memory_queries
from app.repositories import memory_flow_sessions, personal_filling
from app.repositories.branch_state import node_is_ready
from app.repositories.flow_instances import _draft_value_hash, _json_object
from app.repositories.flow_runtime_state import effective_deadline, version_config
from app.repositories.memory_consistency_sources import form_prefill_memories
from app.services.memory_fill_artifacts import workbook_target
from app.services.security import utc_now_iso

MAX_MEMORY_REFS = 20
MAX_FILL_FIELDS = 20
FILL_CONTEXT_TTL = timedelta(minutes=15)
WORKBOOK_STAGE_TTL = timedelta(minutes=2)
_REF = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,255}\Z")


class MemoryFillAccessError(PermissionError):
    """A student, target or source is no longer authorized for memory fill."""


class MemoryFillConflict(ValueError):
    """A preview is stale or an operation identifier was reused."""


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _memory_scope_key(subject: str, task_id: str) -> str:
    return f"subjects/{subject}/memoryAgent/fillContexts/{task_id}"


def _private_source_scope(subject: str, account_id: int | None, fields: list[dict],
                          mapped_sources: dict, *, user_id: str | None = None,
                          user_generation: str | None = None) -> tuple[dict, list[str]]:
    tx = current_state()
    raw_records = []
    session_refs: set[str] = set()
    watermarks: dict[str, int] = {}
    expected_revisions = {}
    for key, value in tx.scan("subjects/" + subject + "/memories/"):
        memory_ref = key.rsplit("/", 1)[-1]
        if (not _REF.fullmatch(memory_ref) or not isinstance(value, dict)
                or value.get("status") not in {"active", "proposed"}):
            continue
        if not any(_memory_value(value, field, mapped_sources.get(field["fieldId"])) is not None
                   for field in fields):
            continue
        refs = value.get("sourceSessionRefs")
        source_watermarks = value.get("sourceWatermarks")
        if (not isinstance(refs, list) or not refs or len(refs) > 64
                or not isinstance(source_watermarks, dict)
                or any(not isinstance(ref, str) or not _REF.fullmatch(ref)
                       or type(source_watermarks.get(ref)) is not int
                       or source_watermarks[ref] < 1 for ref in refs)):
            continue
        if len(session_refs.union(refs)) > 64:
            continue
        for ref in refs:
            session_refs.add(ref)
            watermarks[ref] = max(watermarks.get(ref, 0), source_watermarks[ref])
        expected_revisions[memory_ref] = int(value.get("version", 1))
        raw_records.append(memory_ref)
        if len(raw_records) >= MAX_MEMORY_REFS:
            break
    binding = next(((key.rsplit("/", 1)[-1], value) for key, value in tx.scan("bindings/")
                    if isinstance(value, dict) and value.get("subjectKey") == subject
                    and value.get("status") == "active" and value.get("platform") == "wecom_ai_bot"), None)
    if (user_id is None) != (user_generation is None):
        raise ValueError("Canonical user identity must include both id and generation")
    scope = {
        "taskId": uuid.uuid4().hex,
        "operationId": uuid.uuid4().hex,
        "taskKind": "extract",
        "purpose": "memory_extraction",
        "subject": {"userId": str(user_id if user_id is not None else account_id),
                    "accountGeneration": user_generation or subject.rsplit(":", 1)[-1]},
        "authorizedSessionRefs": sorted(session_refs),
        "sourceWatermarks": watermarks,
        "expectedRevisions": expected_revisions,
        "callBudget": {"maxCalls": 32, "maxReferences": 64, "maxResultBytes": 196608},
    }
    if binding is not None:
        scope["bindingRef"] = {"bindingId": binding[0], "bindingGeneration": binding[1].get("generation")}
    return scope, raw_records


def _target_snapshot(connection, node_instance_id: str, account_id: int, field_ids: list[str] | None,
                     target_kind: str, *, default_prefill: bool = False):
    identity = personal_filling._web_identity(connection, node_instance_id, account_id)
    identity["student_account_id"] = account_id
    instance_id, version_id, node_key = (identity[key] for key in ("instance_id", "version_id", "node_key"))
    config = version_config(connection, version_id)
    node = node_by_key(config, node_key)
    deadline = effective_deadline(connection, instance_id, version_id, node_key)
    if (identity["instance_status"] != "in_progress"
            or identity["node_status"] not in personal_filling.WRITABLE_STATES
            or pending_node_status(node_is_ready(connection, instance_id, config, node_key),
                                   node.get("startAt"), deadline, kind=node["kind"]) != "available"):
        raise MemoryFillConflict("当前节点不可填写")
    draft = connection.execute(
        "SELECT payload, memory_fill_json, revision FROM node_drafts WHERE node_instance_id = ?",
        (node_instance_id,),
    ).fetchone()
    payload = _json_object(draft["payload"]) if draft else {}
    revision = int(draft["revision"] if draft else 0)
    workbook = None
    if target_kind == "workbook":
        workbook = workbook_target(connection, node, identity, node_instance_id, account_id)
        fields = workbook["fields"]
        if field_ids and set(field_ids) - {field["fieldId"] for field in fields}:
            raise ValueError("所选单元格未配置记忆填写")
        if field_ids:
            fields = [field for field in fields if field["fieldId"] in field_ids]
    else:
        if node["kind"] != "form":
            raise MemoryFillConflict("当前节点不支持表单记忆填写")
        form_fields = normalize_form_fields(node.get("infoFields", []))
        mappings = form_fill_mappings(node)
        if default_prefill:
            field_ids = [field["id"] for field in form_fields
                         if field["type"] in {"text", "textarea"} and field["id"] not in mappings]
            protected_answers = set(payload)
        elif field_ids is None:
            field_ids = [key for key, mapping in mappings.items() if "sourceForm" in mapping]
            # A saved blank is a student edit. Initial prefill only supplies missing keys.
            protected_answers = set(payload)
        else:
            protected_answers = {key for key, value in payload.items() if not _empty(value)}
        if set(field_ids) - {field["id"] for field in form_fields}:
            raise ValueError("所选字段不属于当前表单")
        fields = [
            {"fieldId": field["id"], "answerKey": field["answerKey"], "fieldLabel": field["label"],
             "dataType": "text", "formField": field, **mappings.get(field["id"], {})}
            for field in form_fields
            if field["id"] in field_ids and (default_prefill or field["id"] in mappings)
            and sum(other["answerKey"] == field["answerKey"] for other in form_fields) == 1
            and field["answerKey"] not in protected_answers
        ]
    return {
        "kind": target_kind, "fields": fields, "workbook": workbook, "node": node, "identity": identity,
        "flowVersionId": version_id, "attemptNo": identity["attempt_no"], "draftRevision": revision,
        "payload": payload, "memoryFillJson": _json_object(draft["memory_fill_json"]) if draft else {},
        "targetHash": memory_queries.digest([identity, node, deadline, revision, payload, workbook]),
    }


def _canonical_target_snapshot(connection, node_instance_id: str, user_id: str, user_generation: str,
                               field_ids: list[str] | None = None, *, default_prefill: bool = False,
                               expected_assignment_revision: int | None = None,
                               target_kind: str = "form"):
    """Resolve a writable target through the active canonical receiver assignment."""
    if target_kind not in {"form", "workbook"}:
        raise MemoryFillConflict("当前填写目标无效")
    row = connection.execute(
        """SELECT f.id AS flow_id,f.owner_id,v.id AS version_id,
                  i.id AS instance_id,i.status AS instance_status,
                  n.id AS node_instance_id,n.node_key,n.status AS node_status,
                  n.attempt_no,n.attempt_reset_no,r.assignment_revision
             FROM node_instances n
             JOIN flow_instances i ON i.id=n.flow_instance_id
             JOIN flow_versions v ON v.id=i.flow_version_id AND v.status='published'
             JOIN flows f ON f.id=v.flow_id AND f.status='published' AND f.kind='normal'
             JOIN flow_roster_entries r ON r.id=i.assignment_id AND r.flow_id=f.id
            WHERE n.id=? AND (i.student_account_id IS NULL OR EXISTS (
                  SELECT 1 FROM student_accounts a WHERE a.id=i.student_account_id
                    AND a.user_id=i.receiver_user_id AND a.user_generation=i.receiver_user_generation
                    AND a.status='active' AND a.account_kind='normal'))
              AND i.receiver_user_id=? AND i.receiver_user_generation=?
              AND r.receiver_user_id=? AND r.receiver_user_generation=?
              AND r.status='active' AND r.binding_state='bound'
              AND NOT EXISTS (SELECT 1 FROM flow_preview_sessions p WHERE p.flow_instance_id=i.id)""",
        (node_instance_id, user_id, user_generation, user_id, user_generation),
    ).fetchone()
    if row is None:
        raise MemoryFillAccessError("当前节点不存在或无权访问")
    if (expected_assignment_revision is not None
            and int(row["assignment_revision"]) != int(expected_assignment_revision)):
        raise MemoryFillConflict("任务分配已变化，请重新获取填写参考")
    identity = dict(row)
    config = version_config(connection, row["version_id"])
    node = node_by_key(config, row["node_key"])
    deadline = effective_deadline(connection, row["instance_id"], row["version_id"], row["node_key"])
    if (identity["instance_status"] != "in_progress"
            or identity["node_status"] not in personal_filling.WRITABLE_STATES
            or pending_node_status(node_is_ready(connection, row["instance_id"], config, row["node_key"]),
                                   node.get("startAt"), deadline, kind=node["kind"]) != "available"):
        raise MemoryFillConflict("当前节点不可填写")
    draft = connection.execute(
        "SELECT payload,memory_fill_json,revision FROM node_drafts WHERE node_instance_id=?",
        (node_instance_id,),
    ).fetchone()
    payload = _json_object(draft["payload"]) if draft else {}
    revision = int(draft["revision"] if draft else 0)
    workbook = None
    if target_kind == "workbook":
        workbook = workbook_target(
            connection, node, identity, node_instance_id, None,
            user_id=user_id, user_generation=user_generation,
        )
        fields = workbook["fields"]
        if field_ids and set(field_ids) - {field["fieldId"] for field in fields}:
            raise ValueError("所选单元格未配置记忆填写")
        if field_ids:
            fields = [field for field in fields if field["fieldId"] in field_ids]
    else:
        if node["kind"] != "form":
            raise MemoryFillConflict("当前节点不支持表单记忆填写")
        form_fields = normalize_form_fields(node.get("infoFields", []))
        mappings = form_fill_mappings(node)
        if field_ids is None:
            field_ids = [field["id"] for field in form_fields
                         if field["type"] in {"text", "textarea"} and field["id"] not in payload]
        elif (not field_ids or len(field_ids) > MAX_FILL_FIELDS
              or len(set(field_ids)) != len(field_ids)
              or not set(field_ids) <= {field["id"] for field in form_fields}
              or any(field["type"] not in {"text", "textarea"}
                     for field in form_fields if field["id"] in field_ids)):
            raise ValueError("所选字段不是当前表单的有效文本字段")
        protected_answers = set(payload)
        fields = [{"fieldId": field["id"], "answerKey": field["answerKey"],
                   "fieldLabel": field["label"], "dataType": "text", "formField": field,
                   **mappings.get(field["id"], {})}
                  for field in form_fields if field["id"] in field_ids and field["answerKey"] not in protected_answers
                  and (default_prefill or field["id"] in mappings)
                  and sum(other["answerKey"] == field["answerKey"] for other in form_fields) == 1]
    identity.update(user_id=user_id, user_generation=user_generation)
    target = {"kind": target_kind, "fields": fields, "workbook": workbook, "node": node,
              "identity": identity, "flowVersionId": row["version_id"],
              "attemptNo": int(row["attempt_no"]), "draftRevision": revision,
              "payload": payload, "memoryFillJson": _json_object(draft["memory_fill_json"] if draft else None)}
    target["targetHash"] = memory_queries.digest([
        identity, node, deadline, revision, payload, workbook,
    ])
    return target


def _empty(value) -> bool:
    return (value is None or isinstance(value, str) and not value.strip()
            or isinstance(value, dict) and not any(value.values()))


@command
def create_memory_fill_context(node_instance_id: str, account_id: int,
                               operation_id: str, field_ids: list[str], *, target_kind: str = "form") -> dict:
    if not isinstance(operation_id, str) or not _REF.fullmatch(operation_id):
        raise ValueError("填写操作编号无效")
    if (target_kind not in {"form", "workbook"} or not isinstance(field_ids, list)
            or not (int(target_kind == "form") <= len(field_ids) <= MAX_FILL_FIELDS)
            or any(not isinstance(field, str) for field in field_ids)
            or len(set(field_ids)) != len(field_ids)):
        raise ValueError("填写范围无效")
    try:
        subject = subject_key("student", account_id)
    except ValueError as exc:
        raise MemoryFillAccessError("学生身份已变化") from exc
    tx = current_state()
    operation_key = f"subjects/{subject}/memoryAgent/fillOperations/{operation_id}"
    existing = tx.get(operation_key)
    if existing is not None:
        context = tx.get(_memory_scope_key(subject, existing["taskId"]))
        if (context is None or existing["nodeInstanceId"] != node_instance_id
                or context["targetKind"] != target_kind or context["fieldIds"] != sorted(field_ids)):
            raise MemoryFillConflict("填写操作编号已用于其他请求")
        return context["coreScope"]
    with closing(get_connection()) as connection, connection:
        connection.execute("BEGIN")
        target = _target_snapshot(connection, node_instance_id, account_id, field_ids, target_kind)
        mapped_sources = _mapped_sources(connection, account_id, target)
    source_scope, eligible = _private_source_scope(subject, account_id, target["fields"], mapped_sources)

    now = _now()
    task_id = uuid.uuid4().hex
    core_scope = {
        "targetRef": uuid.uuid4().hex,
        "taskId": task_id,
        "operationId": operation_id,
        "taskKind": "fill",
        "purpose": "student_fill",
        "nodeInstanceId": node_instance_id,
        "flowVersionId": target["flowVersionId"],
        "attemptNo": int(target["attemptNo"]),
        "draftRevision": int(target["draftRevision"]),
        "callBudget": {"maxCalls": 32, "maxReferences": 64, "maxResultBytes": 196608},
    }
    field_refs = {uuid.uuid4().hex: field for field in target["fields"]}
    context = {
        "taskId": task_id,
        "operationId": operation_id,
        "subjectKey": subject,
        "accountId": account_id,
        "coreScope": core_scope,
        "sourceScope": source_scope,
        "memoryRefs": eligible,
        "fieldRefs": field_refs,
        "fieldIds": sorted(field_ids),
        "targetKind": target_kind,
        "targetHash": target["targetHash"],
        "status": "queued",
        "createdAt": now,
        "expiresAt": (datetime.now(UTC) + FILL_CONTEXT_TTL).isoformat(),
        "fillPlan": None,
    }
    context_key = _memory_scope_key(subject, task_id)
    tx.put(context_key, context)
    tx.put("memoryAgent/fillTasks/" + task_id, {"subjectKey": subject, "taskId": task_id,
                                               "expiresAt": context["expiresAt"]})
    tx.put(operation_key,
           {"taskId": task_id, "nodeInstanceId": node_instance_id, "createdAt": now, "status": "queued"})
    return core_scope


@command
def create_memory_fill_context_user(node_instance_id: str, user_id: str, user_generation: str,
                                    operation_id: str, field_ids: list[str], *, target_kind: str = "form") -> dict:
    """Create an explicit form-fill scope for a canonical receiver."""
    if target_kind not in {"form", "workbook"} or not isinstance(user_id, str) or not user_id \
            or not isinstance(user_generation, str) or not user_generation:
        raise MemoryFillAccessError("当前用户不支持该填写目标")
    if (not isinstance(operation_id, str) or not _REF.fullmatch(operation_id)
            or not isinstance(field_ids, list)
            or int(target_kind == "form") <= len(field_ids) <= MAX_FILL_FIELDS
            or len(set(field_ids)) != len(field_ids) or any(not isinstance(field, str) for field in field_ids)):
        raise ValueError("填写范围无效")
    from app.repositories.users import resolve_user_subject

    subject = resolve_user_subject(user_id, user_generation)["subjectKey"]
    tx = current_state()
    operation_key = f"subjects/{subject}/memoryAgent/fillOperations/{operation_id}"
    existing = tx.get(operation_key)
    if existing is not None:
        context = tx.get(_memory_scope_key(subject, existing["taskId"]))
        if (context is None or existing.get("nodeInstanceId") != node_instance_id
                or context.get("targetKind") != target_kind or context.get("fieldIds") != sorted(field_ids)):
            raise MemoryFillConflict("填写操作编号已用于其他请求")
        return context["coreScope"]
    with closing(get_connection()) as connection, connection:
        connection.execute("BEGIN")
        target = _canonical_target_snapshot(
            connection, node_instance_id, user_id, user_generation, field_ids, target_kind=target_kind,
        )
    source_scope, eligible = _private_source_scope(
        subject, None, target["fields"], {}, user_id=user_id, user_generation=user_generation,
    )
    now = _now()
    task_id = uuid.uuid4().hex
    core_scope = {
        "targetRef": uuid.uuid4().hex, "taskId": task_id, "operationId": operation_id,
        "taskKind": "fill", "purpose": "student_fill", "nodeInstanceId": node_instance_id,
        "flowVersionId": target["flowVersionId"], "attemptNo": int(target["attemptNo"]),
        "draftRevision": int(target["draftRevision"]),
        "assignmentRevision": target["identity"].get("assignment_revision"),
        "callBudget": {"maxCalls": 32, "maxReferences": 64, "maxResultBytes": 196608},
    }
    field_refs = {uuid.uuid4().hex: field for field in target["fields"]}
    context = {
        "taskId": task_id, "operationId": operation_id, "subjectKey": subject,
        "accountId": None, "userId": user_id, "userGeneration": user_generation,
        "coreScope": core_scope, "sourceScope": source_scope, "memoryRefs": eligible,
        "fieldRefs": field_refs, "fieldIds": sorted(field_ids), "targetKind": target_kind,
        "targetHash": target["targetHash"], "status": "queued", "createdAt": now,
        "expiresAt": (datetime.now(UTC) + FILL_CONTEXT_TTL).isoformat(), "fillPlan": None,
    }
    tx.put(_memory_scope_key(subject, task_id), context)
    tx.put("memoryAgent/fillTasks/" + task_id, {"subjectKey": subject, "taskId": task_id,
                                               "expiresAt": context["expiresAt"]})
    tx.put(operation_key, {"taskId": task_id, "nodeInstanceId": node_instance_id,
                           "createdAt": now, "status": "queued"})
    return core_scope


def _context(scope: dict) -> dict:
    if (not isinstance(scope, dict) or scope.get("taskKind") != "fill"
            or scope.get("purpose") != "student_fill" or not _REF.fullmatch(str(scope.get("taskId", "")))):
        raise MemoryFillAccessError("填写作业无效")
    context_index = current_state().get("memoryAgent/fillTasks/" + scope["taskId"])
    if not isinstance(context_index, dict) or not isinstance(context_index.get("subjectKey"), str):
        raise MemoryFillAccessError("填写作业不可访问")
    context = current_state().get(_memory_scope_key(context_index["subjectKey"], scope["taskId"]))
    if (not isinstance(context, dict) or context.get("coreScope") != scope
            or context["status"] != "queued"
            or datetime.fromisoformat(context["expiresAt"]) <= datetime.now(UTC)):
        raise MemoryFillConflict("填写作业已过期")
    return context


def _verify_current_target(context: dict, connection=None):
    if connection is None:
        with closing(get_connection()) as reader, reader:
            reader.execute("BEGIN")
            return _verify_current_target(context, reader)
    if context.get("userId") and context.get("userGeneration"):
        current = _canonical_target_snapshot(
            connection, context["coreScope"]["nodeInstanceId"],
            context["userId"], context["userGeneration"], context["fieldIds"],
            expected_assignment_revision=context["coreScope"].get("assignmentRevision"),
            target_kind=context.get("targetKind", "form"),
        )
    else:
        if subject_key("student", context["accountId"], connection) != context["subjectKey"]:
            raise MemoryFillAccessError("学生账号代次已变化")
        current = _target_snapshot(connection, context["coreScope"]["nodeInstanceId"],
                                   context["accountId"], context["fieldIds"], context["targetKind"])
    if current["targetHash"] != context["targetHash"]:
        raise MemoryFillConflict("表单草稿或填写目标已变化")
    return current


def _current_memory(context: dict, memory_ref: str) -> dict:
    if memory_ref not in context["memoryRefs"]:
        raise MemoryFillAccessError("记忆来源不在本次授权范围")
    try:
        record = memory_queries.memory_record(context["sourceScope"], memory_ref)
    except memory_queries.MemoryAccessError as exc:
        if exc.status in {"unavailable", "limit_exceeded"}:
            raise
        raise MemoryFillConflict("记忆来源已变化") from exc
    if (record is None or record.get("evidenceVerified") is not True
            or record.get("status") not in {"active", "proposed"}):
        raise MemoryFillConflict("记忆来源已变化")
    expected = context["sourceScope"]["expectedRevisions"].get(memory_ref)
    now = datetime.now(UTC)
    try:
        valid_from = memory_queries._time(record["validFrom"]) if record.get("validFrom") else None
        valid_until = memory_queries._time(record["validUntil"]) if record.get("validUntil") else None
    except memory_queries.MemoryAccessError as exc:
        raise MemoryFillConflict("记忆有效期无效") from exc
    if (record["revision"] != expected
            or valid_from and valid_from > now
            or valid_until and valid_until <= now):
        raise MemoryFillConflict("记忆版本已变化")
    return record


def _current_memories(context: dict, refs: list[str]) -> dict:
    records = {}
    for ref in refs:
        try:
            records[ref] = _current_memory(context, ref)
        except (MemoryFillAccessError, MemoryFillConflict, memory_queries.MemoryAccessError):
            continue
    return records


def _source_description(record: dict, scope: dict, mapped_source: dict | None = None) -> str:
    if mapped_source is not None:
        return _form_source_description(mapped_source["nodeTitle"], mapped_source["fieldLabel"],
                                        mapped_source["submittedAt"])
    source = "本人历史流程记录"
    refs = record.get("sourceSessionRefs") or []
    if refs:
        try:
            snapshot = memory_queries.load_session(scope, refs[0])
            source = "本人企微私聊记录" if snapshot["meta"].get("sessionType") == "astrbot_chat" else "本人流程记录"
        except memory_queries.MemoryAccessError:
            pass
    created = record.get("createdAt")
    date_text = created[:10] if isinstance(created, str) and len(created) >= 10 else "时间未记录"
    try:
        from app.repositories.memory_document_sources import FRAGMENT_TYPE, source_description
        evidence = memory_queries.collect_evidence(scope, record.get("evidenceRefs", []), refs)
        documents = [source_description(item["event"]) for item in evidence.values()
                     if item["event"]["eventType"] == FRAGMENT_TYPE]
        if documents:
            return f"来源于本人提交附件（{date_text}）：" + "；".join(dict.fromkeys(documents))
    except memory_queries.MemoryAccessError:
        pass
    return f"来源于{source}（{date_text}）"


def _form_source_description(title: str, label: str, submitted_at: str) -> str:
    return f"来源于本人流程「{title}」的「{label}」（{submitted_at[:10]}）"


def _match_key(value: str) -> str:
    return unicodedata.normalize("NFKC", value).strip().casefold()


def _read_mapped_source_node(connection, account_id: int, target: dict, mapping: dict) -> dict | None:
    try:
        node = personal_filling.form_node(version_config(connection, mapping["flowVersionId"]), mapping["nodeKey"])
        record, signature = personal_filling.source_record(connection, account_id, {
            **mapping, "schemaHash": personal_filling.schema_hash(node),
        })
    except (KeyError, ValueError):
        return None
    if (record is None or signature["ownerId"] != target["identity"]["owner_id"]
            or record["flowId"] == target["identity"]["flow_id"]
            or record["instance_status"] not in {"in_progress", "completed"}):
        return None
    flow = connection.execute("SELECT name FROM flows WHERE id=?", (record["flowId"],)).fetchone()
    if flow is None:
        return None
    return {**record, "flowTitle": flow["name"]}


def _mapped_sources(connection, account_id: int, target: dict) -> dict:
    """Resolve only the teacher's pinned source fields for the current student."""
    sources = {}
    source_nodes = {}
    for field in target["fields"]:
        mapping = field.get("sourceForm")
        if mapping is None:
            continue
        node_ref = (mapping["flowVersionId"], mapping["nodeKey"])
        if node_ref not in source_nodes:
            source_nodes[node_ref] = _read_mapped_source_node(connection, account_id, target, mapping)
        record = source_nodes[node_ref]
        if record is None:
            continue
        form_fields = normalize_form_fields(record["node"].get("infoFields", []))
        answer = next((row for row in form_fields if row["id"] == mapping["fieldId"]), None)
        if (answer is None or answer["type"] not in {"text", "textarea"}
                or sum(row["answerKey"] == answer["answerKey"] for row in form_fields) != 1):
            continue
        value = _json_object(record["payload_snapshot"]).get(answer["answerKey"])
        if not isinstance(value, str) or not value.strip():
            continue
        scope = memory_flow_sessions._session_scope(connection, account_id, record["instance_id"])
        if scope is None:
            continue
        subject, flow, _ = scope
        session_ref, _ = memory_flow_sessions._session_path(flow, subject)
        sources[field["fieldId"]] = {
            "sessionRef": session_ref, "submissionId": record["submission_id"],
            "nodeInstanceId": record["node_instance_id"], "attemptNo": record["attempt_no"],
            "answerKey": answer["answerKey"], "value": value, "submittedAt": record["submitted_at"],
            "flowTitle": record["flowTitle"], "nodeTitle": record["node"].get("title") or mapping["nodeKey"],
            "fieldLabel": answer["label"],
        }
    return sources


def _memory_value(record: dict, field: dict, mapped_source: dict | None = None):
    content = record.get("content")
    if not isinstance(content, dict):
        return None
    category = content.get("category")
    if "sourceForm" in field:
        if (mapped_source is None or record.get("sourceType") != "business_event"
                or record.get("sourceSessionRefs") != [mapped_source["sessionRef"]]):
            return None
        value = content.get("value") if category == "fact" else content.get("name") if category == "entity" else None
        if value != mapped_source["value"]:
            return None
    else:
        if category != "fact" or not isinstance(content.get("predicate"), str):
            return None
        qualifiers = content.get("qualifiers") or {}
        if record.get("derivedFromMemoryRef") and record.get("sourceType") == "business_event":
            if content["predicate"] != normalize_predicate(field["predicate"]):
                return None
        elif _match_key(content["predicate"]) != _match_key(field["predicate"]) or qualifiers:
            return None
        value = content.get("value")
    form_field = field.get("formField", {})
    field_type = form_field.get("type")
    if field_type in {"radio", "checkbox"}:
        proposed = value if field_type == "checkbox" else [value]
        if not isinstance(proposed, list) or not proposed or not all(isinstance(item, str) for item in proposed):
            return None
        options = [item for item in form_field.get("options", []) if item["id"] != "other"]
        matched = [[item["id"] for item in options if key == item["id"]
                    or _match_key(key) == _match_key(item["label"])] for key in proposed]
        if any(len(ids) != 1 for ids in matched) or len({ids[0] for ids in matched}) != len(proposed):
            return None
        selected = {ids[0] for ids in matched}
        if field_type == "radio":
            return {"selectedOptionId": matched[0][0], "otherText": None}
        if not form_field.get("minSelections", 0) <= len(selected) <= form_field.get("maxSelections", len(options)):
            return None
        return {"selectedOptionIds": [item["id"] for item in options if item["id"] in selected], "otherText": None}
    data_type = field["dataType"]
    if data_type == "text" and _fits_text_field(value, form_field):
        return value
    if data_type == "number" and type(value) in (float, int) and abs(value) <= 10**15 and math.isfinite(value):
        return value
    if data_type == "boolean" and type(value) is bool:
        return value
    if data_type == "date" and isinstance(value, str):
        try:
            parsed = date.fromisoformat(value)
            if parsed.isoformat() == value and parsed.year >= 1900:
                return value
        except ValueError:
            pass
    return None


def _fits_text_field(value, field) -> bool:
    if not isinstance(value, str) or len(value) > 2000:
        return False
    length = len(value.strip())
    return length > 0 and field.get("minLength", 0) <= length <= field.get("maxLength", 2000)


def _matches_submission(event: dict, source: dict) -> bool:
    ref = event["sourceRef"]
    return all(ref.get(key) == source[key] for key in ("submissionId", "nodeInstanceId", "attemptNo"))


def _has_mapped_answer(event: dict, source: dict) -> bool:
    if (event["eventType"] != "flow.node_submitted" or not memory_queries._eligible(event)
            or not _matches_submission(event, source)):
        return False
    answers = event["payload"].get("payloadSnapshot")
    return isinstance(answers, dict) and answers.get(source["answerKey"]) == source["value"]


def _source_allowed(context: dict, record: dict, policy: str, connection,
                    mapped_source: dict | None = None) -> bool:
    evidence = memory_queries.collect_evidence(
        context["sourceScope"], record["evidenceRefs"], record["sourceSessionRefs"],
    )
    if mapped_source is not None:
        if not evidence or not all(
            item["sessionRef"] == mapped_source["sessionRef"]
            and item["event"]["eventType"] in {"flow.node_submitted", "flow.node_approved"}
            and _matches_submission(item["event"], mapped_source)
            for item in evidence.values()
        ):
            return False
        snapshot = memory_queries.load_session(context["sourceScope"], mapped_source["sessionRef"])
        return any(_has_mapped_answer(event, mapped_source) for event in snapshot["events"])
    if context.get("userId") and context.get("userGeneration"):
        for item in evidence.values():
            event = item["event"]
            session_type = memory_queries.load_session(
                context["sourceScope"], item["sessionRef"],
            )["meta"].get("sessionType")
            if policy == "student_chat":
                if (session_type not in {"astrbot_chat", "stubuddy_chat"}
                        or (event.get("actor"), event.get("eventType")) not in {
                            ("student", "chat.user_message"), ("student", "chat.message_edited"),
                        }):
                    return False
                continue
            if (session_type not in {"moyin_flow_task", "moyin_unified_task"}
                    or event.get("eventType") not in {
                        "flow.node_submitted", "flow.node_approved", "flow.document_fragment",
                    }):
                return False
            source = event.get("sourceRef") or {}
            submission_id = source.get("submissionId")
            node_id = source.get("nodeInstanceId")
            instance_id = source.get("flowInstanceId")
            if not all(isinstance(value, str) and value for value in (submission_id, node_id, instance_id)):
                return False
            approved = connection.execute(
                """SELECT 1 FROM node_submissions s
                     JOIN node_instances n ON n.id=s.node_instance_id
                     JOIN flow_instances i ON i.id=n.flow_instance_id
                     JOIN flow_versions v ON v.id=i.flow_version_id
                     JOIN flows f ON f.id=v.flow_id
                     JOIN flow_roster_entries r ON r.id=i.assignment_id AND r.flow_id=f.id
                    WHERE s.id=? AND n.id=? AND i.id=?
                      AND s.status='approved' AND n.status='approved'
                      AND s.attempt_no=n.attempt_no AND s.attempt_no>n.attempt_reset_no
                      AND i.status IN ('in_progress','completed')
                      AND i.receiver_user_id=? AND i.receiver_user_generation=?
                      AND r.receiver_user_id=i.receiver_user_id
                      AND r.receiver_user_generation=i.receiver_user_generation
                      AND r.status='active' AND r.binding_state='bound'
                      AND v.status IN ('published','disabled') AND f.status='published' AND f.kind='normal'""",
                (submission_id, node_id, instance_id, context["userId"], context["userGeneration"]),
            ).fetchone()
            if approved is None:
                return False
        return bool(evidence)
    for item in evidence.values():
        event = item["event"]
        session_type = memory_queries.load_session(context["sourceScope"], item["sessionRef"])["meta"]["sessionType"]
        if policy == "student_chat":
            if (session_type, event["actor"], event["eventType"]) not in {
                ("astrbot_chat", "student", "chat.user_message"), ("astrbot_chat", "student", "chat.message_edited"),
            }:
                return False
            continue
        source = event["sourceRef"]
        if session_type != "moyin_flow_task" or event["eventType"] not in {
            "flow.node_submitted", "flow.node_approved", "flow.document_fragment",
        } or not connection.execute(
            """SELECT 1 FROM node_submissions s JOIN node_instances n ON n.id=s.node_instance_id
               JOIN flow_instances i ON i.id=n.flow_instance_id
               WHERE s.id=? AND n.id=? AND i.student_account_id=? AND s.status='approved'
                 AND n.status='approved' AND i.status IN ('in_progress','completed')
                 AND s.attempt_no=n.attempt_no AND s.attempt_no>n.attempt_reset_no""",
            (source.get("submissionId"), source.get("nodeInstanceId"), context["accountId"]),
        ).fetchone():
            return False
    return bool(evidence)


def _resolve_fill_value(context: dict, field: dict, source: dict | None, records: dict, connection):
    matches = []
    for memory_ref, record in records.items():
        value = _memory_value(record, field, source)
        if value is not None and _source_allowed(context, record, field["sourcePolicy"], connection, source):
            matches.append((memory_ref, record, value))
    if not matches:
        return "missing", None
    if len({_draft_value_hash(value) for _, _, value in matches}) > 1:
        return "conflicted", None
    ref, record, value = min(matches, key=lambda match: (match[1]["status"] != "active", match[0]))
    return "resolved", {
        "memoryRef": ref, "revision": record["revision"], "status": record["status"], "value": value,
        "validFrom": record.get("validFrom"), "validUntil": record.get("validUntil"),
        "sourceRefs": record.get("sourceSessionRefs", []), "sourceVersions": record.get("sourceVersions", []),
        "sourceDescription": _source_description(record, context["sourceScope"], source),
        "valueHash": _draft_value_hash(value),
    }


def _fill_lineage(field: dict, resolution: dict) -> dict:
    return {
        "fieldId": field["fieldId"], "answerKey": field.get("answerKey"), "fieldLabel": field["fieldLabel"],
        "memoryRef": resolution["memoryRef"], "memoryRevision": resolution["revision"],
        "memoryStatus": resolution["status"], "validFrom": resolution.get("validFrom"),
        "validUntil": resolution.get("validUntil"), "sourceRefs": resolution["sourceRefs"],
        "sourceVersions": resolution["sourceVersions"], "sourceDescription": resolution["sourceDescription"],
        "valueHash": resolution["valueHash"],
    }


def _flow_event_field(item: dict) -> dict:
    field = {"fieldId": item["fieldId"], "valueHash": item["valueHash"],
             "memoryRef": item["memoryRef"],
             "memoryRevision": item.get("revision", item.get("memoryRevision", 1))}
    source_refs = item.get("sourceRefs", [])
    if isinstance(source_refs, list) and len(source_refs) == 1:
        field["sourceSessionRef"] = source_refs[0]
    return field


@command
def finish_memory_fill_preview(task_id: str, operation_id: str, status: str,
                               fill_plan_ref: str | None = None) -> dict:
    if status not in {"ready", "empty", "failed", "cancelled"}:
        raise ValueError("填写作业状态无效")
    index = current_state().get("memoryAgent/fillTasks/" + task_id)
    if not isinstance(index, dict) or not isinstance(index.get("subjectKey"), str):
        raise MemoryFillAccessError("填写作业不可访问")
    subject = index["subjectKey"]
    key = _memory_scope_key(subject, task_id)
    context = current_state().get(key)
    if not isinstance(context, dict) or context.get("operationId") != operation_id:
        raise MemoryFillConflict("填写作业已变化")
    if context["status"] in {"cancelled", "applied"} or context["expiresAt"] <= _now():
        raise MemoryFillConflict("填写作业已结束")
    if context.get("userId") and context.get("userGeneration"):
        with closing(get_connection()) as connection, connection:
            connection.execute("BEGIN")
            _verify_current_target(context, connection)
    if status == "ready":
        plan = context.get("fillPlan")
        if not isinstance(plan, dict) or plan.get("fillPlanRef") != fill_plan_ref:
            raise MemoryFillConflict("Core 返回的填写预览不存在")
    context["status"] = status
    context.pop("resolutions", None)
    if status != "ready":
        context["fillPlan"] = None
    current_state().put(key, context)
    operation_key = f"subjects/{subject}/memoryAgent/fillOperations/{operation_id}"
    operation = current_state().get(operation_key)
    if isinstance(operation, dict):
        operation["status"] = status
        current_state().put(operation_key, operation)
    return {"operationId": operation_id, "status": status, "fillPlanRef": fill_plan_ref,
            "draftRevision": context["coreScope"]["draftRevision"]}


def _memory_fill_preview(context: dict) -> dict:
    plan = context.get("fillPlan")
    if context.get("status") != "ready" or not isinstance(plan, dict):
        return {"operationId": context["operationId"], "status": context.get("status", "queued"), "items": []}
    with closing(get_connection()) as reader, reader:
        reader.execute("BEGIN")
        target = _verify_current_target(context, reader)
        resolved = _revalidate_items(context, list(plan["items"]), target, reader)
    items = [{key: value for key, value in item.items() if key in {
        "fieldId", "fieldLabel", "value", "memoryStatus", "sourceDescription", "sheetName", "cellAddress",
    }} | {"itemRef": ref} for ref, item in resolved.items()]
    return {"operationId": context["operationId"], "status": "ready",
            "fillPlanRef": plan["fillPlanRef"], "draftRevision": context["coreScope"]["draftRevision"],
            "items": items}


@command
def get_memory_fill_preview(node_instance_id: str, account_id: int, operation_id: str) -> dict:
    subject = subject_key("student", account_id)
    operation = current_state().get(f"subjects/{subject}/memoryAgent/fillOperations/{operation_id}")
    if not isinstance(operation, dict) or operation.get("nodeInstanceId") != node_instance_id:
        raise MemoryFillAccessError("填写作业不可访问")
    context = current_state().get(_memory_scope_key(subject, operation["taskId"]))
    if not isinstance(context, dict) or context.get("accountId") != account_id:
        raise MemoryFillAccessError("填写作业不可访问")
    if context["expiresAt"] <= _now():
        raise MemoryFillConflict("填写作业已过期")
    return _memory_fill_preview(context)


@command(read_only=True)
def get_memory_fill_preview_user(node_instance_id: str, user_id: str, user_generation: str,
                                 operation_id: str) -> dict:
    from app.repositories.users import resolve_user_subject

    subject = resolve_user_subject(user_id, user_generation)["subjectKey"]
    operation = current_state().get(f"subjects/{subject}/memoryAgent/fillOperations/{operation_id}")
    if not isinstance(operation, dict) or operation.get("nodeInstanceId") != node_instance_id:
        raise MemoryFillAccessError("填写作业不可访问")
    context = current_state().get(_memory_scope_key(subject, operation["taskId"]))
    if (not isinstance(context, dict) or context.get("userId") != user_id
            or context.get("userGeneration") != user_generation):
        raise MemoryFillAccessError("填写作业不可访问")
    if context["expiresAt"] <= _now():
        raise MemoryFillConflict("填写作业已过期")
    return _memory_fill_preview(context)


@command
def prune_memory_fill_contexts() -> None:
    tx = current_state()
    now = _now()
    for key, index in tx.scan("memoryAgent/fillTasks/"):
        if index["expiresAt"] > now:
            continue
        context_key = _memory_scope_key(index["subjectKey"], index["taskId"])
        context = tx.get(context_key)
        if context:
            tx.delete(f"subjects/{index['subjectKey']}/memoryAgent/fillOperations/{context['operationId']}")
            tx.delete(context_key)
        tx.delete(key)


@command
def workbook_inspection_target(scope: dict) -> dict:
    target = _verify_current_target(_context(scope))
    if target["workbook"] is None:
        raise MemoryFillAccessError("当前节点无 Excel 模板")
    return {"target": target["workbook"], "targetHash": target["targetHash"]}


def _revalidate_items(context: dict, item_refs: list[str], target: dict, connection) -> dict:
    plan = context["fillPlan"]
    selected = {}
    mapped_sources = {} if context.get("userId") else _mapped_sources(connection, context["accountId"], target)
    for ref in item_refs:
        item = plan["items"].get(ref)
        if item is None:
            raise MemoryFillAccessError("填写项目不属于当前预览")
        field = context["fieldRefs"][item["targetItemRef"]]
        record = _current_memory(context, item["memoryRef"])
        source = mapped_sources.get(field["fieldId"])
        value = _memory_value(record, field, source)
        if (value is None or _draft_value_hash(value) != item["valueHash"]
                or record["revision"] != item["memoryRevision"] or record["status"] != item["memoryStatus"]
                or sorted(record.get("sourceVersions", [])) != sorted(item["sourceVersions"])
                or not _source_allowed(context, record, field["sourcePolicy"], connection, source)):
            raise MemoryFillConflict("记忆来源已变化，请重新生成预览")
        selected[ref] = {**item, "value": value}
    return selected


@command
def execute_fill_action(action: str, input_value: dict, scope: dict, inspected_hash: str | None = None) -> dict:
    context = _context(scope)
    current = _verify_current_target(context)
    tx = current_state()
    context_key = _memory_scope_key(context["subjectKey"], context["taskId"])
    if action == "inspect_workbook":
        if current["workbook"] is None:
            return memory_queries.result("forbidden", issues=[{"code": "workbook_target_not_configured"}])
        if inspected_hash != current["targetHash"]:
            return memory_queries.result("stale_reference")
        context["issuedFields"] = context["fieldRefs"]
        tx.put(context_key, context)
        return memory_queries.result("ok", {"targetRef": scope["targetRef"], "cells": [
            {"cellRef": ref, "label": field["predicate"], "valueType": field["dataType"],
             "empty": True, "writable": True}
            for ref, field in context["fieldRefs"].items()
        ]})
    if action == "get_fill_target":
        issued = context["fieldRefs"] if current["kind"] == "form" else {}
        fields = [{"fieldRef": ref, "label": field["fieldLabel"] if "sourceForm" in field else field["predicate"],
                   "valueType": field["dataType"],
                   "empty": True, "writable": True} for ref, field in issued.items()]
        memories = []
        mapped_refs = {ref: [] for ref, field in issued.items() if "sourceForm" in field}
        with closing(get_connection()) as reader, reader:
            reader.execute("BEGIN")
            mapped_sources = {} if context.get("userId") else _mapped_sources(reader, context["accountId"], current)
            for memory_ref, record in _current_memories(context, context["memoryRefs"]).items():
                matched_fields = []
                for field_ref, field in context["fieldRefs"].items():
                    source = mapped_sources.get(field["fieldId"])
                    if _memory_value(record, field, source) is None:
                        continue
                    if source is not None:
                        if not _source_allowed(context, record, field["sourcePolicy"], reader, source):
                            continue
                        mapped_refs[field_ref].append(memory_ref)
                    matched_fields.append((field, source))
                if matched_fields:
                    field, source = matched_fields[0]
                    memories.append({"memoryRef": memory_ref, "memoryType": record["memoryType"],
                                     "status": record["status"], "predicate": field["predicate"],
                                     "sourceDescription": _source_description(record, context["sourceScope"], source)})
        for field in fields:
            if field["fieldRef"] in mapped_refs:
                field["mappedMemoryRefs"] = mapped_refs[field["fieldRef"]]
        if current["kind"] == "form":
            context["issuedFields"] = issued
        context["issuedMemoryRefs"] = [row["memoryRef"] for row in memories]
        tx.put(context_key, context)
        return memory_queries.result("ok", {"targetRef": scope["targetRef"], "fields": fields,
                                             "kind": current["kind"],
                                             "memoryRefs": context["issuedMemoryRefs"], "memoryCandidates": memories})

    if action == "resolve_memory_variables":
        variables = input_value.get("variables") if isinstance(input_value, dict) else None
        if not isinstance(variables, list) or not 1 <= len(variables) <= MAX_FILL_FIELDS:
            return memory_queries.result("invalid_request")
        resolutions = []
        resolution_map = context.get("resolutions", {})
        with closing(get_connection()) as reader, reader:
            reader.execute("BEGIN")
            mapped_sources = {} if context.get("userId") else _mapped_sources(reader, context["accountId"], current)
            issued_memories = context.get("issuedMemoryRefs", [])
            records = _current_memories(context, issued_memories)
            for variable in variables:
                if not isinstance(variable, dict):
                    return memory_queries.result("invalid_request")
                target_ref = variable.get("targetItemRef")
                field = context.get("issuedFields", {}).get(target_ref)
                memory_refs = variable.get("memoryRefs")
                if not field or not isinstance(memory_refs, list):
                    return memory_queries.result("forbidden", issues=[{"code": "unissued_fill_reference"}])
                if any(memory_ref not in issued_memories for memory_ref in memory_refs):
                    return memory_queries.result("forbidden", issues=[{"code": "unissued_memory_reference"}])
                source = mapped_sources.get(field["fieldId"])
                # Check all issued candidates for conflicts even when the model proposes a subset.
                status, option = _resolve_fill_value(context, field, source, records, reader)
                if option is None:
                    resolutions.append({"targetItemRef": target_ref, "status": status})
                    continue
                resolution_ref = uuid.uuid4().hex
                resolution_map[resolution_ref] = {
                    "targetItemRef": target_ref, **{key: value for key, value in option.items() if key != "value"},
                }
                resolutions.append({"targetItemRef": target_ref, "resolutionRef": resolution_ref,
                    "status": "resolved", "memoryStatus": option["status"],
                    "sourceDescription": option["sourceDescription"]})
        context["resolutions"] = resolution_map
        tx.put(context_key, context)
        return memory_queries.result("ok", {"targetRef": scope["targetRef"], "resolutions": resolutions})

    if action == "preview_fill_patch":
        if context["fillPlan"] is not None:
            return memory_queries.result("conflict", issues=[{"code": "preview_already_created"}])
        assignments = input_value.get("assignments") if isinstance(input_value, dict) else None
        if not isinstance(assignments, list) or not 1 <= len(assignments) <= MAX_FILL_FIELDS:
            return memory_queries.result("invalid_request")
        items = []
        plan_ref = uuid.uuid4().hex
        plan_items = {}
        for assignment in assignments:
            ref_key = "fieldRef" if current["kind"] == "form" else "cellRef"
            field_ref = assignment.get(ref_key) if isinstance(assignment, dict) else None
            resolution_ref = assignment.get("resolutionRef") if isinstance(assignment, dict) else None
            field = context.get("issuedFields", {}).get(field_ref)
            resolution = context.get("resolutions", {}).get(resolution_ref)
            if (field is None or resolution is None or resolution.get("targetItemRef") != field_ref
                    or any(item["targetItemRef"] == field_ref for item in plan_items.values())):
                return memory_queries.result("forbidden", issues=[{"code": "unissued_fill_reference"}])
            if current["kind"] == "form" and not _empty(current["payload"].get(field["answerKey"])):
                continue
            item_ref = uuid.uuid4().hex
            metadata = {**_fill_lineage(field, resolution), "targetItemRef": field_ref}
            if current["kind"] == "workbook":
                metadata.update(sheetName=field["sheetName"], cellAddress=field["cellAddress"])
            plan_items[item_ref] = metadata
            items.append({"itemRef": item_ref, "fieldId": field["fieldId"],
                "fieldLabel": field["fieldLabel"],
                "memoryStatus": resolution["status"],
                "sourceDescription": resolution["sourceDescription"]})
        if not items:
            return memory_queries.result("ok", {"targetRef": scope["targetRef"], "status": "empty", "items": []})
        context["fillPlan"] = {"fillPlanRef": plan_ref, "items": plan_items,
            "targetHash": current["targetHash"], "expiresAt": context["expiresAt"]}
        tx.put(context_key, context)
        return memory_queries.result("ok", {"targetRef": scope["targetRef"],
            "fillPlanRef": plan_ref, "items": items})
    return memory_queries.result("invalid_request")


@command
def cancel_memory_fill_context(node_instance_id: str, account_id: int, operation_id: str) -> bool:
    subject = subject_key("student", account_id)
    tx = current_state()
    operation = tx.get(f"subjects/{subject}/memoryAgent/fillOperations/{operation_id}")
    if not isinstance(operation, dict) or operation.get("nodeInstanceId") != node_instance_id:
        return False
    key = _memory_scope_key(subject, operation["taskId"])
    context = tx.get(key)
    if isinstance(context, dict) and context.get("status") != "applied":
        context["status"] = "cancelled"
        context["resolutions"] = {}
        context["fillPlan"] = None
        tx.put(key, context)
        operation["status"] = "cancelled"
        tx.put(f"subjects/{subject}/memoryAgent/fillOperations/{operation_id}", operation)
    return True


@command
def cancel_memory_fill_context_user(node_instance_id: str, user_id: str, user_generation: str,
                                    operation_id: str) -> bool:
    from app.repositories.users import resolve_user_subject

    subject = resolve_user_subject(user_id, user_generation)["subjectKey"]
    tx = current_state()
    operation = tx.get(f"subjects/{subject}/memoryAgent/fillOperations/{operation_id}")
    if not isinstance(operation, dict) or operation.get("nodeInstanceId") != node_instance_id:
        return False
    key = _memory_scope_key(subject, operation["taskId"])
    context = tx.get(key)
    if isinstance(context, dict) and context.get("status") != "applied":
        context["status"] = "cancelled"
        context["resolutions"] = {}
        context["fillPlan"] = None
        tx.put(key, context)
        operation["status"] = "cancelled"
        tx.put(f"subjects/{subject}/memoryAgent/fillOperations/{operation_id}", operation)
    return True


def _application_row(connection, node_id, account_id, operation_id, kind):
    row = connection.execute(
        """SELECT * FROM memory_fill_operations
           WHERE node_instance_id=? AND student_account_id=? AND operation_id=? AND operation_kind=?""",
        (node_id, account_id, operation_id, kind),
    ).fetchone()
    if row is None:
        raise MemoryFillAccessError("填写作业不存在")
    if row["status"] != "applied" and (row["status"] != "ready" or row["expires_at"] <= _now()):
        raise MemoryFillConflict("填写预览已结束，请重新生成")
    return row


def _prior_receipt(row, request_hash):
    if row["status"] != "applied":
        return None
    receipt = json.loads(row["receipt_json"])
    if receipt.pop("requestHash", None) != request_hash:
        raise MemoryFillConflict("填写操作编号已用于其他选择")
    return receipt


def _prepare_application(connection, node_id, account_id, operation_id, plan_ref, item_refs, kind):
    if (not _REF.fullmatch(plan_ref) or not 1 <= len(item_refs) <= MAX_FILL_FIELDS
            or any(not isinstance(ref, str) or not _REF.fullmatch(ref) for ref in item_refs)
            or len(set(item_refs)) != len(item_refs)):
        raise ValueError("请选择有效的填写项目")
    subject = subject_key("student", account_id, connection)
    request_hash = memory_queries.digest([subject, node_id, operation_id, kind, plan_ref, sorted(item_refs)])
    row = _application_row(connection, node_id, account_id, operation_id, kind)
    receipt = _prior_receipt(row, request_hash)
    if receipt is not None:
        return {"receipt": receipt}
    context_key = _memory_scope_key(subject, row["id"])
    context = current_state().get(context_key)
    if (context is None or context["status"] != "ready" or context["expiresAt"] <= _now()
            or context["fillPlan"]["fillPlanRef"] != plan_ref or context["targetKind"] != kind):
        raise MemoryFillConflict("填写预览已变化，请重新生成")
    target = _verify_current_target(context, connection)
    selected = _revalidate_items(context, item_refs, target, connection)
    return {"target": target, "selected": list(selected.values()), "context": context,
            "requestHash": request_hash, "contextKey": context_key, "row": row}


def _prepare_application_user(connection, node_id: str, user_id: str, user_generation: str,
                              operation_id: str, plan_ref: str, item_refs: list[str], kind: str):
    if (not _REF.fullmatch(plan_ref) or not 1 <= len(item_refs) <= MAX_FILL_FIELDS
            or any(not isinstance(ref, str) or not _REF.fullmatch(ref) for ref in item_refs)
            or len(set(item_refs)) != len(item_refs)):
        raise ValueError("请选择有效的填写项目")
    from app.repositories.users import resolve_user_subject
    subject = resolve_user_subject(user_id, user_generation)["subjectKey"]
    request_hash = memory_queries.digest([subject, node_id, operation_id, kind, plan_ref, sorted(item_refs)])
    row = connection.execute(
        """SELECT * FROM memory_fill_operations
           WHERE node_instance_id=? AND student_account_id IS NULL
             AND user_id=? AND user_generation=? AND operation_id=? AND operation_kind=?""",
        (node_id, user_id, user_generation, operation_id, kind),
    ).fetchone()
    if row is None:
        raise MemoryFillAccessError("填写作业不存在")
    receipt = _prior_receipt(row, request_hash)
    if receipt is not None:
        return {"receipt": receipt}
    context_key = _memory_scope_key(subject, row["id"])
    context = current_state().get(context_key)
    if (context is None or context.get("userId") != user_id
            or context.get("userGeneration") != user_generation
            or context.get("status") != "ready" or context.get("expiresAt") <= _now()
            or context.get("fillPlan", {}).get("fillPlanRef") != plan_ref
            or context.get("targetKind") != kind):
        raise MemoryFillConflict("填写预览已变化，请重新生成")
    target = _verify_current_target(context, connection)
    selected = _revalidate_items(context, item_refs, target, connection)
    return {"target": target, "selected": list(selected.values()), "context": context,
            "requestHash": request_hash, "contextKey": context_key, "row": row}


def _write_filled_draft(connection, node_id: str, payload: dict, metadata: dict, revision: int, now: str):
    connection.execute(
        """INSERT INTO node_drafts (node_instance_id,payload,memory_fill_json,revision,updated_at)
           VALUES (?,?,?,?,?) ON CONFLICT(node_instance_id) DO UPDATE SET
           payload=excluded.payload,memory_fill_json=excluded.memory_fill_json,
           revision=excluded.revision,updated_at=excluded.updated_at""",
        (node_id, memory_queries.canonical(payload).decode(), memory_queries.canonical(metadata).decode(), revision, now),
    )


def _save_prefilled_fields(connection, target, options):
    if not options:
        return
    payload, metadata = target["payload"], target["memoryFillJson"]
    now = utc_now_iso()
    operation_id = uuid.uuid4().hex
    for field in target["fields"]:
        field_id = field["fieldId"]
        option = options.get(field_id)
        if option is None:
            continue
        payload[field["answerKey"]] = option["value"]
        metadata[field_id] = {**_fill_lineage(field, option), "operationId": operation_id, "filledAt": now}
    identity = target["identity"]
    node_id = identity["node_instance_id"]
    _write_filled_draft(connection, node_id, payload, metadata, target["draftRevision"] + 1, now)
    from app.repositories.memory_flow_event_outbox import enqueue_event
    identity = target["identity"]
    selected = [options[field["fieldId"]] for field in target["fields"]
                if field["fieldId"] in options]
    from app.repositories.memory_flow_sessions import graph_relation_refs_for_memories
    relation_refs = graph_relation_refs_for_memories(
        identity["student_account_id"], sorted({item["memoryRef"] for item in selected}))
    enqueue_event(connection, account_id=identity["student_account_id"],
        flow_instance_id=identity["instance_id"], node_instance_id=node_id,
        event_type="memory.prefill_applied", operation_id=operation_id, occurred_at=now,
        payload={
            "operationId": operation_id, "useKind": "prefill", "countsAsAcceptedUse": False,
            "memoryRefs": sorted({item["memoryRef"] for item in selected}),
            "memoryRevisions": {item["memoryRef"]: item["revision"] for item in selected},
            "sourceSessionRefs": sorted({ref for item in selected for ref in item.get("sourceRefs", [])}),
            "relationRefs": relation_refs,
            "fields": [_flow_event_field(item) for item in selected],
            "target": {"kind": "draft", "flowInstanceId": identity["instance_id"],
                       "nodeInstanceId": node_id, "draftRevision": target["draftRevision"] + 1},
        })
    if identity["node_status"] != "rejected":
        connection.execute("UPDATE node_instances SET status='draft' WHERE id=?", (node_id,))


def _mapped_prefill_snapshot(connection, node_instance_id: str, account_id: int, target=None):
    if target is None:
        target = _target_snapshot(connection, node_instance_id, account_id, None, "form")
    if not target["fields"]:
        return None
    try:
        subject = subject_key("student", account_id, connection)
    except ValueError as exc:
        raise MemoryFillAccessError("ѧ�������ѱ仯") from exc
    sources = _mapped_sources(connection, account_id, target)
    if not sources:
        return None
    scope, refs = _private_source_scope(subject, account_id, target["fields"], sources)
    context = {"accountId": account_id, "sourceScope": scope, "memoryRefs": refs}
    records = _current_memories(context, refs)
    if not records:
        return None
    flow = connection.execute("SELECT name FROM flows WHERE id=?", (target["identity"]["flow_id"],)).fetchone()
    if flow is None:
        return None
    node_title = target["node"].get("title") or target["identity"]["node_key"]
    items, fields, memories = [], [], []
    for index, field in enumerate(target["fields"], 1):
        field_id = field["fieldId"]
        source = sources.get(field_id)
        if source is None:
            continue
        _, resolution = _resolve_fill_value(context, field, source, records, connection)
        if resolution is None:
            continue
        memory_ref = f"m{len(items) + 1}"
        field_ref = f"f{index}"
        memory = {
            **resolution,
            "ref": memory_ref,
            "label": source["fieldLabel"],
            "flowTitle": source["flowTitle"],
            "nodeTitle": source["nodeTitle"],
        }
        memories.append({key: memory[key] for key in (
            "ref", "label", "value", "flowTitle", "nodeTitle",
        )})
        fields.append({"ref": field_ref, "label": field["fieldLabel"], "sourceRef": memory_ref})
        items.append({
            "fieldId": field_id,
            "fieldRef": field_ref,
            "targetLabel": field["fieldLabel"],
            "memory": memory,
            "resolution": resolution,
        })
    if not items:
        return None
    task = {"flowTitle": flow["name"], "nodeTitle": node_title, "fields": fields, "memories": memories}
    fingerprint = memory_queries.digest([target["targetHash"], task, items])
    return {"target": target, "task": task, "items": items, "fingerprint": fingerprint}


@command(read_only=True)
def read_mapped_form_prefill(node_instance_id: str, account_id: int) -> dict:
    with closing(get_connection()) as connection, connection:
        connection.execute("BEGIN")
        target = _target_snapshot(connection, node_instance_id, account_id, None, "form")
        snapshot = _mapped_prefill_snapshot(connection, node_instance_id, account_id, target)
        return {
            "instanceId": target["identity"]["instance_id"],
            "snapshot": None if snapshot is None else {
                "fingerprint": snapshot["fingerprint"], "task": snapshot["task"], "items": snapshot["items"],
            },
        }


@command
def apply_mapped_form_prefill(
    node_instance_id: str, account_id: int, fingerprint: str, matches: dict,
) -> None:
    with closing(get_connection()) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        snapshot = _mapped_prefill_snapshot(connection, node_instance_id, account_id)
        if snapshot is None or fingerprint != snapshot["fingerprint"]:
            return
        target = snapshot["target"]
        options = {}
        for item in snapshot["items"]:
            resolved = _verified_semantic_prefill(
                matches.get(item["fieldId"]), [item["memory"]], item["targetLabel"],
            )
            if resolved is None:
                continue
            _, value = resolved
            field = next(field for field in target["fields"] if field["fieldId"] == item["fieldId"])
            if not _fits_text_field(value, field["formField"]):
                continue
            options[item["fieldId"]] = {
                **item["resolution"],
                "fieldId": item["fieldId"],
                "value": value,
                "valueHash": _draft_value_hash(value),
            }
        _save_prefilled_fields(connection, target, options)


def _default_prefill_snapshot(connection, node_instance_id, account_id):
    target = _target_snapshot(connection, node_instance_id, account_id, None, "form", default_prefill=True)
    if not target["fields"]:
        return None
    try:
        subject = subject_key("student", account_id, connection)
    except ValueError as exc:
        raise MemoryFillAccessError("学生身份已变化") from exc
    memory = form_prefill_memories(connection, subject, {
        **target["identity"], "student_account_id": account_id, "submission_id": None,
    })
    if not memory["complete"] or not memory["items"]:
        return None
    row = connection.execute("SELECT name FROM flows WHERE id=?", (target["identity"]["flow_id"],)).fetchone()
    target["flowTitle"] = row["name"]
    fingerprint = memory_queries.digest([target["targetHash"], memory["fingerprint"], target["flowTitle"]])
    return target, memory["items"], fingerprint


def _canonical_default_prefill_snapshot(connection, node_instance_id, user_id, user_generation,
                                        expected_assignment_revision=None):
    target = _canonical_target_snapshot(connection, node_instance_id, user_id, user_generation,
                                       default_prefill=True,
                                       expected_assignment_revision=expected_assignment_revision)
    if not target["fields"]:
        return None
    from app.repositories import content_template_sources

    identity = content_template_sources.access_user(
        connection, target["identity"]["instance_id"], user_id, user_generation, "_flow",
    )
    candidates, complete = content_template_sources.read_candidates(connection, identity)
    if not complete or not candidates:
        return None
    row = connection.execute("SELECT name FROM flows WHERE id=?", (target["identity"]["flow_id"],)).fetchone()
    if row is None:
        return None
    target["flowTitle"] = row["name"]
    memories = []
    for index, item in enumerate(candidates, 1):
        if not isinstance(item.get("value"), str) or not item["value"].strip():
            continue
        memories.append({
            "ref": item.get("ref") or f"m{index}", "memoryRef": item.get("memoryRef"),
            "label": item.get("fieldLabel") or item.get("label"), "value": item["value"],
            "flowTitle": item.get("flowTitle") or item.get("context") or row["name"],
            "nodeTitle": item.get("nodeTitle") or "流程记录",
            "submittedAt": item.get("submittedAt") or "时间未记录",
            "status": item.get("status", "active"), "revision": item.get("revision", 1),
            "memoryType": item.get("memoryType"), "memoryKind": item.get("memoryKind"),
            "sourceRefs": item.get("sourceRefs", []), "sourceVersions": item.get("sourceVersions", []),
            "documentSource": item.get("documentSource"),
        })
    if not memories:
        return None
    task = {
        "flowTitle": target["flowTitle"], "nodeTitle": target["node"].get("title") or "",
        "fields": [{"ref": f"f{index}", "label": field["fieldLabel"]}
                   for index, field in enumerate(target["fields"], 1)],
        "memories": [{key: memory[key] for key in ("ref", "label", "value", "flowTitle", "nodeTitle")}
                     for memory in memories],
    }
    fingerprint = memory_queries.digest([target["targetHash"], identity["sourceHash"], task, memories, complete])
    return target, memories, fingerprint


def _verified_semantic_prefill(match, memories, target_label: str):
    if not isinstance(match, dict) or set(match) != {"sources"}:
        return None
    sources = match["sources"]
    if not isinstance(sources, list) or not sources or len(sources) > len(memories):
        return None
    by_ref = {item["ref"]: item for item in memories}
    selected = []
    values = []
    seen = set()
    for source in sources:
        if (not isinstance(source, dict) or set(source) != {"ref", "value"}
                or not isinstance(source["ref"], str) or source["ref"] in seen
                or source["ref"] not in by_ref or not isinstance(source["value"], str)):
            return None
        seen.add(source["ref"])
        item = by_ref[source["ref"]]
        original = item.get("value")
        extracted = source["value"]
        if (not isinstance(original, str) or not extracted.strip()
                or extracted not in original
                or original.index(extracted) != original.rindex(extracted)
                or (extracted == original and requires_component_extraction(target_label, item.get("label", "")))):
            return None
        selected.append(item)
        values.append(extracted)
    selected_labels = {
        " ".join(unicodedata.normalize("NFKC", item["label"]).strip().split()).casefold()
        for item in selected
    }
    required_refs = {
        item["ref"] for item in memories
        if " ".join(unicodedata.normalize("NFKC", item["label"]).strip().split()).casefold()
        in selected_labels
    }
    if seen != required_refs or len({_draft_value_hash(value) for value in values}) != 1:
        return None
    # Candidate unions that still disagree keep the field blank; frequency never
    # picks a winner. Different semantic labels never merge into one group.
    chosen = min(selected, key=lambda item: (item["status"] != "active", item["memoryRef"]))
    return chosen, values[0]


@command(read_only=True)
def read_default_form_prefill(node_instance_id: str, account_id: int) -> dict | None:
    with closing(get_connection()) as connection, connection:
        connection.execute("BEGIN")
        snapshot = _default_prefill_snapshot(connection, node_instance_id, account_id)
        if snapshot is None:
            return None
        target, memories, fingerprint = snapshot
        return {"fingerprint": fingerprint, "task": {
            "flowTitle": target["flowTitle"], "nodeTitle": target["node"].get("title") or "",
            "fields": [{"ref": f"f{index}", "label": field["fieldLabel"]}
                       for index, field in enumerate(target["fields"], 1)],
            "memories": [{key: memory[key] for key in (
                "ref", "label", "value", "flowTitle", "nodeTitle",
            )}
                         for memory in memories],
        }}


@command
def apply_default_form_prefill(node_instance_id: str, account_id: int, fingerprint: str, matches: dict) -> None:
    with closing(get_connection()) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        snapshot = _default_prefill_snapshot(connection, node_instance_id, account_id)
        if snapshot is None or fingerprint != snapshot[2]:
            return
        target, memories, _ = snapshot
        options = {}
        for index, field in enumerate(target["fields"], 1):
            resolved = _verified_semantic_prefill(matches.get(f"f{index}"), memories, field["fieldLabel"])
            if resolved is None:
                continue
            item, value = resolved
            if not _fits_text_field(value, field["formField"]):
                continue
            options[field["fieldId"]] = {
                **item, "fieldId": field["fieldId"], "value": value,
                "valueHash": _draft_value_hash(value),
                "sourceDescription": _form_source_description(item["flowTitle"], item["label"], item["submittedAt"])
                    + (" · " + item["documentSource"] if item.get("documentSource") else ""),
            }
        _save_prefilled_fields(connection, target, options)


def _save_prefilled_fields_for_user(connection, target, options, user_id: str, user_generation: str):
    if not options:
        return
    payload, metadata = target["payload"], target["memoryFillJson"]
    now = utc_now_iso()
    operation_id = uuid.uuid4().hex
    for field in target["fields"]:
        option = options.get(field["fieldId"])
        if option is None:
            continue
        payload[field["answerKey"]] = option["value"]
        metadata[field["fieldId"]] = {**_fill_lineage(field, option), "operationId": operation_id, "filledAt": now}
    _write_filled_draft(connection, target["identity"]["node_instance_id"], payload, metadata,
                        target["draftRevision"] + 1, now)
    from app.repositories.memory_flow_event_outbox import enqueue_event_for_user
    from app.repositories.memory_flow_sessions import graph_relation_refs_for_user

    selected = [options[field["fieldId"]] for field in target["fields"] if field["fieldId"] in options]
    memory_refs = sorted({item["memoryRef"] for item in selected if item.get("memoryRef")})
    relation_refs = graph_relation_refs_for_user(user_id, user_generation, memory_refs)
    event_id = enqueue_event_for_user(
        connection, user_id=user_id, user_generation=user_generation,
        flow_instance_id=target["identity"]["instance_id"],
        node_instance_id=target["identity"]["node_instance_id"],
        event_type="memory.prefill_applied", operation_id=operation_id, occurred_at=now,
        assignment_revision=target["identity"].get("assignment_revision"),
        payload={
            "operationId": operation_id, "useKind": "prefill", "countsAsAcceptedUse": False,
            "memoryRefs": memory_refs,
            "memoryRevisions": {item["memoryRef"]: item["revision"] for item in selected if item.get("memoryRef")},
            "sourceSessionRefs": sorted({ref for item in selected for ref in item.get("sourceRefs", [])}),
            "relationRefs": relation_refs,
            "fields": [_flow_event_field(item) for item in selected],
            "target": {"kind": "draft", "flowInstanceId": target["identity"]["instance_id"],
                       "nodeInstanceId": target["identity"]["node_instance_id"],
                       "draftRevision": target["draftRevision"] + 1},
        },
    )
    if event_id is None:
        raise MemoryFillConflict("任务分配已变化，请重新获取填写参考")
    if target["identity"]["node_status"] != "rejected":
        connection.execute("UPDATE node_instances SET status='draft' WHERE id=?",
                           (target["identity"]["node_instance_id"],))


@command(read_only=True)
def read_default_form_prefill_user(node_instance_id: str, user_id: str, user_generation: str,
                                   assignment_revision: int | None = None) -> dict | None:
    with closing(get_connection()) as connection, connection:
        connection.execute("BEGIN")
        snapshot = _canonical_default_prefill_snapshot(
            connection, node_instance_id, user_id, user_generation, assignment_revision,
        )
        if snapshot is None:
            return None
        target, memories, fingerprint = snapshot
        return {"fingerprint": fingerprint, "task": {
            "flowTitle": target["flowTitle"], "nodeTitle": target["node"].get("title") or "",
            "fields": [{"ref": f"f{index}", "label": field["fieldLabel"]}
                       for index, field in enumerate(target["fields"], 1)],
            "memories": [{key: memory[key] for key in ("ref", "label", "value", "flowTitle", "nodeTitle")}
                         for memory in memories],
        }}


@command
def apply_default_form_prefill_user(node_instance_id: str, user_id: str, user_generation: str,
                                    fingerprint: str, matches: dict,
                                    assignment_revision: int | None = None) -> None:
    with closing(get_connection()) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        snapshot = _canonical_default_prefill_snapshot(
            connection, node_instance_id, user_id, user_generation, assignment_revision,
        )
        if snapshot is None or fingerprint != snapshot[2]:
            return
        target, memories, _ = snapshot
        options = {}
        for index, field in enumerate(target["fields"], 1):
            resolved = _verified_semantic_prefill(matches.get(f"f{index}"), memories, field["fieldLabel"])
            if resolved is None:
                continue
            item, value = resolved
            if not _fits_text_field(value, field["formField"]):
                continue
            options[field["fieldId"]] = {
                **item, "fieldId": field["fieldId"], "value": value,
                "valueHash": _draft_value_hash(value),
                "sourceDescription": _form_source_description(item["flowTitle"], item["label"], item["submittedAt"])
                    + (" · " + item["documentSource"] if item.get("documentSource") else ""),
            }
        _save_prefilled_fields_for_user(connection, target, options, user_id, user_generation)


def _commit_application(
    node_id, account_id, operation_id, plan_ref, item_refs, kind, staged=None
):
    now = utc_now_iso()
    with closing(get_connection()) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        prepared = _prepare_application(connection, node_id, account_id, operation_id, plan_ref, item_refs, kind)
        if "receipt" in prepared:
            return prepared["receipt"]
        request_hash, context, selected = (prepared[key] for key in ("requestHash", "context", "selected"))
        row = prepared["row"]
        if kind == "workbook":
            if not isinstance(staged, dict) or staged.get("requestHash") != request_hash:
                raise MemoryFillConflict("Excel 副本与当前填写请求不一致")
            if (
                row["lease_token"] != staged.get("leaseToken")
                or not row["lease_until"]
                or datetime.fromisoformat(row["lease_until"]) <= datetime.now(UTC)
            ):
                raise MemoryFillConflict("Excel 副本暂存已失效，请重试")
        current = prepared["target"]
        payload, metadata = current["payload"], current["memoryFillJson"]
        revision = current["draftRevision"] + 1
        receipt = {"operationId": operation_id, "status": "applied", "draftRevision": revision,
                   "fieldIds": sorted(item["fieldId"] for item in selected)}
        lineage = [{key: value for key, value in item.items() if key not in {"value", "targetItemRef"}}
                   | {"operationId": operation_id, "filledAt": now} for item in selected]
        from app.repositories.memory_flow_sessions import graph_relation_refs_for_memories
        relation_refs = graph_relation_refs_for_memories(
            account_id, sorted({item["memoryRef"] for item in selected}))
        for item in lineage:
            item["relationRefs"] = relation_refs
        if kind == "form":
            for item in selected:
                payload[item["answerKey"]] = item["value"]
            payload = normalize_form_answers(current["node"], payload, strict=False)
            metadata.update({item["fieldId"]: item for item in lineage})
        else:
            assert staged is not None
            connection.execute(
                """INSERT INTO student_uploaded_files
                   (id,node_instance_id,student_account_id,storage_key,original_name,content_type,
                    size_bytes,sha256,etag,created_at) VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (staged["fileId"], node_id, account_id, staged["storageKey"], staged["originalName"],
                 staged["contentType"], staged["sizeBytes"], staged["sha256"], staged["etag"], staged["createdAt"]),
            )
            payload["file"] = {"fileId": staged["fileId"], "name": staged["originalName"],
                               "size": staged["sizeBytes"], "type": staged["contentType"]}
            metadata["file"] = {"answerKey": "file", "fileId": staged["fileId"],
                                "fileSha256": staged["sha256"], "items": lineage}
            receipt.update(fileId=staged["fileId"], artifactRef=staged["fileId"], sha256=staged["sha256"])
        _write_filled_draft(connection, node_id, payload, metadata, revision, now)
        from app.repositories.memory_flow_event_outbox import enqueue_event
        identity = current["identity"]
        enqueue_event(connection, account_id=account_id,
            flow_instance_id=identity["instance_id"], node_instance_id=node_id,
            event_type="memory.prefill_applied", operation_id=operation_id, occurred_at=now,
            payload={
                "operationId": operation_id, "useKind": "prefill", "countsAsAcceptedUse": False,
                "memoryRefs": sorted({item["memoryRef"] for item in selected}),
                "memoryRevisions": {item["memoryRef"]: item["memoryRevision"] for item in selected},
                "sourceSessionRefs": sorted({ref for item in selected for ref in item.get("sourceRefs", [])}),
                "relationRefs": relation_refs,
                "fields": [_flow_event_field(item) for item in selected],
                "target": {"kind": "draft" if kind == "form" else "workbook",
                           "flowInstanceId": identity["instance_id"], "nodeInstanceId": node_id,
                           "draftRevision": revision,
                           **({"fileSha256": staged["sha256"]} if kind == "workbook" else {})},
            })
        connection.execute(
            """UPDATE memory_fill_operations SET status='applied',preview_json=NULL,receipt_json=?,
               updated_at=?,lease_token=NULL,lease_until=NULL WHERE id=?""",
            (memory_queries.canonical({**receipt, "requestHash": request_hash}).decode(), now, row["id"]),
        )
        connection.execute("UPDATE node_instances SET status='draft' WHERE id=?", (node_id,))
    context.update(status="applied", resolutions={}, fillPlan=None)
    current_state().put(prepared["contextKey"], context)
    return receipt


@command
def apply_memory_fill_patch(node_instance_id: str, account_id: int, operation_id: str,
                            fill_plan_ref: str, item_refs: list[str]) -> dict:
    return _commit_application(node_instance_id, account_id, operation_id, fill_plan_ref, item_refs, "form")


def _commit_application_user(node_id: str, user_id: str, user_generation: str,
                             operation_id: str, plan_ref: str, item_refs: list[str],
                             kind: str, staged: dict | None = None) -> dict:
    now = utc_now_iso()
    old_storage_keys: list[str] = []
    with closing(get_connection()) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        prepared = _prepare_application_user(
            connection, node_id, user_id, user_generation, operation_id, plan_ref, item_refs, kind,
        )
        if "receipt" in prepared:
            return prepared["receipt"]
        request_hash, context, selected = (prepared[key] for key in ("requestHash", "context", "selected"))
        row = prepared["row"]
        if kind == "workbook":
            if not isinstance(staged, dict) or staged.get("requestHash") != request_hash:
                raise MemoryFillConflict("Excel 副本与当前填写请求不一致")
            if (row["lease_token"] != staged.get("leaseToken") or not row["lease_until"]
                    or datetime.fromisoformat(row["lease_until"]) <= datetime.now(UTC)):
                raise MemoryFillConflict("Excel 副本暂存已失效，请重试")
        current = prepared["target"]
        payload, metadata = current["payload"], current["memoryFillJson"]
        revision = current["draftRevision"] + 1
        receipt = {"operationId": operation_id, "status": "applied", "draftRevision": revision,
                   "fieldIds": sorted(item["fieldId"] for item in selected)}
        lineage = [{key: value for key, value in item.items() if key not in {"value", "targetItemRef"}}
                   | {"operationId": operation_id, "filledAt": now} for item in selected]
        from app.repositories.memory_flow_sessions import graph_relation_refs_for_user
        relation_refs = graph_relation_refs_for_user(
            user_id, user_generation, sorted({item["memoryRef"] for item in selected})
        )
        for item in lineage:
            item["relationRefs"] = relation_refs
        if kind == "form":
            for item in selected:
                payload[item["answerKey"]] = item["value"]
            payload = normalize_form_answers(current["node"], payload, strict=False)
            metadata.update({item["fieldId"]: item for item in lineage})
        else:
            if not isinstance(staged, dict):
                raise MemoryFillConflict("Excel 副本暂存无效")
            old_rows = connection.execute(
                """SELECT storage_key FROM receiver_uploaded_files
                   WHERE node_instance_id=? AND receiver_user_id=? AND receiver_user_generation=?
                     AND submission_id IS NULL""",
                (node_id, user_id, user_generation),
            ).fetchall()
            old_storage_keys = [row["storage_key"] for row in old_rows]
            connection.execute(
                """DELETE FROM receiver_uploaded_files
                   WHERE node_instance_id=? AND receiver_user_id=? AND receiver_user_generation=?
                     AND submission_id IS NULL""",
                (node_id, user_id, user_generation),
            )
            connection.execute(
                """INSERT INTO receiver_uploaded_files
                   (id,node_instance_id,receiver_user_id,receiver_user_generation,storage_key,
                    original_name,content_type,size_bytes,sha256,etag,created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (staged["fileId"], node_id, user_id, user_generation, staged["storageKey"],
                 staged["originalName"], staged["contentType"], staged["sizeBytes"],
                 staged["sha256"], staged.get("etag", ""), staged["createdAt"]),
            )
            payload["file"] = {"fileId": staged["fileId"], "name": staged["originalName"],
                               "size": staged["sizeBytes"], "type": staged["contentType"]}
            metadata["file"] = {"answerKey": "file", "fileId": staged["fileId"],
                                "fileSha256": staged["sha256"], "items": lineage}
            receipt.update(fileId=staged["fileId"], artifactRef=staged["fileId"], sha256=staged["sha256"])
        _write_filled_draft(connection, node_id, payload, metadata, revision, now)
        from app.repositories.memory_flow_event_outbox import enqueue_event_for_user
        identity = current["identity"]
        event_id = enqueue_event_for_user(
            connection, user_id=user_id, user_generation=user_generation,
            flow_instance_id=identity["instance_id"], node_instance_id=node_id,
            event_type="memory.prefill_applied", operation_id=operation_id, occurred_at=now,
            assignment_revision=identity.get("assignment_revision"),
            payload={
                "operationId": operation_id, "useKind": "prefill", "countsAsAcceptedUse": False,
                "memoryRefs": sorted({item["memoryRef"] for item in selected}),
                "memoryRevisions": {item["memoryRef"]: item["memoryRevision"] for item in selected},
                "sourceSessionRefs": sorted({ref for item in selected for ref in item.get("sourceRefs", [])}),
                "relationRefs": relation_refs, "fields": [_flow_event_field(item) for item in selected],
                "target": {"kind": "draft" if kind == "form" else "workbook",
                           "flowInstanceId": identity["instance_id"], "nodeInstanceId": node_id,
                           "draftRevision": revision,
                           **({"fileSha256": staged["sha256"]} if kind == "workbook" else {})},
            },
        )
        if event_id is None:
            raise MemoryFillConflict("任务分配已变化，请重新获取填写参考")
        connection.execute(
            """UPDATE memory_fill_operations SET status='applied',preview_json=NULL,receipt_json=?,
               updated_at=?,lease_token=NULL,lease_until=NULL WHERE id=?
                 AND student_account_id IS NULL AND user_id=? AND user_generation=?""",
            (memory_queries.canonical({**receipt, "requestHash": request_hash}).decode(), now,
             row["id"], user_id, user_generation),
        )
        connection.execute("UPDATE node_instances SET status='draft' WHERE id=?", (node_id,))
    if old_storage_keys:
        from app.services.object_storage import get_object_storage
        for key in old_storage_keys:
            try:
                if key != staged.get("storageKey") if staged else True:
                    get_object_storage().delete_object(key)
            except Exception:
                pass
    context.update(status="applied", resolutions={}, fillPlan=None)
    current_state().put(prepared["contextKey"], context)
    return receipt


@command
def apply_memory_fill_workbook_user(node_instance_id: str, user_id: str, user_generation: str,
                                         operation_id: str, fill_plan_ref: str,
                                         item_refs: list[str], staged: dict) -> dict:
    return _commit_application_user(
        node_instance_id, user_id, user_generation, operation_id, fill_plan_ref, item_refs,
        "workbook", staged,
    )


@command
def apply_memory_fill_patch_user(node_instance_id: str, user_id: str, user_generation: str,
                                 operation_id: str, fill_plan_ref: str, item_refs: list[str]) -> dict:
    from app.repositories.users import resolve_user_subject
    from app.repositories.memory_flow_event_outbox import enqueue_event_for_user
    from app.repositories.memory_flow_sessions import graph_relation_refs_for_user

    subject = resolve_user_subject(user_id, user_generation)["subjectKey"]
    if (not _REF.fullmatch(fill_plan_ref) or not 1 <= len(item_refs) <= MAX_FILL_FIELDS
            or len(set(item_refs)) != len(item_refs)
            or any(not isinstance(item, str) or not _REF.fullmatch(item) for item in item_refs)):
        raise ValueError("请选择有效的填写项目")
    request_hash = memory_queries.digest([subject, node_instance_id, operation_id, "form",
                                         fill_plan_ref, sorted(item_refs)])
    now = utc_now_iso()
    with closing(get_connection()) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            """SELECT * FROM memory_fill_operations
               WHERE node_instance_id=? AND student_account_id IS NULL
                 AND user_id=? AND user_generation=? AND operation_id=? AND operation_kind='form'""",
            (node_instance_id, user_id, user_generation, operation_id),
        ).fetchone()
        if row is None:
            raise MemoryFillAccessError("填写作业不存在")
        if row["status"] == "applied":
            receipt = json.loads(row["receipt_json"] or "{}")
            if receipt.get("requestHash") != request_hash:
                raise MemoryFillConflict("填写操作编号已用于其他选择")
            receipt.pop("requestHash", None)
            return receipt
        if row["status"] != "ready" or row["expires_at"] <= now:
            raise MemoryFillConflict("填写预览已结束，请重新生成")
        preview = _json_object(row["preview_json"])
        if preview.get("fillPlanRef") != fill_plan_ref:
            raise MemoryFillConflict("填写预览已变化，请重新生成")
        operation = current_state().get(f"subjects/{subject}/memoryAgent/fillOperations/{operation_id}")
        context = current_state().get(_memory_scope_key(subject, row["id"]))
        if (not isinstance(context, dict) or operation is None
                or context.get("status") != "ready"
                or context.get("fillPlan", {}).get("fillPlanRef") != fill_plan_ref):
            raise MemoryFillConflict("填写预览已变化，请重新生成")
        target = _verify_current_target(context, connection)
        selected = list(_revalidate_items(context, item_refs, target, connection).values())
        payload, metadata = target["payload"], target["memoryFillJson"]
        revision = target["draftRevision"] + 1
        lineage = []
        for item in selected:
            payload[item["answerKey"]] = item["value"]
            field = context["fieldRefs"][item["targetItemRef"]]
            lineage.append({
                "fieldId": field["fieldId"], "answerKey": field.get("answerKey"),
                "fieldLabel": field["fieldLabel"], "memoryRef": item["memoryRef"],
                "memoryRevision": item["memoryRevision"], "memoryStatus": item["memoryStatus"],
                "validFrom": item.get("validFrom"), "validUntil": item.get("validUntil"),
                "sourceRefs": item.get("sourceRefs", []), "sourceVersions": item.get("sourceVersions", []),
                "sourceDescription": item["sourceDescription"], "valueHash": item["valueHash"],
                "operationId": operation_id, "filledAt": now,
            })
        payload = normalize_form_answers(target["node"], payload, strict=False)
        memory_refs = sorted({item["memoryRef"] for item in selected})
        relation_refs = graph_relation_refs_for_user(user_id, user_generation, memory_refs)
        for item in lineage:
            item["relationRefs"] = relation_refs
            metadata[item["fieldId"]] = item
        _write_filled_draft(connection, node_instance_id, payload, metadata, revision, now)
        event_id = enqueue_event_for_user(
            connection, user_id=user_id, user_generation=user_generation,
            flow_instance_id=target["identity"]["instance_id"], node_instance_id=node_instance_id,
            event_type="memory.prefill_applied", operation_id=operation_id, occurred_at=now,
            assignment_revision=target["identity"].get("assignment_revision"),
            payload={
                "operationId": operation_id, "useKind": "prefill", "countsAsAcceptedUse": False,
                "memoryRefs": memory_refs,
                "memoryRevisions": {item["memoryRef"]: item["memoryRevision"] for item in selected},
                "sourceSessionRefs": sorted({ref for item in selected for ref in item.get("sourceRefs", [])}),
                "relationRefs": relation_refs, "fields": [_flow_event_field(item) for item in selected],
                "target": {"kind": "draft", "flowInstanceId": target["identity"]["instance_id"],
                           "nodeInstanceId": node_instance_id, "draftRevision": revision},
            },
        )
        if event_id is None:
            raise MemoryFillConflict("任务分配已变化，请重新获取填写参考")
        receipt = {"operationId": operation_id, "status": "applied", "draftRevision": revision,
                   "fieldIds": sorted(item["fieldId"] for item in selected), "requestHash": request_hash}
        connection.execute(
            """UPDATE memory_fill_operations SET status='applied',preview_json=NULL,receipt_json=?,
               updated_at=?,lease_token=NULL,lease_until=NULL WHERE id=? AND user_id=? AND user_generation=?""",
            (memory_queries.canonical(receipt).decode(), now, row["id"], user_id, user_generation),
        )
        connection.execute("UPDATE node_instances SET status='draft' WHERE id=?", (node_instance_id,))
    context.update(status="applied", resolutions={}, fillPlan=None)
    current_state().put(_memory_scope_key(subject, row["id"]), context)
    receipt.pop("requestHash", None)
    return receipt


@command
def prepare_workbook_fill(node_instance_id: str, account_id: int, operation_id: str,
                          fill_plan_ref: str, item_refs: list[str]) -> dict:
    now = datetime.now(UTC)
    lease_token = uuid.uuid4().hex
    with closing(get_connection()) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        prepared = _prepare_application(connection, node_instance_id, account_id, operation_id, fill_plan_ref,
                                        item_refs, "workbook")
        if "receipt" in prepared:
            return prepared
        row = prepared["row"]
        if row["lease_token"] and row["lease_until"] and (
            datetime.fromisoformat(row["lease_until"]) > now
        ):
            raise MemoryFillConflict("Excel 副本正在生成，请稍后重试")
        if row["expires_at"] <= now.isoformat():
            raise MemoryFillConflict("填写预览已过期，请重新生成")
        lease_until = min(
            now + WORKBOOK_STAGE_TTL,
            datetime.fromisoformat(row["expires_at"]),
        ).isoformat()
        connection.execute(
            "UPDATE memory_fill_operations SET lease_token=?,lease_until=?,updated_at=? WHERE id=?",
            (lease_token, lease_until, now.isoformat(), row["id"]),
        )
    return {"target": prepared["target"]["workbook"], "requestHash": prepared["requestHash"],
            "selected": [{"fieldId": item["fieldId"], "value": item["value"]} for item in prepared["selected"]],
            "leaseToken": lease_token}


@command
def finalize_workbook_fill(node_instance_id: str, account_id: int, operation_id: str,
                           fill_plan_ref: str, item_refs: list[str], staged: dict) -> dict:
    return _commit_application(node_instance_id, account_id, operation_id, fill_plan_ref, item_refs, "workbook", staged)


@command
def prepare_workbook_fill_user(node_instance_id: str, user_id: str, user_generation: str,
                               operation_id: str, fill_plan_ref: str, item_refs: list[str]) -> dict:
    now = datetime.now(UTC)
    lease_token = uuid.uuid4().hex
    with closing(get_connection()) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        prepared = _prepare_application_user(
            connection, node_instance_id, user_id, user_generation, operation_id,
            fill_plan_ref, item_refs, "workbook",
        )
        if "receipt" in prepared:
            return prepared
        row = prepared["row"]
        if row["lease_token"] and row["lease_until"] and datetime.fromisoformat(row["lease_until"]) > now:
            raise MemoryFillConflict("Excel 副本正在生成，请稍后重试")
        if row["expires_at"] <= now.isoformat():
            raise MemoryFillConflict("填写预览已过期，请重新生成")
        lease_until = min(now + WORKBOOK_STAGE_TTL, datetime.fromisoformat(row["expires_at"])).isoformat()
        connection.execute(
            "UPDATE memory_fill_operations SET lease_token=?,lease_until=?,updated_at=? WHERE id=?",
            (lease_token, lease_until, now.isoformat(), row["id"]),
        )
    return {"target": prepared["target"]["workbook"], "requestHash": prepared["requestHash"],
            "selected": [{"fieldId": item["fieldId"], "value": item["value"]} for item in prepared["selected"]],
            "leaseToken": lease_token}


@command
def finalize_workbook_fill_user(node_instance_id: str, user_id: str, user_generation: str,
                                  operation_id: str, fill_plan_ref: str, item_refs: list[str],
                                  staged: dict) -> dict:
    return _commit_application_user(
        node_instance_id, user_id, user_generation, operation_id, fill_plan_ref, item_refs,
        "workbook", staged,
    )


@command
def claim_workbook_stage_cleanup_user(node_instance_id: str, user_id: str, user_generation: str,
                                        operation_id: str, request_hash: str, lease_token: str,
                                        storage_key: str, file_id: str) -> str | None:
    cleanup_token = f"cleanup:{lease_token}"
    with closing(get_connection()) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            """SELECT id,status,receipt_json,lease_token,expires_at FROM memory_fill_operations
               WHERE node_instance_id=? AND student_account_id IS NULL AND user_id=?
                 AND user_generation=? AND operation_id=? AND operation_kind='workbook'""",
            (node_instance_id, user_id, user_generation, operation_id),
        ).fetchone()
        if row is None or row["status"] == "applied":
            return None
        if row["lease_token"] not in {lease_token, cleanup_token} and row["status"] not in {"cancelled", "expired"}:
            return None
        receipt = _json_object(row["receipt_json"])
        if receipt.get("requestHash") == request_hash and receipt.get("fileId") == file_id:
            return None
        referenced = connection.execute(
            """SELECT 1 FROM receiver_uploaded_files WHERE storage_key=? OR id=? LIMIT 1""",
            (storage_key, file_id),
        ).fetchone()
        if referenced is not None:
            return None
        connection.execute(
            "UPDATE memory_fill_operations SET lease_token=?,lease_until=?,updated_at=? WHERE id=?",
            (cleanup_token, row["expires_at"], utc_now_iso(), row["id"]),
        )
    return cleanup_token


@command
def release_workbook_stage_cleanup_user(node_instance_id: str, user_id: str, user_generation: str,
                                          operation_id: str, cleanup_token: str) -> bool:
    with closing(get_connection()) as connection, connection:
        cursor = connection.execute(
            """UPDATE memory_fill_operations SET lease_token=NULL,lease_until=NULL,updated_at=?
               WHERE node_instance_id=? AND student_account_id IS NULL AND user_id=?
                 AND user_generation=? AND operation_id=? AND operation_kind='workbook'
                 AND lease_token=?""",
            (utc_now_iso(), node_instance_id, user_id, user_generation, operation_id, cleanup_token),
        )
    return cursor.rowcount == 1


@command
def claim_workbook_stage_cleanup(node_instance_id: str, account_id: int, operation_id: str,
                                 request_hash: str, lease_token: str,
                                 storage_key: str, file_id: str) -> str | None:
    """Fence a failed workbook stage before its unreferenced OSS object is removed."""
    cleanup_token = f"cleanup:{lease_token}"
    with closing(get_connection()) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            """SELECT id,status,receipt_json,lease_token,expires_at
               FROM memory_fill_operations WHERE node_instance_id=? AND student_account_id=?
                 AND operation_id=? AND operation_kind='workbook'""",
            (node_instance_id, account_id, operation_id),
        ).fetchone()
        if row is None or row["status"] == "applied":
            return None
        if row["lease_token"] not in {lease_token, cleanup_token} and row["status"] not in {
            "cancelled", "expired",
        }:
            return None
        receipt = _json_object(row["receipt_json"])
        if receipt.get("requestHash") == request_hash and receipt.get("fileId") == file_id:
            return None
        referenced = connection.execute(
            """SELECT 1 FROM student_uploaded_files WHERE storage_key=? OR id=? LIMIT 1""",
            (storage_key, file_id),
        ).fetchone()
        if referenced is not None:
            return None
        connection.execute(
            """UPDATE memory_fill_operations SET lease_token=?,lease_until=?,updated_at=?
               WHERE id=?""",
            (cleanup_token, row["expires_at"], utc_now_iso(), row["id"]),
        )
    return cleanup_token


@command
def release_workbook_stage_cleanup(node_instance_id: str, account_id: int, operation_id: str,
                                   cleanup_token: str) -> bool:
    with closing(get_connection()) as connection, connection:
        cursor = connection.execute(
            """UPDATE memory_fill_operations SET lease_token=NULL,lease_until=NULL,updated_at=?
               WHERE node_instance_id=? AND student_account_id=? AND operation_id=?
                 AND operation_kind='workbook' AND lease_token=?""",
            (utc_now_iso(), node_instance_id, account_id, operation_id, cleanup_token),
        )
    return cursor.rowcount == 1

