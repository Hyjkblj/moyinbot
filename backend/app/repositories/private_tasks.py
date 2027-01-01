"""User-owned private tasks on the existing workflow and assignment tables."""

import base64
import hashlib
import json
from contextlib import closing, contextmanager, nullcontext
from datetime import timedelta
from uuid import uuid4

from app.core.config import settings
from app.core.database import get_connection
from app.core.organization_authorization import organization_authorization
from app.domain.node_configuration import public_config
from app.domain.task_access import TaskError, can_manage_task, may_show_publisher_result, require_revision, task_not_found
from app.domain.workflow import FlowValidationError, validate_flow_config
from app.domain.workflow_runtime import deadline_has_passed, parse_datetime
from app.repositories import organizations, task_files
from app.repositories.users import ACTIVE_USER_DIRECTORY as DIRECTORY
from app.repositories.workflows import canonical_json
from app.services.security import utc_now, utc_now_iso
from app.services.user_identity import recheck_user_session

RECEIVER_MATCH = """r.flow_id=f.id AND r.binding_state='bound' AND r.status='active'
                   AND r.receiver_user_id=:user_id AND r.receiver_user_generation=:generation
                   AND r.received_at IS NOT NULL"""
PUBLISHER_MATCH = "(f.publisher_user_id=:user_id AND f.publisher_user_generation=:generation)"
SHARED_MATCH = """(f.visibility='authenticated' OR (f.visibility='organization' AND EXISTS (
                      SELECT 1 FROM json_each(f.visibility_org_ids_json) organization
                      WHERE organization.value IN (
                          SELECT value FROM json_each(CASE WHEN f.include_descendants
                              THEN :ancestors ELSE :direct END)
                      )
                  )))"""


@contextmanager
def task_transaction(user: dict, *, write: bool = False):
    with closing(get_connection()) as connection, connection:
        connection.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        recheck_user_session(connection, user)
        yield connection


def _digest(value) -> str:
    return hashlib.sha256(canonical_json(value).encode()).hexdigest()


def _pair(user: dict) -> tuple[str, str]:
    return user["userId"], user["userGeneration"]


def _mutation_receipt(connection, receipt_id, request_hash):
    row = connection.execute(
        """SELECT after_data,created_at FROM audit_logs WHERE action='unified_operation_committed'
           AND entity_type='user_operation' AND entity_id=?""", (receipt_id,),
    ).fetchone()
    if row:
        receipt = json.loads(row["after_data"])
        if receipt["requestHash"] != request_hash:
            raise TaskError(409, "IDEMPOTENCY_CONFLICT", "此操作标识已用于不同请求")
        if parse_datetime(row["created_at"]) <= utc_now() - timedelta(days=30):
            raise TaskError(409, "OPERATION_EXPIRED", "操作回执已超过重试期限")
        return receipt["result"]
    return None


def mutation(connection, user: dict, key: str, action: str, command: dict, execute):
    """Store a small, non-content receipt in the same transaction as the change."""
    receipt_id = _digest([*_pair(user), key])
    request_hash = _digest([action, command])
    replay = _mutation_receipt(connection, receipt_id, request_hash)
    if replay is not None:
        return replay
    result = execute(receipt_id)
    connection.execute(
        """INSERT INTO audit_logs(actor_id,action,entity_type,entity_id,after_data,created_at)
           VALUES (?,'unified_operation_committed','user_operation',?,?,?)""",
        (user["userId"], receipt_id, canonical_json({
            "requestHash": request_hash, "taskId": result["taskId"], "result": result,
        }), utc_now_iso()),
    )
    return result


def record_task_event(
    connection, actor: dict, subject: tuple[str, str], task, event_type: str, *,
    operation: str, version_id: str, now: str, assignment=None, relation=None, **references,
) -> None:
    event_id = _digest([operation, event_type, *subject, assignment["id"] if assignment is not None else None])
    event = {
        "schemaVersion": 2, "eventId": event_id, "eventType": event_type,
        "actorUserId": actor["userId"], "subjectUserId": subject[0], "subjectGeneration": subject[1],
        "taskRelation": relation or ("publisher" if event_type in {"task.published", "task.submission_received"} else "receiver"),
        "taskId": task["id"], "taskVersionId": version_id, "occurredAt": now,
        "operationId": operation, "sourceRevision": task["draft_revision"],
        "permissionRevision": task["acl_revision"], **references,
    }
    if assignment is not None:
        event.update(assignmentId=assignment["id"], assignmentRevision=assignment["assignment_revision"])
    connection.execute(
        """INSERT OR IGNORE INTO audit_logs(actor_id,action,entity_type,entity_id,after_data,created_at)
           VALUES (?,?,'unified_task_event',?,?,?)""",
        (actor["userId"], event_type, event_id, canonical_json(event), now),
    )


def _assignment_event(connection, actor, task, assignment, event_type, operation, version_id, now):
    record_task_event(
        connection, actor, (assignment["receiver_user_id"], assignment["receiver_user_generation"]),
        task, event_type, operation=operation, version_id=version_id, now=now, assignment=assignment,
    )


def _scope_arguments(scope):
    return {"direct": canonical_json(scope["directIds"]), "ancestors": canonical_json(scope["ancestorIds"])}


def load_task(connection, user, task_id: str, *, org_scope=None, lookup_organization=False):
    task = connection.execute(
        "SELECT * FROM flows WHERE id=? AND authoring_mode='simple' AND kind='normal'", (task_id,),
    ).fetchone()
    if task is None:
        raise task_not_found()
    owner = can_manage_task(task, user)
    assignment = None
    if task["status"] == "published":
        assignment = connection.execute(
            """SELECT * FROM flow_roster_entries WHERE flow_id=? AND binding_state='bound'
               AND receiver_user_id=? AND receiver_user_generation=? AND status='active'
               AND received_at IS NOT NULL""", (task_id, *_pair(user)),
        ).fetchone()
    if owner or assignment is not None:
        return task, owner, assignment, None
    if task["status"] == "published":
        if task["visibility"] == "authenticated":
            return task, False, None, None
        if task["visibility"] == "organization":
            if org_scope is None and lookup_organization:
                with organizations.owner_errors():
                    org_scope = organizations.scope(*_pair(user))
            if org_scope is not None and connection.execute(
                f"SELECT 1 FROM flows f WHERE f.id=:task AND {SHARED_MATCH}",
                {"task": task_id, **_scope_arguments(org_scope)},
            ).fetchone():
                return task, False, None, org_scope["organizationRevision"]
    raise task_not_found()


def _owned_task(connection, user, task_id, *, lookup_organization=False):
    task, owner, _, _ = load_task(connection, user, task_id, lookup_organization=lookup_organization)
    if not owner:
        raise TaskError(403, "ACTION_FORBIDDEN", "仅发布者可以管理此任务")
    return task


def _require_task_status(task, *allowed):
    if task["status"] not in allowed:
        raise TaskError(409, "TASK_NOT_EDITABLE", "当前任务状态不允许此操作")


def published_version(connection, task_id):
    version = connection.execute(
        """SELECT * FROM flow_versions WHERE flow_id=? AND status='published'
           ORDER BY version_no DESC LIMIT 1""", (task_id,),
    ).fetchone()
    if version is None:
        raise task_not_found()
    return version


def _build_draft(command: dict) -> tuple[str, str, str]:
    name, description = command["name"].strip(), command["description"].strip()
    if not name or not description:
        raise TaskError(422, "INVALID_TASK", "请填写任务标题和说明")
    step = {
        "id": "response", "kind": command["stepKind"], "title": name,
        "completionPolicy": "on_submit", "resultVisibility": command["resultVisibility"],
        "autoApprove": True,
    }
    if command["deadlineAt"]:
        step["deadlineAt"] = command["deadlineAt"]
    if step["kind"] == "form":
        step["infoFields"] = [
            {"id": "response", "label": "回复内容", "type": "textarea", "required": True, "maxLength": 4000},
        ]
    config = {"authoringMode": "simple", "nodes": [step], "edges": []}
    try:
        validate_flow_config(config, require_publishable=True)
    except FlowValidationError as exc:
        raise TaskError(422, "POLICY_CONFLICT", str(exc)) from exc
    return name, description, canonical_json(public_config(config))


def create_task(user, key, command):
    name, description, config = _build_draft(command)
    with task_transaction(user, write=True) as connection:
        def create(_operation):
            task_id, now = str(uuid4()), utc_now_iso()
            connection.execute(
                """INSERT INTO flows
                   (id,name,description,owner_id,authoring_mode,publisher_user_id,publisher_user_generation,
                    draft_config,created_at,updated_at)
                   VALUES (?,?,?,?,'simple',?,?,?,?,?)""",
                (task_id, name, description, user["userId"], *_pair(user), config, now, now),
            )
            return {"taskId": task_id, "draftRevision": 1}

        return mutation(connection, user, key, "task.create", command, create)


def update_draft(user, task_id, key, command):
    name, description, config = _build_draft(command)
    with task_transaction(user, write=True) as connection:
        task = _owned_task(connection, user, task_id)

        def update(_operation):
            _require_task_status(task, "draft")
            require_revision(command["expectedDraftRevision"], task["draft_revision"])
            revision = task["draft_revision"] + 1
            connection.execute(
                "UPDATE flows SET name=?,description=?,draft_config=?,draft_revision=?,updated_at=? WHERE id=?",
                (name, description, config, revision, utc_now_iso(), task_id),
            )
            return {"taskId": task_id, "draftRevision": revision}

        return mutation(connection, user, key, f"task.draft:{task_id}", command, update)


def search_directory(user, query: str):
    with task_transaction(user) as connection:
        manage = "organization.manage" in recheck_user_session(connection, user)["capabilities"]
        rows = connection.execute(
            f"""SELECT user_id,user_generation,name,number,account_type FROM ({DIRECTORY})
                WHERE name=? OR number=? ORDER BY name,user_id LIMIT 26""", (query, query),
        ).fetchall()
        return {"items": [
            {"userId": row["user_id"], "displayName": row["name"],
             **({"userGeneration": row["user_generation"]} if manage else {}),
             "accountHint": ("学号" if row["account_type"] == "student" else "工号") + " · " + row["number"][-4:]}
            for row in rows[:25]
        ], "truncated": len(rows) > 25}


def _active_recipients(connection, user_ids):
    rows = connection.execute(
        f"SELECT * FROM ({DIRECTORY}) WHERE user_id IN (SELECT value FROM json_each(?))",
        (canonical_json(user_ids),),
    ).fetchall()
    if sorted(row["user_id"] for row in rows) != user_ids:
        raise TaskError(422, "INVALID_RECIPIENT", "所选接收人中有账号不可用，请重新选择")
    return rows


def assign_recipients(user, task_id, key, command):
    action = f"task.assign:{task_id}"
    snapshot = None
    user_ids = command.get("userIds")
    if user_ids is not None:
        command = {**command, "userIds": sorted(set(user_ids))}
    else:
        operation_id = _digest([*_pair(user), key])
        with task_transaction(user) as connection:
            task = _owned_task(connection, user, task_id)
            replay = _mutation_receipt(connection, operation_id, _digest([action, command]))
            if replay is not None:
                return replay
            _require_task_status(task, "draft", "published")
            require_revision(command["expectedRecipientRevision"], task["recipient_revision"])
            require_revision(command["expectedAclRevision"], task["acl_revision"])
        if not settings.unified_task_visibility:
            raise TaskError(422, "INVALID_ORGANIZATION", "组织下发暂未开放")
        with organizations.owner_errors():
            snapshot = organizations.freeze_recipients(user, task_id, operation_id, command)
            targets_current = organizations.frozen_targets_current(snapshot["targets"])

    with task_transaction(user, write=True) as connection:
        task = _owned_task(connection, user, task_id)

        def assign(operation):
            _require_task_status(task, "draft", "published")
            require_revision(command["expectedRecipientRevision"], task["recipient_revision"])
            require_revision(command["expectedAclRevision"], task["acl_revision"])
            sources = {}
            if snapshot is None:
                people = _active_recipients(connection, command["userIds"])
            else:
                if snapshot["expiresAt"] <= utc_now_iso():
                    raise TaskError(409, "RECIPIENT_SNAPSHOT_EXPIRED", "接收人快照已过期，请重新预览")
                targets = snapshot["targets"]
                sources = {p["userId"]: p for p in targets}
                try:
                    people = _active_recipients(connection, sorted(sources))
                except TaskError as exc:
                    raise TaskError(409, "AUTHORIZATION_CHANGED", "接收人账号已变化，请重新预览") from exc
                if not targets_current or any(
                    sources[row["user_id"]]["generation"] != row["user_generation"] for row in people
                ):
                    raise TaskError(409, "AUTHORIZATION_CHANGED", "接收人账号已变化，请重新预览")
            now = utc_now_iso()
            version = published_version(connection, task_id) if task["status"] == "published" else None
            changes = []
            for person in people:
                source = sources.get(person["user_id"])
                provenance = canonical_json({
                    "snapshotId": snapshot["snapshotId"], "digest": snapshot["digest"],
                    "frozenAt": snapshot["frozenAt"], "organizationRevision": snapshot["organizationRevision"],
                    "organizationIds": source["organizationIds"], "explicit": source["explicit"],
                }) if source else "{}"
                row = connection.execute(
                    """INSERT INTO flow_roster_entries
                       (flow_id,name,created_at,updated_at,updated_by,receiver_user_id,receiver_user_generation,
                        binding_state,received_at,source_json)
                       VALUES (?,?,?,?,?,?,?,'bound',?,?)
                       ON CONFLICT(flow_id,receiver_user_id,receiver_user_generation) WHERE binding_state='bound'
                       DO UPDATE SET status='active', assignment_revision=assignment_revision+1,
                           updated_at=excluded.updated_at, updated_by=excluded.updated_by,
                           received_at=excluded.received_at, name=excluded.name, source_json=excluded.source_json
                       WHERE flow_roster_entries.status='revoked'
                       RETURNING *""",
                    (task_id, person["name"], now, now, user["userId"], person["user_id"],
                     person["user_generation"], now if version is not None else None, provenance),
                ).fetchone()
                if row is not None:
                    changes.append(row)
            current_task = task
            if changes:
                total = connection.execute(
                    "SELECT COUNT(*) FROM flow_roster_entries WHERE flow_id=? AND status='active'", (task_id,),
                ).fetchone()[0]
                if total > organizations.MAX_RECIPIENTS:
                    raise TaskError(422, "INVALID_RECIPIENT", f"单个任务最多分配给 {organizations.MAX_RECIPIENTS} 人")
                current_task = connection.execute(
                    """UPDATE flows SET recipient_revision=recipient_revision+1,acl_revision=acl_revision+1,
                       updated_at=? WHERE id=? RETURNING *""", (now, task_id),
                ).fetchone()
            if version is not None:
                for row in changes:
                    _assignment_event(connection, user, current_task, row, "task.received", operation, version["id"], now)
            result = {"taskId": task_id, "recipientRevision": current_task["recipient_revision"],
                      "aclRevision": current_task["acl_revision"], "changedCount": len(changes)}
            if snapshot is not None:
                result.update(recipientSnapshotRef=snapshot["snapshotId"], frozenAt=snapshot["frozenAt"],
                              digest=snapshot["digest"])
            return result

        return mutation(connection, user, key, action, command, assign)


def preview_recipients(user, task_id, key, command):
    if not settings.unified_task_visibility:
        raise TaskError(422, "INVALID_ORGANIZATION", "组织下发暂未开放")
    with task_transaction(user) as connection:
        task = _owned_task(connection, user, task_id)
        _require_task_status(task, "draft", "published")
        acl, recipients = task["acl_revision"], task["recipient_revision"]
    with organizations.owner_errors():
        return organizations.preview_recipients(user, task_id, key, command["orgIds"], command["includeDescendants"],
                                                command["userIds"], acl, recipients)


def update_access(user, task_id, key, command):
    visibility = command["visibility"]
    org_ids = sorted(set(command["organizationIds"]))
    include_descendants = command["includeDescendants"]
    if (visibility == "organization") != bool(org_ids) or (not org_ids and include_descendants):
        raise TaskError(422, "INVALID_ORGANIZATION", "仅选中组织可见时可设置组织范围")
    command = {**command, "organizationIds": org_ids}
    coordination = organization_authorization() if org_ids else nullcontext()
    with coordination, organizations.owner_errors():
        selection = organizations.selection_scope(*_pair(user), org_ids) if org_ids else None
        return _update_access(user, task_id, key, command, selection)


def _update_access(user, task_id, key, command, selection):
    visibility = command["visibility"]
    with task_transaction(user, write=True) as connection:
        task = _owned_task(connection, user, task_id)

        def update(_operation):
            _require_task_status(task, "draft", "published")
            require_revision(command["expectedAclRevision"], task["acl_revision"])
            if visibility != "private" and not settings.unified_task_visibility:
                raise TaskError(422, "POLICY_CONFLICT", "共享可见性暂未开放")
            if selection is not None:
                context = recheck_user_session(connection, user)
                if not selection["active"]:
                    raise TaskError(422, "INVALID_ORGANIZATION", "请选择有效组织")
                if not selection["member"] and "organization.manage" not in context["capabilities"]:
                    raise TaskError(403, "ACTION_FORBIDDEN", "只能选择本人所属或获管理授权的组织")
            revision = task["acl_revision"]
            scope = (visibility, canonical_json(command["organizationIds"]), command["includeDescendants"])
            if scope != (task["visibility"], task["visibility_org_ids_json"], task["include_descendants"]):
                revision += 1
                connection.execute(
                    """UPDATE flows SET visibility=?,visibility_org_ids_json=?,include_descendants=?,
                       acl_revision=?,updated_at=? WHERE id=?""",
                    (*scope, revision, utc_now_iso(), task_id),
                )
            return {"taskId": task_id, "visibility": visibility, "aclRevision": revision}

        return mutation(connection, user, key, f"task.access:{task_id}", command, update)


def revoke_recipient(user, task_id, assignment_id, key, command):
    with task_transaction(user, write=True) as connection:
        task = _owned_task(connection, user, task_id)

        def revoke(operation):
            _require_task_status(task, "published", "draft")
            require_revision(command["expectedRecipientRevision"], task["recipient_revision"])
            current = connection.execute(
                "SELECT * FROM flow_roster_entries WHERE id=? AND flow_id=? AND binding_state='bound'",
                (assignment_id, task_id),
            ).fetchone()
            if current is None:
                raise task_not_found()
            require_revision(command["expectedAssignmentRevision"], current["assignment_revision"])
            if current["status"] != "active":
                return {"taskId": task_id, "recipientRevision": task["recipient_revision"]}
            now = utc_now_iso()
            assignment = connection.execute(
                """UPDATE flow_roster_entries SET status='revoked',assignment_revision=assignment_revision+1,
                   updated_at=?,updated_by=? WHERE id=? RETURNING *""", (now, user["userId"], assignment_id),
            ).fetchone()
            revision = task["recipient_revision"] + 1
            updated = connection.execute(
                """UPDATE flows SET recipient_revision=?,acl_revision=acl_revision+1,updated_at=?
                   WHERE id=? RETURNING *""", (revision, now, task_id),
            ).fetchone()
            if task["status"] == "published":
                version = published_version(connection, task_id)
                _assignment_event(connection, user, updated, assignment, "task.access_revoked", operation, version["id"], now)
            return {"taskId": task_id, "recipientRevision": revision}

        return mutation(connection, user, key, f"task.revoke:{task_id}:{assignment_id}", command, revoke)


def publish_task(user, task_id, key, command):
    with task_transaction(user, write=True) as connection:
        task = _owned_task(connection, user, task_id)

        def publish(operation):
            _require_task_status(task, "draft")
            require_revision(command["expectedDraftRevision"], task["draft_revision"])
            require_revision(command["expectedRecipientRevision"], task["recipient_revision"])
            require_revision(command["expectedAclRevision"], task["acl_revision"])
            config = json.loads(task["draft_config"])
            config_hash = _digest(config)
            if command["expectedDraftConfigHash"] != config_hash:
                raise TaskError(409, "REVISION_CONFLICT", "草稿内容已变化，请刷新")
            if deadline_has_passed(config["nodes"][0].get("deadlineAt")):
                raise TaskError(422, "INVALID_DEADLINE", "截止时间须晚于发布时间")
            recipients = connection.execute(
                """SELECT * FROM flow_roster_entries
                   WHERE flow_id=? AND binding_state='bound' AND status='active'""", (task_id,),
            ).fetchall()
            if not recipients:
                raise TaskError(422, "INVALID_RECIPIENT", "请至少添加一位接收人")
            people = _active_recipients(connection, sorted(row["receiver_user_id"] for row in recipients))
            valid = {(row["user_id"], row["user_generation"]) for row in people}
            if any((row["receiver_user_id"], row["receiver_user_generation"]) not in valid for row in recipients):
                raise TaskError(422, "INVALID_RECIPIENT", "接收人账号已变化，请重新选择")

            now, version_id = utc_now_iso(), str(uuid4())
            connection.execute(
                """INSERT INTO flow_versions
                   (id,flow_id,version_no,config_snapshot,config_hash,published_by,published_at,
                    published_by_user_id,published_by_user_generation)
                   VALUES (?,?,1,?,?,?,?,?,?)""",
                (version_id, task_id, task["draft_config"], config_hash, user["userId"], now, *_pair(user)),
            )
            task_files.freeze_assets(connection, task_id, version_id)
            connection.execute("UPDATE flows SET status='published',updated_at=? WHERE id=?", (now, task_id))
            connection.execute(
                "UPDATE flow_roster_entries SET received_at=? WHERE flow_id=? AND status='active'", (now, task_id),
            )
            record_task_event(
                connection, user, _pair(user), task, "task.published", operation=operation, version_id=version_id, now=now,
            )
            for row in recipients:
                _assignment_event(connection, user, task, row, "task.received", operation, version_id, now)
            from app.services.notification_events import enqueue_published_events
            enqueue_published_events(connection, flow_id=task_id, flow_version_id=version_id, flow_name=task["name"])
            return {"taskId": task_id, "taskVersionId": version_id, "status": "published"}

        return mutation(connection, user, key, f"task.publish:{task_id}", command, publish)


def withdraw_task(user, task_id, key, command):
    with task_transaction(user, write=True) as connection:
        task = _owned_task(connection, user, task_id)

        def withdraw(operation):
            _require_task_status(task, "published")
            require_revision(command["expectedAclRevision"], task["acl_revision"])
            now = utc_now_iso()
            version = published_version(connection, task_id)
            updated = connection.execute(
                """UPDATE flows SET status='archived',closure_reason='withdrawn',acl_revision=acl_revision+1,
                   updated_at=? WHERE id=? RETURNING *""", (now, task_id),
            ).fetchone()
            record_task_event(
                connection, user, _pair(user), updated, "task.access_revoked",
                operation=operation, version_id=version["id"], now=now, relation="publisher",
            )
            for row in connection.execute(
                "SELECT * FROM flow_roster_entries WHERE flow_id=? AND status='active'", (task_id,),
            ):
                _assignment_event(connection, user, updated, row, "task.access_revoked", operation, version["id"], now)
            return {"taskId": task_id, "status": "archived", "aclRevision": updated["acl_revision"]}

        return mutation(connection, user, key, f"task.withdraw:{task_id}", command, withdraw)


def _summary(task, *, participant: bool) -> dict:
    return {
        "taskId": task["id"], "name": task["name"], "status": task["status"],
        "visibility": task["visibility"],
        **({"updatedAt": task["updated_at"]} if participant else {}),
    }


def list_tasks(user, box, query, cursor, limit):
    scope = [*_pair(user), box, query]
    position = None
    if cursor:
        try:
            owner_scope, catalog, organization_revision, created, key = json.loads(base64.urlsafe_b64decode(cursor))
            if owner_scope != scope or type(catalog) is not int or type(organization_revision) is not int:
                raise ValueError
            if not isinstance(created, str) or not isinstance(key, str):
                raise ValueError
        except (ValueError, TypeError, UnicodeError) as exc:
            raise TaskError(422, "INVALID_CURSOR", "列表游标无效，请刷新") from exc
        position = (catalog, organization_revision, created, key)
    # A published organization ACL is still enforced when its write switch is off.
    check_org = box == "visible" or settings.unified_task_visibility
    for _ in range(2):
        with organizations.owner_errors():
            org = organizations.scope(*_pair(user)) if check_org else {
                "organizationRevision": 0, "directIds": [], "ancestorIds": [],
            }
        with task_transaction(user) as connection:
            result = _task_page(connection, user, box, query, scope, org, position, limit)
        with organizations.owner_errors():
            if not check_org or org["organizationRevision"] == organizations.revision():
                return result
    raise TaskError(409, "AUTHORIZATION_CHANGED", "组织授权已变化，请重新查询任务")


def _task_page(connection, user, box, query, scope, org, position, limit):
    conditions = ["f.authoring_mode='simple'", "f.kind='normal'"]
    args = {"user_id": user["userId"], "generation": user["userGeneration"], "limit": limit + 1,
            **_scope_arguments(org)}
    join = f"LEFT JOIN flow_roster_entries r ON {RECEIVER_MATCH}"
    if box == "published":
        conditions.append(PUBLISHER_MATCH)
    else:
        conditions.append("f.status='published'")
        conditions.append("r.id IS NOT NULL" if box == "received" else
                          f"({PUBLISHER_MATCH} OR r.id IS NOT NULL OR {SHARED_MATCH})")
    if query:
        conditions.append("instr(lower(f.name),lower(:query))>0")
        args["query"] = query
    catalog = connection.execute("SELECT revision FROM unified_task_catalog WHERE id=1").fetchone()[0]
    org_revision = org["organizationRevision"]
    if position:
        if position[:2] != (catalog, org_revision):
            raise TaskError(409, "AUTHORIZATION_CHANGED", "任务列表已更新，请从第一页开始")
        args.update(created=position[2], key=position[3])
    where = " AND ".join(conditions)
    total = connection.execute(f"SELECT COUNT(*) FROM flows f {join} WHERE {where}", args).fetchone()[0]
    if position:
        where += " AND (f.created_at,f.id)<(:created,:key)"
    rows = connection.execute(
        f"""SELECT f.id,f.name,f.status,f.visibility,f.updated_at,f.created_at,{PUBLISHER_MATCH} AS publisher,
                   CASE WHEN r.id IS NOT NULL THEN COALESCE((
                       SELECT i.status FROM flow_instances i JOIN flow_versions v ON v.id=i.flow_version_id
                       WHERE i.assignment_id=r.id AND v.flow_id=f.id AND v.status='published'
                       ORDER BY v.version_no DESC LIMIT 1
                   ),'not_entered') END AS execution_status
            FROM flows f {join} WHERE {where} ORDER BY f.created_at DESC,f.id DESC LIMIT :limit""",
        args,
    ).fetchall()
    next_cursor = None
    if len(rows) > limit:
        last = rows[limit - 1]
        raw = canonical_json([scope, catalog, org_revision, last["created_at"], last["id"]])
        next_cursor = base64.urlsafe_b64encode(raw.encode()).decode()
    items = []
    for row in rows[:limit]:
        receiver = row["execution_status"] is not None
        publisher = bool(row["publisher"])
        item = {**_summary(row, participant=publisher or receiver), "relation": _relation(publisher, receiver),
                "allowedActions": ["task.read", "task.execute"] if receiver else ["task.read"]}
        if receiver and box != "published":
            item["executionStatus"] = row["execution_status"]
        items.append(item)
    return {"items": items, "nextCursor": next_cursor, "total": total}


def _relation(publisher, receiver):
    if publisher:
        return "publisher_receiver" if receiver else "publisher"
    return "receiver" if receiver else "viewer"


def get_task(user, task_id):
    for _ in range(2):
        with task_transaction(user) as connection:
            task, owner, assignment, org_revision = load_task(connection, user, task_id, lookup_organization=True)
            result = _task_detail(connection, task, owner, assignment)
        with organizations.owner_errors():
            if org_revision is None or org_revision == organizations.revision():
                return result
    raise TaskError(409, "AUTHORIZATION_CHANGED", "组织授权已变化，请刷新任务")


def _task_detail(connection, task, owner, assignment):
    task_id = task["id"]
    version = None if task["status"] == "draft" else published_version(connection, task_id)
    publisher = connection.execute(
        f"SELECT name FROM ({DIRECTORY}) WHERE user_id=? AND user_generation=?",
        (task["publisher_user_id"], task["publisher_user_generation"]),
    ).fetchone()
    result = {
        **_summary(task, participant=owner or assignment is not None),
        "description": task["description"], "publisherName": publisher["name"] if publisher else None,
        "relation": _relation(owner, assignment is not None), "allowedActions": ["task.read"],
        "attachments": task_files.assets(connection, task_id, version["id"] if version else None),
    }
    if not owner and assignment is None:
        return result
    config = json.loads(task["draft_config"] if version is None else version["config_snapshot"])
    result.update(node=config["nodes"][0], aclRevision=task["acl_revision"])
    if owner:
        result.update(draftRevision=task["draft_revision"], draftConfigHash=_digest(config),
                      recipientRevision=task["recipient_revision"],
                      organizationIds=json.loads(task["visibility_org_ids_json"]),
                      includeDescendants=bool(task["include_descendants"]))
        if task["status"] != "archived":
            result["allowedActions"].append("task.assign")
            if settings.unified_task_visibility or task["visibility"] != "private":
                result["allowedActions"].append("task.access")
        if task["status"] == "draft":
            result["allowedActions"].extend(["task.edit", "task.publish"])
        else:
            result["allowedActions"].append("task.results")
            if task["status"] == "published":
                result["allowedActions"].append("task.withdraw")
    if assignment is not None:
        instance = connection.execute(
            "SELECT id,status FROM flow_instances WHERE assignment_id=? AND flow_version_id=?",
            (assignment["id"], version["id"]),
        ).fetchone()
        result["assignment"] = {
            "id": assignment["id"], "revision": assignment["assignment_revision"],
            "receivedAt": assignment["received_at"], "instanceId": instance["id"] if instance else None,
            "status": instance["status"] if instance else "not_entered",
        }
        result["allowedActions"].append("task.execute")
    return result


def list_recipients(user, task_id, after_id, limit):
    with task_transaction(user) as connection:
        task = _owned_task(connection, user, task_id, lookup_organization=True)
        version = None if task["status"] == "draft" else published_version(connection, task_id)
        node = json.loads(version["config_snapshot"])["nodes"][0] if version is not None else {}
        can_view_result = may_show_publisher_result(node)
        rows = connection.execute(
            """SELECT r.id,r.name,r.status,r.assignment_revision,r.received_at,r.receiver_user_id,
                      i.status AS execution_status,n.id AS node_id,s.id AS submission_id,
                      CASE WHEN ? THEN s.payload_snapshot END AS submission_payload,
                      CASE WHEN ? THEN s.submitted_at END AS submitted_at
               FROM flow_roster_entries r
               LEFT JOIN flow_instances i ON i.assignment_id=r.id AND i.flow_version_id=?
               LEFT JOIN node_instances n ON n.flow_instance_id=i.id AND n.node_key='response'
               LEFT JOIN node_submissions s ON s.node_instance_id=n.id AND s.attempt_no=n.attempt_no
                   AND s.status='approved' AND s.acceptance_kind='self_submitted'
                   AND json_extract(s.result_disclosure_json,'$.resultVisibility')='publisher_and_receiver'
               WHERE r.flow_id=? AND r.binding_state='bound' AND r.id>? ORDER BY r.id LIMIT ?""",
            (can_view_result, can_view_result, version["id"] if version else None, task_id, after_id, limit + 1),
        ).fetchall()
        items = [{
            "id": row["id"], "displayName": row["name"], "status": row["status"],
            "userId": row["receiver_user_id"], "revision": row["assignment_revision"],
            "receivedAt": row["received_at"],
            "executionStatus": row["execution_status"] or "not_entered",
            **({"submission": json.loads(row["submission_payload"]), "submittedAt": row["submitted_at"],
                "submissionFiles": task_files.submissions(connection, row["node_id"], row["submission_id"])}
               if row["submission_payload"] is not None else {}),
        } for row in rows[:limit]]
    return {
        "items": items,
        "nextAfterId": rows[limit - 1]["id"] if len(rows) > limit else None,
    }
