"""Document authoring compatibility over the native OA ``flows`` row.

The browser owns the transient JSON workspace. After save, this module only
reads and updates authoring metadata attached to the OA flow; it does not own
a second import task or event table.
"""
import json
import uuid

from app.core.database import get_connection
from app.domain.file_review_steps import step_kind
from app.domain.flow_import import canonical, digest
from app.domain.node_configuration import public_config
from app.domain.workflow import FlowValidationError
from app.services.security import utc_now_iso


class ImportConflict(ValueError):
    pass


def event(connection, flow_id, actor, action, snapshot):
    connection.execute(
        """INSERT INTO audit_logs
           (actor_id, action, entity_type, entity_id, after_data, created_at)
           VALUES (?, ?, 'flow', ?, ?, ?)""",
        (str(actor), "flow_authoring_" + str(action).lower(), str(flow_id),
         canonical(snapshot), utc_now_iso()),
    )


def owned(connection, flow_id, owner):
    row = connection.execute(
        "SELECT * FROM flows WHERE id = ? AND owner_id = ?", (flow_id, str(owner))
    ).fetchone()
    if row is None:
        raise KeyError(flow_id)
    return row


def _metadata(row):
    try:
        value = json.loads(row["authoring_meta_json"] or "{}")
    except (TypeError, ValueError):
        value = {}
    return value if isinstance(value, dict) else {}


def _requirement_coverage_issues(row, config):
    metadata = _metadata(row)
    if metadata.get("pipelineVersion") != "coreagent-requirements-v2":
        return []
    from app.domain.flow_import_requirements import (
        compile_requirement_plan,
        validate_requirement_coverage,
        validate_requirement_plan,
    )

    plan = metadata.get("requirementPlan")
    extraction = metadata.get("extraction")
    blocks = extraction.get("blocks", []) if isinstance(extraction, dict) else []
    issues = validate_requirement_plan(plan, blocks)
    if issues:
        return issues
    _, coverage = compile_requirement_plan(plan)
    return validate_requirement_coverage(plan, coverage, config)


def _documents(row):
    try:
        value = json.loads(row["source_documents_json"] or "[]")
    except (TypeError, ValueError):
        value = []
    return value if isinstance(value, list) else []


def _candidate_config(config):
    """Project native draft nodes for the authoring views."""
    if not isinstance(config, dict):
        return {"nodes": [], "edges": []}
    raw_nodes = config.get("nodes")
    nodes = [node for node in raw_nodes if isinstance(node, dict)] if isinstance(raw_nodes, list) else []
    config = public_config({**config, "nodes": nodes})
    for node in config["nodes"]:
        steps = node.get("fileReviewSteps")
        manual_review = isinstance(steps, list) and any(step_kind(step) == "manual" for step in steps)
        for key in ("x", "y", "status", "auditScriptName", "auditScriptType",
                    "scanAuditEnabled", "fileReviewSteps"):
            node.pop(key, None)
        node["manualReview"] = manual_review
    return config


def _candidate(row, metadata):
    value = metadata.get("candidate")
    candidate = dict(value) if isinstance(value, dict) else {}
    if "config" not in candidate:
        try:
            config = json.loads(row["draft_config"] or "{}")
        except (TypeError, ValueError):
            config = {}
        candidate.update({
            "schemaVersion": "1.0",
            "title": row["name"],
            "description": row["description"],
            "config": _candidate_config(config),
        })
    return candidate


def serialize(row, detail=True):
    metadata = _metadata(row)
    result = {
        "id": row["id"], "status": row["authoring_status"],
        "version": row["authoring_version"], "modelCardId": metadata.get("modelCardId", ""),
        "flowId": row["id"], "attempts": metadata.get("attempts", 0),
        "createdAt": row["created_at"], "updatedAt": row["updated_at"],
        "failure": metadata.get("failure"),
        "documents": [{k: v for k, v in item.items() if k != "storageKey"}
                       for item in _documents(row) if isinstance(item, dict)],
        "reviewedAt": row["authoring_reviewed_at"],
        "publishedVersionId": row["authoring_published_version_id"],
    }
    if detail:
        for name in ("extraction", "analysis", "candidate", "validation"):
            result[name] = _candidate(row, metadata) if name == "candidate" else metadata.get(name, {})
        if metadata.get("pipelineVersion") == "coreagent-requirements-v2":
            result["pipelineVersion"] = metadata["pipelineVersion"]
            result["requirementPlan"] = metadata.get("requirementPlan", {})
            result["requirementCoverage"] = metadata.get("requirementCoverage", {})
        # Only mark the new association as saved when the referenced assets exist.
        with get_connection() as connection:
            assets = connection.execute(
                """SELECT id, node_key, storage_key, original_name, size_bytes FROM flow_assets
                   WHERE flow_id = ? AND asset_kind = 'announcement' ORDER BY created_at, id""", (row["id"],)
            ).fetchall()
        config = json.loads(row["draft_config"] or "{}")
        from app.domain.document_notice import TITLE
        from app.domain.node_assets import referenced_announcement_file_ids
        for node in config.get("nodes", []):
            if node.get("kind") == "announcement" and node.get("title") == TITLE and referenced_announcement_file_ids(node):
                references = referenced_announcement_file_ids(node)
                originals = {document["storageKey"] for document in _documents(row)}
                files = [asset for asset in assets if asset["node_key"] == node["id"]
                         and asset["id"] in references and asset["storage_key"] in originals]
                if files:
                    result["sourceNotice"] = {"nodeId": node["id"], "files": [
                        {"fileName": asset["original_name"], "sizeBytes": asset["size_bytes"]} for asset in files
                    ]}
                break
    with get_connection() as connection:
        result["events"] = [{
            "id": item["id"],
            "action": item["action"].removeprefix("flow_authoring_"),
            "createdAt": item["created_at"],
        } for item in connection.execute(
            """SELECT id, action, created_at FROM audit_logs
               WHERE entity_type = 'flow' AND entity_id = ?
                 AND action LIKE 'flow_authoring_%'
               ORDER BY id DESC LIMIT 100""", (row["id"],)
        )]
    return result


def get_import(import_id, owner):
    with get_connection() as connection:
        return serialize(owned(connection, import_id, owner))


def list_imports(owner):
    with get_connection() as connection:
        rows = connection.execute(
            """SELECT * FROM flows WHERE owner_id = ? AND authoring_status != 'NONE'
               ORDER BY updated_at DESC LIMIT 50""", (str(owner),)
        ).fetchall()
    return [serialize(row, False) for row in rows]


def student_task_plan(flow_id, owner):
    from app.domain.student_tasks import compile_student_task_plan
    with get_connection() as connection:
        row = owned(connection, flow_id, owner)
        students = [dict(item) for item in connection.execute(
            """SELECT student_no AS studentNo, name FROM flow_roster_entries
               WHERE flow_id = ? AND status = 'active' ORDER BY student_no""", (flow_id,)
        )]
        return compile_student_task_plan(json.loads(row["draft_config"]), students, source=f"flow:{flow_id}")


def delete_import(import_id, owner):
    raise ImportConflict("导入内容已并入 OA 流程，请在流程管理中删除该流程")


def _workspace_request_content(draft):
    keys = ["id", "modelCardId", "documents", "extraction", "candidate"]
    if draft.get("pipelineVersion") == "coreagent-requirements-v2":
        keys.extend(("pipelineVersion", "requirementPlan"))
    else:
        keys.append("analysis")
    return {name: draft.get(name) for name in keys}


def workspace_request(draft):
    return "workspace:" + str(draft["id"]), digest(_workspace_request_content(draft))


def _matches_saved_workspace(row, draft, request_hash):
    if row["authoring_request_hash"] == request_hash:
        return True
    if draft.get("pipelineVersion") != "coreagent-requirements-v2":
        return False
    # Earlier CoreAgent drafts included the derived analysis and coverage in the digest.
    metadata = _metadata(row)
    previous_content = _workspace_request_content(draft)
    previous_content.update(analysis=metadata.get("analysis"), requirementCoverage=metadata.get("requirementCoverage"))
    return row["authoring_request_hash"] == digest(previous_content)


def saved_workspace(draft, owner):
    from app.repositories.workflows import get_flow
    key, request_hash = workspace_request(draft)
    with get_connection() as connection:
        row = connection.execute(
            "SELECT * FROM flows WHERE owner_id = ? AND authoring_request_key = ?",
            (str(owner), key),
        ).fetchone()
    if row is None:
        return None
    if not _matches_saved_workspace(row, draft, request_hash):
        raise ImportConflict("这份本机草稿已暂存其他版本，请从已有流程继续编辑")
    return {"task": serialize(row), "flow": get_flow(row["id"], owner)}


def _authoring_metadata(draft, validation):
    candidate = draft.get("candidate") or {}
    compact_candidate = {
        key: value for key, value in candidate.items()
        if key not in {"title", "description", "config"}
    }
    return canonical({
        "pipelineVersion": draft.get("pipelineVersion", "legacy-v1"),
        "modelCardId": draft["modelCardId"],
        "extraction": draft.get("extraction") or {},
        "analysis": draft.get("analysis") or {},
        "candidate": compact_candidate,
        "requirementPlan": draft.get("requirementPlan"),
        "requirementCoverage": draft.get("requirementCoverage"),
        "validation": validation or draft.get("validation") or {},
    })


def save_workspace(draft, owner, documents, validation):
    """Persist the final candidate directly as a native OA draft."""
    from app.domain.document_notice import notice_config
    from app.domain.flow_import import runtime_config
    from app.repositories.flow_announcement_files import validate_announcement_files
    from app.repositories.flow_assets import insert_asset
    from app.repositories.workflows import DuplicateFlowNameError, get_flow
    key, request_hash = workspace_request(draft)
    candidate, now = draft["candidate"], utc_now_iso()
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        previous = connection.execute(
            "SELECT * FROM flows WHERE owner_id = ? AND authoring_request_key = ?",
            (str(owner), key),
        ).fetchone()
        if previous is not None:
            if not _matches_saved_workspace(previous, draft, request_hash):
                raise ImportConflict("这份本机草稿已暂存其他版本，请从已有流程继续编辑")
            return {"task": serialize(previous), "flow": get_flow(previous["id"], owner)}
        if connection.execute(
            """SELECT 1 FROM flows WHERE owner_id = ? AND name = ?
               AND kind = 'normal' AND status != 'archived'""",
            (str(owner), candidate["title"]),
        ).fetchone():
            raise DuplicateFlowNameError("存在同名流程，请先修改候选标题")
        flow_id = str(uuid.uuid4())
        asset_ids = [str(uuid.uuid5(uuid.NAMESPACE_URL, f"moyin-import-source:{flow_id}:{doc['documentId']}"))
                     for doc in documents]
        config, notice_id = notice_config(runtime_config(candidate), documents, asset_ids,
                                         (draft.get("analysis") or {}).get("summary", ""))
        connection.execute(
            """INSERT INTO flows
               (id, name, description, owner_id, draft_config, source_documents_json,
                authoring_meta_json, authoring_status, authoring_version,
                authoring_request_key, authoring_request_hash, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, 'PENDING_REVIEW', 1, ?, ?, ?, ?)""",
            (flow_id, candidate["title"], candidate["description"], str(owner),
             canonical(config), canonical(documents),
             _authoring_metadata(draft, validation), key, request_hash, now, now),
        )
        for document, asset_id in zip(documents, asset_ids, strict=True):
            insert_asset(connection, "announcement", id=asset_id, flow_id=flow_id, node_key=notice_id,
                         storage_key=document["storageKey"], original_name=document["fileName"],
                         content_type=document["mediaType"], size_bytes=document["sizeBytes"],
                         sha256=document["sha256"], etag="", created_by=owner, created_at=now)
        validate_announcement_files(connection, flow_id, config)
        event(connection, flow_id, owner, "WORKSPACE_SAVED", {
            "workspaceId": draft["id"], "candidateHash": digest(candidate),
        })
        event(connection, flow_id, owner, "DRAFT_ATTACHED", {"flowId": flow_id})
    with get_connection() as connection:
        saved = owned(connection, flow_id, owner)
    return {"task": serialize(saved), "flow": get_flow(flow_id, owner)}


def review_hash(connection, flow_id, config, keys):
    from app.repositories.answer_sheet_keys import composite_draft_hash
    row = connection.execute("SELECT name, description FROM flows WHERE id = ?", (flow_id,)).fetchone()
    return digest({"draft": composite_draft_hash(config, keys), "name": row["name"], "description": row["description"]})


def review(import_id, owner, version, decision, comment, expected_hash):
    from app.repositories.answer_sheet_keys import get_draft_answer_keys, set_answer_sheet_keys
    from app.repositories.workflows import prepare_runtime_config
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = owned(connection, import_id, owner)
        if row["authoring_version"] != version or row["authoring_status"] not in {
            "PENDING_REVIEW", "REJECTED", "APPROVED", "PUBLISHED", "PUBLISHING_FAILED"
        }:
            raise ImportConflict("审核状态已变化，请刷新后重试")
        config, keys = json.loads(row["draft_config"]), get_draft_answer_keys(connection, import_id)
        prepare_runtime_config(connection, import_id, config)
        set_answer_sheet_keys(config, keys, require_publishable=True)
        fingerprint = review_hash(connection, import_id, config, keys)
        if fingerprint != expected_hash:
            raise ImportConflict("审核时草稿已被修改，请刷新后重新确认")
        if decision == "approve":
            coverage_issues = _requirement_coverage_issues(row, config)
            if coverage_issues:
                raise ValueError("仍有未解决的业务要求覆盖问题：" + canonical(coverage_issues))
        if decision == "reject" and not comment.strip():
            raise ValueError("驳回必须填写原因")
        status = "APPROVED" if decision == "approve" else "REJECTED"
        connection.execute(
            """UPDATE flows SET authoring_status = ?, authoring_approved_hash = ?,
               authoring_reviewed_by = ?, authoring_reviewed_at = ?, authoring_version = authoring_version + 1,
               updated_at = ? WHERE id = ?""",
            (status, fingerprint if decision == "approve" else None, owner if isinstance(owner, int) else None, utc_now_iso(), utc_now_iso(), import_id),
        )
        event(connection, import_id, owner, status, {"comment": comment, "hash": fingerprint})
    return get_import(import_id, owner)


def flow_review_state(flow_id, owner):
    from app.repositories.answer_sheet_keys import get_draft_answer_keys, set_answer_sheet_keys
    from app.repositories.workflows import prepare_runtime_config
    with get_connection() as connection:
        connection.execute("BEGIN")
        row = connection.execute(
            "SELECT * FROM flows WHERE id = ? AND owner_id = ?", (flow_id, str(owner))
        ).fetchone()
        if row is None or row["authoring_status"] == "NONE":
            return None
        result = serialize(row)
        config, keys = json.loads(row["draft_config"]), get_draft_answer_keys(connection, flow_id)
        try:
            prepare_runtime_config(connection, flow_id, config)
            set_answer_sheet_keys(config, keys, require_publishable=True)
            coverage_issues = _requirement_coverage_issues(row, config)
            result["requirementReviewIssues"] = coverage_issues
            result["draftHash"] = review_hash(connection, flow_id, config, keys)
            result["approvalCurrent"] = (
                row["authoring_status"] in {"APPROVED", "PUBLISHED", "PUBLISHING_FAILED"}
                and result["draftHash"] == row["authoring_approved_hash"]
                and not coverage_issues
            )
            if coverage_issues:
                result["reviewError"] = "仍有未解决的业务要求覆盖问题，请核对原文和当前流程。"
        except ValueError as exc:
            result.update({"draftHash": None, "approvalCurrent": False, "reviewError": str(exc),
                           "requirementReviewIssues": []})
        result["candidate"].update(title=row["name"], description=row["description"], config=_candidate_config(config))
        return result


def require_approved(connection, flow_id, config, keys):
    row = connection.execute("SELECT * FROM flows WHERE id = ?", (flow_id,)).fetchone()
    if row is None or row["authoring_status"] == "NONE":
        return None
    coverage_issues = _requirement_coverage_issues(row, config)
    if coverage_issues:
        raise FlowValidationError("文档生成流程仍有未解决的业务要求覆盖问题")
    if row["authoring_status"] not in {"APPROVED", "PUBLISHED", "PUBLISHING_FAILED"} or row["authoring_approved_hash"] != review_hash(connection, flow_id, config, keys):
        raise FlowValidationError("文档生成流程必须由人工审核通过；配置变更后请重新审核")
    connection.execute("UPDATE flows SET authoring_status = 'PUBLISHING' WHERE id = ?", (flow_id,))
    event(connection, flow_id, row["owner_id"], "PUBLISHING", {"approvedHash": row["authoring_approved_hash"]})
    return flow_id


def require_reviewed_copy(connection, flow_id):
    row = connection.execute("SELECT * FROM flows WHERE id = ?", (flow_id,)).fetchone()
    if row is None or row["authoring_status"] == "NONE":
        return
    from app.repositories.answer_sheet_keys import get_draft_answer_keys, set_answer_sheet_keys
    from app.repositories.workflows import prepare_runtime_config
    flow = connection.execute("SELECT draft_config FROM flows WHERE id = ?", (flow_id,)).fetchone()
    config, keys = json.loads(flow["draft_config"]), get_draft_answer_keys(connection, flow_id)
    prepare_runtime_config(connection, flow_id, config)
    set_answer_sheet_keys(config, keys, require_publishable=True)
    coverage_issues = _requirement_coverage_issues(row, config)
    if coverage_issues:
        raise FlowValidationError("文档生成流程仍有未解决的业务要求覆盖问题")
    if row["authoring_status"] not in {"APPROVED", "PUBLISHED", "PUBLISHING_FAILED"} or row["authoring_approved_hash"] != review_hash(connection, flow_id, config, keys):
        raise FlowValidationError("文档生成流程需先人工审核通过，再复制或发布为流程模板")


def mark_published(connection, import_id, version_id, owner):
    if import_id:
        connection.execute(
            """UPDATE flows SET authoring_status = 'PUBLISHED', authoring_published_version_id = ?,
               updated_at = ? WHERE id = ?""", (version_id, utc_now_iso(), import_id)
        )
        event(connection, import_id, owner, "PUBLISHED", {"versionId": version_id})


def record_publish_failure(flow_id, owner):
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            "SELECT * FROM flows WHERE id = ? AND owner_id = ?", (flow_id, str(owner))
        ).fetchone()
        if row is None or row["authoring_status"] not in {"APPROVED", "PUBLISHING_FAILED"}:
            return
        failure = {"failedStage": "PUBLISHING", "errorCode": "PUBLISH_FAILED",
                   "errorMessage": "发布未完成，请检查名单、草稿版本和审核状态后重试",
                   "retryable": True, "lastFailedAt": utc_now_iso()}
        metadata = _metadata(row)
        metadata["failure"] = failure
        connection.execute(
            """UPDATE flows SET authoring_status = 'PUBLISHING_FAILED', authoring_meta_json = ?,
               updated_at = ? WHERE id = ?""", (canonical(metadata), utc_now_iso(), flow_id)
        )
        event(connection, flow_id, owner, "PUBLISHING_FAILED", failure)


def edit_candidate(import_id, owner, version, candidate):
    raise ImportConflict("流程已暂存，请直接在 OA 设计器中编辑")


def retry(import_id, owner, version):
    raise ImportConflict("暂存前分析结果仅保存在浏览器，请返回本机草稿继续分析")


def attach_draft(import_id, owner, version):
    from app.repositories.workflows import get_flow
    return get_flow(import_id, owner)
