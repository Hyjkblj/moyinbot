"""Academic workflow execution for recipients bound to a unified user."""
import json
from uuid import uuid4

from app.domain.answer_sheet import grade_answer_sheet, normalize_answer_sheet_submission
from app.domain.answer_sheet_context import capture_context
from app.domain.excel_memory import automatic_excel
from app.domain.file_review_steps import apply_legacy_review_steps_to_config, structured_steps
from app.domain.form_fields import FormAnswerValidationError, normalize_form_answers
from app.domain.task_access import TaskError, may_show_publisher_result
from app.domain.workflow import confirmation_requires_scans
from app.domain.workflow_capabilities import capability_diagnostics
from app.domain.workflow_runtime import pending_node_status, validate_confirmation_scan_filenames
from app.repositories import receiver_files
from app.repositories.answer_sheet_grades import answer_sheet_condition_form_values
from app.repositories.answer_sheet_keys import get_version_answer_key
from app.repositories.branch_state import resolve_routes, sync_branch_states
from app.repositories.flow_files import (
    FileContextError,
    attach_uploaded_file,
    attach_uploaded_files,
    get_pending_scans_for_submit,
)
from app.repositories.flow_runtime_state import (
    advance_downstream,
    complete_flow_if_ready,
    effective_deadline,
    initialize_node_instances,
    version_config,
)
from app.repositories.flow_templates import get_version_template_original_name
from app.repositories.private_tasks import record_task_event, task_transaction
from app.services.security import utc_now_iso
from app.services.task_sequence_capture import capture_unified_task_operation

ASSIGNMENTS = """
    FROM flow_roster_entries r
    JOIN flows f ON f.id=r.flow_id
    JOIN flow_versions v ON v.flow_id=f.id AND v.status='published'
    LEFT JOIN flow_instances i ON i.flow_version_id=v.id AND i.assignment_id=r.id
        AND i.receiver_user_id=r.receiver_user_id AND i.receiver_user_generation=r.receiver_user_generation
    WHERE f.kind='normal' AND f.status='published'
      AND r.binding_state='bound' AND r.status='active'
      AND r.receiver_user_id=? AND r.receiver_user_generation=?
"""


def pair(user):
    return user["userId"], user["userGeneration"]


def assignments(user):
    with task_transaction(user) as db:
        return [dict(row) for row in db.execute(
            """SELECT f.id AS flowId, f.name, i.id AS instanceId, r.assignment_revision AS assignmentRevision, v.published_at AS publishedAt,
                      i.last_active_at AS lastActiveAt, COALESCE(i.status, 'not_started') AS status"""
            + ASSIGNMENTS + """
            AND v.id=(SELECT id FROM flow_versions WHERE flow_id=f.id AND status='published'
                      ORDER BY version_no DESC LIMIT 1)
            ORDER BY v.published_at DESC, f.id""", pair(user))]


def instances(user):
    """Keep authorized instances from every published version available."""
    with task_transaction(user) as db:
        return [dict(row) for row in db.execute(
            """SELECT i.id,f.id AS flowId,f.name,i.status,i.last_active_at AS lastActiveAt"""
            + ASSIGNMENTS + """
            AND i.id IS NOT NULL
            AND NOT EXISTS(SELECT 1 FROM flow_preview_sessions p WHERE p.flow_instance_id=i.id)
            ORDER BY i.last_active_at DESC,i.id""", pair(user))]


def unsupported_capability_diagnostics(config):
    """Return actionable gaps in the current unified executor's handlers."""
    config = apply_legacy_review_steps_to_config(config)
    diagnostics = capability_diagnostics(config, enabled_processors={"answer_sheet"})
    if not isinstance(config, dict) or not isinstance(config.get("nodes"), list):
        return diagnostics

    def add_feature(node_id, node_type, feature, processor):
        diagnostics.append({
            "nodeId": str(node_id),
            "nodeType": str(node_type),
            "feature": feature,
            "processor": processor,
            "reason": "missing_processor",
        })

    for node in config["nodes"]:
        if not isinstance(node, dict):
            continue
        node_id = str(node.get("id", "unknown"))
        kind = node.get("kind")
        review_steps = node.get("fileReviewSteps")
        if node.get("scanAuditEnabled") is True and not review_steps:
            add_feature(node_id, kind, "scan_audit", "scan_audit")
        # Template, reference, content and announcement assets are resolved from the
        # published version snapshot by the unified receiver routes.
        if node.get("autoApprove") is False or node.get("manualReview") is True:
            if not (kind in {"file", "confirmation"} and review_steps):
                add_feature(node_id, kind, "manual_review", "review_assignment")
        if node.get("auditScriptId") and not review_steps:
            add_feature(node_id, kind, "audit_script", "audit_script")
    return diagnostics


def unsupported_capabilities(config):
    """Return a compact list for callers that need a readable summary."""
    return [
        f"node:{item['nodeId']}:{item['nodeType']}:{item.get('feature') or item['reason']}"
        for item in unsupported_capability_diagnostics(config)
    ]


def require_supported(config):
    diagnostics = unsupported_capability_diagnostics(config)
    if diagnostics:
        summary = ",".join(
            f"{item['nodeId']}({item['nodeType']})/{item.get('processor') or item['reason']}"
            for item in diagnostics[:20]
        )
        raise TaskError(
            422,
            "UNSUPPORTED_CAPABILITY",
            "统一办理缺少节点处理器：" + summary,
            diagnostics=diagnostics,
        )


@capture_unified_task_operation
def enter(user, flow_id):
    with task_transaction(user, write=True) as db:
        target = db.execute(
            "SELECT v.id AS version_id, r.id AS roster_id, r.assignment_revision AS assignment_revision, i.id AS instance_id" + ASSIGNMENTS
            + " AND f.id=? ORDER BY v.version_no DESC LIMIT 1", (*pair(user), flow_id),
        ).fetchone()
        if target is None:
            raise KeyError(flow_id)
        config = apply_legacy_review_steps_to_config(version_config(db, target["version_id"]))
        require_supported(config)
        if target["instance_id"]:
            return target["instance_id"]
        instance_id, now = str(uuid4()), utc_now_iso()
        db.execute(
            """INSERT INTO flow_instances
               (id, flow_version_id, assignment_id, student_account_id, receiver_user_id,
                receiver_user_generation, started_at, last_active_at)
               VALUES (?, ?, ?,
                 (SELECT id FROM student_accounts
                    WHERE user_id=? AND user_generation=? AND account_kind='normal'
                    ORDER BY id LIMIT 1),
                 ?, ?, ?, ?)""",
            (instance_id, target["version_id"], target["roster_id"], *pair(user), *pair(user), now, now),
        )
        initialize_node_instances(db, instance_id, target["version_id"], config, now)
        student = db.execute(
            "SELECT student_account_id,receiver_user_id,receiver_user_generation FROM flow_instances WHERE id=?", (instance_id,),
        ).fetchone()
        if student is not None:
            from app.repositories.memory_prefill_jobs import enqueue_available, enqueue_available_user

            if student["student_account_id"] is not None:
                enqueue_available(db, instance_id, int(student["student_account_id"]), config)
            elif student["receiver_user_id"] and student["receiver_user_generation"]:
                enqueue_available_user(
                    db, instance_id, student["receiver_user_id"], student["receiver_user_generation"], config,
                )
        return instance_id


@capture_unified_task_operation
def write_node(user, node_id, payload, expected_revision, *, operation=None):
    with task_transaction(user, write=True) as db:
        row = db.execute(
            "SELECT i.id AS instance_id, i.student_account_id, v.id AS version_id, v.flow_id AS flow_id, r.assignment_revision AS assignment_revision" + ASSIGNMENTS
            + " AND EXISTS(SELECT 1 FROM node_instances WHERE id=? AND flow_instance_id=i.id)",
            (*pair(user), node_id),
        ).fetchone()
        if row is None:
            raise KeyError(node_id)
        draft_lineage_row = db.execute(
            "SELECT memory_fill_json FROM node_drafts WHERE node_instance_id=?", (node_id,),
        ).fetchone()
        draft_lineage = json.loads(draft_lineage_row["memory_fill_json"] or "{}") if draft_lineage_row else {}
        config = apply_legacy_review_steps_to_config(version_config(db, row["version_id"]))
        require_supported(config)
        instance_id = row["instance_id"]
        sync_branch_states(db, instance_id, config)
        state = db.execute("SELECT * FROM node_instances WHERE id=?", (node_id,)).fetchone()
        node = next(node for node in config["nodes"] if node["id"] == state["node_key"])
        from app.domain.memory_consistency import compile_consistency
        consistency = compile_consistency(node) if operation is not None else None
        consistency_applicable = bool(consistency and node["kind"] == "form")
        configured_review_steps = node.get("fileReviewSteps") if isinstance(node.get("fileReviewSteps"), list) else None
        preserve_reviews = bool(consistency and consistency.get("schemaVersion") == 3)
        review_steps = configured_review_steps if not consistency or preserve_reviews else None
        structured_review = bool(review_steps and structured_steps(node))
        uploaded_scans: list[dict] = []
        deadline = effective_deadline(db, instance_id, row["version_id"], state["node_key"])
        _, _, ready = resolve_routes(db, instance_id, config)
        status = pending_node_status(state["node_key"] in ready, node.get("startAt"), deadline, kind=node["kind"])
        if operation is not None and status == "expired":
            raise TaskError(422, "NODE_EXPIRED", "节点已超过截止时间")
        approved_resubmission = (
            state["status"] == "approved" and node["kind"] in {"form", "answer_sheet"}
        )
        try:
            if node["kind"] == "form":
                payload = normalize_form_answers(node, payload, strict=operation is not None)
            elif node["kind"] == "answer_sheet":
                payload = normalize_answer_sheet_submission(
                    node, payload, strict=operation is not None,
                    form_values=answer_sheet_condition_form_values(db, instance_id, config),
                )
            elif node["kind"] == "branch":
                from app.domain.workflow_runtime import validate_submission

                if operation is not None:
                    validate_submission(node, payload)
                else:
                    branch_id = payload.get("branchId")
                    valid_ids = {option["id"] for option in node.get("branches", [])}
                    if set(payload) - {"branchId"} or (branch_id is not None and branch_id not in valid_ids):
                        raise ValueError("请选择一个有效分支后再提交")
            elif node["kind"] == "file":
                file_value = payload.get("file")
                if file_value is not None and not isinstance(file_value, dict):
                    raise ValueError("文件信息无效")
            elif node["kind"] == "or_gate":
                from app.domain.workflow_runtime import validate_submission

                validate_submission(node, payload)
            elif node["kind"] == "announcement":
                if set(payload) - {"confirmed"} or (
                    "confirmed" in payload and type(payload["confirmed"]) is not bool
                ):
                    raise ValueError("公告节点只接受阅读确认")
            else:
                confirmed = payload.get("confirmed")
                if set(payload) - {"confirmed"} or (confirmed is not None and type(confirmed) is not bool):
                    raise ValueError("当前节点只接受确认操作")
        except FormAnswerValidationError as exc:
            raise TaskError(422, "INVALID_SUBMISSION", "表单内容未通过校验", diagnostics=[
                {"fieldId": field, "reason": message} for field, message in exc.field_errors.items()
            ]) from exc
        except ValueError as exc:
            raise TaskError(422, "INVALID_SUBMISSION", str(exc)) from exc
        if operation is not None:
            if node["kind"] in {"confirmation", "announcement"} and payload.get("confirmed") is False:
                raise TaskError(422, "INVALID_SUBMISSION", "请确认后再提交")
            if node["kind"] in {"confirmation", "announcement"}:
                payload = {"confirmed": True}
            if node["kind"] == "confirmation" and confirmation_requires_scans(node):
                duplicate = db.execute(
                    "SELECT payload_snapshot FROM node_submissions WHERE node_instance_id=? AND idempotency_key=?",
                    (node_id, operation),
                ).fetchone()
                if duplicate:
                    return instance_id
                if row["student_account_id"] is None:
                    uploaded_scans = receiver_files.get_receiver_pending_scans_for_submit(
                        db, node_id, str(user["userId"]), str(user["userGeneration"]),
                    )
                else:
                    uploaded_scans = get_pending_scans_for_submit(
                        db, node_id, int(row["student_account_id"]),
                    )
                if not uploaded_scans:
                    raise TaskError(422, "FILE_REQUIRED", "请先上传扫描件")
                template_filename = get_version_template_original_name(
                    db, row["version_id"], node["id"],
                )
                try:
                    validate_confirmation_scan_filenames(
                        [str(item["original_name"]) for item in uploaded_scans],
                        template_filename,
                    )
                except ValueError as exc:
                    raise TaskError(409, "INVALID_SUBMISSION", str(exc)) from exc
                payload = {
                    "scans": [
                        {
                            "fileId": item["id"],
                            "name": item["original_name"],
                            "size": item["size_bytes"],
                            "type": item["content_type"],
                            "pageCount": item["page_count"],
                            "order": item["display_order"],
                        }
                        for item in uploaded_scans
                    ],
                }
            if node["kind"] == "file":
                file_value = payload.get("file")
                file_id = file_value.get("fileId") if isinstance(file_value, dict) else None
                if not file_id:
                    raise TaskError(422, "FILE_REQUIRED", "请先上传文件再提交")
                duplicate = db.execute(
                    "SELECT payload_snapshot FROM node_submissions WHERE node_instance_id=? AND idempotency_key=?",
                    (node_id, operation),
                ).fetchone()
                if duplicate:
                    previous = json.loads(duplicate["payload_snapshot"])
                    previous_file = previous.get("file") if isinstance(previous, dict) else None
                    if isinstance(previous_file, dict) and previous_file.get("fileId") == str(file_id):
                        return instance_id
                    raise TaskError(409, "IDEMPOTENCY_CONFLICT", "该提交编号已用于其他内容")
                if automatic_excel(config, node):
                    from app.repositories.excel_memory_jobs import submit_gate, submit_gate_receiver

                    if row["student_account_id"] is not None:
                        gate = submit_gate(
                            db, node_id, int(row["student_account_id"]), row["version_id"], node
                        )
                    else:
                        gate = submit_gate_receiver(
                            db, node_id, str(user["userId"]), str(user["userGeneration"]),
                            row["version_id"], node,
                        )
                    if gate:
                        raise TaskError(409, "EXCEL_SUBMISSION_GATE", gate)
                if row["student_account_id"] is None:
                    owned_file = receiver_files.get_receiver_uploaded_file_for_node(
                        db, str(file_id), node_id, str(user["userId"]), str(user["userGeneration"]),
                    )
                else:
                    owned_file = db.execute(
                        """SELECT id, original_name, content_type, size_bytes, sha256, etag
                           FROM student_uploaded_files
                           WHERE id=? AND node_instance_id=? AND submission_id IS NULL
                             AND student_account_id=(SELECT student_account_id FROM flow_instances WHERE id=?)""",
                        (str(file_id), node_id, instance_id),
                    ).fetchone()
                if owned_file is None:
                    raise TaskError(409, "FILE_NOT_AVAILABLE", "文件不存在、已提交或已失效")
                if consistency:
                    from app.domain.memory_consistency import should_run_consistency

                    consistency_applicable = should_run_consistency(node, [dict(owned_file)])["applicable"]
                from app.domain.workflow_runtime import validate_file_metadata

                try:
                    validate_file_metadata(node, owned_file["original_name"], owned_file["size_bytes"])
                except ValueError as exc:
                    raise TaskError(422, "INVALID_SUBMISSION", str(exc)) from exc
                # Freeze server-owned metadata into the submission. Client
                # supplied names, sizes and hashes are never trusted as the
                # attachment snapshot.
                payload["file"] = {
                    "fileId": owned_file["id"],
                    "name": owned_file["original_name"],
                    "contentType": owned_file["content_type"],
                    "size": owned_file["size_bytes"],
                    "byteSize": owned_file["size_bytes"],
                    "sha256": owned_file["sha256"],
                    "etag": owned_file["etag"],
                    "taskVersionId": row["version_id"],
                    "assignmentRevision": row["assignment_revision"],
                }
        snapshot = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        if operation is not None:
            if node["kind"] != "file":
                duplicate = db.execute(
                    "SELECT payload_snapshot FROM node_submissions WHERE node_instance_id=? AND idempotency_key=?",
                    (node_id, operation),
                ).fetchone()
                if duplicate:
                    # Visibility rules may prune different client fields on a
                    # replay; the original attempt is authoritative.
                    if node["kind"] == "answer_sheet":
                        return instance_id
                    if json.loads(duplicate["payload_snapshot"]) != payload:
                        raise TaskError(409, "IDEMPOTENCY_CONFLICT", "该提交编号已用于其他内容")
                    return instance_id
        if operation is not None and node["kind"] == "answer_sheet":
            form_values = answer_sheet_condition_form_values(db, instance_id, config)
            context = capture_context(node, payload.get("answers", {}), form_values)
            grade_answer_sheet(
                node,
                get_version_answer_key(db, row["version_id"], node["id"])["gradingKey"],
                payload,
                form_values=form_values,
                context=context,
            )
        if (
            status != "available"
            or (state["status"] not in {"available", "draft", "locked", "scheduled", "expired", "rejected"}
                and not approved_resubmission)
            or (state["status"] == "audit_error" and node["kind"] not in {"file", "confirmation"})
        ):
            raise TaskError(409, "NODE_NOT_EDITABLE", "当前节点不可提交或保存")
        draft = db.execute("SELECT revision FROM node_drafts WHERE node_instance_id=?", (node_id,)).fetchone()
        revision = draft["revision"] if draft else 0
        if expected_revision is not None and expected_revision != revision:
            raise TaskError(409, "DRAFT_REVISION_CONFLICT", "草稿已更新，请刷新后重试")
        now = utc_now_iso()
        if operation is None:
            draft_context = (
                capture_context(
                    node, payload.get("answers", {}),
                    answer_sheet_condition_form_values(db, instance_id, config),
                )
                if node["kind"] == "answer_sheet" else {}
            )
            db.execute(
                """INSERT INTO node_drafts(node_instance_id,payload,revision,updated_at,answer_sheet_context_json) VALUES(?,?,?,?,?)
                   ON CONFLICT(node_instance_id) DO UPDATE SET
                     payload=excluded.payload, revision=excluded.revision, updated_at=excluded.updated_at,
                     answer_sheet_context_json=excluded.answer_sheet_context_json""",
                (node_id, snapshot, revision + 1, now, json.dumps(draft_context, ensure_ascii=False, sort_keys=True)),
            )
            if not approved_resubmission:
                db.execute("UPDATE node_instances SET status='draft' WHERE id=?", (node_id,))
        else:
            attempt = state["attempt_no"] + 1
            submission_id = str(uuid4())
            if consistency_applicable:
                submission_status = "reviewing"
            elif review_steps:
                submission_status = "reviewing"
            elif node["kind"] == "file" and "fileReviewSteps" in node:
                submission_status = "approved"
            else:
                submission_status = "approved" if node.get("autoApprove", True) else "reviewing"
            db.execute(
                """INSERT INTO node_submissions
                   (id,node_instance_id,attempt_no,idempotency_key,payload_snapshot,status,submitted_at,
                    acceptance_kind,result_disclosure_json)
                   VALUES (?,?,?,?,?,?,?,'self_submitted',?)""",
                (
                    submission_id, node_id, attempt, operation, snapshot, submission_status, now,
                    json.dumps({
                        "resultVisibility": node.get("resultVisibility"),
                        "taskVersionId": row["version_id"],
                    }, ensure_ascii=False, sort_keys=True),
                ),
            )
            if node["kind"] == "answer_sheet":
                context = capture_context(
                    node, payload.get("answers", {}),
                    answer_sheet_condition_form_values(db, instance_id, config),
                )
                db.execute(
                    "UPDATE node_submissions SET answer_sheet_context_json=? WHERE id=?",
                    (json.dumps(context, ensure_ascii=False, sort_keys=True), submission_id),
                )
            if draft_lineage and row["student_account_id"] is None:
                from app.repositories.flow_instances import _matching_memory_fill
                from app.repositories.memory_flow_event_outbox import enqueue_event_for_user
                from app.repositories.memory_flow_sessions import graph_relation_refs_for_user

                accepted = _matching_memory_fill(json.dumps(draft_lineage, ensure_ascii=False), payload)
                if accepted:
                    memory_refs = sorted({item["memoryRef"] for item in accepted.values()})
                    relation_refs = graph_relation_refs_for_user(
                        str(user["userId"]), str(user["userGeneration"]), memory_refs,
                    )
                    enqueue_event_for_user(
                        db, user_id=str(user["userId"]), user_generation=str(user["userGeneration"]),
                        flow_instance_id=instance_id, node_instance_id=node_id,
                        event_type="memory.reference_accepted", operation_id=operation,
                        occurred_at=now, assignment_revision=int(row["assignment_revision"]),
                        payload={
                            "operationId": operation, "useKind": "accepted", "countsAsAcceptedUse": True,
                            "memoryRefs": memory_refs,
                            "memoryRevisions": {item["memoryRef"]: item.get("memoryRevision", 1)
                                                for item in accepted.values()},
                            "sourceSessionRefs": sorted({ref for item in accepted.values()
                                                          for ref in item.get("sourceRefs", [])
                                                          if isinstance(ref, str)}),
                            "relationRefs": relation_refs,
                            "fields": [
                                {"fieldId": field_id, "valueHash": item["valueHash"],
                                 "memoryRef": item["memoryRef"],
                                 "memoryRevision": item.get("memoryRevision", 1),
                                 **({"sourceSessionRef": item["sourceRefs"][0]}
                                    if isinstance(item.get("sourceRefs"), list)
                                    and len(item["sourceRefs"]) == 1 else {})}
                                for field_id, item in accepted.items()
                            ],
                            "target": {"kind": "submission", "flowInstanceId": instance_id,
                                       "nodeInstanceId": node_id, "submissionId": submission_id,
                                       "attemptNo": attempt},
                        },
                    )
            if review_steps:
                db.execute(
                    "INSERT INTO audit_runs (submission_id, steps_json, status) VALUES (?, ?, 'active')",
                    (submission_id, json.dumps(review_steps, ensure_ascii=False, sort_keys=True)),
                )
                if structured_review:
                    from app.repositories.file_review_tasks import enqueue_steps

                    try:
                        enqueue_steps(db, submission_id, node, now)
                    except ValueError as exc:
                        raise TaskError(409, "AUDIT_UNAVAILABLE", str(exc)) from exc
                elif "ai" in review_steps and node.get("auditScriptId"):
                    from app.repositories.audit_jobs import create_audit_job
                    from app.repositories.audit_policies import (
                        AuditPolicyConflictError,
                        resolve_effective_audit_binding,
                    )
                    from app.services.audit_script_catalog import AuditScriptCatalogError
                    from app.services.audit_script_parameters import AuditScriptParameterError

                    try:
                        binding = resolve_effective_audit_binding(
                            db, str(row["flow_id"]), str(node["id"]),
                            str(node["auditScriptId"]), row["version_id"],
                        )
                    except (
                        AuditPolicyConflictError,
                        AuditScriptCatalogError,
                        AuditScriptParameterError,
                    ) as exc:
                        raise TaskError(409, "AUDIT_UNAVAILABLE", str(exc)) from exc
                    create_audit_job(
                        db,
                        submission_id=submission_id,
                        node_instance_id=node_id,
                        flow_id=str(row["flow_id"]),
                        node_key=str(node["id"]),
                        script_id=str(binding["scriptId"]),
                        script_generation=int(binding["scriptGeneration"]),
                        script_content_hash=str(binding["scriptContentHash"]),
                        policy_generation=int(binding["policyGeneration"]),
                        policy_hash=str(binding["policyHash"]),
                        script_params=dict(binding["params"]),
                        script_settings=dict(binding["settings"]),
                        now=now,
                    )
            if consistency_applicable:
                from app.repositories.memory_consistency import enqueue
                enqueue(db, submission_id=submission_id, node_instance_id=node_id,
                        flow_id=str(row["flow_id"]), node_key=str(node["id"]), now=now,
                        policy=consistency)
            db.execute("DELETE FROM node_drafts WHERE node_instance_id=?", (node_id,))
            db.execute(
                "UPDATE node_instances SET status=?,attempt_no=?,submitted_at=?,approved_at=? WHERE id=?",
                (submission_status, attempt, now, now if submission_status == "approved" else None, node_id),
            )
            if node["kind"] == "file":
                try:
                    if row["student_account_id"] is None:
                        receiver_files.attach_receiver_files(
                            db, [str(payload["file"]["fileId"])], submission_id,
                        )
                    else:
                        attach_uploaded_file(db, str(payload["file"]["fileId"]), submission_id)
                except (FileContextError, receiver_files.ReceiverFileError) as exc:
                    raise TaskError(409, "FILE_NOT_AVAILABLE", str(exc)) from exc
            if uploaded_scans:
                try:
                    if row["student_account_id"] is None:
                        receiver_files.attach_receiver_files(
                            db, [str(item["id"]) for item in uploaded_scans], submission_id,
                        )
                    else:
                        attach_uploaded_files(
                            db, [str(item["id"]) for item in uploaded_scans], submission_id,
                        )
                except (FileContextError, receiver_files.ReceiverFileError) as exc:
                    raise TaskError(409, "FILE_NOT_AVAILABLE", str(exc)) from exc
            if submission_status == "approved":
                advance_downstream(db, instance_id, row["version_id"], config)
                complete_flow_if_ready(db, instance_id, now)
            task = db.execute("SELECT * FROM flows WHERE id=(SELECT flow_id FROM flow_versions WHERE id=?)",
                              (row["version_id"],)).fetchone()
            assignment = db.execute("SELECT * FROM flow_roster_entries WHERE id=(SELECT assignment_id FROM flow_instances WHERE id=?)",
                                    (instance_id,)).fetchone()
            references = {
                "instanceId": instance_id,
                "nodeInstanceId": node_id,
                "submissionId": submission_id,
                "attemptNo": attempt,
                "sourceRevision": attempt,
                "acceptanceKind": "self_submitted",
            }
            if task is not None and assignment is not None:
                record_task_event(
                    db, user, pair(user), task, "task.submitted", operation=operation,
                    version_id=row["version_id"], now=now, assignment=assignment, **references,
                )
                status_row = db.execute("SELECT status FROM flow_instances WHERE id=?", (instance_id,)).fetchone()
                if status_row is not None and status_row["status"] == "completed":
                    record_task_event(
                        db, user, pair(user), task, "task.completed", operation=operation,
                        version_id=row["version_id"], now=now, assignment=assignment, **references,
                    )
                publisher = (task["publisher_user_id"], task["publisher_user_generation"])
                if publisher[0] and publisher[1] and publisher != pair(user):
                    publisher_refs = {
                        "operation": operation,
                        "version_id": row["version_id"],
                        "now": now,
                        "assignment": assignment,
                    }
                    if may_show_publisher_result(node):
                        publisher_refs.update(references)
                    record_task_event(
                        db, user, publisher, task, "task.submission_received", **publisher_refs,
                    )
        db.execute("UPDATE flow_instances SET last_active_at=? WHERE id=?", (now, instance_id))
        return instance_id
def withdraw_node(user, node_id, operation):
    with task_transaction(user, write=True) as db:
        row = db.execute("SELECT i.id AS instance_id, i.status AS instance_status, v.id AS version_id, f.id AS flow_id, n.status AS node_status, s.id AS submission_id FROM node_instances n JOIN flow_instances i ON i.id=n.flow_instance_id JOIN flow_versions v ON v.id=i.flow_version_id JOIN flows f ON f.id=v.flow_id LEFT JOIN node_submissions s ON s.node_instance_id=n.id AND s.attempt_no=n.attempt_no WHERE n.id=? AND i.receiver_user_id=? AND i.receiver_user_generation=?", (node_id, *pair(user))).fetchone()
        if row is None:
            raise KeyError(node_id)
        if row["instance_status"] == "completed" or row["node_status"] != "approved" or not row["submission_id"]:
            raise TaskError(409, "SUBMISSION_NOT_WITHDRAWABLE", "当前提交不可撤回")
        db.execute("UPDATE node_submissions SET status='cancelled' WHERE id=? AND status='approved'", (row["submission_id"],))
        db.execute("UPDATE node_instances SET status='available', submitted_at=NULL, approved_at=NULL WHERE id=?", (node_id,))
        task = db.execute("SELECT * FROM flows WHERE id=?", (row["flow_id"],)).fetchone()
        assignment = db.execute("SELECT * FROM flow_roster_entries WHERE id=(SELECT assignment_id FROM flow_instances WHERE id=?)", (row["instance_id"],)).fetchone()
        if task is not None and assignment is not None:
            record_task_event(db, user, pair(user), task, "task.submission_withdrawn", operation=operation, version_id=row["version_id"], now=utc_now_iso(), assignment=assignment, instanceId=row["instance_id"], nodeInstanceId=node_id, submissionId=row["submission_id"])
        return row["instance_id"]
