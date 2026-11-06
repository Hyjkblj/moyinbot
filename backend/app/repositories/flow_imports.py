"""Persistent import state, ownership, versioned output and review-bound publication."""
import json
import uuid

from app.core.database import get_connection
from app.domain.flow_import import FAILURES, STAGES, canonical, digest
from app.domain.workflow import FlowValidationError
from app.services.security import utc_now_iso


class ImportConflict(ValueError):
    pass


def event(connection, import_id, actor, action, snapshot):
    connection.execute("""INSERT INTO flow_import_events
        (import_id, actor_id, action, snapshot_json, created_at) VALUES (?, ?, ?, ?, ?)""",
        (import_id, str(actor), action, canonical(snapshot), utc_now_iso()))


def owned(connection, import_id, owner):
    row = connection.execute("SELECT * FROM flow_imports WHERE id = ? AND owner_id = ?",
                             (import_id, owner)).fetchone()
    if row is None:
        raise KeyError(import_id)
    return row


def serialize(row, detail=True):
    result = {"id": row["id"], "status": row["status"], "version": row["version"],
              "modelCardId": row["model_card_id"], "flowId": row["flow_id"],
              "attempts": row["attempts"], "createdAt": row["created_at"],
              "updatedAt": row["updated_at"], "failure": json.loads(row["failure_json"] or "null"),
              "documents": [{k: v for k, v in doc.items() if k != "storageKey"}
                            for doc in json.loads(row["documents_json"])],
              "reviewedAt": row["reviewed_at"], "publishedVersionId": row["published_version_id"]}
    if detail:
        for name in ("extraction", "analysis", "candidate", "validation"):
            result[name] = json.loads(row[name + "_json"])
        from app.domain.flow_import import GENERATION_SCHEMA, schema_errors
        if result["candidate"] and schema_errors(result["candidate"], GENERATION_SCHEMA):
            # Keep malformed output available for repair without feeding it to typed UI components.
            result["rawCandidate"] = result["candidate"]
            result["candidate"] = {}
    return result


def get_import(import_id, owner):
    with get_connection() as connection:
        result = serialize(owned(connection, import_id, owner))
        result["events"] = [{"id": e["id"], "action": e["action"], "createdAt": e["created_at"]}
                            for e in connection.execute("""SELECT id, action, created_at FROM flow_import_events
                                WHERE import_id = ? ORDER BY id DESC LIMIT 100""", (import_id,))]
        return result


def student_task_plan(import_id, owner):
    from app.domain.student_tasks import compile_student_task_plan
    with get_connection() as connection:
        row = owned(connection, import_id, owner)
        if not row["flow_id"]:
            raise ImportConflict("请先将候选保存为流程草稿")
        flow = connection.execute(
            "SELECT draft_config FROM flows WHERE id = ? AND owner_id = ?",
            (row["flow_id"], str(owner)),
        ).fetchone()
        if flow is None:
            raise KeyError(row["flow_id"])
        students = [dict(item) for item in connection.execute(
            """SELECT student_no AS studentNo, name FROM flow_roster_entries
               WHERE flow_id = ? AND status = 'active' ORDER BY student_no""",
            (row["flow_id"],),
        )]
        return compile_student_task_plan(json.loads(flow["draft_config"]), students,
                                         source=f"flow:{row['flow_id']}")


def delete_import(import_id, owner):
    """Delete an owner's import history and return original object keys for cleanup."""
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = owned(connection, import_id, owner)
        if row["run_token"] is not None or row["status"] in STAGES:
            raise ImportConflict("任务正在处理中，请等待本阶段结束后再删除")
        if row["flow_id"]:
            raise ImportConflict("原文仍关联 OA 流程，请先在流程管理中删除该流程后再删除导入记录")
        documents = json.loads(row["documents_json"])
        keys = [item["storageKey"] for item in documents if item.get("storageKey")]
        connection.execute("DELETE FROM flow_imports WHERE id = ? AND owner_id = ?", (import_id, owner))
        return keys


def list_imports(owner):
    with get_connection() as connection:
        return [serialize(row, False) for row in connection.execute(
            "SELECT * FROM flow_imports WHERE owner_id = ? ORDER BY created_at DESC LIMIT 50", (owner,))]


def find_request(owner, key, request_hash):
    with get_connection() as connection:
        row = connection.execute("SELECT * FROM flow_imports WHERE owner_id = ? AND request_key = ?",
                                 (owner, key)).fetchone()
    if row and row["request_hash"] != request_hash:
        raise ImportConflict("幂等键已用于其他文档或模型，请重新提交")
    return serialize(row) if row else None


def create_import(import_id, owner, key, request_hash, card_id, documents):
    now = utc_now_iso()
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute("""INSERT INTO flow_imports
            (id, owner_id, request_key, request_hash, model_card_id, status, documents_json, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, 'UPLOADED', ?, ?, ?)""",
            (import_id, owner, key, request_hash, card_id, canonical(documents), now, now))
        event(connection, import_id, owner, "UPLOADED", {"documents": documents, "modelCardId": card_id})
    return get_import(import_id, owner)


def workspace_request(draft):
    """Stable save identity: UI timestamps, status and validation are not authoritative."""
    return "workspace:" + str(draft["id"]), digest({
        name: draft.get(name) for name in
        ("id", "modelCardId", "documents", "extraction", "analysis", "candidate")
    })


def saved_workspace(draft, owner):
    from app.repositories.workflows import get_flow
    key, request_hash = workspace_request(draft)
    result = find_request(owner, key, request_hash)
    if result is None:
        return None
    if not result["flowId"]:
        raise ImportConflict("暂存记录的流程已删除，请重新上传文档")
    return {"task": result, "flow": get_flow(result["flowId"], owner)}


def save_workspace(draft, owner, documents, validation):
    """Persist the first saved JSON and native OA draft together, without a worker."""
    from app.domain.flow_import import runtime_config
    from app.repositories.workflows import DuplicateFlowNameError, get_flow
    key, request_hash = workspace_request(draft)
    candidate = draft["candidate"]
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        previous = connection.execute(
            "SELECT * FROM flow_imports WHERE owner_id = ? AND request_key = ?", (owner, key),
        ).fetchone()
        if previous is not None:
            if previous["request_hash"] != request_hash:
                raise ImportConflict("这份本机草稿已暂存其他版本，请从已有流程继续编辑")
            if not previous["flow_id"]:
                raise ImportConflict("暂存记录的流程已删除，请重新上传文档")
            flow_id, import_id = previous["flow_id"], previous["id"]
        else:
            if connection.execute(
                "SELECT 1 FROM flows WHERE owner_id = ? AND name = ? AND kind = 'normal' AND status != 'archived'",
                (str(owner), candidate["title"]),
            ).fetchone():
                raise DuplicateFlowNameError("存在同名流程，请先修改候选标题")
            now, import_id, flow_id = utc_now_iso(), str(uuid.uuid4()), str(uuid.uuid4())
            connection.execute("""INSERT INTO flows
                (id, name, description, owner_id, draft_config, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (flow_id, candidate["title"], candidate["description"], str(owner),
                 canonical(runtime_config(candidate)), now, now))
            connection.execute("""INSERT INTO flow_imports
                (id, owner_id, request_key, request_hash, model_card_id, status, documents_json,
                 extraction_json, analysis_json, candidate_json, validation_json, version, flow_id,
                 created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, 'PENDING_REVIEW', ?, ?, ?, ?, ?, 1, ?, ?, ?)""",
                (import_id, owner, key, request_hash, draft["modelCardId"], canonical(documents),
                 canonical(draft["extraction"]), canonical(draft.get("analysis") or {}),
                 canonical(candidate), canonical(validation), flow_id, now, now))
            # Client history is descriptive data, never trusted worker/audit provenance.
            history = [{"action": str(item.get("action", ""))[:80],
                        "createdAt": str(item.get("createdAt", ""))[:64]}
                       for item in (draft.get("events") or [])[-100:] if isinstance(item, dict)]
            event(connection, import_id, owner, "WORKSPACE_SAVED", {
                "workspaceId": draft["id"], "candidateHash": digest(candidate),
                "clientHistory": history,
            })
            event(connection, import_id, owner, "DRAFT_ATTACHED", {"flowId": flow_id})
    return {"task": get_import(import_id, owner), "flow": get_flow(flow_id, owner)}


def recover_interrupted():
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        for row in connection.execute("SELECT * FROM flow_imports WHERE run_token IS NOT NULL").fetchall():
            failure = {"errorCode": "WORKER_INTERRUPTED", "errorMessage": "任务因服务重启中断，请重试当前阶段",
                       "failedStage": row["status"], "retryable": True,
                       "attempts": row["attempts"], "lastFailedAt": utc_now_iso()}
            connection.execute("""UPDATE flow_imports SET status = ?, run_token = NULL,
                failure_json = ?, updated_at = ? WHERE id = ?""",
                (row["status"] + "_FAILED", canonical(failure), utc_now_iso(), row["id"]))
            event(connection, row["id"], "worker", "INTERRUPTED", failure)


def claim():
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute("""SELECT * FROM flow_imports WHERE run_token IS NULL AND
            status IN ('UPLOADED','PARSING','ANALYZING','GENERATING','VALIDATING')
            ORDER BY created_at LIMIT 1""").fetchone()
        if row is None:
            return None
        token = uuid.uuid4().hex
        stage = "PARSING" if row["status"] == "UPLOADED" else row["status"]
        connection.execute("""UPDATE flow_imports SET status = ?, run_token = ?, attempts = attempts + 1,
            updated_at = ? WHERE id = ?""", (stage, token, utc_now_iso(), row["id"]))
        event(connection, row["id"], "worker", stage, {"attempt": row["attempts"] + 1})
        return dict(connection.execute("SELECT * FROM flow_imports WHERE id = ?", (row["id"],)).fetchone())


def checkpoint(row, status, **values):
    columns = {"extraction": "extraction_json", "analysis": "analysis_json",
               "candidate": "candidate_json", "validation": "validation_json"}
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        current = connection.execute("SELECT * FROM flow_imports WHERE id = ? AND run_token = ?",
                                     (row["id"], row["run_token"])).fetchone()
        if current is None:
            return False
        updates = ["status = ?", "updated_at = ?", "failure_json = NULL"]
        params = [status, utc_now_iso()]
        for name, value in values.items():
            updates.append(columns[name] + " = ?")
            params.append(canonical(value))
        if "candidate" in values:
            updates.append("version = version + 1")
        if status not in STAGES:
            updates.append("run_token = NULL")
        params.extend((row["id"], row["run_token"]))
        connection.execute("UPDATE flow_imports SET " + ", ".join(updates) + " WHERE id = ? AND run_token = ?", params)
        event(connection, row["id"], "worker", status, values)
    row["status"] = status
    for name, value in values.items():
        row[columns[name]] = canonical(value)
    return True


def fail(row, code, message):
    stage = row["status"]
    failure = {"errorCode": code, "errorMessage": message[:2000], "failedStage": stage,
               "retryable": True, "attempts": row["attempts"], "lastFailedAt": utc_now_iso()}
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        cursor = connection.execute("""UPDATE flow_imports SET status = ?, failure_json = ?, run_token = NULL,
            updated_at = ? WHERE id = ? AND run_token = ?""",
            (stage + "_FAILED", canonical(failure), utc_now_iso(), row["id"], row["run_token"]))
        if cursor.rowcount:
            event(connection, row["id"], "worker", stage + "_FAILED", failure)


def retry(import_id, owner, version):
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = owned(connection, import_id, owner)
        if row["version"] != version or row["status"] not in FAILURES or row["status"] == "PUBLISHING_FAILED":
            raise ImportConflict("任务状态已变化或不允许重试；发布失败请在设计器重新确认发布")
        stage = FAILURES[row["status"]]
        connection.execute("""UPDATE flow_imports SET status = ?, failure_json = NULL,
            run_token = NULL, updated_at = ? WHERE id = ?""", (stage, utc_now_iso(), import_id))
        event(connection, import_id, owner, "RETRY", {"stage": stage})
    return get_import(import_id, owner)


def edit_candidate(import_id, owner, version, candidate):
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = owned(connection, import_id, owner)
        if row["version"] != version or row["status"] not in {"PENDING_REVIEW", "VALIDATING_FAILED", "REJECTED"} or row["flow_id"]:
            raise ImportConflict("候选已变化或已导入设计器，请刷新；已导入的流程请在设计器修改")
        connection.execute("""UPDATE flow_imports SET candidate_json = ?, status = 'VALIDATING',
            validation_json = '{"manualEdit":true}', approved_hash = NULL, failure_json = NULL,
            version = version + 1, updated_at = ? WHERE id = ?""",
            (canonical(candidate), utc_now_iso(), import_id))
        event(connection, import_id, owner, "CANDIDATE_EDITED", {"candidate": candidate})
    return get_import(import_id, owner)


def attach_draft(import_id, owner, version):
    from app.domain.flow_import import runtime_config, validate_candidate
    from app.repositories.workflows import DuplicateFlowNameError, get_flow
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = owned(connection, import_id, owner)
        if row["flow_id"]:
            flow_id = row["flow_id"]
        else:
            if row["status"] != "PENDING_REVIEW" or row["version"] != version:
                raise ImportConflict("候选未通过校验或版本已改变")
            candidate = json.loads(row["candidate_json"])
            validation = validate_candidate(candidate, json.loads(row["extraction_json"])["blocks"])
            if not validation["valid"]:
                raise FlowValidationError("候选尚未通过校验")
            name = candidate["title"]
            if connection.execute("SELECT 1 FROM flows WHERE owner_id = ? AND name = ? AND kind = 'normal' AND status != 'archived'",
                                  (str(owner), name)).fetchone():
                raise DuplicateFlowNameError("存在同名流程，请先修改候选标题")
            flow_id, now = str(uuid.uuid4()), utc_now_iso()
            connection.execute("""INSERT INTO flows
                (id, name, description, owner_id, draft_config, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (flow_id, name, candidate["description"], str(owner), canonical(runtime_config(candidate)), now, now))
            connection.execute("UPDATE flow_imports SET flow_id = ?, updated_at = ? WHERE id = ?", (flow_id, now, import_id))
            event(connection, import_id, owner, "DRAFT_ATTACHED", {"flowId": flow_id})
    return get_flow(flow_id, owner)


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
        if row["version"] != version or not row["flow_id"] or row["status"] not in {
            "PENDING_REVIEW", "REJECTED", "APPROVED", "PUBLISHED", "PUBLISHING_FAILED"}:
            raise ImportConflict("任务状态已变化，请先导入草稿并刷新")
        flow = connection.execute("SELECT * FROM flows WHERE id = ? AND owner_id = ?", (row["flow_id"], str(owner))).fetchone()
        if flow is None:
            raise KeyError(row["flow_id"])
        config, keys = json.loads(flow["draft_config"]), get_draft_answer_keys(connection, row["flow_id"])
        prepare_runtime_config(connection, row["flow_id"], config)
        set_answer_sheet_keys(config, keys, require_publishable=True)
        fingerprint = review_hash(connection, row["flow_id"], config, keys)
        if fingerprint != expected_hash:
            raise ImportConflict("审核时草稿已被修改，请刷新后重新确认")
        if decision == "reject" and not comment.strip():
            raise ValueError("驳回必须填写原因")
        status = "APPROVED" if decision == "approve" else "REJECTED"
        connection.execute("""UPDATE flow_imports SET status = ?, approved_hash = ?, reviewed_by = ?,
            reviewed_at = ?, version = version + 1, updated_at = ?, failure_json = NULL WHERE id = ?""",
            (status, fingerprint if decision == "approve" else None, owner, utc_now_iso(), utc_now_iso(), import_id))
        event(connection, import_id, owner, status, {"comment": comment, "hash": fingerprint,
                                                  "config": config, "answerSheetKeys": keys})
    return get_import(import_id, owner)


def flow_review_state(flow_id, owner):
    from app.repositories.answer_sheet_keys import get_draft_answer_keys, set_answer_sheet_keys
    from app.repositories.workflows import prepare_runtime_config
    with get_connection() as connection:
        connection.execute("BEGIN")
        row = connection.execute("SELECT * FROM flow_imports WHERE flow_id = ? AND owner_id = ?", (flow_id, owner)).fetchone()
        if row is None:
            return None
        result = serialize(row)
        flow = connection.execute("SELECT draft_config FROM flows WHERE id = ? AND owner_id = ?", (flow_id, str(owner))).fetchone()
        if flow is None:
            raise KeyError(flow_id)
        config, keys = json.loads(flow["draft_config"]), get_draft_answer_keys(connection, flow_id)
        try:
            prepare_runtime_config(connection, flow_id, config)
            set_answer_sheet_keys(config, keys, require_publishable=True)
            result["draftHash"] = review_hash(connection, flow_id, config, keys)
            result["approvalCurrent"] = row["status"] in {"APPROVED", "PUBLISHED", "PUBLISHING_FAILED"} and result["draftHash"] == row["approved_hash"]
        except ValueError as exc:
            result.update({"draftHash": None, "approvalCurrent": False, "reviewError": str(exc)})
        return result


def require_approved(connection, flow_id, config, keys):
    row = connection.execute("SELECT * FROM flow_imports WHERE flow_id = ?", (flow_id,)).fetchone()
    if row is None:
        return None
    if row["status"] not in {"APPROVED", "PUBLISHED", "PUBLISHING_FAILED"} or row["approved_hash"] != review_hash(connection, flow_id, config, keys):
        raise FlowValidationError("文档生成流程必须由人工审核通过；配置变更后请重新审核")
    connection.execute("UPDATE flow_imports SET status = 'PUBLISHING' WHERE id = ?", (row["id"],))
    event(connection, row["id"], row["owner_id"], "PUBLISHING", {"approvedHash": row["approved_hash"]})
    return row["id"]


def require_reviewed_copy(connection, flow_id):
    """Templates and clones must not launder an unreviewed AI candidate."""
    imported = connection.execute("SELECT * FROM flow_imports WHERE flow_id = ?", (flow_id,)).fetchone()
    if imported is None:
        return
    from app.repositories.answer_sheet_keys import get_draft_answer_keys, set_answer_sheet_keys
    from app.repositories.workflows import prepare_runtime_config
    flow = connection.execute("SELECT draft_config FROM flows WHERE id = ?", (flow_id,)).fetchone()
    config, keys = json.loads(flow["draft_config"]), get_draft_answer_keys(connection, flow_id)
    prepare_runtime_config(connection, flow_id, config)
    set_answer_sheet_keys(config, keys, require_publishable=True)
    if imported["status"] not in {"APPROVED", "PUBLISHED", "PUBLISHING_FAILED"} or imported["approved_hash"] != review_hash(connection, flow_id, config, keys):
        raise FlowValidationError("文档生成流程需先人工审核通过，再复制或发布为流程模板")


def mark_published(connection, import_id, version_id, owner):
    if import_id:
        connection.execute("""UPDATE flow_imports SET status = 'PUBLISHED', published_version_id = ?,
            failure_json = NULL, updated_at = ? WHERE id = ?""", (version_id, utc_now_iso(), import_id))
        event(connection, import_id, owner, "PUBLISHED", {"versionId": version_id})


def record_publish_failure(flow_id, owner):
    # Called after the native publish transaction rolls back. Do not invalidate a successful concurrent publication.
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute("SELECT * FROM flow_imports WHERE flow_id = ? AND owner_id = ?", (flow_id, owner)).fetchone()
        if row is None or row["status"] not in {"APPROVED", "PUBLISHING_FAILED"}:
            return
        failure = {"failedStage": "PUBLISHING", "errorCode": "PUBLISH_FAILED",
                   "errorMessage": "发布未完成，请检查名单、草稿版本和审核状态后重试", "retryable": True,
                   "attempts": row["attempts"], "lastFailedAt": utc_now_iso()}
        connection.execute("UPDATE flow_imports SET status = 'PUBLISHING_FAILED', failure_json = ?, updated_at = ? WHERE id = ?",
                           (canonical(failure), utc_now_iso(), row["id"]))
        event(connection, row["id"], owner, "PUBLISHING_FAILED", failure)
