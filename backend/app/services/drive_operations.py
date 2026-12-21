"""Durable OSS operations with SQL quota reservations and final authorization."""

import asyncio
import hashlib
import json
import logging
from contextlib import closing, contextmanager
from datetime import timedelta
from threading import Event, Thread
from uuid import uuid4

from fastapi import HTTPException

from app.core.config import settings
from app.core.database import get_connection
from app.core.extension_state import StateConflict, StateUnavailable
from app.core.organization_authorization import organization_authorization
from app.domain.task_access import TaskError, require_revision
from app.domain.workflow_runtime import parse_datetime
from app.repositories import organizations, personal_drive, task_files, users
from app.repositories.unified_memory_timeline import record_file_registration
from app.repositories.workflows import canonical_json
from app.services.object_storage import ObjectStorageError, get_object_storage, object_key
from app.services.security import utc_now, utc_now_iso

logger = logging.getLogger(__name__)
LEASE = timedelta(minutes=5)
RETRY_DELAY = timedelta(seconds=15)
RECEIPT_WINDOW = timedelta(days=30)
DRIVE_CREATES = {"upload", "import"}
TASK_CREATES = {"asset", "submission"}
DELETES = {"delete_drive", "delete_task"}


@contextmanager
def _write():
    with closing(get_connection()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        yield db


def _hash(value):
    return hashlib.sha256(canonical_json(value).encode()).hexdigest()


def _owner(actor):
    return actor["userId"], actor["userGeneration"]


def _authorized_actor(op):
    ref = json.loads(op["actor_json"])
    if ref.get("legacyDrive"):
        return ref
    return authorize_session(ref["sessionHash"], (op["actor_id"], op["actor_generation"]))


def authorize_session(session_hash, owner):
    actor = users.read_session(session_hash)
    if not actor or _owner(actor) != owner:
        raise TaskError(401, "SESSION_REQUIRED", "提交操作的会话已失效")
    users.resolve_mapping(actor["userId"], actor["userGeneration"], actor["subjectKey"])
    return actor


@contextmanager
def _source_scope(actor, kind):
    if kind == "import":
        with organization_authorization(), organizations.owner_errors():
            yield organizations.scope(*_owner(actor))
    else:
        yield None


def _source(db, actor, kind, request, org_scope):
    if kind == "import":
        row, fence = task_files.read_file(db, actor, request["fileId"], org_scope=org_scope)
        require_revision(request["expectedFileRevision"], 1)
        return row, fence
    row = personal_drive.get_owned_file(db, actor, request["fileId"])
    require_revision(request["expectedFileRevision"], row["revision"])
    return row, [row["revision"]]


def _file_metadata(row):
    return {
        "name": row["original_name"], "contentType": row["content_type"], "sizeBytes": row["size_bytes"],
        "sha256": row["sha256"],
    }


def begin(actor, key, kind, request, *, stream=None):
    request_key = _hash([*_owner(actor), key])
    request_hash = _hash([kind, request])
    with _source_scope(actor, kind) as org_scope, personal_drive.transaction(actor, write=True) as db:
        op = db.execute("SELECT * FROM user_file_operations WHERE request_key=?", (request_key,)).fetchone()
        if op is not None:
            if op["request_hash"] != request_hash:
                raise TaskError(409, "IDEMPOTENCY_CONFLICT", "此操作标识已用于不同请求")
            _require_current_receipt(op)
            claim = None
        else:
            op = _register(db, actor, kind, request, request_key, request_hash, org_scope)
            claim = op if op["lease_token"] else None
    if claim is None and op["status"] in {"pending", "discarding"}:
        claim = _claim(op["id"])
    if claim is not None:
        _process(claim, stream=stream)
    return operation_view(actor, op["id"])


def _register(db, actor, kind, request, request_key, request_hash, org_scope):
    op_id, file_id, token = str(uuid4()), str(uuid4()), uuid4().hex
    created = utc_now()
    flow_id = node_id = version_id = None
    payload = {"request": request}
    if kind == "delete_drive":
        row = personal_drive.get_owned_file(db, actor, request["fileId"], include_deleted=True)
        if row["state"] == "ready":
            if not actor.get("legacyDrive"):
                require_revision(request["expectedFileRevision"], row["revision"])
            db.execute("UPDATE teacher_drive_files SET state='deleting',revision=revision+1 WHERE id=?", (row["id"],))
    elif kind == "delete_task":
        row = task_files.remove_draft_file(db, actor, request["targetKind"], request["targetId"], request["fileId"], request)
        flow_id, node_id = row["flow_id"], row["node_instance_id"]
    else:
        row = None
        file = request.get("upload")
        if file is None:
            source, fence = _source(db, actor, kind, request, org_scope)
            file = _file_metadata(source)
            payload["source"] = {"key": source["storage_key"], "etag": source["etag"], "fence": fence}
        payload["file"] = file
        size = file["sizeBytes"]
        if kind in DRIVE_CREATES:
            if size > settings.drive_max_file_bytes:
                raise TaskError(413, "FILE_TOO_LARGE", "文件超过个人云盘的单文件上限")
            if settings.unified_drive or not actor.get("legacyDrive"):
                quota = personal_drive.capacity(db, actor)
                if quota["usedBytes"] + quota["reservedBytes"] + size > quota["quotaBytes"]:
                    raise TaskError(422, "QUOTA_EXCEEDED", "个人云盘剩余容量不足")
        else:
            flow_id, version_id, node_id = task_files.editable_target(db, actor, kind, request["targetId"], request)
            task_files.check_capacity(db, flow_id, node_id, size)
            payload["versionId"] = version_id
    if row is None:
        namespace = "drive" if kind in DRIVE_CREATES else "task"
        storage_key = object_key(settings.oss_prefix, "unified", namespace, file_id)
    else:
        file_id, storage_key, size = row["id"], row["storage_key"], row["size_bytes"]
    teacher_id, teacher_created_at = personal_drive.teacher_fence(db, actor)
    actor_ref = actor if actor.get("legacyDrive") else {"sessionHash": actor["sessionHash"]}
    status = "ready" if kind == "delete_drive" and row["state"] == "deleted" else "pending"
    return db.execute(
        """INSERT INTO user_file_operations
           (id,request_key,request_hash,actor_id,actor_generation,teacher_id,teacher_created_at,actor_json,
            kind,file_id,flow_id,node_instance_id,storage_key,size_bytes,command_json,status,lease_token,
            available_at,created_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) RETURNING *""",
        (op_id, request_key, request_hash, *_owner(actor), teacher_id, teacher_created_at,
         canonical_json(actor_ref) if kind not in DELETES else "{}", kind, file_id, flow_id, node_id,
         storage_key if status == "pending" else "", size if status == "pending" else 0,
         canonical_json(payload) if kind not in DELETES else "{}", status,
         token if status == "pending" else None, (created + LEASE).isoformat(), created.isoformat()),
    ).fetchone()


def _require_current_receipt(op):
    if parse_datetime(op["created_at"]) <= utc_now() - RECEIPT_WINDOW:
        raise TaskError(409, "OPERATION_EXPIRED", "文件操作回执已超过重试期限")


def operation_view(actor, op_id):
    with personal_drive.transaction(actor) as db:
        op = db.execute(
            "SELECT * FROM user_file_operations WHERE id=? AND actor_id=? AND actor_generation=?", (op_id, *_owner(actor)),
        ).fetchone()
        if op is None:
            raise TaskError(404, "RESOURCE_NOT_FOUND", "文件操作不存在")
        _require_current_receipt(op)
        status = op["status"]
        result = {"operationId": op["id"], "status": "pending" if status == "discarding" else status}
        if status == "ready":
            if op["kind"] in DRIVE_CREATES:
                result["file"] = personal_drive.serialize_file(personal_drive.get_owned_file(db, actor, op["file_id"]))
            elif op["kind"] in TASK_CREATES:
                row, _ = task_files.read_file(db, actor, op["file_id"])
                result["file"] = task_files.file_view(row)
        if status == "failed":
            result["errorCode"] = op["error_code"]
        return result


def _claim(op_id=None):
    now = utc_now()
    with _write() as db:
        return db.execute(
            """UPDATE user_file_operations SET lease_token=?, available_at=? WHERE id=(
                 SELECT id FROM user_file_operations
                 WHERE status IN ('pending','discarding') AND available_at<=? AND (? IS NULL OR id=?)
                 ORDER BY available_at,id LIMIT 1
               ) RETURNING *""",
            (uuid4().hex, (now + LEASE).isoformat(), now.isoformat(), op_id, op_id),
        ).fetchone()


def _set_lease(op, until, *, release=False):
    with _write() as db:
        return db.execute(
            """UPDATE user_file_operations SET available_at=?, lease_token=?
               WHERE id=? AND lease_token=? AND status IN ('pending','discarding')""",
            (until.isoformat(), None if release else op["lease_token"], op["id"], op["lease_token"]),
        ).rowcount


@contextmanager
def _renew_lease(op):
    stop = Event()

    def renew():
        while not stop.wait(30):
            try:
                if not _set_lease(op, utc_now() + LEASE):
                    return
            except Exception:
                logger.exception("Could not renew file operation %s", op["id"])

    thread = Thread(target=renew, name="drive-lease", daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join()


def _current(db, op):
    return db.execute(
        "SELECT * FROM user_file_operations WHERE id=? AND lease_token=?", (op["id"], op["lease_token"]),
    ).fetchone()


def _close(db, op, *, failed=False):
    if op["purge_on_finish"]:
        db.execute("DELETE FROM user_file_operations WHERE id=?", (op["id"],))
    else:
        db.execute(
            """UPDATE user_file_operations SET status=?,lease_token=NULL,actor_json='{}',command_json='{}',
               storage_key='',size_bytes=0
               WHERE id=?""",
            ("failed" if failed else "ready", op["id"]),
        )


def _discard(op, code):
    with _write() as db:
        current = _current(db, op)
        if current is not None and current["status"] == "pending":
            db.execute(
                "UPDATE user_file_operations SET status='discarding', error_code=?, actor_json='{}' WHERE id=?",
                (code, op["id"]),
            )


def _erase(storage, op):
    storage.delete_object(op["storage_key"])
    with _write() as db:
        current = _current(db, op)
        if current is None:
            return
        if op["kind"] == "delete_drive":
            db.execute("UPDATE teacher_drive_files SET state='deleted' WHERE id=? AND state='deleting'", (op["file_id"],))
        _close(db, current, failed=current["status"] == "discarding")


def _validate(db, actor, op, payload, org_scope):
    kind, request = op["kind"], payload["request"]
    if payload.get("source"):
        try:
            row, fence = _source(db, actor, kind, request, org_scope)
        except TaskError as exc:
            if exc.status >= 500:
                raise
            code = "AUTHORIZATION_CHANGED" if kind == "import" else "SOURCE_CHANGED"
            raise TaskError(409, code, "源文件或访问权限已更新") from exc
        if row["storage_key"] != payload["source"]["key"] or fence != payload["source"]["fence"]:
            raise TaskError(409, "SOURCE_CHANGED", "源文件或访问权限已更新")
    if kind in TASK_CREATES:
        flow_id, version_id, node_id = task_files.editable_target(db, actor, kind, request["targetId"], request)
        if (flow_id, version_id, node_id) != (op["flow_id"], payload["versionId"], op["node_instance_id"]):
            raise TaskError(409, "AUTHORIZATION_CHANGED", "任务或分配已更新")
        task_files.check_capacity(db, flow_id, node_id, op["size_bytes"])


def _ensure_object(storage, op, payload, stream):
    key, file = op["storage_key"], payload["file"]
    expected = {
        "x-oss-meta-moyin-operation": op["id"],
        "x-oss-meta-moyin-sha256": file["sha256"] or "",
    }
    metadata = storage.file_metadata(key)
    if metadata is None:
        source = payload.get("source")
        if source is not None:
            original = storage.file_metadata(source["key"])
            if (
                original is None or not original.etag or original.size_bytes != op["size_bytes"]
                or (source["etag"] and source["etag"] != original.etag)
            ):
                raise TaskError(409, "SOURCE_CHANGED", "源文件已变化或无法读取")
            storage.copy_object(source["key"], key, headers={
                **expected, "x-oss-forbid-overwrite": "true",
                "x-oss-copy-source-if-match": '"' + original.etag + '"',
                "x-oss-metadata-directive": "REPLACE", "Content-Type": file["contentType"],
            })
        elif stream is not None:
            storage.put_object_if_absent(key, stream, file["contentType"], metadata=expected)
        else:
            if parse_datetime(op["created_at"]) + LEASE <= utc_now():
                raise TaskError(409, "UPLOAD_INTERRUPTED", "上传中断，请重新上传文件")
            return None
        metadata = storage.file_metadata(key)
        if metadata is None:
            raise ObjectStorageError("文件写入后暂时无法确认")
    if (
        metadata.size_bytes != op["size_bytes"] or metadata.operation_id != op["id"]
        or metadata.sha256 != expected["x-oss-meta-moyin-sha256"] or not metadata.etag
    ):
        raise TaskError(409, "OBJECT_MISMATCH", "存储中的文件与本次操作不一致")
    return metadata


def _finish(op, actor, payload, metadata):
    with _source_scope(actor, op["kind"]) as org_scope, personal_drive.transaction(actor, write=True) as db:
        current = _current(db, op)
        if current is None or current["status"] != "pending":
            return
        _validate(db, actor, current, payload, org_scope)
        file = payload["file"]
        if op["kind"] in TASK_CREATES:
            task_files.add_snapshot(db, current, file, payload["versionId"], metadata.etag)
        else:
            teacher_id, created_at = personal_drive.teacher_fence(db, actor)
            owner = _owner(actor)
            if actor.get("legacyDrive"):
                anchor = db.execute("SELECT user_id,user_generation FROM teacher_accounts WHERE id=?", (teacher_id,)).fetchone()
                owner = tuple(anchor)
            provenance = None
            if op["kind"] == "import":
                provenance = canonical_json({
                    "taskFileId": payload["request"]["fileId"], "operationId": op["id"], "savedBy": actor["userId"],
                })
            now = utc_now_iso()
            db.execute(
                """INSERT INTO teacher_drive_files
                   (id,owner_teacher_id,owner_user_id,owner_user_generation,owner_account_created_at,
                    original_name,content_type,size_bytes,storage_key,created_at,sha256,etag,source_json)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (op["file_id"], teacher_id, *owner, created_at, file["name"], file["contentType"],
                 op["size_bytes"], op["storage_key"], now, file["sha256"], metadata.etag, provenance),
            )
            if all(owner):
                record_file_registration(db, op["id"], op["file_id"], owner, now)
        _close(db, current)


def _process(op, *, stream=None):
    with _renew_lease(op):
        try:
            storage = get_object_storage()
            if op["status"] == "discarding" or op["kind"] in DELETES:
                _erase(storage, op)
                return
            payload = json.loads(op["command_json"])
            actor = _authorized_actor(op)
            with _source_scope(actor, op["kind"]) as org_scope, personal_drive.transaction(actor) as db:
                _validate(db, actor, op, payload, org_scope)
            if not _set_lease(op, utc_now() + LEASE):
                return
            metadata = _ensure_object(storage, op, payload, stream)
            if metadata is not None:
                _finish(op, _authorized_actor(op), payload, metadata)
        except (StateUnavailable, ObjectStorageError):
            logger.info("File operation %s will retry", op["id"])
        except (StateConflict, TaskError, HTTPException) as exc:
            if ((isinstance(exc, HTTPException) and exc.status_code >= 500)
                or (isinstance(exc, TaskError) and exc.status >= 500)):
                logger.info("File operation %s is waiting for authorization", op["id"])
            else:
                code = exc.code if isinstance(exc, TaskError) else "AUTHORIZATION_CHANGED"
                _discard(op, code)
    _set_lease(op, utc_now() + RETRY_DELAY, release=True)


def recover_one():
    op = _claim()
    if op is not None:
        _process(op)
    return op is not None


async def run_drive_recovery(stop: asyncio.Event):
    while not stop.is_set():
        try:
            handled = await asyncio.to_thread(recover_one)
            if handled:
                continue
        except Exception:
            logger.exception("File operation recovery failed")
        try:
            await asyncio.wait_for(stop.wait(), timeout=2)
        except TimeoutError:
            pass
