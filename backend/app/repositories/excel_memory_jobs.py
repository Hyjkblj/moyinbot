"""Student-scoped Excel jobs, private artifact access, and version-bound receipts."""
import hashlib
import hmac
import secrets
from contextlib import closing
from datetime import UTC, datetime, timedelta

from app.repositories.flow_roster import student_roster_match_sql
from app.core.database import get_connection
from app.core.extension_state import StateConflict, command, current_state, subject_key
from app.domain.excel_memory import POLICY, automatic_excel
from app.domain.sequence_contract import digest
from app.domain.workflow_runtime import node_by_key
from app.repositories.flow_assets import get_node_template
from app.repositories.flow_roster import RosterAccessError, assert_student_roster_access
from app.repositories.flow_runtime_state import version_config
from app.repositories.flow_templates import get_student_template
from app.repositories.memory_consistency_sources import read_global_variable_collection
from app.services.security import utc_now_iso

_CLOSED = {"approved", "reviewing", "skipped"}


def _target_for_job(connection, job):
    if job.get("userId") and job.get("userGeneration"):
        return _receiver_target_from_connection(
            connection, job["instanceNodeId"], job["userId"], job["userGeneration"],
        )
    legacy_owner = job.get("accountId")
    if isinstance(legacy_owner, str) and legacy_owner.startswith("user:"):
        _, user_id, user_generation = legacy_owner.split(":", 2)
        row = connection.execute(
            """SELECT n.id FROM node_instances n JOIN flow_instances i ON i.id=n.flow_instance_id
               WHERE i.flow_version_id=? AND i.receiver_user_id=? AND i.receiver_user_generation=?
                 AND n.node_key=? ORDER BY n.id LIMIT 1""",
            (job["versionId"], user_id, user_generation, job["nodeKey"]),
        ).fetchone()
        if row is None:
            raise KeyError(job["nodeKey"])
        return _receiver_target_from_connection(connection, row["id"], user_id, user_generation)
    return _node_target(connection, legacy_owner, job["versionId"], job["nodeKey"])


def _later(seconds):
    return (datetime.now(UTC) + timedelta(seconds=seconds)).isoformat()


def _target(connection, account_id, version_id, node, version=None):
    if version is None:
        version = connection.execute(
            """SELECT v.flow_id,f.owner_id,f.publisher_user_id,f.publisher_user_generation
               FROM flow_versions v JOIN flows f ON f.id=v.flow_id
               WHERE v.id=? AND v.status='published' AND f.status='published' AND f.kind='normal'""",
            (version_id,),
        ).fetchone()
    if version is None:
        raise KeyError(version_id)
    assert_student_roster_access(connection, version["flow_id"], account_id)
    subject = subject_key("student", account_id, connection)
    instance = connection.execute(
        """SELECT n.id,n.status,i.id AS flow_instance_id,r.assignment_revision
           FROM node_instances n
           JOIN flow_instances i ON i.id=n.flow_instance_id
           JOIN flow_roster_entries r ON r.id=i.assignment_id AND r.flow_id=?
             AND r.status='active'
           WHERE i.flow_version_id=? AND i.student_account_id=? AND n.node_key=?""",
        (version["flow_id"], version_id, account_id, node["id"]),
    ).fetchone()
    template = node["templateAsset"]
    asset = get_node_template(connection, version["flow_id"], node)
    if asset is None:
        raise KeyError(node["id"])
    row = connection.execute("SELECT sha256 FROM flow_assets WHERE id=?", (asset["id"],)).fetchone()
    if row is None:
        raise KeyError(asset["id"])
    if (asset["original_name"], asset["size_bytes"], row["sha256"]) != (
        template["originalName"], template["sizeBytes"], template["sha256"]
    ):
        raise StateConflict("发布模板已变化")
    scope = digest([version_id, node["id"]])
    artifact_scope = f"pending-{digest([version_id, node['id'], account_id])[:32]}"
    return {
        "key": f"subjects/{subject}/excelMemory/jobs/{scope}",
        "receiptPrefix": f"subjects/{subject}/excelMemory/receipts/{scope}/",
        "subject": subject, "accountId": account_id, "versionId": version_id,
        "taskVersionId": version_id, "nodeKey": node["id"],
        # Keep the assignment anchor on every job/artifact boundary.  The
        # historical student FK remains an implementation detail; a copied
        # workbook is valid only for this published version and assignment
        # revision.
        "assignmentRevision": instance["assignment_revision"] if instance is not None else None,
        "instanceNodeId": instance["id"] if instance else "",
        "artifactNodeId": instance["id"] if instance else artifact_scope,
        "flowInstanceId": instance["flow_instance_id"] if instance else artifact_scope,
        "nodeStatus": instance["status"] if instance else "",
        "flowId": version["flow_id"], "ownerId": version["owner_id"],
        "publisherUserId": version["publisher_user_id"],
        "publisherUserGeneration": version["publisher_user_generation"], "node": node,
        "template": {"fileId": asset["id"], "fileName": asset["original_name"],
                     "sizeBytes": asset["size_bytes"], "sha256": row["sha256"], "storageKey": asset["storage_key"]},
        "templateFingerprint": digest([template, node.get("memoryFill")]),
    }


def _node_target(connection, account_id, version_id, node_key, version=None):
    config = version_config(connection, version_id)
    node = node_by_key(config, node_key)
    if not automatic_excel(config, node):
        raise KeyError(node_key)
    return _target(connection, account_id, version_id, node, version)


def _epoch(target):
    return current_state().get(f"subjects/{target['subject']}/contentRendering/memoryRevision", 0)


def _collection(connection, target):
    if target.get("userId") and target.get("userGeneration"):
        scope = {
            "student_account_id": None, "receiver_user_id": target["userId"],
            "receiver_user_generation": target["userGeneration"], "owner_id": target["ownerId"],
            "publisher_user_id": target.get("publisherUserId"),
            "publisher_user_generation": target.get("publisherUserGeneration"),
            "flow_id": target["flowId"], "flow_title": target["node"].get("title", ""),
            "node_instance_id": target["instanceNodeId"], "submission_id": "",
            "assignment_revision": target.get("assignmentRevision"),
        }
    else:
        scope = {
            "student_account_id": target["accountId"], "owner_id": target["ownerId"],
            "flow_id": target["flowId"], "node_instance_id": target["instanceNodeId"], "submission_id": "",
        }
    return read_global_variable_collection(connection, target["subject"], scope, purpose="workbook_prefill")


def _discard_later(job):
    if job and job.get("artifact"):
        key = job["artifact"]["storageKey"]
        current_state().put("excelMemory/cleanup/" + digest(key), {"storageKey": key, "after": _later(300)})


def _queue(target, previous=None):
    _discard_later(previous)
    owner_keys = ("userId", "userGeneration") if target.get("userId") else ("accountId",)
    job = {key: target[key] for key in ("key", *owner_keys, "versionId", "nodeKey", "templateFingerprint")}
    if target.get("instanceNodeId"):
        job["instanceNodeId"] = target["instanceNodeId"]
    job["taskVersionId"] = target.get("taskVersionId", target["versionId"])
    job["assignmentRevision"] = target.get("assignmentRevision")
    job.update(status="queued", attempts=0, epoch=_epoch(target), nextAt=utc_now_iso())
    current_state().put(job["key"], job)
    return job


def _ensure(target):
    old = current_state().get(target["key"])
    if (
        old
        and old["epoch"] == _epoch(target)
        and old["templateFingerprint"] == target["templateFingerprint"]
        and old.get("assignmentRevision") == target.get("assignmentRevision")
    ):
        if old.get("status") not in {"empty", "failed"}:
            return old
        if old.get("recheckAt", "") > utc_now_iso():
            return old
        _diag(f"recheck stale terminal key={target['key'][:60]} status={old.get('status')}")
    return _queue(target, old)


def _retry_failed_job(target):
    old = current_state().get(target["key"])
    if not old or old.get("status") != "failed":
        raise StateConflict("当前副本不需要重试，请刷新状态")
    return _queue(target, old)




_DIAG_PATH = None


def _diag(message):
    """Append a diagnostic line to storage/excel-memory-diag.log, ignoring failures."""
    global _DIAG_PATH
    try:
        if _DIAG_PATH is None:
            from app.core.config import settings
            from pathlib import Path
            _DIAG_PATH = Path(settings.database_path).resolve().parent / "excel-memory-diag.log"
        from datetime import UTC, datetime
        with _DIAG_PATH.open("a", encoding="utf-8") as stream:
            stream.write(f"{datetime.now(UTC).isoformat()} {message}\n")
    except Exception:
        pass


def _discover_receiver_jobs(connection, tx, limit):
    rows = connection.execute(
        """SELECT DISTINCT n.id AS node_id,i.receiver_user_id,i.receiver_user_generation,
                          v.id AS version_id,v.flow_id,f.owner_id
             FROM node_instances n
             JOIN flow_instances i ON i.id=n.flow_instance_id AND i.student_account_id IS NULL
             JOIN flow_versions v ON v.id=i.flow_version_id AND v.status='published'
             JOIN flows f ON f.id=v.flow_id AND f.status='published' AND f.kind='normal'
             JOIN flow_roster_entries r ON r.id=i.assignment_id AND r.flow_id=f.id
            WHERE i.status IN ('in_progress','completed')
              AND r.status='active' AND r.binding_state='bound'
              AND r.receiver_user_id=i.receiver_user_id
              AND r.receiver_user_generation=i.receiver_user_generation
              AND v.config_snapshot LIKE ?
            ORDER BY i.receiver_user_id,i.receiver_user_generation,v.id,n.id LIMIT ?""",
        (f'%"{POLICY}"%', limit),
    ).fetchall()
    for row in rows:
        try:
            target = _receiver_target_from_connection(
                connection, row["node_id"], row["receiver_user_id"], row["receiver_user_generation"],
            )
        except (KeyError, ValueError, RosterAccessError, StateConflict):
            continue
        if target["nodeStatus"] in _CLOSED:
            continue
        try:
            _ensure(target)
        except Exception as exc:
            _diag(f"receiver ensure failed node={row['node_id']} {type(exc).__name__}: {exc}")


@command
def discover_jobs(limit=32):
    tx = current_state()
    cursor = tx.get("control/excelMemoryDiscoveryCursor", [0, ""])
    with closing(get_connection()) as connection, connection:
        connection.execute("BEGIN")
        rows = connection.execute(
            f"""SELECT DISTINCT a.id AS account_id,v.id AS version_id,v.flow_id,f.owner_id,
                                  f.publisher_user_id,f.publisher_user_generation
               FROM flow_versions v JOIN flows f ON f.id=v.flow_id
               JOIN flow_roster_entries r ON r.flow_id=f.id AND r.status='active'
               JOIN student_accounts a ON {student_roster_match_sql()}
               WHERE v.status='published' AND f.status='published' AND f.kind='normal'
                 AND a.account_kind='normal' AND a.status='active'
                 AND v.config_snapshot LIKE ?
                 AND (v.version_no=(SELECT MAX(p.version_no) FROM flow_versions p
                                    WHERE p.flow_id=f.id AND p.status='published')
                      OR EXISTS (SELECT 1 FROM flow_instances i
                                 WHERE i.flow_version_id=v.id AND i.student_account_id=a.id))
                 AND (a.id,v.id)>(?,?)
               ORDER BY a.id,v.id LIMIT ?""",
            (f'%"{POLICY}"%', *cursor, limit),
        ).fetchall()
        if rows or tx.get("control/excelMemoryDiscoveryCursor") != [0, ""]:
            _diag(f"discover rows={len(rows)}")
        for row in rows:
            try:
                config = version_config(connection, row["version_id"])
            except Exception as exc:
                _diag(f"config failed version={row['version_id']} {type(exc).__name__}: {exc}")
                continue
            for node in config["nodes"]:
                if not automatic_excel(config, node):
                    continue
                _diag(f"candidate account={row['account_id']} version={row['version_id']} node={node.get('id')}")
                try:
                    target = _target(connection, row["account_id"], row["version_id"], node, row)
                except Exception as exc:
                    _diag(f"target failed node={node.get('id')} {type(exc).__name__}: {exc}")
                    continue
                if target["nodeStatus"] in _CLOSED:
                    _diag(f"closed node={node.get('id')} status={target['nodeStatus']}")
                    continue
                try:
                    _ensure(target)
                    _diag(f"queued key={target['key'][:60]}")
                except Exception as exc:
                    _diag(f"ensure failed node={node.get('id')} {type(exc).__name__}: {exc}")
        _discover_receiver_jobs(connection, tx, limit)
    last = rows[-1] if len(rows) == limit else None
    tx.put("control/excelMemoryDiscoveryCursor", [last["account_id"], last["version_id"]] if last else [0, ""])


@command
def claim_job():
    tx = current_state()
    now = utc_now_iso()
    ready = [job for key, job in tx.scan("subjects/") if "/excelMemory/jobs/" in key and (
        job["status"] == "queued" and job["nextAt"] <= now
        or job["status"] == "running" and job["leaseUntil"] <= now
    )]
    for job in sorted(ready, key=lambda item: item["nextAt"]):
        with closing(get_connection()) as connection, connection:
            connection.execute("BEGIN")
            try:
                target = _target_for_job(connection, job)
            except (KeyError, ValueError, RosterAccessError, StateConflict):
                tx.delete(job["key"])
                continue
            if target["key"] != job["key"] or target["nodeStatus"] in _CLOSED:
                tx.delete(job["key"])
                continue
            job = _ensure(target)
            if job["attempts"] >= 3:
                tx.put(job["key"], {**job, "status": "failed"})
                continue
            collection = _collection(connection, target)
        token = secrets.token_hex(16)
        job = {**job, "status": "running", "attempts": job["attempts"] + 1,
               "lease": token, "leaseUntil": _later(180)}
        tx.put(job["key"], job)
        return {"target": target, "token": token, "memory": collection}
    return None


@command
def finish_job(key, token, fingerprint, artifact=None):
    tx = current_state()
    job = tx.get(key)
    if not job or job["status"] != "running" or job["lease"] != token or job["leaseUntil"] <= utc_now_iso():
        if artifact:
            _discard_later({"artifact": artifact})
        return False
    with closing(get_connection()) as connection, connection:
        connection.execute("BEGIN")
        try:
            target = _target_for_job(connection, job)
        except (KeyError, ValueError, RosterAccessError, StateConflict):
            target = None
        if target is None or target["key"] != key or target["nodeStatus"] in _CLOSED:
            tx.delete(key)
        elif (
            job["templateFingerprint"] != target["templateFingerprint"]
            or job.get("assignmentRevision") != target.get("assignmentRevision")
            or job["epoch"] != _epoch(target)
            or fingerprint != _collection(connection, target)["fingerprint"]
        ):
            _queue(target, job)
        else:
            tx.put(key, {**job, "status": "ready" if artifact else "empty", "artifact": artifact,
                         "collectionFingerprint": fingerprint, "recheckAt": _later(30)})
            return True
    if artifact:
        _discard_later({"artifact": artifact})
    return False


@command
def fail_job(key, token):
    tx = current_state()
    job = tx.get(key)
    if job and job["status"] == "running" and job["lease"] == token:
        attempts = job["attempts"]
        tx.put(key, {**job, "status": "failed" if attempts >= 3 else "queued", "nextAt": _later(15 * attempts)})


@command(read_only=True)
def due_cleanup():
    now = utc_now_iso()
    return next(({"key": key, **item} for key, item in current_state().scan("excelMemory/cleanup/")
                 if item["after"] <= now), None)


@command
def finish_cleanup(key):
    if key.startswith("excelMemory/cleanup/"):
        current_state().delete(key)


def _current(connection, target, *, recheck=False):
    job = _ensure(target)
    if job["status"] in {"ready", "empty"} and (recheck or job["recheckAt"] <= utc_now_iso()):
        if job["collectionFingerprint"] != _collection(connection, target)["fingerprint"]:
            return _queue(target, job)
        if not recheck:
            job = {**job, "recheckAt": _later(30)}
            current_state().put(job["key"], job)
    return job


def _receiver_target_from_connection(connection, node_id, user_id, user_generation):
    """Build a canonical Excel target without inventing a legacy account id."""
    from app.repositories import receiver_files
    from app.repositories.users import resolve_user_subject

    record = receiver_files._assignment_row(connection, node_id, user_id, user_generation)
    if record is None:
        raise RosterAccessError("当前统一用户无权访问该 Excel 节点")
    config = version_config(connection, record["flow_version_id"])
    node = node_by_key(config, record["node_key"])
    from app.repositories.branch_state import node_is_ready
    from app.repositories.flow_runtime_state import effective_deadline, is_preview_instance
    from app.domain.workflow_runtime import pending_node_status

    state = pending_node_status(
        node_is_ready(connection, record["flow_instance_id"], config, record["node_key"]),
        None if is_preview_instance(connection, record["flow_instance_id"]) else node.get("startAt"),
        effective_deadline(connection, record["flow_instance_id"], record["flow_version_id"], record["node_key"]),
        kind=node.get("kind"),
    )
    if state != "available" or record["status"] not in {"available", "draft", "rejected", "scheduled", "locked", "expired", "audit_error"}:
        raise StateConflict("当前节点尚未开放或已截止")
    if not automatic_excel(config, node):
        raise KeyError(record["node_key"])
    published = connection.execute(
        """SELECT f.owner_id, f.publisher_user_id, f.publisher_user_generation
           FROM flow_versions v JOIN flows f ON f.id=v.flow_id WHERE v.id=?""",
        (record["flow_version_id"],),
    ).fetchone()
    template = node.get("templateAsset")
    asset = get_node_template(connection, record["flow_id"], node)
    if asset is None or not isinstance(template, dict):
        raise KeyError(record["node_key"])
    row = connection.execute("SELECT sha256 FROM flow_assets WHERE id=?", (asset["id"],)).fetchone()
    if row is None:
        raise KeyError(asset["id"])
    if (asset["original_name"], asset["size_bytes"], row["sha256"]) != (
        template["originalName"], template["sizeBytes"], template["sha256"]
    ):
        raise StateConflict("发布模板已变化")
    assignment = connection.execute(
        """SELECT r.assignment_revision FROM flow_instances i
           JOIN flow_roster_entries r ON r.id=i.assignment_id AND r.flow_id=?
           WHERE i.id=? AND r.receiver_user_id=? AND r.receiver_user_generation=?""",
        (record["flow_id"], record["flow_instance_id"], user_id, user_generation),
    ).fetchone()
    subject = resolve_user_subject(user_id, user_generation)["subjectKey"]
    scope = digest([record["flow_version_id"], node["id"]])
    return {
        "key": f"subjects/{subject}/excelMemory/jobs/{scope}",
        "receiptPrefix": f"subjects/{subject}/excelMemory/receipts/{scope}/",
        "subject": subject, "accountId": None, "userId": user_id,
        "userGeneration": user_generation, "versionId": record["flow_version_id"],
        "taskVersionId": record["flow_version_id"], "nodeKey": node["id"],
        "assignmentRevision": assignment["assignment_revision"] if assignment else None,
        "instanceNodeId": record["id"], "artifactNodeId": record["id"],
        "flowInstanceId": record["flow_instance_id"], "nodeStatus": record["status"],
        "flowId": record["flow_id"], "ownerId": published["owner_id"] if published else "",
        "publisherUserId": published["publisher_user_id"] if published else None,
        "publisherUserGeneration": published["publisher_user_generation"] if published else None,
        "node": node,
        "template": {"fileId": asset["id"], "fileName": asset["original_name"],
                     "sizeBytes": asset["size_bytes"], "sha256": row["sha256"],
                     "storageKey": asset["storage_key"]},
        "templateFingerprint": digest([template, node.get("memoryFill")]),
        "receiver": {"userId": user_id, "userGeneration": user_generation},
    }


def _receiver_target(node_id, user_id, user_generation):
    with closing(get_connection()) as connection, connection:
        connection.execute("BEGIN")
        return _receiver_target_from_connection(connection, node_id, user_id, user_generation)


def _open_target(connection, node_id, account_id):
    record = get_student_template(node_id, account_id)
    return _node_target(connection, account_id, record["flow_version_id"], record["node_key"])


def _receipt_key(target, file, kind):
    return target["receiptPrefix"] + digest([target["instanceNodeId"], kind, file["fileId"], file["sha256"]])


def _view(target, job):
    tx = current_state()
    original = tx.get(_receipt_key(target, target["template"], "original"))
    artifact = job.get("artifact") if job["status"] == "ready" else None
    receipt = tx.get(_receipt_key(target, artifact, "copy")) if artifact else None
    return {"status": job["status"], "originalDownloaded": original is not None, "copy": (
        {**{key: artifact[key] for key in ("fileId", "fileName", "sizeBytes")},
         "byteSize": artifact.get("byteSize", artifact["sizeBytes"]),
         "taskVersionId": artifact.get("taskVersionId", target["versionId"]),
         "assignmentRevision": artifact.get("assignmentRevision", target.get("assignmentRevision")),
         "downloaded": receipt is not None, "confirmed": bool(receipt and receipt.get("confirmedAt")),
         "memoryHeaders": artifact.get("memoryHeaders", [])}
        if artifact else None
    )}


@command
def read_receiver_state(node_id, user_id, user_generation):
    target = _receiver_target(node_id, user_id, user_generation)
    with closing(get_connection()) as connection, connection:
        connection.execute("BEGIN")
        return _view(target, _current(connection, target))


@command
def read_state(node_id, account_id):
    with closing(get_connection()) as connection, connection:
        connection.execute("BEGIN")
        target = _open_target(connection, node_id, account_id)
        return _view(target, _current(connection, target))


@command
def retry_failed(node_id, account_id):
    with closing(get_connection()) as connection, connection:
        connection.execute("BEGIN")
        target = _open_target(connection, node_id, account_id)
        job = _retry_failed_job(target)
        return _view(target, job)


def _file(target, job, kind):
    if kind == "original":
        return target["template"]
    if kind == "copy" and job["status"] == "ready":
        return job["artifact"]
    raise StateConflict("记忆填写副本已变化，请刷新节点")


def _ticket(key, file_key, expiration):
    return hmac.new(bytes.fromhex(key), f"{file_key}:{expiration}".encode(), hashlib.sha256).hexdigest()


@command
def prepare_download(node_id, account_id, kind):
    with closing(get_connection()) as connection, connection:
        connection.execute("BEGIN")
        target = _open_target(connection, node_id, account_id)
        job = _current(connection, target, recheck=kind == "copy")
        file = _file(target, job, kind)
        tx = current_state()
        secret = tx.get("control/excelMemoryDownloadKey")
        if not secret:
            secret = secrets.token_hex(32)
            tx.put("control/excelMemoryDownloadKey", secret)
        expiration = _later(900)
        token = expiration + "|" + _ticket(secret, _receipt_key(target, file, kind), expiration)
        return {**file, "token": token}


@command
def retry_receiver_failed(node_id, user_id, user_generation):
    target = _receiver_target(node_id, user_id, user_generation)
    with closing(get_connection()) as connection, connection:
        connection.execute("BEGIN")
        job = _retry_failed_job(target)
        return _view(target, job)


@command
def prepare_receiver_download(node_id, user_id, user_generation, kind):
    target = _receiver_target(node_id, user_id, user_generation)
    with closing(get_connection()) as connection, connection:
        connection.execute("BEGIN")
        job = _current(connection, target, recheck=kind == "copy")
        file = _file(target, job, kind)
        tx = current_state()
        secret = tx.get("control/excelMemoryDownloadKey")
        if not secret:
            secret = secrets.token_hex(32)
            tx.put("control/excelMemoryDownloadKey", secret)
        expiration = _later(900)
        token = expiration + "|" + _ticket(secret, _receipt_key(target, file, kind), expiration)
        return {**file, "token": token}


@command
def acknowledge_receiver(node_id, user_id, user_generation, kind, token=None, file_id=None):
    target = _receiver_target(node_id, user_id, user_generation)
    tx = current_state()
    with closing(get_connection()) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        job = _current(connection, target, recheck=kind == "copy")
        file = _file(target, job, kind)
        key = _receipt_key(target, file, kind)
        existing = tx.get(key)
        if file_id is not None:
            if kind != "copy" or file["fileId"] != file_id or not existing:
                raise StateConflict("请下载并核对当前版本的记忆填写副本")
            tx.put(key, {**existing, "confirmedAt": utc_now_iso()})
        else:
            expiration, _, signature = (token or "").partition("|")
            secret = tx.get("control/excelMemoryDownloadKey")
            if (not secret or expiration <= utc_now_iso() or not signature.isascii()
                    or not hmac.compare_digest(signature, _ticket(secret, key, expiration))):
                raise StateConflict("下载回执已失效，请重新下载")
            tx.put(key, existing or {"downloadedAt": utc_now_iso()})
            if kind == "original":
                connection.execute(
                    """INSERT INTO receiver_template_download_events
                       (node_instance_id, template_asset_id, receiver_user_id, receiver_user_generation, downloaded_at)
                       VALUES (?, ?, ?, ?, ?)
                       ON CONFLICT(node_instance_id, template_asset_id, receiver_user_id, receiver_user_generation)
                       DO UPDATE SET downloaded_at=excluded.downloaded_at""",
                    (node_id, file["fileId"], user_id, user_generation, utc_now_iso()),
                )
        return _view(target, job)


@command
def acknowledge(node_id, account_id, kind, token=None, file_id=None):


    tx = current_state()
    with closing(get_connection()) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        target = _open_target(connection, node_id, account_id)
        job = _current(connection, target, recheck=kind == "copy")
        file = _file(target, job, kind)
        key = _receipt_key(target, file, kind)
        existing = tx.get(key)
        if file_id is not None:
            if kind != "copy" or file["fileId"] != file_id or not existing:
                raise StateConflict("请下载并核对当前版本的记忆填写副本")
            tx.put(key, {**existing, "confirmedAt": utc_now_iso()})
        else:
            expiration, _, signature = (token or "").partition("|")
            secret = tx.get("control/excelMemoryDownloadKey")
            if (not secret or expiration <= utc_now_iso() or not signature.isascii()
                    or not hmac.compare_digest(signature, _ticket(secret, key, expiration))):
                raise StateConflict("下载回执已失效，请重新下载")
            tx.put(key, existing or {"downloadedAt": utc_now_iso()})
            if kind == "original":
                connection.execute("""INSERT INTO node_template_download_events
                    (node_instance_id,template_asset_id,student_account_id,downloaded_at)
                    VALUES (?,?,?,?) ON CONFLICT(node_instance_id,template_asset_id)
                    DO UPDATE SET downloaded_at=excluded.downloaded_at""",
                    (node_id, file["fileId"], account_id, utc_now_iso()))
        return _view(target, job)


@command(read_only=True)
def original_downloaded(node_id, account_id, version_id, node_key):
    with closing(get_connection()) as connection, connection:
        connection.execute("BEGIN")
        target = _node_target(connection, account_id, version_id, node_key)
        return (target["instanceNodeId"] == node_id
                and current_state().get(_receipt_key(target, target["template"], "original")) is not None)


def submit_gate(connection, node_id, account_id, version_id, node):
    """Runs in the owner's serialized command and the attachment transaction."""
    target = _target(connection, account_id, version_id, node)
    if target["instanceNodeId"] != node_id:
        return "当前节点不可提交"
    job = _current(connection, target, recheck=True)
    view = _view(target, job)
    if not view["originalDownloaded"]:
        return "请先下载当前节点模板"
    if job["status"] in {"queued", "running"}:
        return "记忆填写副本正在准备，请稍后提交"
    if view["copy"] and not view["copy"]["confirmed"]:
        return "请下载并核对当前版本的记忆填写副本"
    return None


def submit_gate_receiver(connection, node_id, user_id, user_generation, version_id, node):
    """Apply the same generated-copy gate to a receiver without a legacy FK."""
    target = _receiver_target_from_connection(connection, node_id, user_id, user_generation)
    if target["versionId"] != version_id or target["instanceNodeId"] != node_id:
        return "当前节点不可提交"
    job = _current(connection, target, recheck=True)
    view = _view(target, job)
    if not view["originalDownloaded"]:
        return "请先下载当前节点模板"
    if job["status"] in {"queued", "running"}:
        return "记忆填写副本正在准备，请稍后提交"
    if view["copy"] and not view["copy"]["confirmed"]:
        return "请下载并核对当前版本的记忆填写副本"
    return None


@command
def submit_excel_node(node_id, account_id, payload, idempotency_key, expected_draft_revision):
    from app.repositories.flow_instances import (
        _submit_node_transaction, ExcelSubmissionGate, RuntimeConflictError, RuntimeDeadlineError,
    )
    with closing(get_connection()) as connection, connection:
        connection.execute("BEGIN")
        row = connection.execute(
            """SELECT i.flow_version_id,n.node_key FROM node_instances n
               JOIN flow_instances i ON i.id=n.flow_instance_id
               JOIN flow_versions v ON v.id=i.flow_version_id
               WHERE n.id=? AND i.student_account_id=? AND v.status='published'""",
            (node_id, account_id),
        ).fetchone()
        if row is None:
            raise StateConflict("当前节点不存在")
        config = version_config(connection, row["flow_version_id"])
        node = node_by_key(config, row["node_key"])
        gate = submit_gate(connection, node_id, account_id, row["flow_version_id"], node)
    if gate:
        return {"gate": gate}
    try:
        instance, automatic_id = _submit_node_transaction(
            node_id, account_id, payload, idempotency_key,
            expected_draft_revision=expected_draft_revision, excel_owner=True,
        )
        return {"instance": instance, "automaticId": automatic_id}
    except ExcelSubmissionGate as exc:
        return {"gate": str(exc)}
    except (RuntimeConflictError, RuntimeDeadlineError) as exc:
        raise StateConflict(str(exc)) from exc
