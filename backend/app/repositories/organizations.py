"""Organization membership and recipient snapshots in the existing JSON owner."""

import hashlib
import json
from collections import defaultdict
from contextlib import closing, contextmanager
from datetime import timedelta
from uuid import NAMESPACE_URL, uuid4, uuid5

from fastapi import HTTPException

from app.core.database import get_connection
from app.core.extension_state import StateConflict, StateUnavailable, command, current_state
from app.domain.task_access import TaskError
from app.repositories import users
from app.services.security import utc_now
from app.services.user_identity import recheck_user_session

REVISION_KEY = "control/organizationRevision"
MAX_RECIPIENTS = 5000


class InvalidOrganization(ValueError):
    pass


class OrganizationForbidden(ValueError):
    pass


class OrganizationNotFound(ValueError):
    pass


class SnapshotExpired(StateConflict):
    pass


class OrganizationOperationConflict(StateConflict):
    pass


@contextmanager
def owner_errors():
    """Translate errors across the owner command boundary."""
    try:
        yield
    except InvalidOrganization as exc:
        raise TaskError(422, "INVALID_ORGANIZATION", str(exc)) from exc
    except OrganizationForbidden as exc:
        raise TaskError(403, "ACTION_FORBIDDEN", str(exc)) from exc
    except OrganizationNotFound as exc:
        raise TaskError(404, "RESOURCE_NOT_FOUND", str(exc)) from exc
    except SnapshotExpired as exc:
        raise TaskError(409, "RECIPIENT_SNAPSHOT_EXPIRED", str(exc)) from exc
    except OrganizationOperationConflict as exc:
        raise TaskError(409, "IDEMPOTENCY_CONFLICT", str(exc)) from exc
    except StateConflict as exc:
        raise TaskError(409, "AUTHORIZATION_CHANGED", str(exc)) from exc
    except StateUnavailable as exc:
        raise TaskError(503, "SOURCE_UNAVAILABLE", "组织服务暂不可用") from exc


def _digest(value):
    data = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(data.encode()).hexdigest()


def _actor(actor, db, *, manage=False):
    try:
        context = recheck_user_session(db, actor)
        users.resolve_mapping(actor["userId"], actor["userGeneration"], actor["subjectKey"])
    except HTTPException as exc:
        raise StateConflict("发起人的账号已变化，请刷新") from exc
    if manage and "organization.manage" not in context["capabilities"]:
        raise OrganizationForbidden("需要组织管理权限")
    return context


def _revision(tx):
    return tx.get(REVISION_KEY, 0)


def _advance(tx):
    revision = _revision(tx) + 1
    tx.put(REVISION_KEY, revision)
    return revision


def _organization(tx, org_id):
    return tx.get("organizations/" + org_id)


def _member_key(org_id, user_id):
    return f"organizationMembers/{org_id}/{user_id}"


def _ancestors(tx, org_id):
    seen = set()
    while org_id and org_id not in seen:
        org = _organization(tx, org_id)
        if org is None or org["status"] != "active":
            break
        seen.add(org_id)
        yield org_id
        org_id = org["parentId"]


def _scope(tx, user_id, generation):
    direct, ancestors = set(), set()
    for key, _ in tx.scan(f"userOrganizations/{user_id}/"):
        org_id = key.rsplit("/", 1)[1]
        member = tx.get(_member_key(org_id, user_id))
        if not member or member["generation"] != generation or member["status"] != "active":
            continue
        chain = set(_ancestors(tx, org_id))
        if chain:
            direct.add(org_id)
            ancestors.update(chain)
    return {"organizationRevision": _revision(tx), "directIds": sorted(direct), "ancestorIds": sorted(ancestors)}


@command(read_only=True)
def revision():
    return _revision(current_state())


@command(read_only=True)
def scope(user_id, generation):
    return _scope(current_state(), user_id, generation)


def _select(tx, actor, org_ids, manage, *, descendants=False):
    org_ids = set(org_ids)
    direct = set(_scope(tx, actor["userId"], actor["userGeneration"])["directIds"])
    if not org_ids or len(org_ids) > 100 or any(
        (_organization(tx, org_id) or {}).get("status") != "active" for org_id in org_ids
    ):
        raise InvalidOrganization("请选择 1 到 100 个有效组织")
    if not manage and not org_ids <= direct:
        raise OrganizationForbidden("只能选择本人所属或获管理授权的组织")
    if descendants:
        return {org["orgId"] for _, org in tx.scan("organizations/")
                if org_ids.intersection(_ancestors(tx, org["orgId"]))}
    return org_ids


@command(read_only=True)
def selection_scope(user_id, generation, org_ids):
    tx = current_state()
    return {
        "active": all((_organization(tx, org_id) or {}).get("status") == "active" for org_id in org_ids),
        "member": set(org_ids) <= set(_scope(tx, user_id, generation)["directIds"]),
    }


@command(read_only=True)
def list_organizations(actor):
    tx = current_state()
    with closing(get_connection()) as db:
        manage = "organization.manage" in _actor(actor, db)["capabilities"]
    direct = _scope(tx, actor["userId"], actor["userGeneration"])["directIds"]
    records = (org for _, org in tx.scan("organizations/")) if manage else (_organization(tx, oid) for oid in direct)
    return {
        "items": sorted(records, key=lambda org: (org["name"], org["orgId"])),
        "organizationRevision": _revision(tx), "canManage": manage,
    }


def _directory(db, user_ids):
    return db.execute(
        f"""SELECT * FROM ({users.ACTIVE_USER_DIRECTORY})
            WHERE user_id IN (SELECT value FROM json_each(?)) ORDER BY user_id""",
        (json.dumps(sorted(user_ids)),),
    )


def _mapped(tx, row):
    record = tx.get("users/" + row["user_id"])
    if record is None or record["userGeneration"] != row["user_generation"]:
        return False
    tx.subject_reads.add(record["subjectKey"])
    return tx.get("deletions/" + record["subjectKey"]) is None


@command(read_only=True)
def list_members(actor, org_id, after, expected, limit):
    tx = current_state()
    if expected is not None and expected != _revision(tx):
        raise StateConflict("组织成员已变化，请从第一页开始")
    with closing(get_connection()) as db:
        manage = "organization.manage" in _actor(actor, db)["capabilities"]
        org = _organization(tx, org_id)
        direct = _scope(tx, actor["userId"], actor["userGeneration"])["directIds"]
        if org is None or not (manage or org_id in direct):
            raise OrganizationNotFound("组织不存在")
        prefix = "organizationMembers/" + org_id + "/"
        memberships = {key.rsplit("/", 1)[1]: member for key, member in
                       tx.scan(prefix, after=prefix + after if after else None) if member["status"] == "active"}
        rows = [row for row in _directory(db, memberships)
                if row["user_generation"] == memberships[row["user_id"]]["generation"] and _mapped(tx, row)]
    return {
        "items": [{"userId": row["user_id"], "userGeneration": row["user_generation"], "displayName": row["name"]}
                  for row in rows[:limit]],
        "nextAfterUserId": rows[limit - 1]["user_id"] if len(rows) > limit else None,
        "organizationRevision": _revision(tx),
    }


def _manage_operation(tx, actor, key, request, apply):
    receipt_key = "organizationOperations/" + _digest([actor["userId"], actor["userGeneration"], key])
    fingerprint = _digest(request)
    receipt = tx.get(receipt_key)
    if receipt:
        if receipt["fingerprint"] != fingerprint or receipt["expiresAt"] <= utc_now().isoformat():
            raise OrganizationOperationConflict("此操作标识已被使用或过期")
        return receipt["result"]
    result = apply()
    tx.put(receipt_key, {"fingerprint": fingerprint, "result": result, "subjectKey": actor["subjectKey"],
                         "expiresAt": (utc_now() + timedelta(days=30)).isoformat()})
    return result


def _validate_org(tx, org_id, record):
    if not record["name"]:
        raise InvalidOrganization("请输入组织名称")
    parent_id = record["parentId"]
    if parent_id:
        chain = list(_ancestors(tx, parent_id))
        if not chain or org_id in chain or parent_id == org_id:
            raise InvalidOrganization("上级组织无效或会形成循环")
    for _, other in tx.scan("organizations/"):
        if other["orgId"] == org_id:
            continue
        if other["status"] == record["status"] == "active" and (
            other["parentId"] == parent_id and other["name"].casefold() == record["name"].casefold()
        ):
            raise InvalidOrganization("同一上级下已经存在同名组织")
        if record["status"] == "archived" and other["parentId"] == org_id and other["status"] == "active":
            raise InvalidOrganization("请先移除或归档下级组织")


@command
def put_organization(actor, org_id, key, record, expected):
    tx = current_state()
    with closing(get_connection()) as db:
        _actor(actor, db, manage=True)

    def apply():
        existing = _organization(tx, org_id)
        if expected != (existing["revision"] if existing else 0):
            raise StateConflict("组织已更新，请刷新")
        _validate_org(tx, org_id, record)
        org = {"orgId": org_id, **record, "revision": _advance(tx)}
        tx.put("organizations/" + org_id, org)
        return {"organization": org, "organizationRevision": org["revision"]}

    return _manage_operation(tx, actor, key, ["organization", org_id, record, expected], apply)


def _write_member(tx, org_id, user_id, generation, active, source, revision_number):
    tx.put(_member_key(org_id, user_id), {
        "generation": generation, "status": "active" if active else "removed",
        "revision": revision_number, "source": source,
    })
    index = f"userOrganizations/{user_id}/{org_id}"
    if active:
        tx.put(index, True)
    else:
        tx.delete(index)


@command
def set_member(actor, org_id, user_id, generation, active, expected, key):
    tx = current_state()
    with closing(get_connection()) as db:
        db.execute("BEGIN")
        _actor(actor, db, manage=True)

        def apply():
            if expected != _revision(tx):
                raise StateConflict("组织成员已变更，请刷新")
            org = _organization(tx, org_id)
            if not org or org["status"] != "active":
                raise OrganizationNotFound("有效组织不存在")
            old = tx.get(_member_key(org_id, user_id))
            if active:
                row = next(_directory(db, [user_id]), None)
                if row is None or row["user_generation"] != generation or not _mapped(tx, row):
                    raise StateConflict("所选用户已停用或代次变化")
            elif old is None or old["generation"] != generation:
                raise OrganizationNotFound("此成员代次不存在")
            status = "active" if active else "removed"
            if old is None or (old["generation"], old["status"]) != (generation, status):
                _write_member(tx, org_id, user_id, generation, active, "manual", _advance(tx))
            return {"organizationRevision": _revision(tx)}

        return _manage_operation(tx, actor, key, ["member", org_id, user_id, generation, active, expected], apply)


def _select_people(tx, db, selected, explicit):
    sources = defaultdict(set)
    for org_id in selected:
        for key, member in tx.scan(f"organizationMembers/{org_id}/"):
            if member["status"] == "active":
                user_id = key.rsplit("/", 1)[1]
                sources[(user_id, member["generation"])].add(org_id)
    user_ids = {uid for uid, _ in sources} | explicit
    people, sample = [], []
    for row in _directory(db, user_ids):
        pair = (row["user_id"], row["user_generation"])
        if not (pair in sources or pair[0] in explicit) or not _mapped(tx, row):
            continue
        people.append({"userId": pair[0], "generation": pair[1],
                       "organizationIds": sorted(sources[pair]), "explicit": pair[0] in explicit})
        if len(sample) < 10:
            sample.append(row["name"])
        if len(people) > MAX_RECIPIENTS:
            raise InvalidOrganization(f"一次最多选择 {MAX_RECIPIENTS} 位接收人")
    if not people or {p["userId"] for p in people if p["explicit"]} != explicit:
        raise InvalidOrganization("请选择有效接收人")
    return people, sample


def _snapshot_scope(actor, task_id):
    return [actor["userId"], actor["userGeneration"], task_id]


@command
def preview_recipients(actor, task_id, key, org_ids, include_descendants, user_ids, acl_revision, recipient_revision):
    tx = current_state()
    with closing(get_connection()) as db:
        db.execute("BEGIN")
        manage = "organization.manage" in _actor(actor, db)["capabilities"]
        selected = _select(tx, actor, org_ids, manage, descendants=include_descendants) if org_ids else set()
        people, sample = _select_people(tx, db, selected, set(user_ids))
    now = utc_now()
    for key, old in tx.scan("recipientSnapshots/"):
        if old.get("retainUntil", old["expiresAt"]) <= now.isoformat():
            tx.delete(key)
    preview_id = str(uuid5(NAMESPACE_URL, _digest([*_snapshot_scope(actor, task_id), key])))
    preview_key = "recipientSnapshots/preview/" + preview_id
    value = {
        "scope": _snapshot_scope(actor, task_id), "organizationRevision": _revision(tx),
        "aclRevision": acl_revision, "recipientRevision": recipient_revision, "orgIds": sorted(set(org_ids)),
        "includeDescendants": include_descendants, "targets": people, "state": "preview",
    }
    digest = _digest(value)
    previous = tx.get(preview_key)
    if previous and previous["digest"] != digest:
        raise StateConflict("所选范围或成员已变化，请重新预览")
    expires = previous["expiresAt"] if previous else (now + timedelta(minutes=5)).isoformat()
    if previous is None:
        tx.put(preview_key, {**value, "digest": digest, "expiresAt": expires})
    return {"previewRef": preview_id, "digest": digest, "count": len(people), "sample": sample,
            "organizationRevision": value["organizationRevision"], "expiresAt": expires}


@command
def freeze_recipients(actor, task_id, operation_id, request):
    tx = current_state()
    with closing(get_connection()) as db:
        manage = "organization.manage" in _actor(actor, db)["capabilities"]
    now = utc_now()
    key = "recipientSnapshots/frozen/" + operation_id
    frozen = tx.get(key)
    scope_key = _snapshot_scope(actor, task_id)
    fingerprint = _digest(request)
    if frozen:
        if frozen["scope"] != scope_key or frozen["requestHash"] != fingerprint:
            raise OrganizationOperationConflict("此操作标识已用于不同请求")
        if frozen["expiresAt"] <= now.isoformat():
            raise SnapshotExpired("冻结的接收人快照已过期，请重新预览")
        frozen_targets_current(frozen["targets"])
        return frozen
    preview = tx.get("recipientSnapshots/preview/" + request["previewRef"])
    if preview is None or preview["scope"] != scope_key or preview["expiresAt"] <= now.isoformat():
        raise SnapshotExpired("接收人预览已过期，请重新预览")
    if (preview["digest"] != request["digest"] or preview["organizationRevision"] != _revision(tx)
        or preview["aclRevision"] != request["expectedAclRevision"]
        or preview["recipientRevision"] != request["expectedRecipientRevision"]):
        raise StateConflict("组织或任务已变化，请重新预览接收人")
    if preview["orgIds"]:
        _select(tx, actor, preview["orgIds"], manage)
    frozen = {
        **preview, "state": "frozen", "requestHash": fingerprint, "snapshotId": str(uuid4()),
        "frozenAt": now.isoformat(), "expiresAt": (now + timedelta(seconds=60)).isoformat(),
        "retainUntil": max(preview["expiresAt"], (now + timedelta(seconds=60)).isoformat()),
    }
    tx.put(key, frozen)
    frozen_targets_current(frozen["targets"])
    return frozen


@command(read_only=True)
def frozen_targets_current(targets):
    tx = current_state()
    valid = [_mapped(tx, {"user_id": target["userId"], "user_generation": target["generation"]}) for target in targets]
    return all(valid)


def purge_user_records(tx, subject):
    account = tx.get("userAliases/" + subject.replace(":", "/"))
    if account is None:
        return
    user_id, generation = account["userId"], account["userGeneration"]
    changed = False
    for key, member in tx.scan("organizationMembers/"):
        if key.rsplit("/", 1)[1] == user_id and member["generation"] == generation:
            org_id = key.split("/")[1]
            tx.delete(key)
            tx.delete(f"userOrganizations/{user_id}/{org_id}")
            changed = True
    for key, snapshot in tx.scan("recipientSnapshots/"):
        if snapshot["scope"][:2] == [user_id, generation] or any(
            (target["userId"], target["generation"]) == (user_id, generation) for target in snapshot["targets"]
        ):
            tx.delete(key)
    if changed:
        _advance(tx)


def _class_candidates(tx, db):
    classes = defaultdict(list)
    for row in db.execute(
        """SELECT trim(a.class_name) AS class_name,s.user_id,s.user_generation
           FROM registration_allowlist a LEFT JOIN student_accounts s
             ON a.student_no=s.student_no AND a.name=s.name AND s.status='active' AND s.account_kind='normal'
           WHERE trim(a.class_name)<>'' ORDER BY trim(a.class_name),a.student_no,a.name"""
    ):
        classes[row["class_name"]].append(
            [row["user_id"], row["user_generation"]] if row["user_id"] and _mapped(tx, row) else None,
        )
    return dict(classes)


def _candidate_manifest(tx, classes):
    names = defaultdict(list)
    for name in classes:
        names[name.casefold()].append(name)
    issues = []
    for name in classes:
        if len(name) > 128 or len(names[name.casefold()]) > 1:
            issues.append(name)
            continue
        org_id = str(uuid5(NAMESPACE_URL, "moyin/organization/registration-class/" + name))
        if any(org["orgId"] != org_id and org["name"].casefold() == name.casefold()
               and org["parentId"] is None and org["status"] == "active" for _, org in tx.scan("organizations/")):
            issues.append(name)
    return {
        "organizationRevision": _revision(tx), "digest": _digest(classes),
        "items": [{"name": name, "matchedCount": len({tuple(p) for p in people if p}),
                   "unmatchedCount": people.count(None)} for name, people in classes.items()],
        "conflicts": sorted(issues),
    }


@command(read_only=True)
def class_import_preview(actor):
    tx = current_state()
    with closing(get_connection()) as db:
        db.execute("BEGIN")
        _actor(actor, db, manage=True)
        return _candidate_manifest(tx, _class_candidates(tx, db))


@command
def import_classes(actor, key, digest, expected):
    tx = current_state()
    with closing(get_connection()) as db:
        db.execute("BEGIN")
        _actor(actor, db, manage=True)
        def apply():
            candidates = _class_candidates(tx, db)
            manifest = _candidate_manifest(tx, candidates)
            if manifest["organizationRevision"] != expected or manifest["digest"] != digest:
                raise StateConflict("班级来源或组织已变更，请重新预览")
            if manifest["conflicts"]:
                raise InvalidOrganization("存在名称冲突，请先确认班级归属")
            changed_orgs = changed_members = 0
            for name, people in candidates.items():
                org_id = str(uuid5(NAMESPACE_URL, "moyin/organization/registration-class/" + name))
                org_key = "organizations/" + org_id
                org = tx.get(org_key)
                if org is None:
                    tx.put(org_key, {"orgId": org_id, "name": name, "type": "class", "parentId": None,
                                     "status": "active", "revision": _advance(tx)})
                    changed_orgs += 1
                elif org["status"] != "active" or org["type"] != "class":
                    continue
                for user_id, generation in sorted({tuple(p) for p in people if p}):
                    if tx.get(_member_key(org_id, user_id)) is None:
                        _write_member(tx, org_id, user_id, generation, True, "registration_allowlist", _advance(tx))
                        changed_members += 1
            return {"organizationRevision": _revision(tx), "createdOrganizations": changed_orgs,
                    "addedMembers": changed_members}

        return _manage_operation(tx, actor, key, ["import", digest, expected], apply)
