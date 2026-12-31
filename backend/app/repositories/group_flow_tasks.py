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


def _administrator_account(anchor, connection):
    if isinstance(anchor, str) and anchor.startswith("u_"):
        matches = []
        for kind in ("student", "teacher"):
            row = connection.execute(f"SELECT * FROM {kind}_accounts WHERE user_id=?", (anchor,)).fetchone()
            if row is not None:
                matches.append((kind, row))
        if len(matches) != 1:
            raise GroupFlowError("管理员主体映射不唯一或已失效")
        return matches[0]
    row = connection.execute("SELECT * FROM teacher_accounts WHERE id=?", (int(anchor),)).fetchone()
    return "teacher", row


def _teacher(teacher_id: int | str, expected: str | None = None, connection=None) -> str:
    from app.repositories.administrator_roles import is_administrator
    from app.repositories.users import resolve_mapping

    own = connection is None
    db = connection or get_connection()
    try:
        kind, row = _administrator_account(teacher_id, db)
        if row is None or not is_administrator(kind, row, db) or row["must_change_password"]:
            raise GroupFlowError("经办管理员已失效或需先修改初始密码")
        subject = subject_key(kind, row["id"], connection=db)
        if expected is not None and expected != subject:
            raise GroupFlowError("管理员账号代次已变化")
        if not row["user_id"] or not row["user_generation"]:
            raise GroupFlowError("管理员尚未完成统一身份映射")
        resolve_mapping(row["user_id"], row["user_generation"], subject)
        return subject
    except (ValueError, KeyError, TypeError) as exc:
        raise GroupFlowError("经办管理员身份已失效") from exc
    finally:
        if own:
            db.close()


def _teacher_pair(teacher_id: int | str, connection=None) -> tuple[str | None, str | None]:
    own = connection is None
    db = connection or get_connection()
    try:
        _, row = _administrator_account(teacher_id, db)
        return (row["user_id"], row["user_generation"]) if row else (None, None)
    finally:
        if own:
            db.close()


def _administrator_grant_revision(teacher_id: int | str, connection) -> str:
    """Fence a group grant to the exact administrator-role grant generation."""
    from app.repositories.administrator_roles import administrator_grant_revision

    kind, row = _administrator_account(teacher_id, connection)
    if row is None:
        raise GroupFlowError("经办管理员已失效")
    revision = administrator_grant_revision(connection, kind, row)
    if not revision:
        raise GroupFlowError("经办管理员授权已撤销")
    return revision


def _sender_binding(scope, user_id, generation):
    from app.services.bot_integration import BotBindingError, resolve_binding

    try:
        binding = resolve_binding(corp_id=scope["channelId"], platform="wecom_ai_bot", wecom_user_id=scope["senderId"])
    except BotBindingError as exc:
        raise GroupFlowError("群发送者须先绑定当前管理员账号") from exc
    if (binding["moyinUserId"], binding["moyinUserGeneration"]) != (user_id, generation):
        raise GroupFlowError("群发送者绑定与经办管理员不一致")
    return binding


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
        raise GroupFlowError("当前群发送者尚未获得创建流程授权，请由经办管理员配置")
    if expected_revision is not None and grant["revision"] != expected_revision:
        raise GroupFlowError("群创建授权已变更，请重新发起")
    _teacher(grant["teacherId"], grant["teacherSubject"], connection)
    if connection is None:
        with get_connection() as db:
            role_revision = _administrator_grant_revision(grant["teacherId"], db)
    else:
        role_revision = _administrator_grant_revision(grant["teacherId"], connection)
    if grant.get("administratorGrantRevision") != role_revision:
        raise GroupFlowError("管理员授权已撤销或重新授予，群创建授权需重新配置")
    user_id, generation = _canonical_teacher(grant["teacherId"], connection=connection)
    if (grant.get("teacherUserId"), grant.get("teacherUserGeneration")) != (user_id, generation):
        raise GroupFlowError("群任务授权主体或用户代次已变化，请重新配置")
    binding = _sender_binding(scope, user_id, generation)
    if (grant.get("bindingId"), grant.get("bindingGeneration"), grant.get("boundAt")) != (
            binding["bindingId"], binding["bindingGeneration"], binding["boundAt"]):
        raise GroupFlowError("群授权的绑定已变化，请管理员重新配置")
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
def set_grant(teacher_id: int | str, scope: dict[str, str], class_names: list[str], enabled: bool = True,
              *, user_id: str | None = None, user_generation: str | None = None,
              management_record: dict | None = None):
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
    if enabled and existing is not None and existing["teacherSubject"] != subject:
        raise GroupFlowError("该来源授权属于其他管理员，不能覆盖")
    if not enabled and existing is None:
        raise GroupFlowError("群创建授权不存在，无需停用")
    if enabled:
        with get_connection() as connection:
            available = {item["className"] for item in _roster_classes(connection)}
        if not set(classes).issubset(available):
            raise GroupFlowError("所选班级没有当前有效已注册学生，请先核对系统名单")
    with get_connection() as connection:
        connection.execute("BEGIN")
        if management_record is not None:
            from fastapi import HTTPException

            from app.repositories.administrator_roles import management_actor
            try:
                actor = management_actor(connection, management_record)
            except HTTPException as exc:
                raise GroupFlowError("管理会话或权限已变化，请重新登录") from exc
            if actor != f"user:{canonical_id}:{canonical_generation}":
                raise GroupFlowError("管理会话与授权用户不一致")
        _teacher(teacher_id, subject, connection=connection)
        current_id, current_generation = _canonical_teacher(teacher_id, connection=connection)
        if (current_id, current_generation) != (canonical_id, canonical_generation):
            raise GroupFlowError("经办用户代次已变化")
        admin_grant_revision = _administrator_grant_revision(teacher_id, connection)
    binding = _sender_binding(scope, canonical_id, canonical_generation) if enabled else None
    result = {**scope, "bindingId": binding["bindingId"] if binding else None,
              "bindingGeneration": binding["bindingGeneration"] if binding else None,
              "boundAt": binding["boundAt"] if binding else None,
              "teacherId": teacher_id, "teacherUserId": canonical_id,
              "teacherUserGeneration": canonical_generation,
              "teacherSubject": subject, "subjectKey": subject,
              "administratorGrantRevision": admin_grant_revision,
              "classNames": classes, "enabled": bool(enabled), "revision": uuid.uuid4().hex,
              "updatedAt": utc_now_iso()}
    if not enabled:
        # Revoking a stale grant must never silently transfer its ownership.
        result = {**existing, "enabled": False, "revision": result["revision"],
                  "updatedAt": result["updatedAt"]}
    current_state().put(key, result)
    current_state().put("pendingAudits/" + uuid.uuid4().hex, {
        "actorId": f"user:{canonical_id}:{canonical_generation}", "action": "group_flow_grant_changed", "entityId": _hash(scope),
        "subjectKey": subject, "at": utc_now_iso(),
        "details": {"enabled": bool(enabled), "classNames": classes, **scope},
    })
    return {k: v for k, v in result.items() if k not in {"teacherSubject", "subjectKey"}}


@command
def list_grants(teacher_id: int | str, *, user_id: str | None = None, user_generation: str | None = None):
    subject = _teacher(teacher_id)
    canonical_id, canonical_generation = _canonical_teacher(
        teacher_id, user_id=user_id, user_generation=user_generation)
    result = []
    for _, grant in current_state().scan(GRANTS):
        if grant.get("teacherSubject") != subject:
            continue
        stored_pair = (grant.get("teacherUserId"), grant.get("teacherUserGeneration"))
        if stored_pair not in {(None, None), (canonical_id, canonical_generation)}:
            continue
        item = {k: v for k, v in grant.items() if k not in {"teacherSubject", "subjectKey"}}
        item["authorizationStatus"] = "disabled"
        if grant.get("enabled"):
            try:
                _grant({field: grant.get(field) for field in SCOPE_FIELDS})
            except GroupFlowError as exc:
                item.update(authorizationStatus="requires_reconfiguration", authorizationReason=str(exc))
            else:
                item["authorizationStatus"] = "active"
        result.append(item)
    return result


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
            task.update(status="failed", error="创建授权或经办管理员已失效，请重新配置后发起", updatedAt=utc_now_iso())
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
                        + "\n\n群内创建要求（管理员发布前核对；固定结构以外的要求未自动应用）：\n"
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
            description = ("群文档生成草稿，待管理员核对后发布。截止时间未自动设置；文件格式 PDF/DOCX、5 MiB 为待核对默认值。"
                           "完整群内创建要求保留在阅读通知节点末尾，须由管理员逐项核对。")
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
            roster, changes = import_roster_transaction(connection, flow_id, {"accountId": teacher_id,
                                                         "userId": task["teacherUserId"], "userGeneration": task["teacherUserGeneration"]}, [], "群任务班级选择",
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


@command
def publish_draft(task_id: str, scope: dict[str, str]):
    """Explicitly publish a reviewed group draft after a second authorization check."""
    task = _owned_task(task_id, scope)
    status = task.get("status")
    if status not in {"draft_ready", "published"}:
        raise GroupFlowError("当前群任务尚未生成可发布草稿")
    grant = _grant(scope, task["className"], expected_revision=task["grantRevision"])
    # SQL publication commits before this JSON owner command acknowledges the
    # task state. If that acknowledgement is lost, reconcile the existing
    # published version instead of attempting a second publish with a stale
    # expected version baseline.
    with get_connection() as connection:
        published = connection.execute(
            """SELECT v.id FROM flows f JOIN flow_versions v ON v.flow_id=f.id
               WHERE f.id=? AND f.owner_id=? AND f.kind='normal'
                 AND f.status='published' AND v.status='published'
               ORDER BY v.version_no DESC LIMIT 1""",
            (task["flowId"], str(task["teacherId"])),
        ).fetchone()
    if published is not None:
        task.update(status="published", flowVersionId=published["id"], updatedAt=utc_now_iso())
        task.pop("error", None)
        current_state().put(PREFIX + task_id, task)
        return _public(task)
    if status == "published":
        raise GroupFlowError("任务发布回执与正式版本不一致，请管理员核对流程")
    try:
        from app.repositories.workflows import publish_flow

        result = publish_flow(
            task["flowId"], task["teacherId"],
            administrator_authorization={
                "userId": task["teacherUserId"],
                "userGeneration": task["teacherUserGeneration"],
                "roleRevision": grant["administratorGrantRevision"],
            },
        )
    except (KeyError, ValueError) as exc:
        raise GroupFlowError("草稿发布校验未通过，流程仍保持草稿状态") from exc
    task.update(status="published", flowVersionId=result.get("flowVersionId"), updatedAt=utc_now_iso())
    current_state().put(PREFIX + task_id, task)
    return _public(task)
