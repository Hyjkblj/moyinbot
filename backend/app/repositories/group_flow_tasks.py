"""Authorized, durable group-to-draft work; metadata uses the JSON single writer."""
from __future__ import annotations

import hashlib
import json
import re
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import PurePosixPath
from typing import Any

from app.core.config import settings
from app.core.database import get_connection
from app.core.extension_state import command, current_state, subject_key
from app.domain.workflow import validate_flow_config
from app.repositories.flow_assets import insert_asset
from app.repositories.flow_roster import _roster_classes, import_roster_transaction
from app.services.security import utc_now_iso

PREFIX = "groupFlowTasks/"
GRANTS = "groupFlowGrants/"
SCOPE_FIELDS = ("channelId", "adapterId", "groupId", "senderId")
LEASE_SECONDS = 300


class GroupFlowError(ValueError):
    """A safe task input or authorization failure."""


def _hash(value: Any) -> str:
    encoded = json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def _scope(scope: dict[str, str]) -> dict[str, str]:
    result = {}
    for field in SCOPE_FIELDS:
        value = scope.get(field)
        if (not isinstance(value, str) or not 1 <= len(value) <= 256 or value != value.strip()
                or any(ord(char) < 32 for char in value)):
            raise GroupFlowError("群来源标识无效")
        result[field] = value
    return result


def _teacher(teacher_id: int, expected: str | None = None, connection=None) -> str:
    own = connection is None
    connection = connection or get_connection()
    try:
        try:
            subject = subject_key("teacher", int(teacher_id), connection=connection)
        except ValueError as exc:
            raise GroupFlowError("经办教师已失效") from exc
        row = connection.execute("SELECT must_change_password, role FROM teacher_accounts WHERE id=?", (teacher_id,)).fetchone()
        if (row is None or row[0] or row[1] not in {"teacher", "super_admin"}
                or (expected is not None and subject != expected)):
            raise GroupFlowError("经办教师已失效或需先修改初始密码")
        return subject
    finally:
        if own:
            connection.close()


def _teacher_pair(teacher_id: int, connection=None) -> tuple[str | None, str | None]:
    """Return the canonical owner pair for a legacy teacher grant."""
    own = connection is None
    connection = connection or get_connection()
    try:
        columns = {row["name"] for row in connection.execute("PRAGMA table_info(teacher_accounts)")}
        if not {"user_id", "user_generation"} <= columns:
            return None, None
        row = connection.execute(
            "SELECT user_id,user_generation FROM teacher_accounts WHERE id=?", (int(teacher_id),)
        ).fetchone()
        if row is None:
            return None, None
        return row["user_id"], row["user_generation"]
    finally:
        if own:
            connection.close()


def _canonical_teacher(teacher_id: int, user_id=None, user_generation=None, connection=None):
    current_id, current_generation = _teacher_pair(teacher_id, connection)
    if not current_id or not current_generation:
        raise GroupFlowError("经办用户尚未完成统一身份映射")
    if ((user_id is not None or user_generation is not None)
            and (str(user_id or ""), str(user_generation or "")) != (str(current_id), str(current_generation))):
        raise GroupFlowError("经办用户代次已变化")
    return str(current_id), str(current_generation)


def _grant(scope, class_name: str | None = None, *, expected_revision=None, connection=None):
    scope = _scope(scope)
    grant = current_state().get(GRANTS + _hash(scope))
    if grant is None or not grant.get("enabled"):
        raise GroupFlowError("当前群发送者尚未获得创建流程授权，请由经办教师配置")
    if expected_revision is not None and grant["revision"] != expected_revision:
        raise GroupFlowError("群创建授权已变更，请重新发起")
    _teacher(grant["teacherId"], grant["teacherSubject"], connection)
    user_id, generation = _canonical_teacher(grant["teacherId"], connection=connection)
    if (grant.get("teacherUserId"), grant.get("teacherUserGeneration")) != (user_id, generation):
        raise GroupFlowError("群任务授权主体或用户代次已变化，请重新配置")
    if class_name is not None and class_name not in grant["classNames"]:
        raise GroupFlowError("该班级不在当前发送者的授权范围内")
    return grant


def _public(task):
    result = {name: task[name] for name in ("id", "status", "fileName", "className", "createdAt", "updatedAt")}
    if task["status"] == "draft_ready":
        result.update(flowId=task["flowId"], studentCount=task["studentCount"],
                      draftPath="/academic-flow/" + task["flowId"],
                      confirmationRequired=["核对通知、附件、名单与提交要求", "截止时间未自动设置", "上传格式 PDF/DOCX、5 MiB 默认值待核对"])
    if task.get("error"):
        result["error"] = task["error"]
    return result


@command
def set_grant(teacher_id: int, scope: dict[str, str], class_names: list[str], enabled: bool = True,
              *, user_id: str | None = None, user_generation: str | None = None):
    scope = _scope(scope)
    subject = _teacher(teacher_id)
    canonical_id, canonical_generation = _canonical_teacher(
        teacher_id, user_id=user_id, user_generation=user_generation)
    if not isinstance(class_names, list) or not 1 <= len(class_names) <= 100:
        raise GroupFlowError("授权需包含 1–100 个明确班级")
    if any(not isinstance(name, str) or not name.strip() or len(name) > 128 for name in class_names):
        raise GroupFlowError("班级名称无效")
    classes = sorted({name.strip() for name in class_names})
    key = GRANTS + _hash(scope)
    existing = current_state().get(key)
    if existing is not None and existing["teacherSubject"] != subject:
        raise GroupFlowError("该来源授权属于其他教师，不能覆盖")
    if enabled:
        with get_connection() as connection:
            available = {item["className"] for item in _roster_classes(connection)}
        if not set(classes).issubset(available):
            raise GroupFlowError("所选班级没有当前有效已注册学生，请先核对系统名单")
    with get_connection() as connection:
        current_id, current_generation = _canonical_teacher(teacher_id, connection=connection)
        if (current_id, current_generation) != (canonical_id, canonical_generation):
            raise GroupFlowError("经办用户代次已变化")
    result = {**scope, "teacherId": int(teacher_id), "teacherUserId": canonical_id,
              "teacherUserGeneration": canonical_generation,
              "teacherSubject": subject, "subjectKey": subject,
              "classNames": classes, "enabled": bool(enabled), "revision": uuid.uuid4().hex,
              "updatedAt": utc_now_iso()}
    current_state().put(key, result)
    current_state().put("pendingAudits/" + uuid.uuid4().hex, {
        "actorId": str(teacher_id), "action": "group_flow_grant_changed", "entityId": _hash(scope),
        "subjectKey": subject, "at": utc_now_iso(),
        "details": {"enabled": bool(enabled), "classNames": classes, **scope},
    })
    return {k: v for k, v in result.items() if k not in {"teacherSubject", "subjectKey"}}


@command
def list_grants(teacher_id: int, *, user_id: str | None = None, user_generation: str | None = None):
    subject = _teacher(teacher_id)
    canonical_id, canonical_generation = _canonical_teacher(
        teacher_id, user_id=user_id, user_generation=user_generation)
    return [{k: v for k, v in grant.items() if k not in {"teacherSubject", "subjectKey"}}
            for _, grant in current_state().scan(GRANTS)
            if (grant.get("teacherUserId"), grant.get("teacherUserGeneration"))
            == (canonical_id, canonical_generation) and grant.get("teacherSubject") == subject]


@command
def check_permission(scope: dict[str, str], class_name: str):
    _grant(scope, class_name)
    with get_connection() as connection:
        count = next((item["studentCount"] for item in _roster_classes(connection)
                      if item["className"] == class_name), 0)
    if not count:
        raise GroupFlowError("该班级没有当前有效已注册学生，尚未创建流程")
    return {"allowed": True, "className": class_name, "studentCount": count}


@command
def prepare_task(scope: dict[str, str], message_id: str, filename: str,
                 class_name: str, instruction: str, sha256: str, size_bytes: int):
    scope = _scope(scope)
    grant = _grant(scope, class_name)
    if (not isinstance(message_id, str) or not 1 <= len(message_id) <= 256
            or any(ord(char) < 32 for char in message_id)):
        raise GroupFlowError("缺少稳定来源消息 ID，不能可靠创建流程")
    if (PurePosixPath(filename.replace("\\", "/")).name != filename or not 1 <= len(filename) <= 255
            or PurePosixPath(filename).suffix.lower() not in {".docx", ".pdf"}
            or any(ord(char) < 32 for char in filename)):
        raise GroupFlowError("仅支持有效文件名的 DOCX 或 PDF")
    if not isinstance(instruction, str) or not 1 <= len(instruction) <= 4000:
        raise GroupFlowError("创建要求不能为空且不能超过 4000 字符")
    if not re.fullmatch(r"[a-f0-9]{64}", sha256) or not 0 < size_bytes <= 50 * 1024 * 1024:
        raise GroupFlowError("文件摘要或大小无效")
    task_id = str(uuid.uuid5(uuid.NAMESPACE_URL, "moyin-group-flow:" + _hash([scope, message_id])))
    from app.services.object_storage import object_key
    storage_key = object_key(settings.oss_prefix, "group-flow-source", task_id,
                             sha256 + PurePosixPath(filename).suffix.lower())
    request_hash = _hash([filename, class_name, instruction, sha256, size_bytes])
    previous = current_state().get(PREFIX + task_id)
    if previous:
        if previous["requestHash"] != request_hash:
            raise GroupFlowError("相同来源消息包含不同内容，不能覆盖已有任务")
        if previous["grantRevision"] != grant["revision"]:
            raise GroupFlowError("原任务授权已变化，请重新发起创建请求")
        return {"task": _public(previous), "uploadRequired": previous["status"] == "receiving",
                "storageKey": previous["storageKey"]}
    if len(current_state().scan(PREFIX, limit=10001)) >= 10000:
        raise GroupFlowError("群任务记录达到上限，请联系管理员整理后重试")
    now = utc_now_iso()
    task = {**scope, "id": task_id, "messageId": message_id, "fileName": filename,
            "className": class_name, "instruction": instruction, "sha256": sha256, "sizeBytes": size_bytes,
            "storageKey": storage_key, "requestHash": request_hash, "grantRevision": grant["revision"],
            "teacherId": grant["teacherId"], "teacherUserId": grant.get("teacherUserId"),
            "teacherUserGeneration": grant.get("teacherUserGeneration"),
            "teacherSubject": grant["teacherSubject"], "subjectKey": grant["teacherSubject"],
            "status": "receiving", "createdAt": now, "updatedAt": now, "attempts": 0,
            "flowId": str(uuid.uuid5(uuid.NAMESPACE_URL, "moyin-group-draft:" + task_id))}
    current_state().put(PREFIX + task_id, task)
    return {"task": _public(task), "uploadRequired": True, "storageKey": storage_key}


def _owned_task(task_id, scope):
    task = current_state().get(PREFIX + str(task_id))
    if task is None or any(task.get(k) != v for k, v in _scope(scope).items()):
        raise GroupFlowError("群创建任务不存在或无权访问")
    _grant(scope, task["className"], expected_revision=task["grantRevision"])
    return task


@command
def mark_uploaded(task_id: str, scope: dict[str, str], media_type: str, etag: str):
    task = _owned_task(task_id, scope)
    if task["status"] == "receiving":
        task.update(status="queued", mediaType=media_type, etag=etag, updatedAt=utc_now_iso())
        current_state().put(PREFIX + task_id, task)
    return _public(task)


@command
def get_task(task_id: str, scope: dict[str, str]):
    return _public(_owned_task(task_id, scope))


@command
def list_group_flow_tasks(scope: dict[str, str], limit: int = 20):
    """List recent tasks visible to the current authorized WeCom sender.

    Args:
        scope: Exact channel, adapter, group, and sender identity.
        limit: Maximum number of recent task summaries to return.

    Returns:
        Recent public summaries belonging to the active grant revision.

    Raises:
        GroupFlowError: If the current sender has no active group grant.
    """
    scope = _scope(scope)
    grant = _grant(scope)
    bounded_limit = max(1, min(int(limit), 50))
    matching = []
    for _, task in current_state().scan(PREFIX, limit=10000):
        if not isinstance(task, dict):
            continue
        if any(task.get(field) != value for field, value in scope.items()):
            continue
        if (task.get("grantRevision") != grant.get("revision")
                or task.get("className") not in grant.get("classNames", [])):
            continue
        matching.append(task)
    matching.sort(
        key=lambda task: (str(task.get("createdAt") or ""), str(task.get("id") or "")),
        reverse=True,
    )
    return [_public(task) for task in matching[:bounded_limit]]


@command
def claim_task():
    now = datetime.now(UTC)
    for key, task in current_state().scan(PREFIX):
        eligible = (task["status"] == "queued" and task.get("nextAttemptAt", "") <= now.isoformat()) or (
            task["status"] == "processing" and task.get("leaseUntil", "") <= now.isoformat())
        if not eligible:
            continue
        try:
            _grant(task, task["className"], expected_revision=task["grantRevision"])
        except ValueError:
            task.update(status="failed", error="创建授权或经办教师已失效，请重新配置后发起", updatedAt=utc_now_iso())
            current_state().put(key, task)
            continue
        token = uuid.uuid4().hex
        task.update(status="processing", leaseToken=token, leaseUntil=(now + timedelta(seconds=LEASE_SECONDS)).isoformat(),
                    attempts=task["attempts"] + 1, updatedAt=utc_now_iso())
        current_state().put(key, task)
        return task
    return None


@command
def fail_task(task_id: str, token: str, reason: str, retry: bool = False):
    task = current_state().get(PREFIX + task_id)
    if task and task.get("leaseToken") == token and task["status"] == "processing":
        again = retry and task["attempts"] < 3
        task.update(status="queued" if again else "failed", error=reason[:500], updatedAt=utc_now_iso())
        if again:
            task["nextAttemptAt"] = (datetime.now(UTC) + timedelta(seconds=30 * task["attempts"])).isoformat()
        task.pop("leaseToken", None)
        task.pop("leaseUntil", None)
        current_state().put(PREFIX + task_id, task)


def _escape_notice(text):
    # Source text must not become native asset references or Markdown actions.
    text = text.replace("asset://", "asset：//")
    return re.sub(r"([\\`*_{}\[\]()<>#!|])", r"\\\1", text)


def _native_config(task, text, asset_id):
    text = _escape_notice(text)
    # The native attachment recognizer uses a deliberately simple Markdown link.
    # A safe label preserves ordinary filenames without admitting a second link.
    filename = task["fileName"].replace("[", "［").replace("]", "］").replace("\\", "＼")
    common = {"status": "disabled", "infoFields": [], "auditScriptName": "", "auditScriptType": "none",
              "scanAuditEnabled": False, "startAt": None, "deadlineAt": None,
              "fileExtensions": "", "fileLimitMb": ""}
    return {"nodes": [
        {**common, "id": "read-notice", "kind": "announcement", "title": "阅读通知与下载原文", "x": 220, "y": 100,
         "requirement": text + f"\n\n原始通知附件：[{filename}](asset://{asset_id})"
                        + "\n\n群内创建要求（教师发布前核对；固定结构以外的要求未自动应用）：\n"
                        + _escape_notice(task["instruction"])},
        {**common, "id": "submit-file", "kind": "file", "title": "上传本人填写文件", "x": 220, "y": 400,
         "requirement": "请阅读上一步通知，按要求填写后上传本人文件。原始通知不作为你的提交记录。",
         "fileExtensions": "pdf, docx", "fileLimitMb": "5", "fileReviewSteps": []},
    ], "edges": [{"id": "read-then-submit", "source": "read-notice", "target": "submit-file",
                  "sourcePort": "bottom", "targetPort": "top"}]}


@command
def commit_draft(task_id: str, token: str, text: str):
    """Save SQL once while the JSON owner serializes grant mutation and claims."""
    task = current_state().get(PREFIX + task_id)
    if (not task or task["status"] != "processing" or task.get("leaseToken") != token
            or task.get("leaseUntil", "") <= datetime.now(UTC).isoformat()):
        raise GroupFlowError("群任务租约已失效")
    if not isinstance(text, str) or not text.strip() or len(text) > 300_000:
        raise GroupFlowError("通知正文为空或超过支持范围，尚未创建流程")
    _grant(task, task["className"], expected_revision=task["grantRevision"])
    flow_id, teacher_id = task["flowId"], task["teacherId"]
    asset_id = str(uuid.uuid5(uuid.NAMESPACE_URL, "moyin-group-asset:" + task_id))
    config = _native_config(task, text, asset_id)
    validate_flow_config(config)
    changes = []
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        _grant(task, task["className"], expected_revision=task["grantRevision"], connection=connection)
        flow_columns = {row["name"] for row in connection.execute("PRAGMA table_info(flows)")}
        has_publisher_identity = {"publisher_user_id", "publisher_user_generation"} <= flow_columns
        if has_publisher_identity:
            previous = connection.execute(
                "SELECT id, owner_id, publisher_user_id, publisher_user_generation FROM flows WHERE id=?",
                (flow_id,),
            ).fetchone()
        else:
            previous = connection.execute("SELECT id, owner_id FROM flows WHERE id=?", (flow_id,)).fetchone()
        audit = connection.execute(
            "SELECT after_data FROM audit_logs WHERE entity_type='flow' AND entity_id=? AND action='group_flow_draft_created'",
            (flow_id,),
        ).fetchone()
        if previous:
            if (not has_publisher_identity
                    or str(previous["owner_id"]) != str(teacher_id)
                    or previous["publisher_user_id"] != task.get("teacherUserId")
                    or previous["publisher_user_generation"] != task.get("teacherUserGeneration")
                    or audit is None
                    or json.loads(audit[0]).get("requestHash") != task["requestHash"]):
                raise GroupFlowError("草稿标识发生冲突，未覆盖已有流程")
            # A lost JSON acknowledgement must not rewrite an edited SQL draft.
            student_count = connection.execute("SELECT count(*) FROM flow_roster_entries WHERE flow_id=? AND status='active'", (flow_id,)).fetchone()[0]
        else:
            if audit is not None:
                raise GroupFlowError("先前创建的草稿已被删除，不会自动恢复，请重新发起")
            now = utc_now_iso()
            title = f"{PurePosixPath(task['fileName']).stem[:65]}（{task['className'][:30]}）-{task_id[:8]}"
            description = ("群文档生成草稿，待教师核对后发布。截止时间未自动设置；文件格式 PDF/DOCX、5 MiB 为待核对默认值。"
                           "完整群内创建要求保留在阅读通知节点末尾，须由教师逐项核对。")
            if has_publisher_identity:
                connection.execute(
                    """INSERT INTO flows
                       (id,name,description,owner_id,publisher_user_id,publisher_user_generation,
                        status,kind,draft_config,created_at,updated_at)
                       VALUES (?,?,?,?,?,?,'draft','normal',?,?,?)""",
                    (flow_id, title, description, str(teacher_id), task.get("teacherUserId"),
                     task.get("teacherUserGeneration"), json.dumps(config, ensure_ascii=False), now, now),
                )
            else:
                connection.execute(
                    """INSERT INTO flows (id,name,description,owner_id,status,kind,draft_config,created_at,updated_at)
                       VALUES (?,?,?,?,'draft','normal',?,?,?)""",
                    (flow_id, title, description, str(teacher_id), json.dumps(config, ensure_ascii=False), now, now),
                )
            insert_asset(connection, "announcement", id=asset_id, flow_id=flow_id, node_key="read-notice",
                         storage_key=task["storageKey"], original_name=task["fileName"], content_type=task["mediaType"],
                         size_bytes=task["sizeBytes"], sha256=task["sha256"], etag=task["etag"],
                         created_by=teacher_id, created_at=now)
            roster, changes = import_roster_transaction(connection, flow_id, teacher_id, [], "群任务班级选择",
                                                         class_names=[task["className"]])
            student_count = roster["activeCount"]
            connection.execute(
                """INSERT INTO audit_logs (actor_id,action,entity_type,entity_id,after_data,created_at)
                   VALUES (?,'group_flow_draft_created','flow',?,?,?)""",
                (str(teacher_id), flow_id, json.dumps({"taskId": task_id, "requestHash": task["requestHash"],
                 "sourceSha256": task["sha256"], "sourceScopeHash": _hash({k: task[k] for k in SCOPE_FIELDS}),
                 "studentCount": student_count}, ensure_ascii=False), now),
            )
    if changes:
        from app.services.task_sequence_capture import capture_roster_changes
        capture_roster_changes(flow_id, teacher_id, task_id, changes)
    task.update(status="draft_ready", studentCount=student_count, updatedAt=utc_now_iso())
    task.pop("leaseToken", None)
    task.pop("leaseUntil", None)
    task.pop("error", None)
    current_state().put(PREFIX + task_id, task)
    return _public(task)
