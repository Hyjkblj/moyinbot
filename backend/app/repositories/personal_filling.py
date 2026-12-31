"""Version-bound rules and read-only personal form evidence.

Rule definitions and minimal authorization contexts use local JSON commands.
Student answers are read from SQL snapshots and never copied into outbox/state.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from datetime import UTC, datetime
from typing import Any

from app.core.database import get_connection
from app.core.extension_state import command, current_state, subject_identity, subject_key
from app.domain.flow_deadlines import resolve_deadlines
from app.domain.form_fields import normalize_form_answers, normalize_form_fields
from app.domain.personal_filling import FillingRulesRequest
from app.domain.workflow_runtime import incoming_nodes, pending_node_status
from app.repositories.branch_state import resolve_routes
from app.repositories.flow_roster import student_roster_match_sql
from app.repositories.flow_runtime_state import version_config
from app.repositories.node_configuration import current_config

Owner = int | str | dict[str, object]

FILLING_EVENT_TYPES = {"published", "deadline_reminder", "deadline_overdue",
                       "review_rejected", "review_approved"}
WRITABLE_STATES = {"available", "draft", "in_progress", "rejected", "locked", "scheduled"}


class FillingRulesConflict(ValueError):
    pass


class FillingRulesNotFound(KeyError):
    pass


class FillingTargetUnavailable(ValueError):
    pass


class FillingHistoryUnavailable(ValueError):
    pass


class FillingAccessDenied(PermissionError):
    pass


class FillingFieldSelectionError(ValueError):
    pass


def digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()


def form_node(config: dict, node_key: str) -> dict:
    node = next((node for node in config["nodes"]
                 if node["id"] == node_key and node.get("kind") == "form"), None)
    if node is None:
        raise ValueError("规则引用的表单不存在")
    return node


def schema_hash(node: dict) -> str:
    return digest({key: node.get(key) for key in ("id", "kind", "title", "requirement", "infoFields")})


def _text_field(node: dict, field_id: str) -> dict:
    field = next((field for field in normalize_form_fields(node.get("infoFields", []))
                  if field["id"] == field_id), None)
    if field is None or field.get("type") not in {"text", "textarea"}:
        raise ValueError("首期规则仅支持已存在的文本字段")
    return field


def _owner_scope(owner: Owner) -> tuple[str, tuple[object, ...]]:
    """Authorize a flow by its publisher pair with a legacy storage fallback."""
    if isinstance(owner, dict) and owner.get("userId") and owner.get("userGeneration"):
        legacy = owner.get("userId") if owner.get("accountType") == "student" else owner.get("accountId", owner.get("id"))
        return (
            "((f.publisher_user_id=? AND f.publisher_user_generation=?) "
            "OR (f.publisher_user_id IS NULL AND f.owner_id=?))",
            (owner["userId"], owner["userGeneration"], str(legacy)),
        )
    return "f.publisher_user_id IS NULL AND f.owner_id=?", (str(owner),)


def _owner_subject(connection, owner: Owner) -> str:
    """Use a stable canonical namespace after verifying its account anchor."""
    if isinstance(owner, dict):
        account_id = owner.get("accountId", owner.get("id"))
        role = owner.get("accountType", "teacher")
        user_id, generation = owner.get("userId"), owner.get("userGeneration")
    else:
        account_id = owner
        role = "teacher"
        user_id = generation = None
    if role not in {"student", "teacher"} or account_id is None:
        raise FillingRulesNotFound("用户主体无效")
    if isinstance(user_id, str) and user_id and isinstance(generation, str) and generation:
        row = connection.execute(
            f"SELECT user_id,user_generation,status"
            f"{' ,account_kind' if role == 'student' else ''} "
            f"FROM {role}_accounts WHERE id=?",
            (account_id,),
        ).fetchone()
        if (row is None or row["status"] != "active"
                or (role == "student" and row["account_kind"] != "normal")
                or (row["user_id"], row["user_generation"]) != (user_id, generation)):
            raise FillingRulesNotFound("用户主体已失效")
        if (not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", user_id)
                or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", generation)):
            raise FillingRulesNotFound("用户主体无效")
        return f"user:{user_id}:{generation}"
    try:
        return subject_key(str(role), int(account_id), connection)
    except (TypeError, ValueError) as exc:
        raise FillingRulesNotFound("用户主体已失效") from exc


def _owner_version(connection, flow_id: str, version_id: str, owner: Owner):
    predicate, args = _owner_scope(owner)
    if version_id == "draft":
        row = connection.execute(
            f"SELECT id FROM flows f WHERE f.id=? AND {predicate} "
            "AND f.kind='normal' AND f.status!='archived'",
            (flow_id, *args),
        ).fetchone()
        if row is None:
            raise FillingRulesNotFound("无权配置该流程草稿")
        return current_config(connection, flow_id)
    row = connection.execute(
        f"""SELECT v.id FROM flows f JOIN flow_versions v ON v.flow_id=f.id
           WHERE f.id=? AND v.id=? AND {predicate} AND f.kind='normal'
             AND f.status='published' AND v.status='published'
             AND v.version_no=(SELECT MAX(vv.version_no) FROM flow_versions vv
                               WHERE vv.flow_id=f.id AND vv.status='published')""",
        (flow_id, version_id, *args),
    ).fetchone()
    if row is None:
        raise FillingRulesNotFound("无权配置该发布版本")
    return version_config(connection, version_id)


def _rules_key(subject: str, flow_id: str, version_id: str) -> str:
    return f"subjects/{subject}/fillingRules/{flow_id}/{version_id}"


def _rules_view(document: dict | None) -> dict:
    document = document or {}
    rules = []
    for stored in document.get("rules", []):
        rule = {key: value for key, value in stored.items() if key != "targetSchemaHash"}
        rule["sources"] = [{key: value for key, value in source.items() if key != "schemaHash"}
                           for source in rule["sources"]]
        rules.append(rule)
    return {"generation": document.get("generation", 0), "rules": rules,
            "targetVersionNo": document.get("targetVersionNo")}


@command
def get_filling_rules(flow_id: str, version_id: str, owner: Owner) -> dict:
    with get_connection() as connection:
        subject = _owner_subject(connection, owner)
        _owner_version(connection, flow_id, version_id, owner)
        legacy_subject = None
        if isinstance(owner, dict) and owner.get("accountId", owner.get("id")) is not None:
            try:
                legacy_subject = subject_key(
                    str(owner.get("accountType", "teacher")),
                    int(owner.get("accountId", owner.get("id"))),
                    connection,
                )
            except (TypeError, ValueError):
                legacy_subject = None
    document = current_state().get(_rules_key(subject, flow_id, version_id))
    if document is None and legacy_subject and legacy_subject != subject:
        document = current_state().get(_rules_key(legacy_subject, flow_id, version_id))
    return _rules_view(document)


@command
def put_filling_rules(flow_id: str, version_id: str, owner: Owner, payload: dict) -> dict:
    request = FillingRulesRequest.model_validate(payload)
    rules = []
    with get_connection() as connection:
        subject = _owner_subject(connection, owner)
        key = _rules_key(subject, flow_id, version_id)
        predicate, args = _owner_scope(owner)
        connection.execute("PRAGMA query_only=ON")
        connection.execute("BEGIN")
        target_config = _owner_version(connection, flow_id, version_id, owner)
        old = current_state().get(key)
        if request.expectedGeneration != (old or {}).get("generation", 0):
            raise FillingRulesConflict("填写参考规则已变化，请刷新后再保存")
        target_version_no = connection.execute(
            "SELECT COALESCE(MAX(version_no),0)+1 FROM flow_versions WHERE flow_id=? AND status!='preview'", (flow_id,),
        ).fetchone()[0] if version_id == "draft" else None
        for item in request.rules:
            rule = item.model_dump(mode="json")
            target = form_node(target_config, item.targetNodeKey)
            _text_field(target, item.targetFieldId)
            rule["targetSchemaHash"] = schema_hash(target)
            for source in rule["sources"]:
                row = connection.execute(
                    f"""SELECT f.owner_id FROM flow_versions v JOIN flows f ON f.id=v.flow_id
                       WHERE v.id=? AND v.status='published' AND f.status='published'
                         AND f.kind='normal' AND {predicate}""",
                    (source["flowVersionId"], *args),
                ).fetchone()
                if row is None:
                    raise ValueError("来源须为本人拥有的正式发布表单")
                node = form_node(version_config(connection, source["flowVersionId"]), source["nodeKey"])
                for field_key in ("valueFieldId", "eventKeyFieldId", "dateFieldId"):
                    if source.get(field_key):
                        _text_field(node, source[field_key])
                source["schemaHash"] = schema_hash(node)
            rules.append(rule)
    document = {"subjectKey": subject, "flowId": flow_id, "flowVersionId": version_id,
                "generation": request.expectedGeneration + 1, "rules": rules,
                "targetVersionNo": target_version_no}
    if isinstance(owner, dict) and owner.get("userId") and owner.get("userGeneration"):
        document.update(
            ownerUserId=owner["userId"],
            ownerUserGeneration=owner["userGeneration"],
            ownerAccountType=owner.get("accountType"),
            ownerAccountId=owner.get("accountId", owner.get("id")),
        )
    current_state().put(key, document)
    return _rules_view(document)


def notification_rules(connection, flow_id: str, version_id: str) -> dict:
    """Read rules inside an authenticated local JSON command."""
    row = connection.execute(
        "SELECT owner_id,publisher_user_id,publisher_user_generation FROM flows WHERE id=?",
        (flow_id,),
    ).fetchone()
    if row is None:
        return {}
    subject = None
    if row["publisher_user_id"] and row["publisher_user_generation"]:
        subject = f"user:{row['publisher_user_id']}:{row['publisher_user_generation']}"
    if subject is None:
        account = connection.execute(
            "SELECT user_id,user_generation,status FROM teacher_accounts WHERE id=?",
            (row["owner_id"],),
        ).fetchone()
        if account is not None and account["status"] == "active" and account["user_id"] and account["user_generation"]:
            subject = f"user:{account['user_id']}:{account['user_generation']}"
    try:
        legacy_subject = subject_key("teacher", int(row["owner_id"]), connection)
    except ValueError:
        legacy_subject = None
    if subject is None:
        subject = legacy_subject
    document = current_state().get(_rules_key(subject, flow_id, version_id)) if subject else None
    if document is None and legacy_subject and subject != legacy_subject:
        document = current_state().get(_rules_key(legacy_subject, flow_id, version_id))
    if document is None:
        # Configure before publication so the existing publication notification
        # can contain suggestions. A prepared rule targets exactly the next
        # version number, never all future versions of a similarly named form.
        draft = current_state().get(_rules_key(subject, flow_id, "draft")) if subject else None
        if draft is None and legacy_subject and subject != legacy_subject:
            draft = current_state().get(_rules_key(legacy_subject, flow_id, "draft"))
        draft = draft or {}
        version = connection.execute("SELECT version_no FROM flow_versions WHERE id=? AND flow_id=?",
                                     (version_id, flow_id)).fetchone()
        if version and version["version_no"] == draft.get("targetVersionNo"):
            document = draft
    document = document or {}
    return document if document.get("flowId", flow_id) == flow_id else {}


def _web_identity(connection, node_instance_id: str, account_id: int, *, user_id=None, user_generation=None) -> dict:
    """Small identity query shared by the JSON context and read-only snapshot."""
    if user_id is not None or user_generation is not None:
        from app.repositories.assistant_scope import MEMBER_INSTANCE, MEMBERS, actor
        resolved = actor(connection, account_id, user_id, user_generation)
        kind = resolved["accountType"]
        account = connection.execute(f"SELECT must_change_password,phone FROM {kind}_accounts WHERE id=?",
                                     (resolved["accountId"],)).fetchone()
        if account["must_change_password"] or not account["phone"]:
            raise FillingAccessDenied("请先完成用户账号验证")
        row = connection.execute(MEMBERS + f""" SELECT DISTINCT f.id AS flow_id,f.owner_id,
            f.publisher_user_id,f.publisher_user_generation,v.id AS version_id,
            i.id AS instance_id,i.status AS instance_status,n.id AS node_instance_id,
            n.node_key,n.status AS node_status,n.attempt_no,n.attempt_reset_no,r.assignment_revision
            FROM node_instances n JOIN flow_instances i ON i.id=n.flow_instance_id
            JOIN flow_versions v ON v.id=i.flow_version_id AND v.status='published'
            JOIN flows f ON f.id=v.flow_id AND f.status='published' AND f.kind='normal'
            JOIN members m ON m.flow_id=f.id AND {MEMBER_INSTANCE}
            JOIN flow_roster_entries r ON r.id=m.member_id
            WHERE n.id=? AND (m.member_key=? OR (m.student_account_id=? AND ?='student'))
              AND v.version_no=(SELECT MAX(vv.version_no) FROM flow_versions vv
                                WHERE vv.flow_id=f.id AND vv.status='published')
              AND NOT EXISTS(SELECT 1 FROM flow_preview_sessions p WHERE p.flow_instance_id=i.id)""",
            (node_instance_id, f"user:{user_id}:{user_generation}", resolved["accountId"], kind),
        ).fetchone()
        if row is None:
            raise FillingRulesNotFound("当前节点不存在或无权访问")
        return dict(row)
    row = connection.execute(
        f"""SELECT f.id AS flow_id, f.owner_id, f.publisher_user_id, f.publisher_user_generation,
                  v.id AS version_id, i.id AS instance_id, i.status AS instance_status,
                  n.id AS node_instance_id, n.node_key, n.status AS node_status,
                  n.attempt_no, n.attempt_reset_no, a.must_change_password, a.phone,
                  (SELECT r.assignment_revision FROM flow_roster_entries r
                    WHERE r.id=i.assignment_id) AS assignment_revision
           FROM node_instances n
           JOIN flow_instances i ON i.id=n.flow_instance_id AND i.student_account_id=?
           JOIN student_accounts a ON a.id=i.student_account_id
             AND a.status='active' AND a.account_kind='normal'
           JOIN flow_versions v ON v.id=i.flow_version_id AND v.status='published'
           JOIN flows f ON f.id=v.flow_id AND f.status='published' AND f.kind='normal'
           WHERE n.id=?
             AND v.version_no=(SELECT MAX(vv.version_no) FROM flow_versions vv
                               WHERE vv.flow_id=f.id AND vv.status='published')
             AND EXISTS(SELECT 1 FROM flow_roster_entries r WHERE r.flow_id=f.id
                        AND {student_roster_match_sql()} AND r.status='active')
             AND NOT EXISTS(SELECT 1 FROM flow_preview_sessions p WHERE p.flow_instance_id=i.id)""",
        (account_id, node_instance_id),
    ).fetchone()
    if row is None:
        raise FillingRulesNotFound("当前节点不存在或无权访问")
    if row["must_change_password"] or not row["phone"]:
        raise FillingAccessDenied("请先完成学生账号验证")
    return {key: value for key, value in dict(row).items() if key not in {"must_change_password", "phone"}}


@command
def student_filling_context(node_instance_id: str, account_id: int, *, user_id=None, user_generation=None) -> dict:
    """Authenticated local JSON read; history computation stays outside its lock."""
    try:
        with get_connection() as connection:
            connection.execute("PRAGMA query_only=ON")
            connection.execute("PRAGMA busy_timeout=1000")
            connection.execute("BEGIN")
            try:
                if user_id is not None or user_generation is not None:
                    from app.repositories.assistant_scope import actor
                    subject = actor(connection, account_id, user_id, user_generation)["subjectKey"]
                else:
                    subject = subject_key("student", account_id, connection)
            except ValueError as exc:
                raise FillingAccessDenied("学生账号身份已变化") from exc
            target = _web_identity(connection, node_instance_id, account_id,
                                   user_id=user_id, user_generation=user_generation)
            rules = notification_rules(connection, target["flow_id"], target["version_id"])
    except sqlite3.DatabaseError as exc:
        # Marshal a registered exception through the JSON service, never a raw
        # database error that the RPC client would turn into a plain ValueError.
        raise FillingHistoryUnavailable("个人参考暂不可用") from exc
    return {"subjectKey": subject, "targetIdentity": target, "rules": rules,
            **({"userId": user_id, "userGeneration": user_generation} if user_id else {})}


def student_filling_target(connection, context: dict, field_ids: list[str] | None, *, now: datetime) -> dict:
    """Project a real student's currently writable form without advancing state.

    Unlike notification_target, server drafts do not filter fields: the browser
    may have cleared a previously saved answer without saving the new draft.
    """
    role, account_id = subject_identity(context["subjectKey"])
    try:
        current_subject = subject_key(role, account_id, connection)
    except ValueError as exc:
        raise FillingAccessDenied("学生账号身份已变化") from exc
    if (role != "student" and not context.get("userId")) or current_subject != context["subjectKey"]:
        raise FillingAccessDenied("学生账号代次已变化")
    expected = context["targetIdentity"]
    current = _web_identity(connection, expected["node_instance_id"], account_id,
                            **({"user_id": context["userId"], "user_generation": context["userGeneration"]}
                               if context.get("userId") else {}))
    if current != expected:
        raise FillingTargetUnavailable("当前填写节点已变化，请刷新后重试")
    if current["instance_status"] != "in_progress" or current["node_status"] not in WRITABLE_STATES:
        raise FillingTargetUnavailable("当前节点不可填写")
    config = version_config(connection, current["version_id"])
    try:
        node = form_node(config, current["node_key"])
    except ValueError as exc:
        raise FillingTargetUnavailable("当前节点暂不支持个人填写参考") from exc
    _, skipped, ready = resolve_routes(connection, current["instance_id"], config)
    deadlines = resolve_deadlines(config)
    overrides = connection.execute(
        "SELECT node_key,deadline_at FROM node_deadline_overrides WHERE flow_instance_id=?",
        (current["instance_id"],),
    ).fetchall()
    deadlines.update({row["node_key"]: row["deadline_at"] for row in overrides})
    key = current["node_key"]
    if (key in skipped or key not in ready
            or pending_node_status(True, node.get("startAt"), deadlines.get(key), now, kind="form") != "available"):
        raise FillingTargetUnavailable("当前节点尚未开放、已截止或不在当前分支")
    fields = [field for field in normalize_form_fields(node.get("infoFields", []))
              if field["type"] in {"text", "textarea"}]
    if field_ids is not None:
        if (not 1 <= len(field_ids) <= 20 or len(set(field_ids)) != len(field_ids)
                or any(not isinstance(key, str) or not 1 <= len(key) <= 100 for key in field_ids)):
            raise FillingFieldSelectionError("每次请选择 1 至 20 个不重复字段")
        selected = set(field_ids)
        if not selected <= {field["id"] for field in fields}:
            raise FillingFieldSelectionError("所选字段不是当前节点的有效文本字段")
        fields = [field for field in fields if field["id"] in selected]
    return {"instanceId": current["instance_id"], "flowVersionId": current["version_id"],
            "nodeInstanceId": current["node_instance_id"], "nodeKey": key,
            "attemptNo": current["attempt_no"],
            "fields": [{"nodeKey": key, "nodeTitle": node.get("title") or "信息填写",
                        "field": field, "schemaHash": schema_hash(node)} for field in fields],
            "targetHash": digest({"identity": current, "config": config,
                                  "ready": sorted(ready), "skipped": sorted(skipped), "deadlines": deadlines})}


def notification_target(connection, context: dict, *, now: datetime | None = None) -> dict | None:
    """Authorize and project the precise current event target without writes."""
    if context["eventType"] not in FILLING_EVENT_TYPES:
        return None
    role, account_id = subject_identity(context["subjectKey"])
    if subject_key(role, account_id, connection) != context["subjectKey"]:
        raise FillingTargetUnavailable("通知账号代次已变化")
    payload = context["payload"]
    if role == "student":
        row = connection.execute(
            f"""SELECT f.id AS flow_id, v.id AS version_id, i.id AS instance_id,
                      i.status AS instance_status, a.must_change_password, a.phone
               FROM student_accounts a
               JOIN flow_roster_entries r ON {student_roster_match_sql()} AND r.status='active'
               JOIN flows f ON f.id=r.flow_id AND f.status='published' AND f.kind='normal'
               JOIN flow_versions v ON v.flow_id=f.id AND v.status='published'
               LEFT JOIN flow_instances i ON i.flow_version_id=v.id AND i.student_account_id=a.id
               WHERE a.id=? AND a.status='active' AND a.account_kind='normal'
                 AND f.id=? AND v.id=?
                 AND v.version_no=(SELECT MAX(vv.version_no) FROM flow_versions vv
                                   WHERE vv.flow_id=f.id AND vv.status='published')
                 AND NOT EXISTS(SELECT 1 FROM flow_preview_sessions p WHERE p.flow_instance_id=i.id)""",
            (account_id, payload.get("flowId"), payload.get("flowVersionId")),
        ).fetchone()
    else:
        from app.repositories.assistant_scope import MEMBER_INSTANCE, MEMBERS

        account = connection.execute(
            "SELECT user_id,user_generation,must_change_password,phone FROM teacher_accounts "
            "WHERE id=? AND status='active'", (account_id,),
        ).fetchone()
        canonical = context.get("canonicalSubject") or {}
        expected_pair = (context.get("userId") or canonical.get("userId"),
                         context.get("userGeneration") or canonical.get("userGeneration"))
        if account is None or (account["user_id"], account["user_generation"]) != expected_pair:
            raise FillingTargetUnavailable("通知账号代次已变化")
        member_key = f"user:{account['user_id']}:{account['user_generation']}"
        row = connection.execute(
            MEMBERS + f""" SELECT f.id AS flow_id, v.id AS version_id, i.id AS instance_id,
                      i.status AS instance_status, ? AS must_change_password, ? AS phone
               FROM members m
               JOIN flows f ON f.id=m.flow_id AND f.status='published' AND f.kind='normal'
               JOIN flow_versions v ON v.flow_id=f.id AND v.status='published'
               LEFT JOIN flow_instances i ON i.flow_version_id=v.id
                 AND i.receiver_user_id=m.receiver_user_id
                 AND i.receiver_user_generation=m.receiver_user_generation
                 AND {MEMBER_INSTANCE}
               WHERE m.member_key=? AND f.id=? AND v.id=?
                 AND v.version_no=(SELECT MAX(vv.version_no) FROM flow_versions vv
                                   WHERE vv.flow_id=f.id AND vv.status='published')
                 AND NOT EXISTS(SELECT 1 FROM flow_preview_sessions p WHERE p.flow_instance_id=i.id)""",
            (account["must_change_password"], account["phone"], member_key,
             payload.get("flowId"), payload.get("flowVersionId")),
        ).fetchone()
    if row is None:
        raise FillingTargetUnavailable("通知目标已失效或不再有访问权限")
    # Approval notifications remain useful after the whole flow completed.
    if (row["instance_status"] in {"completed", "cancelled", "invalidated"}
            and not (context["eventType"] == "review_approved" and row["instance_status"] == "completed")):
        raise FillingTargetUnavailable("通知目标已完成或失效")
    config = version_config(connection, row["version_id"])
    instance_id = row["instance_id"]
    nodes = connection.execute("SELECT * FROM node_instances WHERE flow_instance_id=?",
                               (instance_id,)).fetchall() if instance_id else []
    by_key = {item["node_key"]: dict(item) for item in nodes}
    if instance_id:
        _, skipped, ready = resolve_routes(connection, instance_id, config)
    else:
        skipped = set()
        ready = {key for key, parents in incoming_nodes(config).items() if not parents}
    deadlines = resolve_deadlines(config)
    if instance_id:
        deadlines.update({item["node_key"]: item["deadline_at"] for item in connection.execute(
            "SELECT node_key,deadline_at FROM node_deadline_overrides WHERE flow_instance_id=?", (instance_id,))})
    drafts = {item["node_key"]: json.loads(item["payload"]) for item in connection.execute(
        """SELECT n.node_key,d.payload FROM node_drafts d JOIN node_instances n ON n.id=d.node_instance_id
           WHERE n.flow_instance_id=?""", (instance_id,))} if instance_id else {}
    filled = {}
    event_type = context["eventType"]
    node_id = payload.get("nodeInstanceId")
    if event_type != "published":
        stored = next((item for item in nodes if item["id"] == node_id), None)
        if (stored is None or (payload.get("nodeKey") is not None
                               and payload.get("nodeKey") != stored["node_key"])
                or payload.get("flowInstanceId", instance_id) != instance_id):
            raise FillingTargetUnavailable("通知节点不属于当前学生目标")
        if event_type.startswith("review_"):
            submission = connection.execute(
                """SELECT id,status FROM node_submissions WHERE node_instance_id=?
                   AND attempt_no=? AND attempt_no>?""",
                (node_id, stored["attempt_no"], stored["attempt_reset_no"]),
            ).fetchone()
            expected = "approved" if event_type == "review_approved" else "rejected"
            if (submission is None or submission["id"] != payload.get("submissionId")
                    or submission["status"] != expected or stored["status"] != expected):
                raise FillingTargetUnavailable("审核通知来源已变化")
        else:
            key = stored["node_key"]
            if (key not in ready or key in skipped or stored["status"] not in WRITABLE_STATES | {"audit_error", "expired"}
                    or deadlines.get(key) != payload.get("deadlineAt")):
                raise FillingTargetUnavailable("截止提醒目标已变化")
    fields = []
    for node in config["nodes"]:
        key = node["id"]
        if node.get("kind") != "form" or key not in ready or key in skipped:
            continue
        stored = by_key.get(key)
        if event_type != "published" and (not stored or stored["id"] != node_id):
            continue
        if event_type == "review_approved" or (stored and stored["status"] not in WRITABLE_STATES):
            continue
        if pending_node_status(True, node.get("startAt"), deadlines.get(key), now or datetime.now(UTC), kind="form") != "available":
            continue
        # Drafts are never history. Inspect only whether a current target field
        # already contains an answer, then discard values from the projection.
        answers = normalize_form_answers(node, drafts.get(key) or {}, strict=False)
        filled[key] = []
        for field in normalize_form_fields(node.get("infoFields", [])):
            answer = answers.get(field["answerKey"])
            has_answer = (bool(answer.strip()) if isinstance(answer, str)
                          else isinstance(answer, dict) and bool(answer.get("selectedOptionId") or answer.get("selectedOptionIds")))
            if has_answer:
                filled[key].append(field["id"])
                continue
            fields.append({"nodeKey": key, "nodeTitle": node.get("title") or "信息填写",
                           "nodeInstanceId": stored["id"] if stored else None,
                           "field": field, "schemaHash": schema_hash(node)})
    if row["must_change_password"] or not row["phone"]:
        fields = []
    return {"flowId": row["flow_id"], "flowVersionId": row["version_id"],
            "flowInstanceId": instance_id, "fields": fields,
            "targetHash": digest({"config": config, "nodes": by_key, "ready": sorted(ready),
                                  "skipped": sorted(skipped), "deadlines": deadlines, "filledFields": filled})}


def source_record(connection, account_id: int, source: dict, *, user_id=None, user_generation=None) -> tuple[dict | None, dict]:
    """One current attempt per explicitly mapped source; never count attempts."""
    canonical = user_id is not None or user_generation is not None
    if canonical:
        from app.repositories.assistant_scope import MEMBER_INSTANCE, MEMBERS, actor
        actor(connection, account_id, user_id, user_generation)
        row = connection.execute(MEMBERS + """ SELECT v.flow_id,f.owner_id,f.publisher_user_id,f.publisher_user_generation
            FROM flow_versions v JOIN flows f ON f.id=v.flow_id
            JOIN members m ON m.flow_id=f.id AND m.member_key=?
            WHERE v.id=? AND v.status='published' AND f.status='published' AND f.kind='normal'""",
            (f"user:{user_id}:{user_generation}", source["flowVersionId"])).fetchone()
    else:
        row = connection.execute(
            f"""SELECT v.flow_id, f.owner_id, f.publisher_user_id, f.publisher_user_generation
               FROM flow_versions v JOIN flows f ON f.id=v.flow_id
               JOIN flow_roster_entries r ON r.flow_id=f.id AND r.status='active'
               JOIN student_accounts a ON {student_roster_match_sql()}
               WHERE v.id=? AND a.id=? AND a.status='active' AND a.account_kind='normal'
                 AND v.status='published' AND f.status='published' AND f.kind='normal'""",
            (source["flowVersionId"], account_id),
        ).fetchone()
    if row is None:
        raise FillingHistoryUnavailable("填写参考来源已删除或权限已变化")
    config = version_config(connection, source["flowVersionId"])
    node = form_node(config, source["nodeKey"])
    if schema_hash(node) != source["schemaHash"]:
        raise FillingRulesConflict("来源字段定义已变化，请重新核对规则")
    if canonical:
        record = connection.execute(MEMBERS + f""" SELECT DISTINCT i.id AS instance_id,i.status AS instance_status,
            n.id AS node_instance_id,n.status AS node_status,n.attempt_no,n.attempt_reset_no,
            s.id AS submission_id,s.status,s.payload_snapshot,s.submitted_at
            FROM flow_instances i JOIN flow_versions v ON v.id=i.flow_version_id
            JOIN members m ON m.flow_id=v.flow_id AND m.member_key=? AND {MEMBER_INSTANCE}
            JOIN node_instances n ON n.flow_instance_id=i.id AND n.node_key=?
            LEFT JOIN node_submissions s ON s.node_instance_id=n.id AND s.attempt_no=n.attempt_no
            WHERE i.flow_version_id=?
              AND NOT EXISTS(SELECT 1 FROM flow_preview_sessions p WHERE p.flow_instance_id=i.id)""",
            (f"user:{user_id}:{user_generation}", source["nodeKey"], source["flowVersionId"])).fetchone()
    else:
        record = connection.execute(
            """SELECT i.id AS instance_id,i.status AS instance_status,n.id AS node_instance_id,
                      n.status AS node_status,n.attempt_no,n.attempt_reset_no,s.id AS submission_id,
                      s.status,s.payload_snapshot,s.submitted_at
               FROM flow_instances i JOIN node_instances n ON n.flow_instance_id=i.id AND n.node_key=?
               LEFT JOIN node_submissions s ON s.node_instance_id=n.id AND s.attempt_no=n.attempt_no
               WHERE i.flow_version_id=? AND i.student_account_id=?
                 AND NOT EXISTS(SELECT 1 FROM flow_preview_sessions p WHERE p.flow_instance_id=i.id)""",
            (source["nodeKey"], source["flowVersionId"], account_id),
        ).fetchone()
    signature = {
        "source": source,
        "ownerId": row["owner_id"],
        "ownerUserId": row["publisher_user_id"],
        "ownerUserGeneration": row["publisher_user_generation"],
        "record": dict(record) if record else None,
    }
    if record is None:
        return None, signature
    _, skipped, ready = resolve_routes(connection, record["instance_id"], config)
    signature.update(skipped=sorted(skipped), ready=sorted(ready))
    if (record["instance_status"] in {"cancelled", "invalidated"}
            or record["node_status"] != "approved" or record["status"] != "approved"
            or record["attempt_no"] <= record["attempt_reset_no"]
            or source["nodeKey"] in skipped or source["nodeKey"] not in ready):
        return None, signature
    return {**dict(record), "flowId": row["flow_id"], "node": node}, signature
