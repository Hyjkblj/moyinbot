"""Personal file ownership, capacity, and metadata shared by both drive entry points."""

import hashlib
import re
from contextlib import closing, contextmanager
from pathlib import PurePosixPath

from app.core.config import settings
from app.core.database import get_connection
from app.core.extension_state import subject_key
from app.domain.task_access import TaskError, require_revision
from app.services.user_identity import _credential, recheck_user_session

CONTROL_CHARACTERS = re.compile(r"[\x00-\x1f\x7f]")
MEDIA_TYPE = re.compile(r"[a-zA-Z0-9!#$&^_.+-]+/[a-zA-Z0-9!#$&^_.+-]+")


def safe_name(name: str) -> str:
    filename = CONTROL_CHARACTERS.sub("_", PurePosixPath(name.replace("\\", "/")).name).strip()
    if filename in {"", ".", ".."} or len(filename) > 255:
        raise TaskError(422, "INVALID_FILENAME", "请输入 1 到 255 个字符的文件名")
    return filename


def inspect_upload(stream, filename, content_type, max_bytes):
    filename = safe_name(filename or "")
    content_type = content_type or ""
    content_type = content_type if MEDIA_TYPE.fullmatch(content_type) and len(content_type) <= 120 else "application/octet-stream"
    stream.seek(0, 2)
    size = stream.tell()
    stream.seek(0)
    if size > max_bytes:
        raise TaskError(413, "FILE_TOO_LARGE", f"单个文件不能超过 {max_bytes} 字节")
    digest = hashlib.file_digest(stream, "sha256").hexdigest()
    stream.seek(0)
    return {"name": filename, "contentType": content_type, "sizeBytes": size, "sha256": digest}


def legacy_actor(token, teacher_id):
    fingerprint = hashlib.sha256((token or "").encode()).hexdigest()
    with closing(get_connection()) as db:
        row = _credential(db, "teacher", fingerprint)
        if row is None or row["id"] != teacher_id or row["must_change_password"]:
            raise TaskError(401, "SESSION_REQUIRED", "请重新登录")
        subject = subject_key("teacher", teacher_id, db)
    return {
        "accountType": "teacher", "accountId": teacher_id, "userId": f"legacy-teacher:{teacher_id}",
        "userGeneration": subject.rsplit(":", 1)[-1], "credentialSessionRef": fingerprint,
        "subjectKey": subject, "legacyDrive": True,
    }


def check_actor(db, actor):
    if actor.get("legacyDrive"):
        teacher = _credential(db, "teacher", actor["credentialSessionRef"])
        if (
            teacher is None or teacher["id"] != actor["accountId"] or teacher["must_change_password"]
            or subject_key("teacher", teacher["id"], db) != actor["subjectKey"]
        ):
            raise TaskError(401, "SESSION_REQUIRED", "请重新登录")
    else:
        recheck_user_session(db, actor)


@contextmanager
def transaction(actor, *, write=False):
    with closing(get_connection()) as db, db:
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        check_actor(db, actor)
        yield db


def teacher_fence(db, actor):
    if actor["accountType"] == "teacher":
        row = db.execute("SELECT created_at FROM teacher_accounts WHERE id=?", (actor["accountId"],)).fetchone()
        return actor["accountId"], row["created_at"]
    return None, None


def _ownership(db, actor):
    teacher_id, created_at = teacher_fence(db, actor)
    if teacher_id is not None:
        return (
            """owner_teacher_id=? AND owner_account_created_at=?
               AND (owner_user_id IS NULL OR (owner_user_id,owner_user_generation)=
                    (SELECT user_id,user_generation FROM teacher_accounts WHERE id=?))""",
            (teacher_id, created_at, teacher_id),
        )
    return "owner_user_id=? AND owner_user_generation=? AND owner_teacher_id IS NULL", (
        actor["userId"], actor["userGeneration"],
    )


def serialize_file(row):
    return {
        "fileId": row["id"], "originalName": row["original_name"], "contentType": row["content_type"],
        "sizeBytes": row["size_bytes"], "createdAt": row["created_at"], "revision": row["revision"],
        "state": row["state"],
    }


def get_owned_file(db, actor, file_id, *, include_deleted=False):
    ownership, params = _ownership(db, actor)
    state = "" if include_deleted else "AND state='ready'"
    row = db.execute(f"SELECT * FROM teacher_drive_files WHERE id=? AND {ownership} {state}", (file_id, *params)).fetchone()
    if row is None:
        raise TaskError(404, "RESOURCE_NOT_FOUND", "个人文件不存在")
    return row


def capacity(db, actor):
    ownership, params = _ownership(db, actor)
    used = db.execute(
        f"SELECT COALESCE(SUM(size_bytes),0) FROM teacher_drive_files WHERE {ownership} AND state IN ('ready','deleting')",
        params,
    ).fetchone()[0]
    teacher_id, created_at = teacher_fence(db, actor)
    if teacher_id is None:
        scope = "actor_id=? AND actor_generation=?"
        scope_args = (actor["userId"], actor["userGeneration"])
    else:
        scope = "teacher_id=? AND teacher_created_at=?"
        scope_args = (teacher_id, created_at)
    reserved = db.execute(
        f"""SELECT COALESCE(SUM(size_bytes),0) FROM user_file_operations WHERE {scope}
            AND kind IN ('upload','import') AND status IN ('pending','discarding')""",
        scope_args,
    ).fetchone()[0]
    return {
        "usedBytes": used, "reservedBytes": reserved,
        "quotaBytes": settings.drive_user_quota_bytes, "maxFileBytes": settings.drive_max_file_bytes,
    }


def list_drive(actor, query, cursor, limit):
    with transaction(actor) as db:
        ownership, params = _ownership(db, actor)
        previous = get_owned_file(db, actor, cursor, include_deleted=True) if cursor else None
        rows = db.execute(
            f"""SELECT * FROM teacher_drive_files WHERE {ownership} AND state IN ('ready','deleting')
                AND instr(lower(original_name),lower(?))>0
                AND (? IS NULL OR (created_at,id)<(?,?))
                ORDER BY created_at DESC,id DESC LIMIT ?""",
            (*params, query, cursor, previous["created_at"] if previous else None, cursor, limit + 1),
        ).fetchall()
        return {
            **capacity(db, actor), "items": [serialize_file(row) for row in rows[:limit]],
            "nextCursor": rows[limit - 1]["id"] if len(rows) > limit else None,
        }


def rename_file(actor, file_id, name, revision):
    with transaction(actor, write=True) as db:
        row = get_owned_file(db, actor, file_id)
        require_revision(revision, row["revision"])
        updated = db.execute(
            "UPDATE teacher_drive_files SET original_name=?,revision=revision+1 WHERE id=? RETURNING *",
            (safe_name(name), file_id),
        ).fetchone()
        return serialize_file(updated)


def list_files(owner_id):
    """Keep the legacy material library's personal files section."""
    with closing(get_connection()) as db:
        return [serialize_file(row) for row in db.execute(
            """SELECT f.* FROM teacher_drive_files f JOIN teacher_accounts a
               ON a.id=f.owner_teacher_id AND a.created_at=f.owner_account_created_at
               WHERE f.owner_teacher_id=? AND f.state='ready'
                 AND (f.owner_user_id IS NULL OR (f.owner_user_id,f.owner_user_generation)=(a.user_id,a.user_generation))
               ORDER BY f.created_at DESC,f.id""", (owner_id,),
        )]
