from app.services.task_sequence_capture import capture_task_operation, note_automatic_approval
from app.repositories.effective_files import effective_submission, effective_files
from app.repositories.review_timeline import review_timeline
import json
import hashlib
import math
import uuid
from datetime import UTC, datetime
from typing import Any

from app.repositories.branch_state import node_is_ready, resolve_routes
from app.core.database import get_connection
from app.repositories.flow_assets import get_node_template
from app.domain.answer_sheet import (
    normalize_answer_sheet_submission,
)
from app.domain.answer_sheet_context import capture_context
from app.domain.node_configuration import ANSWER_KEY
from app.domain.form_fields import normalize_form_answers
from app.domain.workflow import confirmation_requires_scans
from app.domain.workflow_runtime import (
    node_by_key,
    parse_datetime,
    pending_node_status,
    validate_confirmation_scan_filenames,
    validate_submission,
)
from app.repositories.audit_jobs import create_audit_job
from app.domain.memory_consistency import SCRIPT_ID as CONSISTENCY_SCRIPT_ID, compile_consistency, private_submission
from app.domain.excel_memory import automatic_excel
from app.domain.file_review_steps import structured_steps, step_kind
from app.repositories.manual_review_state import review_evidence
from app.repositories.branch_state import sync_branch_states
from app.repositories.audit_policies import (
    AuditPolicyConflictError,
    resolve_effective_audit_binding,
)
from app.repositories.answer_sheet_grades import (
    answer_sheet_condition_form_values,
    calculate_answer_sheet_grade,
    student_grade_view,
)
from app.repositories.answer_sheet_keys import get_version_answer_key
from app.repositories.flow_files import (
    FileContextError,
    attach_uploaded_file,
    attach_uploaded_files,
    get_pending_scans_for_submit,
    get_uploaded_file_for_node,
)
from app.repositories.flow_roster import assert_student_roster_access, student_roster_match_sql
from app.repositories.flow_templates import get_version_template_original_name
from app.repositories.flow_runtime_state import (
    initialize_node_instances,
    advance_downstream,
    complete_flow_if_ready,
    effective_deadline,
    is_preview_instance,
    version_config,
    version_deadlines,
)
from app.repositories.workflows import canonical_json
from app.services.audit_script_catalog import AuditScriptCatalogError
from app.services.audit_script_parameters import AuditScriptParameterError
from app.services.security import utc_now_iso


class RuntimeConflictError(ValueError):
    pass


class ExcelSubmissionGate(RuntimeConflictError):
    pass


class RuntimeDeadlineError(ValueError):
    pass


class StudentDeadlineValidationError(ValueError):
    pass


def _flow_owner_scope(connection: Any, owner: int | str | dict[str, object], alias: str = "f") -> tuple[str, tuple[object, ...]]:
    """Authorize a flow by its canonical publisher pair when the actor is known."""
    if isinstance(owner, dict):
        from app.repositories.flow_authorization import current_flow_reviewer

        actor = current_flow_reviewer(connection, owner)
        if actor is None:
            return "0=1", ()
        user_id = actor.get("userId")
        generation = actor.get("userGeneration")
        if not isinstance(user_id, str) or not user_id or not isinstance(generation, str) or not generation:
            return "0=1", ()
        legacy = actor.get("accountId", actor.get("id"))
        if actor.get("accountType") == "student":
            legacy = user_id
        predicate = f"{alias}.publisher_user_id=? AND {alias}.publisher_user_generation=?"
        args: tuple[object, ...] = (user_id, generation)
        if legacy is not None:
            predicate = (
                f"(({predicate}) OR ({alias}.publisher_user_id IS NULL AND {alias}.owner_id=?))"
            )
            args = (*args, str(legacy))
        return predicate, args
    return f"{alias}.owner_id=?", (str(owner),)


def _actor_audit_id(owner: int | str | dict[str, object]) -> str:
    if isinstance(owner, dict) and owner.get("userId"):
        return str(owner["userId"])
    return str(owner)


def resolve_instance_for_user(connection: Any, instance_id: str, user_id: str, user_generation: str):
    """Resolve a historical flow instance through the unified user anchor.

    Legacy tables still store ``student_account_id``. Callers entering through
    a unified session must resolve that foreign key from the server-owned user
    anchor before reading an instance. Returning ``None`` keeps unmapped and
    revoked assignments indistinguishable from an absent resource.
    """
    return connection.execute(
        """SELECT i.*
           FROM flow_instances i
           JOIN student_accounts a ON a.id=i.student_account_id
           WHERE i.id=? AND a.user_id=? AND a.user_generation=?
             AND a.status='active' AND a.account_kind='normal'
             AND EXISTS (
                 SELECT 1 FROM flow_roster_entries r
                 WHERE r.id=i.assignment_id
                   AND r.flow_id=(SELECT flow_id FROM flow_versions WHERE id=i.flow_version_id)
                   AND r.status='active'
                   AND r.receiver_user_id=? AND r.receiver_user_generation=?
             )""",
        (instance_id, user_id, user_generation, user_id, user_generation),
    ).fetchone()


def _parse_student_deadline(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (AttributeError, ValueError) as exc:
        raise StudentDeadlineValidationError("延期截止时间格式无效") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise StudentDeadlineValidationError("延期截止时间必须包含时区")
    return parsed.astimezone(UTC)


def _json_object(value: object) -> dict[str, object]:
    if not isinstance(value, str):
        return {}
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _draft_value_hash(value: object) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def _matching_memory_fill(raw: object, payload: dict[str, Any]) -> dict[str, dict]:
    matches = {}
    for field_id, item in _json_object(raw).items():
        if not isinstance(item, dict) or not isinstance(item.get("answerKey"), str):
            continue
        answer_key = item["answerKey"]
        if answer_key not in payload:
            continue
        value = payload[answer_key]
        if (answer_key == "file" and isinstance(item.get("fileId"), str)
                and isinstance(value, dict) and value.get("fileId") == item["fileId"]):
            matches[field_id] = item
        elif item.get("memoryStatus") in {"active", "proposed"} and item.get("valueHash") == _draft_value_hash(value):
            valid_until = item.get("validUntil")
            if isinstance(valid_until, str):
                try:
                    parsed = parse_datetime(valid_until)
                except (TypeError, ValueError, OverflowError):
                    parsed = None
                if parsed is None or parsed <= datetime.now(UTC):
                    continue
            matches[field_id] = item
    return matches


def _draft_memory_fill_view(raw: object, payload: dict[str, object]) -> list[dict[str, object]]:
    metadata = _matching_memory_fill(raw, payload)
    return [
        {"fieldId": field_id, "status": item["memoryStatus"],
         "sourceDescription": item["sourceDescription"]}
        for field_id, item in metadata.items()
        if item.get("memoryStatus") in {"active", "proposed"}
        and isinstance(item.get("sourceDescription"), str)
    ]


def _draft_memory_file_sources_view(
    raw: object, payload: dict[str, object], *, file_sha256: str | None = None,
) -> list[dict[str, object]]:
    file_metadata = _matching_memory_fill(raw, payload).get("file")
    if (file_metadata and isinstance(file_sha256, str)
            and file_metadata.get("fileSha256") == file_sha256
            and isinstance(file_metadata.get("items"), list)):
        visible = []
        for item in file_metadata["items"]:
            if (not isinstance(item, dict) or item.get("memoryStatus") not in {"active", "proposed"}
                    or not isinstance(item.get("sourceDescription"), str)):
                continue
            visible.append({key: item[key] for key in (
                "fieldId", "fieldLabel", "status", "sourceDescription", "sheetName", "cellAddress",
            ) if key in item} | {"status": item["memoryStatus"]})
        return visible
    return []


def _check_draft_revision(draft, expected: int | None) -> None:
    if expected is not None and expected != (int(draft["revision"]) if draft else 0):
        raise RuntimeConflictError("草稿已更新，请刷新后再试")


def _is_approved_resubmission(status: str, node: dict[str, Any]) -> bool:
    return status == "approved" and node.get("kind") in {"form", "answer_sheet"}


def _get_or_create_version_instance(
    connection: Any,
    version_id: str,
    flow_id: str,
    config: dict[str, Any],
    student_id: int,
    now: str,
) -> str:
    assert_student_roster_access(connection, flow_id, student_id)
    row = connection.execute(
        """
        SELECT id FROM flow_instances
        WHERE flow_version_id = ? AND student_account_id = ?
        """,
        (version_id, student_id),
    ).fetchone()
    if row is not None:
        instance_id = str(row["id"])
        connection.execute(
            "UPDATE flow_instances SET last_active_at = ? WHERE id = ?", (now, instance_id)
        )
        return instance_id

    instance_id = str(uuid.uuid4())
    connection.execute(
        """
        INSERT INTO flow_instances
            (id, flow_version_id, student_account_id, started_at, last_active_at,
             assignment_id, receiver_user_id, receiver_user_generation)
        SELECT ?, ?, a.id, ?, ?, r.id, r.receiver_user_id, r.receiver_user_generation
        FROM student_accounts a
        LEFT JOIN flow_roster_entries r ON r.flow_id=? AND r.status='active'
             AND r.binding_state='bound' AND a.account_kind='normal'
             AND r.receiver_user_id=a.user_id AND r.receiver_user_generation=a.user_generation
        WHERE a.id=?
        """,
        (instance_id, version_id, now, now, flow_id, student_id),
    )
    initialize_node_instances(connection, instance_id, version_id, config, now)
    return instance_id


@capture_task_operation
def enter_flow(flow_id: str, student_id: int) -> dict[str, object]:
    now = utc_now_iso()
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        version = connection.execute(
            """
            SELECT v.id AS version_id, v.config_snapshot
            FROM flows f
            JOIN flow_versions v ON v.flow_id = f.id
            WHERE f.id = ? AND f.status = 'published'
              AND v.status = 'published'
            ORDER BY v.version_no DESC
            LIMIT 1
            """,
            (flow_id,),
        ).fetchone()
        if version is None:
            raise KeyError(flow_id)
        instance_id = _get_or_create_version_instance(
            connection,
            str(version["version_id"]),
            flow_id,
            version_config(connection, str(version["version_id"])),
            student_id,
            now,
        )
    return get_instance(instance_id, student_id)


def get_instance(instance_id: str, student_id: int | None = None, *, receiver: dict | None = None) -> dict[str, object]:
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        params: list[object] = [instance_id]
        student_filter = ""
        if receiver is not None:
            from app.services.user_identity import recheck_user_session

            recheck_user_session(connection, receiver)
            student_filter = """ AND i.receiver_user_id=? AND i.receiver_user_generation=?
                AND r.status='active' AND v.status='published' AND f.status='published'"""
            params.extend((receiver["userId"], receiver["userGeneration"]))
        elif student_id is not None:
            student_filter = " AND i.student_account_id = ?"
            params.append(student_id)
        else:
            student_filter = " AND i.student_account_id IS NOT NULL"
        instance = connection.execute(
            f"""
            SELECT i.*, COALESCE(a.student_no, t.employee_no, '') AS student_no,
                   COALESCE(a.name, r.name) AS name, a.account_kind, v.config_snapshot, v.flow_id,
                   f.name AS flow_name, f.description, f.kind AS flow_kind
            FROM flow_instances i
            LEFT JOIN student_accounts a ON a.id = i.student_account_id
            JOIN flow_versions v ON v.id = i.flow_version_id
            JOIN flows f ON f.id = v.flow_id
            LEFT JOIN flow_roster_entries r ON r.id=i.assignment_id AND r.flow_id=f.id
                AND r.binding_state='bound' AND r.receiver_user_id=i.receiver_user_id
                AND r.receiver_user_generation=i.receiver_user_generation
            LEFT JOIN teacher_accounts t ON t.user_id=i.receiver_user_id AND t.user_generation=i.receiver_user_generation
            WHERE i.id = ?{student_filter}
            """,
            params,
        ).fetchone()
        if instance is None:
            raise KeyError(instance_id)
        if student_id is not None:
            assert_student_roster_access(connection, instance["flow_id"], student_id)
        config = version_config(connection, instance["flow_version_id"])
        sync_branch_states(connection, instance_id, config)
        instance_status = connection.execute("SELECT status FROM flow_instances WHERE id = ?", (instance_id,)).fetchone()["status"]
        preview = is_preview_instance(connection, instance_id)
        node_rows = connection.execute(
            """
            SELECT n.*, d.payload AS draft_payload, d.memory_fill_json AS draft_memory_fill_json,
                   d.revision AS draft_revision, s.payload_snapshot AS submission_payload,
                   s.id AS submission_id, s.memory_fill_json AS submission_memory_fill_json,
                   (SELECT p.status FROM memory_prefill_jobs p
                    WHERE p.node_instance_id=n.id
                      AND ((i.student_account_id IS NOT NULL AND p.student_account_id=i.student_account_id)
                           OR (i.student_account_id IS NULL AND p.student_account_id IS NULL
                               AND p.user_id=i.receiver_user_id
                               AND p.user_generation=i.receiver_user_generation))
                      AND p.attempt_no=n.attempt_no) AS memory_prefill_status,
                   j.status AS audit_job_status, j.attempt_count AS audit_attempt_count,
                   j.result_json AS audit_result_json,
                   j.cancellation_reason AS audit_cancellation_reason
            FROM node_instances n
            JOIN flow_instances i ON i.id = n.flow_instance_id
            LEFT JOIN node_drafts d ON d.node_instance_id = n.id
            LEFT JOIN node_submissions s
              ON s.node_instance_id = n.id AND s.attempt_no = n.attempt_no
            LEFT JOIN audit_jobs j ON j.submission_id = s.id AND j.step_index IS NULL
            WHERE n.flow_instance_id = ?
            """,
            (instance_id,),
        ).fetchall()
        form_condition_values = answer_sheet_condition_form_values(
            connection, instance_id, config
        )
        node_order = {node["id"]: index for index, node in enumerate(config["nodes"])}
        reset_notices = {}
        for reset_log in connection.execute(
            "SELECT after_data, reason FROM audit_logs WHERE action = 'node_progress_reset' AND entity_id LIKE ? ORDER BY id DESC",
            (instance_id + ':%',),
        ):
            reset_data = json.loads(reset_log['after_data'])
            for key, attempt in reset_data.get('resetAttempts', {}).items():
                reset_notices.setdefault(key, (attempt, reset_log['reason']))
        nodes = []
        _, _, ready_nodes = resolve_routes(connection, instance_id, config)
        for row in node_rows:
            deadline = effective_deadline(
                connection, instance_id, instance["flow_version_id"], row["node_key"]
            )
            status = row["status"]
            config_node = node_by_key(config, row["node_key"])
            if config_node.get("kind") == "branch":
                deadline = None
            if status in {"available", "draft", "rejected", "locked", "scheduled", "expired"}:
                base_status = pending_node_status(
                    row["node_key"] in ready_nodes,
                    None if preview else config_node.get("startAt"),
                    deadline,
                    kind=config_node.get("kind"),
                )
                status = (
                    status if base_status == "available" and status in {"draft", "rejected"}
                    else base_status
                )
                if status != row["status"]:
                    connection.execute(
                        "UPDATE node_instances SET status = ?, opened_at = ? WHERE id = ?",
                        (status, utc_now_iso() if status == "available" else row["opened_at"], row["id"]),
                    )
            template = get_node_template(connection, instance['flow_id'], config_node)
            if template and instance["student_account_id"] is None:
                downloaded = connection.execute(
                    """SELECT downloaded_at FROM receiver_template_download_events
                       WHERE node_instance_id = ? AND template_asset_id = ?
                         AND receiver_user_id = ? AND receiver_user_generation = ?""",
                    (row['id'], template['id'], instance["receiver_user_id"], instance["receiver_user_generation"]),
                ).fetchone()
            else:
                downloaded = connection.execute(
                    """SELECT downloaded_at FROM node_template_download_events
                       WHERE node_instance_id = ? AND template_asset_id = ? AND student_account_id = ?""",
                    (row['id'], template['id'], instance['student_account_id']),
                ).fetchone() if template else None
            requires_resubmission = int(row["attempt_reset_no"]) > 0 and row["attempt_no"] == row["attempt_reset_no"]
            answer_key = (
                get_version_answer_key(connection, str(instance["flow_version_id"]), str(row["node_key"]))["gradingKey"]
                if config_node.get("kind") == "answer_sheet" and row["submission_id"] and not requires_resubmission
                else None
            )
            grade = calculate_answer_sheet_grade(
                config_node, answer_key,
                _json_object(row["submission_payload"]) if row["submission_id"] and not requires_resubmission else None,
                form_values=form_condition_values,
                connection=connection, submission_id=row["submission_id"],
            )
            grading_policy = (
                config_node.get("answerSheet", {}).get("gradingPolicy", {})
                if config_node.get("kind") == "answer_sheet"
                else {}
            )
            max_attempts = grading_policy.get("maxAttempts")
            attempts_remaining = (
                None
                if max_attempts is None
                else max(0, int(max_attempts) - (int(row["attempt_no"]) - int(row["attempt_reset_no"])))
            )
            deadline_value = parse_datetime(deadline)
            after_deadline = bool(
                deadline_value is not None and deadline_value <= datetime.now(UTC)
            )
            feedback = []
            reviews = []
            if (config_node.get("kind") in {"file", "confirmation"} and any(step_kind(step) == "manual" for step in config_node.get("fileReviewSteps", []))):
                from app.repositories.manual_feedback import published_feedback
                evidence, evidence_hash = review_evidence(connection, instance_id, config, row["node_key"])
                feedback = published_feedback(connection, instance_id, row["node_key"], evidence_hash)
            from app.repositories.file_reviews import review_stage
            current_review_stage = review_stage(connection, row["submission_id"]) if status == "reviewing" else None
            manual_file_rejection = connection.execute("""SELECT 1 FROM audit_runs
                WHERE submission_id = ? AND status = 'rejected'
                AND COALESCE(json_extract(steps_json, '$[' || step_index || '].kind'), json_extract(steps_json, '$[' || step_index || ']')) = 'manual'""",
                (row["submission_id"],)).fetchone() if status in {"rejected", "expired"} else None
            draft_payload = _json_object(row["draft_payload"])
            draft_revision = int(row["draft_revision"] or 0)
            if "displayRules" in config_node.get("answerSheet", {}) and row["draft_payload"]:
                projected = normalize_answer_sheet_submission(config_node, draft_payload, strict=False, form_values=form_condition_values)
                if projected != draft_payload:
                    draft_revision += 1
                    context = capture_context(config_node, projected["answers"], form_condition_values)
                    connection.execute(
                        "UPDATE node_drafts SET payload=?, revision=?, answer_sheet_context_json=? WHERE node_instance_id=?",
                        (canonical_json(projected), draft_revision, canonical_json(context), row["id"]),
                    )
                    draft_payload = projected
            memory_fill_source = row["draft_memory_fill_json"]
            memory_fill_file_hash = None
            if (student_id is not None and config_node.get("kind") == "file"
                    and isinstance(draft_payload.get("file"), dict)):
                draft_file_id = draft_payload["file"].get("fileId")
                if isinstance(draft_file_id, str):
                    uploaded_file = connection.execute(
                        """SELECT sha256 FROM student_uploaded_files
                           WHERE id=? AND node_instance_id=? AND student_account_id=? AND submission_id IS NULL""",
                        (draft_file_id, row["id"], instance["student_account_id"]),
                    ).fetchone()
                    memory_fill_file_hash = uploaded_file["sha256"] if uploaded_file else None
            from app.repositories.memory_consistency import audit_view
            consistency_audit = (
                audit_view(connection, row["submission_id"], status)
                if student_id is not None and row["submission_id"] else None
            )
            nodes.append(
                {
                    "id": row["id"],
                    "nodeKey": row["node_key"],
                    "status": status,
                    "attemptNo": row["attempt_no"],
                    "requiresResubmission": requires_resubmission,
                    "progressResetReason": (reset_notices[row['node_key']][1]
                        if row['node_key'] in reset_notices and reset_notices[row['node_key']][0] == row['attempt_no']
                        and status not in {'approved', 'skipped'} else None),
                    "feedback": feedback,
                    "sourceReviews": reviews,
                    "reviewStage": current_review_stage,
                    "auditHistory": _audit_history(connection, row, config_node) if config_node.get("kind") in {"file", "confirmation"} else [],
                    "reviewTimeline": review_timeline(connection, row["id"], _audit_history(connection, row, config_node)) if config_node.get("kind") in {"file", "confirmation"} else [],
                    "attemptsRemaining": attempts_remaining,
                    "draft": draft_payload,
                    "draftRevision": draft_revision,
                    "answerSheetVisibleIds": [q["questionId"] for q in grade.get("questionResults", [])] if grade else None,
                    "gradeUnavailableReason": "显示快照缺失或失效，需要重新提交，请联系教师开放作答" if config_node.get("kind") == "answer_sheet" and row["submission_id"] and not requires_resubmission and grade is None else None,
                    "memoryPrefillStatus": row["memory_prefill_status"],
                    "draftMemoryFill": (
                        _draft_memory_fill_view(
                            memory_fill_source, draft_payload,
                        )
                        if student_id is not None and config_node.get("kind") == "form" and not preview
                        and instance["flow_kind"] == instance["account_kind"] == "normal" else []
                    ),
                    "submissionMemoryFill": (
                        _draft_memory_fill_view(row["submission_memory_fill_json"],
                                                _json_object(row["submission_payload"]))
                        if student_id is not None and config_node.get("kind") == "form" and not preview
                        and instance["flow_kind"] == instance["account_kind"] == "normal"
                        and row["submission_id"] and not requires_resubmission else []
                    ),
                    "draftMemoryFileSources": (
                        _draft_memory_file_sources_view(
                            memory_fill_source, draft_payload, file_sha256=memory_fill_file_hash,
                        )
                        if student_id is not None and config_node.get("kind") == "file" and not preview
                        and instance["flow_kind"] == instance["account_kind"] == "normal" else []
                    ),
                    "submission": effective_submission(connection, _json_object(row["submission_payload"]), row["submission_id"]),
                    "effectiveDeadline": deadline,
                    "effectiveStartAt": None if preview or config_node.get("kind") in {"branch", "or_gate"} else config_node.get("startAt"),
                    "template": {
                        "assetId": template["id"],
                        "contentType": template["content_type"],
                        "originalName": template["original_name"],
                        "sizeBytes": template["size_bytes"],
                    } if template else None,
                    "templateDownloaded": bool(downloaded),
                    "automaticExcelMemory": bool(student_id is not None and not preview
                                                 and instance["flow_kind"] == "normal"
                                                 and automatic_excel(config, config_node)),
                    "submittedAt": row["submitted_at"],
                    "approvedAt": row["approved_at"],
                    "manualReview": None,
                    "audit": consistency_audit or (_file_step_audit(connection, row, status) if structured_steps(config_node) else
                        None if manual_file_rejection or current_review_stage == "manual" else _audit_summary(row, status, config_node)),
                    "grade": (
                        student_grade_view(
                            grade,
                            str(grading_policy.get("feedback") or "question_result"),
                            answer_key=answer_key,
                            after_deadline=after_deadline,
                        )
                        if student_id is not None
                        else grade
                    ),
                }
            )
        nodes.sort(key=lambda item: node_order[item["nodeKey"]])
        safe_config = {
            **config,
            "nodes": [
                {
                    key: ([{"id": step["id"], "kind": step["kind"]} for step in value]
                          if key == "fileReviewSteps" and structured_steps(node) else value)
                    for key, value in node.items()
                    if not (
                        key in {
                            "_configMeta",
                            ANSWER_KEY,
                            "answerSheetAuthoring", "answerSheetMigration",
                            "auditScriptParams",
                            "consistencyReview",
                            "auditModelCardId",
                            "fileReviewConfigHistory",
                            "auditScriptVersion",
                            "auditScriptHash",
                            "auditScriptConfigHash",
                            "auditScriptSettings",
                        }
                        or (
                            node.get("kind") == "confirmation"
                            and key in {
                                "scanAuditMode", "scanAuditPrompt", "scanAuditThreshold",
                                "auditScriptId",
                                "auditScriptAcceptedExtensions",
                                "auditScriptParams",
                            }
                        )
                    )
                }
                for node in config["nodes"]
            ],
        }
        student_description = instance["description"]
        if student_id is not None or receiver is not None:
            from app.domain.content_templates import PLACEHOLDER, enabled, redact_config
            if enabled(config, "description"):
                student_description = PLACEHOLDER
            safe_config = redact_config(safe_config)
    return {
        "id": instance["id"],
        "flowId": instance["flow_id"],
        "flowVersionId": instance["flow_version_id"],
        "name": instance["flow_name"],
        "description": student_description,
        "status": instance_status,
        "student": {"studentNo": instance["student_no"], "name": instance["name"]},
        "config": safe_config,
        "nodeInstances": nodes,
    }


def list_student_instances(student_id: int) -> list[dict[str, object]]:
    with get_connection() as connection:
        rows = connection.execute(
            f"""
            SELECT i.id, i.status, i.last_active_at, f.name
            FROM flow_instances i
            JOIN student_accounts a ON a.id = i.student_account_id
            JOIN flow_versions v ON v.id = i.flow_version_id
            JOIN flows f ON f.id = v.flow_id
            JOIN flow_roster_entries r
              ON r.flow_id = f.id
             AND {student_roster_match_sql()}
             AND r.status = 'active'
            WHERE i.student_account_id = ?
            ORDER BY i.last_active_at DESC
            """,
            (student_id,),
        ).fetchall()
    return [
        {
            "id": row["id"],
            "name": row["name"],
            "status": row["status"],
            "lastActiveAt": row["last_active_at"],
        }
        for row in rows
    ]


def list_student_flows(student_id: int) -> list[dict[str, object]]:
    with get_connection() as connection:
        rows = connection.execute(
            f"""
            SELECT f.id AS flow_id, f.name,
                   i.id AS instance_id, i.status AS instance_status,
                   EXISTS (
                       SELECT 1 FROM node_instances n
                       LEFT JOIN node_submissions s
                         ON s.node_instance_id = n.id AND s.attempt_no = n.attempt_no
                       WHERE n.flow_instance_id = i.id
                         AND (n.status = 'rejected'
                              OR (n.status = 'draft' AND s.status = 'rejected'))
                   ) AS has_rejected_node,
                   i.last_active_at,
                   (
                       SELECT MIN(history.published_at)
                       FROM flow_versions history
                       WHERE history.flow_id = f.id AND history.status != 'preview'
                   ) AS first_published_at
            FROM student_accounts a
            JOIN flow_roster_entries r
              ON {student_roster_match_sql()}
             AND r.status = 'active'
            JOIN flows f ON f.id = r.flow_id AND f.status = 'published'
            JOIN flow_versions v
              ON v.flow_id = f.id AND v.status = 'published'
             AND v.version_no = (
                 SELECT MAX(latest.version_no)
                 FROM flow_versions latest
                 WHERE latest.flow_id = f.id AND latest.status = 'published'
             )
            LEFT JOIN flow_instances i
              ON i.flow_version_id = v.id
             AND i.student_account_id = a.id
            WHERE a.id = ? AND a.status = 'active'
            ORDER BY first_published_at DESC, f.id ASC
            """,
            (student_id,),
        ).fetchall()
    return [
        {
            "flowId": row["flow_id"],
            "instanceId": row["instance_id"],
            "publishedAt": row["first_published_at"],
            "name": row["name"],
            "status": (
                "completed" if row["instance_status"] == "completed"
                else "rejected" if row["has_rejected_node"]
                else row["instance_status"] or "not_started"
            ),
            "lastActiveAt": row["last_active_at"],
        }
        for row in rows
    ]


@capture_task_operation
def save_node_draft(
    node_instance_id: str, student_id: int, payload: dict[str, Any], *,
    expected_draft_revision: int | None = None,
) -> dict[str, object]:
    now = utc_now_iso()
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            """
            SELECT n.id, n.status, n.flow_instance_id, n.node_key, n.attempt_no, n.attempt_reset_no,
                   i.flow_version_id, v.flow_id, v.config_snapshot
            FROM node_instances n
            JOIN flow_instances i ON i.id = n.flow_instance_id
            JOIN flow_versions v ON v.id = i.flow_version_id
            WHERE n.id = ? AND i.student_account_id = ?
              AND v.status IN ('published', 'preview')
            """,
            (node_instance_id, student_id),
        ).fetchone()
        if row is None:
            raise KeyError(node_instance_id)
        assert_student_roster_access(connection, row["flow_id"], student_id)
        current_config = version_config(connection, row["flow_version_id"])
        sync_branch_states(connection, row["flow_instance_id"], current_config)
        row = {**dict(row), **dict(connection.execute("SELECT status, attempt_reset_no FROM node_instances WHERE id = ?", (node_instance_id,)).fetchone())}

        config = version_config(connection, row["flow_version_id"])
        preview = is_preview_instance(connection, row["flow_instance_id"])
        node = node_by_key(config, row["node_key"])
        approved_resubmission = _is_approved_resubmission(row["status"], node)
        base_status = pending_node_status(
            node_is_ready(connection, row["flow_instance_id"], config, row["node_key"]),
            None if preview else node.get("startAt"),
            effective_deadline(connection, row["flow_instance_id"], row["flow_version_id"], row["node_key"]),
            kind=node.get("kind"),
        )
        if base_status != "available":
            raise RuntimeConflictError("当前节点尚未开放或已截止")
        if (
            row["status"] not in {
                "available", "draft", "rejected", "scheduled", "locked", "expired"
            }
            and not approved_resubmission
            and not (row["status"] == "audit_error" and node.get("kind") in {"file", "confirmation"})
        ):
            raise RuntimeConflictError("当前节点不可暂存")
        if node.get("kind") == "answer_sheet":
            max_attempts = node.get("answerSheet", {}).get("gradingPolicy", {}).get("maxAttempts")
            if max_attempts is not None and (int(row["attempt_no"]) - int(row["attempt_reset_no"])) >= int(max_attempts):
                raise RuntimeConflictError("已达到最大作答次数")
            draft_payload = normalize_answer_sheet_submission(
                node, payload, strict=False,
                form_values=answer_sheet_condition_form_values(connection, row["flow_instance_id"], config),
            )
        elif node.get("kind") == "form":
            draft_payload = normalize_form_answers(node, payload, strict=False)
        else:
            draft_payload = payload
        old_draft = connection.execute(
            "SELECT payload, memory_fill_json, revision FROM node_drafts WHERE node_instance_id = ?",
            (node_instance_id,),
        ).fetchone()
        _check_draft_revision(old_draft, expected_draft_revision)
        lineage = old_draft
        if lineage is None and approved_resubmission:
            lineage = connection.execute(
                "SELECT payload_snapshot AS payload, memory_fill_json FROM node_submissions "
                "WHERE node_instance_id = ? AND attempt_no = ?",
                (node_instance_id, row["attempt_no"]),
            ).fetchone()
        memory_fill = _matching_memory_fill(lineage["memory_fill_json"], draft_payload) if lineage else {}
        draft_revision = int(old_draft["revision"] if old_draft else 0) + 1
        connection.execute(
            """
            INSERT INTO node_drafts (node_instance_id, payload, memory_fill_json, revision, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(node_instance_id) DO UPDATE
            SET payload = excluded.payload, memory_fill_json = excluded.memory_fill_json,
                revision = excluded.revision, updated_at = excluded.updated_at
            """,
            (node_instance_id, canonical_json(draft_payload), canonical_json(memory_fill), draft_revision, now),
        )
        previous_fill = _json_object(old_draft["memory_fill_json"]) if old_draft else {}
        replaced_fields = [(field_id, item) for field_id, item in previous_fill.items()
                           if isinstance(item, dict) and item.get("memoryRef")
                           and field_id not in memory_fill]
        if replaced_fields:
            from app.repositories.memory_flow_event_outbox import enqueue_event
            refs = sorted({item["memoryRef"] for _, item in replaced_fields})
            source_sessions = sorted({ref for _, item in replaced_fields
                                      for ref in item.get("sourceRefs", []) if isinstance(ref, str)})
            enqueue_event(connection, account_id=student_id,
                flow_instance_id=row["flow_instance_id"], node_instance_id=node_instance_id,
                event_type="memory.prefill_replaced",
                operation_id=f"draft:{node_instance_id}:{draft_revision}", occurred_at=now,
                payload={
                    "operationId": f"draft:{node_instance_id}:{draft_revision}",
                    "useKind": "prefill", "countsAsAcceptedUse": False,
                    "memoryRefs": refs,
                    "memoryRevisions": {item["memoryRef"]: item.get("memoryRevision", 1)
                                        for _, item in replaced_fields},
                    "sourceSessionRefs": source_sessions,
                    "relationRefs": sorted({ref for _, item in replaced_fields
                                             for ref in item.get("relationRefs", []) if isinstance(ref, str)}),
                    "fields": [{"fieldId": field_id, "valueHash": item["valueHash"],
                                "memoryRef": item["memoryRef"],
                                "memoryRevision": item.get("memoryRevision", 1),
                                **({"sourceSessionRef": item["sourceRefs"][0]}
                                   if isinstance(item.get("sourceRefs"), list)
                                   and len(item["sourceRefs"]) == 1 else {})}
                               for field_id, item in replaced_fields if item.get("valueHash")],
                    "target": {"kind": "draft", "flowInstanceId": row["flow_instance_id"],
                               "nodeInstanceId": node_instance_id, "draftRevision": draft_revision},
                })
        if node.get("kind") == "answer_sheet":
            context = capture_context(node, draft_payload["answers"],
                                      answer_sheet_condition_form_values(connection, row["flow_instance_id"], config))
            connection.execute(
                "UPDATE node_drafts SET answer_sheet_context_json=? WHERE node_instance_id=?",
                (canonical_json(context), node_instance_id),
            )
        if not approved_resubmission:
            connection.execute(
                "UPDATE node_instances SET status = 'draft' WHERE id = ?",
                (node_instance_id,),
            )
    return get_instance(row["flow_instance_id"], student_id)


@capture_task_operation
def submit_node(
    node_instance_id: str,
    student_id: int,
    payload: dict[str, Any],
    idempotency_key: str,
    *,
    expected_draft_revision: int | None = None,
) -> dict[str, object]:
    from contextlib import closing
    from app.core.extension_state import StateConflict, StateUnavailable
    from app.repositories.excel_memory_jobs import submit_excel_node

    with closing(get_connection()) as connection:
        row = connection.execute(
            """SELECT i.flow_version_id, n.node_key FROM node_instances n
               JOIN flow_instances i ON i.id=n.flow_instance_id
               JOIN flow_versions v ON v.id=i.flow_version_id
               WHERE n.id=? AND i.student_account_id=? AND v.status='published'""",
            (node_instance_id, student_id),
        ).fetchone()
        strict_excel = False
        if row:
            config = version_config(connection, row["flow_version_id"])
            strict_excel = automatic_excel(config, node_by_key(config, row["node_key"]))
    if strict_excel:
        try:
            result = submit_excel_node(node_instance_id, student_id, payload, idempotency_key, expected_draft_revision)
        except (StateConflict, StateUnavailable) as exc:
            raise RuntimeConflictError(str(exc)) from exc
        if result.get("gate"):
            raise RuntimeConflictError(result["gate"])
        instance, approved = result["instance"], result["automaticId"]
    else:
        instance, approved = _submit_node_transaction(
            node_instance_id, student_id, payload, idempotency_key,
            expected_draft_revision=expected_draft_revision,
        )
    if approved:
        note_automatic_approval(approved)
    return get_instance(instance, student_id)


def _submit_node_transaction(
    node_instance_id, student_id, payload, idempotency_key, *,
    expected_draft_revision=None, excel_owner=False,
):
    now = utc_now_iso()
    auto_approved_submission = None
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            """
            SELECT n.*, i.flow_version_id, i.student_account_id, v.flow_id
            FROM node_instances n
            JOIN flow_instances i ON i.id = n.flow_instance_id
            JOIN flow_versions v ON v.id = i.flow_version_id
            WHERE n.id = ? AND i.student_account_id = ?
              AND v.status IN ('published', 'preview')
            """,
            (node_instance_id, student_id),
        ).fetchone()
        if row is None:
            raise KeyError(node_instance_id)
        assert_student_roster_access(connection, row["flow_id"], student_id)
        current_config = version_config(connection, row["flow_version_id"])
        sync_branch_states(connection, row["flow_instance_id"], current_config)
        row = {**dict(row), **dict(connection.execute("SELECT status, attempt_reset_no FROM node_instances WHERE id = ?", (node_instance_id,)).fetchone())}

        duplicate = connection.execute(
            "SELECT id FROM node_submissions WHERE node_instance_id = ? AND idempotency_key = ?",
            (node_instance_id, idempotency_key),
        ).fetchone()
        if duplicate is None:
            draft = connection.execute(
                "SELECT payload, memory_fill_json, revision FROM node_drafts WHERE node_instance_id = ?",
                (node_instance_id,),
            ).fetchone()
            _check_draft_revision(draft, expected_draft_revision)
            deadline = effective_deadline(
                connection,
                row["flow_instance_id"],
                row["flow_version_id"],
                row["node_key"],
            )
            config = version_config(connection, row["flow_version_id"])
            preview = is_preview_instance(connection, row["flow_instance_id"])
            node = node_by_key(config, row["node_key"])
            if not preview and automatic_excel(config, node):
                if not excel_owner:
                    raise RuntimeConflictError("发布版本已变化，请刷新后重试")
            max_attempts = (
                node.get("answerSheet", {}).get("gradingPolicy", {}).get("maxAttempts")
                if node.get("kind") == "answer_sheet"
                else None
            )
            if max_attempts is not None and (int(row["attempt_no"]) - int(row["attempt_reset_no"])) >= int(max_attempts):
                raise RuntimeConflictError("已达到最大作答次数")
            approved_resubmission = _is_approved_resubmission(row["status"], node)
            base_status = pending_node_status(
                node_is_ready(connection, row["flow_instance_id"], config, row["node_key"]),
                None if preview else node.get("startAt"),
                deadline,
                kind=node.get("kind"),
            )
            if base_status == "expired":
                raise RuntimeDeadlineError("节点已超过截止时间")
            if (
                base_status != "available"
                or (
                    row["status"] not in {
                        "available", "draft", "rejected", "scheduled", "locked", "expired"
                    }
                    and not approved_resubmission
                    and not (row["status"] == "audit_error" and node.get("kind") in {"file", "confirmation"})
                )
            ):
                raise RuntimeConflictError("当前节点不可提交")
            consistency = compile_consistency(node) if not preview else None
            preserve_reviews = bool(consistency and consistency.get("schemaVersion") == 3)
            file_review_steps = node.get("fileReviewSteps") if not consistency or preserve_reviews else None
            script_id = node.get("auditScriptId") if not consistency or preserve_reviews else None
            has_audit_script = (
                node.get("kind") != "answer_sheet"
                and isinstance(script_id, str)
                and bool(script_id)
                and not structured_steps(node)
            )
            audit_binding: dict[str, object] | None = None
            if has_audit_script:
                try:
                    audit_binding = resolve_effective_audit_binding(
                        connection, str(row["flow_id"]), str(row["node_key"]), str(script_id), row["flow_version_id"]
                    )
                except (
                    AuditPolicyConflictError,
                    AuditScriptCatalogError,
                    AuditScriptParameterError,
                ) as exc:
                    raise RuntimeConflictError(str(exc)) from exc
            submission_payload = payload
            uploaded_file = None
            uploaded_scans: list[dict[str, object]] = []
            if node.get("kind") == "file":
                file_value = payload.get("file")
                if not isinstance(file_value, dict) or not file_value.get("fileId"):
                    raise RuntimeConflictError("请先上传文件")
                uploaded_file = get_uploaded_file_for_node(
                    connection,
                    str(file_value["fileId"]),
                    node_instance_id,
                    student_id,
                )
                if uploaded_file is None:
                    raise RuntimeConflictError("文件不存在、已提交或不属于当前节点")
                if not preview and automatic_excel(config, node) and not uploaded_file["original_name"].lower().endswith(".xlsx"):
                    raise RuntimeConflictError("请上传填写后的 XLSX 文件")
                submission_payload = dict(payload)
                submission_payload["file"] = {
                    "fileId": uploaded_file["id"],
                    "name": uploaded_file["original_name"],
                    "size": uploaded_file["size_bytes"],
                    "type": uploaded_file["content_type"],
                }
            if confirmation_requires_scans(node):
                uploaded_scans = get_pending_scans_for_submit(
                    connection, node_instance_id, student_id
                )
                if not uploaded_scans:
                    raise RuntimeConflictError("请先上传扫描件")
                template_filename = get_version_template_original_name(
                    connection,
                    str(row["flow_version_id"]),
                    str(row["node_key"]),
                )
                try:
                    validate_confirmation_scan_filenames(
                        [str(item["original_name"]) for item in uploaded_scans],
                        template_filename,
                    )
                except ValueError as exc:
                    raise RuntimeConflictError(str(exc)) from exc
                submission_payload = {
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
            if node.get("kind") == "answer_sheet":
                submission_payload = normalize_answer_sheet_submission(
                    node, payload, strict=True,
                    form_values=answer_sheet_condition_form_values(connection, row["flow_instance_id"], config),
                )
            elif node.get("kind") == "form":
                submission_payload = normalize_form_answers(node, payload, strict=True)
            else:
                try:
                    validate_submission(node, submission_payload)
                except ValueError as exc:
                    raise RuntimeConflictError(str(exc)) from exc
            if node.get("kind") == "branch":
                branch_id = submission_payload["branchId"]
                previous = connection.execute(
                    "SELECT payload_snapshot FROM node_submissions WHERE node_instance_id = ? AND attempt_no > ? ORDER BY attempt_no DESC LIMIT 1",
                    (node_instance_id, row["attempt_reset_no"]),
                ).fetchone()
                if previous and json.loads(previous["payload_snapshot"]).get("branchId") != branch_id:
                    raise RuntimeConflictError("分支提交后不可更改选择")
                submission_payload = {
                    "branchId": branch_id,
                    "branchLabel": next(option["label"] for option in node["branches"] if option["id"] == branch_id),
                }
            lineage = draft
            if lineage is None and approved_resubmission:
                lineage = connection.execute(
                    "SELECT memory_fill_json FROM node_submissions WHERE node_instance_id = ? AND attempt_no = ?",
                    (node_instance_id, row["attempt_no"]),
                ).fetchone()
            memory_fill = _matching_memory_fill(lineage["memory_fill_json"], submission_payload) if lineage else {}
            if uploaded_file is not None:
                file_lineage = memory_fill.pop("file", None)
                if file_lineage is not None and file_lineage.get("fileSha256") == uploaded_file["sha256"]:
                    memory_fill["file"] = file_lineage
            attempt_no = int(row["attempt_no"]) + 1
            if consistency:
                submission_status = "reviewing"
                if approved_resubmission:
                    from app.domain.workflow_revision import reachable_successors
                    from app.repositories.manual_review_state import invalidate_nodes

                    successors = reachable_successors(config, {row["node_key"]}) - {row["node_key"]}
                    invalidate_nodes(connection, row["flow_instance_id"], config, successors, now)
            elif node.get("kind") == "answer_sheet":
                submission_status = "approved"
            elif approved_resubmission:
                submission_status = "approved"
            elif has_audit_script or file_review_steps:
                submission_status = "reviewing"
            elif node.get("kind") == "file" and "fileReviewSteps" in node:
                submission_status = "approved"
            else:
                submission_status = "approved" if node.get("autoApprove", True) else "reviewing"
            submission_id = str(uuid.uuid4())
            connection.execute(
                """
                INSERT INTO node_submissions
                    (id, node_instance_id, attempt_no, idempotency_key,
                     payload_snapshot, memory_fill_json, status, submitted_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    submission_id,
                    node_instance_id,
                    attempt_no,
                    idempotency_key,
                    canonical_json(submission_payload),
                    canonical_json(memory_fill),
                    submission_status,
                    now,
                ),
            )
            if memory_fill:
                from app.repositories.memory_flow_event_outbox import enqueue_event
                accepted = []
                for field_id, item in memory_fill.items():
                    if not isinstance(item, dict):
                        continue
                    if isinstance(item.get("memoryRef"), str) and isinstance(item.get("valueHash"), str):
                        accepted.append((field_id, item))
                    if field_id == "file" and isinstance(item.get("items"), list):
                        accepted.extend(
                            (lineage.get("fieldId"), lineage)
                            for lineage in item["items"]
                            if isinstance(lineage, dict)
                            and isinstance(lineage.get("fieldId"), str)
                            and isinstance(lineage.get("memoryRef"), str)
                            and isinstance(lineage.get("valueHash"), str)
                        )
                if accepted:
                    file_metadata = memory_fill.get("file")
                    accepted_fields = []
                    for field_id, item in accepted:
                        field = {"fieldId": field_id, "valueHash": item["valueHash"],
                                 "memoryRef": item["memoryRef"],
                                 "memoryRevision": item.get("memoryRevision", 1)}
                        source_refs = item.get("sourceRefs", [])
                        if isinstance(source_refs, list) and len(source_refs) == 1:
                            field["sourceSessionRef"] = source_refs[0]
                        accepted_fields.append(field)
                    enqueue_event(connection, account_id=student_id,
                        flow_instance_id=row["flow_instance_id"], node_instance_id=node_instance_id,
                        event_type="memory.reference_accepted", operation_id=idempotency_key,
                        occurred_at=now,
                        payload={
                            "operationId": idempotency_key, "useKind": "accepted",
                            "countsAsAcceptedUse": True,
                            "memoryRefs": sorted({item["memoryRef"] for _, item in accepted}),
                            "memoryRevisions": {item["memoryRef"]: item.get("memoryRevision", 1)
                                                for _, item in accepted},
                            "sourceSessionRefs": sorted({ref for _, item in accepted
                                                          for ref in item.get("sourceRefs", [])
                                                          if isinstance(ref, str)}),
                            "relationRefs": sorted({ref for _, item in accepted
                                                     for ref in item.get("relationRefs", [])
                                                     if isinstance(ref, str)}),
                            "fields": accepted_fields,
                            "target": {"kind": "submission", "flowInstanceId": row["flow_instance_id"],
                                       "nodeInstanceId": node_instance_id, "submissionId": submission_id,
                                       "attemptNo": attempt_no,
                                       **({"fileSha256": file_metadata["fileSha256"]}
                                          if isinstance(file_metadata, dict)
                                          and isinstance(file_metadata.get("fileSha256"), str) else {})},
                        })
            if node.get("kind") == "answer_sheet":
                context = capture_context(node, submission_payload["answers"],
                                          answer_sheet_condition_form_values(connection, row["flow_instance_id"], config))
                connection.execute(
                    "UPDATE node_submissions SET answer_sheet_context_json=? WHERE id=?",
                    (canonical_json(context), submission_id),
                )
            if uploaded_file is not None:
                try:
                    attach_uploaded_file(connection, str(uploaded_file["id"]), submission_id)
                except FileContextError as exc:
                    raise RuntimeConflictError(str(exc)) from exc
            if uploaded_scans:
                try:
                    attach_uploaded_files(
                        connection, [str(item["id"]) for item in uploaded_scans], submission_id
                    )
                except FileContextError as exc:
                    raise RuntimeConflictError(str(exc)) from exc
            if node.get("kind") in {"file", "confirmation"} and file_review_steps:
                connection.execute("INSERT INTO audit_runs (submission_id, steps_json, status) VALUES (?, ?, 'active')",
                                   (submission_id, canonical_json(file_review_steps)))
                if structured_steps(node):
                    from app.repositories.file_review_tasks import enqueue_steps
                    enqueue_steps(connection, submission_id, node, now)
            if audit_binding is not None:
                create_audit_job(
                    connection,
                    submission_id=submission_id,
                    node_instance_id=node_instance_id,
                    flow_id=str(row["flow_id"]),
                    node_key=str(row["node_key"]),
                    script_id=str(audit_binding["scriptId"]),
                    script_generation=int(audit_binding["scriptGeneration"]),
                    script_content_hash=str(audit_binding["scriptContentHash"]),
                    policy_generation=int(audit_binding["policyGeneration"]),
                    policy_hash=str(audit_binding["policyHash"]),
                    script_params=dict(audit_binding["params"]),
                    script_settings=dict(audit_binding["settings"]),
                    now=now,
                )
            if consistency:
                from app.repositories.memory_consistency import enqueue
                enqueue(connection, submission_id=submission_id, node_instance_id=node_instance_id,
                        flow_id=str(row["flow_id"]), node_key=str(row["node_key"]), now=now, policy=consistency)
            connection.execute(
                "DELETE FROM node_drafts WHERE node_instance_id = ?",
                (node_instance_id,),
            )
            connection.execute(
                """
                UPDATE node_instances
                SET status = ?, submitted_at = ?, approved_at = ?, attempt_no = ?
                WHERE id = ?
                """,
                (
                    submission_status,
                    now,
                    now if submission_status == "approved" else None,
                    attempt_no,
                    node_instance_id,
                ),
            )
            if submission_status == "approved":
                advance_downstream(
                    connection,
                    row["flow_instance_id"],
                    row["flow_version_id"],
                    config,
                )
                if not preview:
                    auto_approved_submission = submission_id
            complete_flow_if_ready(connection, row["flow_instance_id"], now)
    return row["flow_instance_id"], auto_approved_submission


def _file_step_audit(connection, row, status):
    task = connection.execute("""SELECT t.* FROM audit_jobs t JOIN audit_runs r
        ON r.submission_id = t.submission_id AND r.step_index = t.step_index
        WHERE t.submission_id = ?""", (row["submission_id"],)).fetchone()
    if task is None or task["status"] == "succeeded":
        return None
    return {"status": status, "attemptCount": task["attempt_count"], "details": None,
            "reason": "自动审核暂时失败，请重新审核" if task["status"] == "failed" else
                "审核程序已更新，请重新提交材料。" if task["status"] == "cancelled" else None,
            "canRetry": status == "audit_error" and task["status"] == "failed"}


def _audit_history(connection, node_row, config_node: dict[str, Any]) -> list[dict[str, object]]:
    """Return persisted business conclusions, never worker exception messages."""
    records = connection.execute(
        """SELECT j.id, j.script_id, j.result_json, j.finished_at, s.attempt_no
           FROM audit_jobs j JOIN node_submissions s ON s.id = j.submission_id
           WHERE j.node_instance_id = ? AND j.step_index IS NULL AND j.status = 'succeeded'
           ORDER BY s.attempt_no DESC, j.finished_at DESC""",
        (node_row["id"],),
    ).fetchall()
    history = []
    for record in records:
        result = _json_object(record["result_json"])
        if not isinstance(result.get("passed"), bool):
            continue
        history.append({
            "id": record["id"], "attemptNo": record["attempt_no"],
            "scriptName": (config_node.get("auditScriptName") or "AI 审核")
                if record["script_id"] == config_node.get("auditScriptId") else "AI 审核",
            "passed": result["passed"],
            "reason": "" if _hide_score_report(record["script_id"], result) else (result.get("reason") if isinstance(result.get("reason"), str) else ""),
            "reviewedAt": record["finished_at"],
        })
    tasks = connection.execute("""SELECT t.*, s.attempt_no FROM audit_jobs t
        JOIN node_submissions s ON s.id = t.submission_id WHERE s.node_instance_id = ? AND t.step_index IS NOT NULL
            AND t.status = 'succeeded' AND t.script_id != ?
        ORDER BY s.attempt_no DESC, t.step_index""", (node_row["id"], CONSISTENCY_SCRIPT_ID)).fetchall()
    for task in tasks:
        result = _json_object(task["result_json"])
        snapshot = _json_object(task["snapshot_json"])
        history.append({"id": task["id"], "attemptNo": task["attempt_no"],
                        "stepIndex": task["step_index"],
                        "scriptName": f"第 {task['step_index'] + 1} 步 · {snapshot['scriptName']}",
                        "passed": result["passed"], "reason": "" if _hide_score_report(snapshot.get("auditScriptId"), result) else result["reason"],
                        "reviewedAt": task["finished_at"]})
    return sorted(history, key=lambda item: (-item["attemptNo"], item.get("stepIndex", 0)))


def _hide_score_report(script_id, result):
    return script_id == "document-score-audit" or (
        script_id == "image-visual-score-audit" and result.get("passed") is True
    )


def _audit_summary(
    row, status: str, config_node: dict[str, Any]
) -> dict[str, object] | None:
    if row["audit_job_status"] is None:
        return None
    result: dict[str, object] = {}
    if row["audit_result_json"]:
        try:
            parsed = json.loads(row["audit_result_json"])
            if isinstance(parsed, dict):
                result = parsed
        except json.JSONDecodeError:
            result = {}
    reason = result.get("reason") if isinstance(result.get("reason"), str) else None
    details = result.get("details") if isinstance(result.get("details"), dict) else None
    if status == "approved":
        reason = None
        details = None
    elif status == "audit_error":
        reason = "自动审核暂时失败，请重新审核"
        details = None
    elif row["audit_job_status"] == "cancelled":
        reason = {
            "script_updated": "审核程序已更新，请重新提交材料。",
            "policy_updated": "审核要求已更新，请重新提交材料。",
        }.get(row["audit_cancellation_reason"], "审核任务已取消，请重新提交材料。")
        details = None
    elif config_node.get("kind") == "confirmation" and isinstance(details, dict):
        details = None
    if _hide_score_report(config_node.get("auditScriptId"), result) and result:
        reason = ""
        details = None
    return {
        "status": status,
        "reason": reason,
        "details": details,
        "attemptCount": int(row["audit_attempt_count"] or 0),
        "canRetry": status == "audit_error" and row["audit_job_status"] == "failed",
    }


def set_student_deadline(
    instance_id: str,
    node_key: str,
    deadline_at: str,
    reason: str,
    teacher_id: int | str | dict[str, object],
) -> dict[str, object]:
    now = utc_now_iso()
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        _set_student_deadline(connection, instance_id, node_key, deadline_at, reason, teacher_id, now)
        bound = connection.execute(
            "SELECT assignment_id FROM flow_instances WHERE id=?", (instance_id,),
        ).fetchone()["assignment_id"] is not None
    if bound:
        return {"id": instance_id}
    return get_instance(instance_id)


def _set_student_deadline(connection, instance_id, node_key, deadline_at, reason, teacher_id, now):
    owner_predicate, owner_args = _flow_owner_scope(connection, teacher_id)
    exists = connection.execute(
        f"""
        SELECT i.id,
               i.flow_version_id,
               v.config_snapshot,
               n.status AS node_status,
               o.deadline_at AS override_deadline
        FROM flow_instances i
        JOIN flow_versions v ON v.id = i.flow_version_id
        JOIN flows f ON f.id = v.flow_id
        JOIN node_instances n
          ON n.flow_instance_id = i.id AND n.node_key = ?
        LEFT JOIN node_deadline_overrides o
          ON o.flow_instance_id = i.id AND o.node_key = n.node_key
        WHERE i.id = ? AND {owner_predicate} AND v.status = 'published'
          AND (i.assignment_id IS NULL OR EXISTS (
              SELECT 1 FROM flow_roster_entries r WHERE r.id=i.assignment_id AND r.flow_id=f.id
                AND r.binding_state='bound' AND r.status='active'
                AND r.receiver_user_id=i.receiver_user_id AND r.receiver_user_generation=i.receiver_user_generation
          ))
        """,
        (node_key, instance_id, *owner_args),
    ).fetchone()
    if exists is None:
        raise KeyError(instance_id)
    clean_reason = reason.strip()
    if not clean_reason:
        raise StudentDeadlineValidationError("请填写延期原因")
    config = version_config(connection, exists["flow_version_id"])
    node = node_by_key(config, node_key)
    if node.get("kind") in {"branch", "or_gate"}:
        raise StudentDeadlineValidationError("流程控制节点不设置截止时间")
    if exists["node_status"] == "approved" and node.get("kind") != "form":
        raise StudentDeadlineValidationError("已通过的非表单节点不能延期")

    current_deadline_value = effective_deadline(connection, instance_id, exists["flow_version_id"], node_key)
    if current_deadline_value is None:
        raise StudentDeadlineValidationError("无截止时间的节点不能设置延期")

    new_deadline = _parse_student_deadline(deadline_at)
    current_deadline = parse_datetime(current_deadline_value)
    now_datetime = datetime.now(UTC)
    if (
        node.get("kind") == "answer_sheet"
        and node.get("answerSheet", {}).get("gradingPolicy", {}).get("feedback")
        == "full_after_deadline"
        and current_deadline is not None
        and current_deadline <= now_datetime
    ):
        raise StudentDeadlineValidationError(
            "该答题卡已在截止后展示标准答案，不能再次延期"
        )
    if new_deadline <= now_datetime:
        raise StudentDeadlineValidationError("延期截止时间必须晚于当前时间")
    if current_deadline is None or new_deadline <= current_deadline:
        raise StudentDeadlineValidationError("延期截止时间必须晚于当前生效截止时间")
    normalized_deadline = new_deadline.isoformat()
    connection.execute(
        """
        INSERT INTO node_deadline_overrides
            (flow_instance_id, node_key, deadline_at, reason, created_by, created_at)
        VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(flow_instance_id, node_key) DO UPDATE
        SET deadline_at = excluded.deadline_at, reason = excluded.reason,
            created_by = excluded.created_by, created_at = excluded.created_at
        """,
        (instance_id, node_key, normalized_deadline, clean_reason, _actor_audit_id(teacher_id), now),
    )
    connection.execute(
        """
        UPDATE node_instances SET status = CASE
            WHEN EXISTS (SELECT 1 FROM node_drafts d WHERE d.node_instance_id = node_instances.id)
            THEN 'draft' ELSE 'available' END
        WHERE flow_instance_id = ? AND node_key = ? AND status = 'expired'
        """,
        (instance_id, node_key),
    )
    node_row = connection.execute(
        "SELECT id, status FROM node_instances WHERE flow_instance_id = ? AND node_key = ?",
        (instance_id, node_key),
    ).fetchone()
    next_status = pending_node_status(
        node_is_ready(connection, instance_id, config, node_key),
        node.get("startAt"),
        normalized_deadline,
    )
    if next_status == "available":
        draft = connection.execute(
            "SELECT 1 FROM node_drafts WHERE node_instance_id = ?", (node_row["id"],)
        ).fetchone()
        next_status = "draft" if draft else "available"
    if node_row["status"] in {"expired", "scheduled", "locked", "available", "draft"}:
        connection.execute(
            "UPDATE node_instances SET status = ?, opened_at = ? WHERE id = ?",
            (next_status, now if next_status == "available" else None, node_row["id"]),
        )
    connection.execute(
        """
        INSERT INTO audit_logs
            (actor_id, action, entity_type, entity_id, after_data, reason, created_at)
        VALUES (?, 'deadline_override', 'node_instance', ?, ?, ?, ?)
        """,
        (
            _actor_audit_id(teacher_id),
            f"{instance_id}:{node_key}",
            canonical_json({"deadlineAt": normalized_deadline}),
            clean_reason,
            now,
        ),
    )


def get_version_progress(version_id: str, teacher_id: int | str | dict[str, object]) -> dict[str, object]:
    with get_connection() as connection:
        owner_predicate, owner_args = _flow_owner_scope(connection, teacher_id)
        version = connection.execute(
            f"""
            SELECT v.id, v.flow_id, v.config_snapshot, f.name FROM flow_versions v
            JOIN flows f ON f.id = v.flow_id
            WHERE v.id = ? AND {owner_predicate} AND v.status = 'published'
            """,
            (version_id, *owner_args),
        ).fetchone()
        if version is None:
            raise KeyError(version_id)
        rows = connection.execute(
            f"""
            SELECT r.id AS roster_id, COALESCE(r.student_no, a.student_no, t.employee_no, '') AS student_no,
                   r.name, i.id,
                   COALESCE(i.status, 'not_entered') AS status, i.last_active_at,
                   SUM(CASE WHEN n.status = 'approved' THEN 1 ELSE 0 END) AS approved_count,
                   SUM(CASE WHEN n.status != 'skipped' THEN 1 ELSE 0 END) AS total_count,
                   SUM(CASE WHEN n.status = 'expired' THEN 1 ELSE 0 END) AS expired_count
            FROM flow_roster_entries r
            LEFT JOIN student_accounts a
              ON {student_roster_match_sql()} AND a.account_kind = 'normal'
            LEFT JOIN teacher_accounts t
              ON t.user_id = r.receiver_user_id AND t.user_generation = r.receiver_user_generation
             AND t.status = 'active'
            LEFT JOIN flow_instances i
              ON i.flow_version_id = ?
             AND ((r.binding_state = 'legacy' AND i.student_account_id = a.id)
                  OR (r.binding_state = 'bound' AND (a.id IS NOT NULL OR t.id IS NOT NULL)
                      AND i.assignment_id = r.id
                      AND i.receiver_user_id = r.receiver_user_id
                      AND i.receiver_user_generation = r.receiver_user_generation))
            LEFT JOIN node_instances n ON n.flow_instance_id = i.id
            WHERE r.flow_id = ? AND r.status = 'active'
            GROUP BY r.id, i.id
            ORDER BY r.student_no
            """,
            (version_id, version["flow_id"]),
        ).fetchall()
        config = version_config(connection, version_id)
        global_deadlines = version_deadlines(connection, version_id)
        node_titles = {
            str(node["id"]): str(node.get("title") or node["id"])
            for node in config["nodes"]
            if not private_submission(node)
        }
        node_rows = connection.execute(
            f"""
            SELECT n.flow_instance_id,
                   n.id AS node_instance_id,
                   n.node_key,
                   n.status,
                   o.deadline_at AS override_deadline
            FROM node_instances n
            JOIN flow_instances i ON i.id = n.flow_instance_id
            LEFT JOIN student_accounts a ON a.id = i.student_account_id AND a.account_kind = 'normal'
            LEFT JOIN teacher_accounts t
              ON t.user_id = i.receiver_user_id AND t.user_generation = i.receiver_user_generation
             AND t.status = 'active'
            JOIN flow_roster_entries roster
              ON roster.flow_id = ? AND roster.status = 'active'
             AND ({student_roster_match_sql("roster", "a")}
                  OR (roster.binding_state = 'bound' AND t.id IS NOT NULL AND roster.id = i.assignment_id
                      AND roster.receiver_user_id = i.receiver_user_id
                      AND roster.receiver_user_generation = i.receiver_user_generation))
            LEFT JOIN node_deadline_overrides o
              ON o.flow_instance_id = i.id AND o.node_key = n.node_key
            WHERE i.flow_version_id = ?
            ORDER BY n.flow_instance_id, n.rowid
            """,
            (version["flow_id"], version_id),
        ).fetchall()
    nodes_by_instance: dict[str, list[dict[str, object]]] = {}
    control_keys = {node["id"] for node in json.loads(version["config_snapshot"])["nodes"] if node.get("kind") in {"branch", "or_gate"}}
    for row in node_rows:
        if row["node_key"] not in node_titles:
            continue
        nodes_by_instance.setdefault(str(row["flow_instance_id"]), []).append(
            {
                "nodeInstanceId": row["node_instance_id"],
                "nodeKey": row["node_key"],
                "title": node_titles.get(row["node_key"], row["node_key"]),
                "status": row["status"],
                "globalDeadline": None if row["node_key"] in control_keys else global_deadlines.get(row["node_key"]),
                "overrideDeadline": None if row["node_key"] in control_keys else row["override_deadline"],
                "effectiveDeadline": None if row["node_key"] in control_keys else row["override_deadline"] or global_deadlines.get(row["node_key"]),
            }
        )
    return {
        "flowVersionId": version_id,
        "name": version["name"],
        "students": [
            {
                "rosterId": row["roster_id"],
                "instanceId": row["id"],
                "studentNo": row["student_no"],
                "name": row["name"],
                "status": row["status"],
                "approvedCount": sum(node["status"] == "approved" for node in nodes_by_instance.get(str(row["id"]), [])),
                "totalCount": sum(node["status"] != "skipped" for node in nodes_by_instance.get(str(row["id"]), [])),
                "expiredCount": sum(node["status"] == "expired" for node in nodes_by_instance.get(str(row["id"]), [])),
                "lastActiveAt": row["last_active_at"],
                "nodes": nodes_by_instance.get(str(row["id"]), []),
            }
            for row in rows
        ],
    }


def get_teacher_submission_detail(
    node_instance_id: str, teacher_id: int | str | dict[str, object]
) -> dict[str, object]:
    with get_connection() as connection:
        connection.execute("BEGIN")
        owner_predicate, owner_args = _flow_owner_scope(connection, teacher_id)
        row = connection.execute(
            f"""
            SELECT n.id, n.flow_instance_id, n.node_key, n.status, n.attempt_no, i.student_account_id,
                   COALESCE(a.student_no, t.employee_no, '') AS student_no,
                   COALESCE(a.name, r.name) AS student_name, v.config_snapshot, i.flow_version_id,
                   s.id AS submission_id, s.status AS submission_status,
                   s.payload_snapshot AS submission_payload,
                   j.result_json, j.status AS audit_job_status,
                   j.effective_params_json
            FROM node_instances n
            JOIN flow_instances i ON i.id = n.flow_instance_id
            LEFT JOIN student_accounts a ON a.id = i.student_account_id
            JOIN flow_versions v ON v.id = i.flow_version_id
            JOIN flows f ON f.id = v.flow_id
            LEFT JOIN flow_roster_entries r ON r.id=i.assignment_id AND r.flow_id=f.id
                AND r.binding_state='bound' AND r.status='active'
                AND r.receiver_user_id=i.receiver_user_id AND r.receiver_user_generation=i.receiver_user_generation
            LEFT JOIN teacher_accounts t ON t.user_id=r.receiver_user_id
                AND t.user_generation=r.receiver_user_generation AND t.status='active'
            LEFT JOIN node_submissions s
              ON s.node_instance_id = n.id AND s.attempt_no = n.attempt_no
            LEFT JOIN audit_jobs j ON j.submission_id = s.id AND j.step_index IS NULL
            WHERE n.id = ? AND {owner_predicate} AND v.status = 'published'
              AND (a.id IS NOT NULL OR (t.id IS NOT NULL AND f.authoring_mode='legacy'))
            """,
            (node_instance_id, *owner_args),
        ).fetchone()
        if row is None:
            raise KeyError(node_instance_id)
        config = version_config(connection, row["flow_version_id"])
        node = node_by_key(config, row["node_key"])
        if private_submission(node):
            raise KeyError(node_instance_id)
        result = _json_object(row["result_json"])
        answer_sheet_grade = calculate_answer_sheet_grade(
            node,
            get_version_answer_key(connection, str(row["flow_version_id"]), str(row["node_key"]))["gradingKey"]
            if node.get("kind") == "answer_sheet" and row["submission_id"] else None,
            _json_object(row["submission_payload"]) if row["submission_id"] else None,
            connection=connection, submission_id=row["submission_id"],
            form_values=answer_sheet_condition_form_values(
                connection,
                str(row["flow_instance_id"]),
                config,
            ),
        ) or {}
        details = result.get("details") if isinstance(result.get("details"), dict) else {}
        effective_params = _json_object(row["effective_params_json"])
        mode = "answer_sheet" if answer_sheet_grade else effective_params.get("scanAuditMode")
        score_value = details.get("score")
        score = (
            float(score_value)
            if mode == "score"
            and not isinstance(score_value, bool)
            and isinstance(score_value, (int, float))
            and math.isfinite(float(score_value))
            and 0 <= float(score_value) <= 100
            else None
        )
        threshold_value = effective_params.get("scanAuditThreshold")
        threshold = (
            int(threshold_value)
            if mode == "score"
            and not isinstance(threshold_value, bool)
            and isinstance(threshold_value, int)
            and 0 <= threshold_value <= 100
            else None
        )
        scans = connection.execute(
            """SELECT id, original_name, content_type, size_bytes, page_count, storage_key
               FROM student_uploaded_files WHERE submission_id = ?
               ORDER BY display_order, created_at, id""",
            (row["submission_id"],),
        ).fetchall() if row["submission_id"] else []
        scans = effective_files(connection, scans)
        submission = effective_submission(connection, _json_object(row["submission_payload"]), row["submission_id"])
    return {
        "nodeInstanceId": row["id"],
        "submissionId": row["submission_id"],
        "submission": submission,
        "attemptNo": int(row["attempt_no"]),
        "nodeTitle": node.get("title") or row["node_key"],
        "student": {"studentNo": row["student_no"], "name": row["student_name"]},
        "mode": mode,
        "status": row["status"],
        "auditJobStatus": row["audit_job_status"],
        "passed": (
            answer_sheet_grade.get("passed")
            if isinstance(answer_sheet_grade.get("passed"), bool)
            else result.get("passed") if isinstance(result.get("passed"), bool) else None
        ),
        "score": answer_sheet_grade.get("score") if answer_sheet_grade else score,
        "threshold": None if answer_sheet_grade else threshold,
        "answerSheetGrade": answer_sheet_grade or None,
        "reason": result.get("reason") if isinstance(result.get("reason"), str) else None,
        "reviewSource": (
            details.get("reviewSource")
            if details.get("reviewSource") in {"ai", "manual"}
            else "ai" if result else None
        ),
        "canManualApprove": bool(
            row["submission_id"]
            and row["audit_job_status"]
            and "fileReviewSteps" not in node
            and scans
            and row["status"] in {"reviewing", "rejected", "audit_error"}
            and row["submission_status"] in {"reviewing", "rejected", "audit_error"}
        ),
        "scans": [dict(scan) for scan in scans],
    }
