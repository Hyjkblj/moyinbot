"""Persistent export queue with publisher and organization-reviewer ACLs."""
import json
import uuid

from app.core.database import get_connection
from app.domain.memory_consistency import private_submission
from app.repositories.manual_reviews import reviewer_authorized_for_flow
from app.services.security import utc_now_iso


def job_payload(row):
    return {
        "id": row["id"], "versionId": row["version_id"], "flowName": row["flow_name"],
        "status": row["status"], "error": row["error"], "filename": row["filename"],
        "createdAt": row["created_at"], "finishedAt": row["finished_at"],
        "expiresAt": row["expires_at"], "seen": row["seen_at"] is not None,
    }


def _flow_version(db, version_id: str):
    row = db.execute(
        """SELECT v.id AS version_id, v.status AS version_status, f.*
           FROM flow_versions v JOIN flows f ON f.id=v.flow_id
           WHERE v.id=?""",
        (version_id,),
    ).fetchone()
    if row is None or row["version_status"] != "published":
        raise KeyError(version_id)
    return row


def _authorized_version(db, version_id: str, owner_key: int | str, reviewer: dict | None = None):
    row = _flow_version(db, version_id)
    if str(row["owner_id"]) == str(owner_key):
        return row
    if reviewer is not None and reviewer_authorized_for_flow(dict(row), reviewer):
        return row
    raise KeyError(version_id)


def _requester_key(owner_key: int | str, reviewer: dict | None) -> str:
    return str(reviewer["userId"]) if reviewer and reviewer.get("userId") else str(owner_key)


def _authorize_job(db, row, owner_key: int | str, reviewer: dict | None = None):
    flow = _authorized_version(db, row["version_id"], owner_key, reviewer)
    if str(row["owner_user_id"] or row["teacher_id"]) != _requester_key(owner_key, reviewer):
        raise KeyError(row["id"])
    if reviewer and row["owner_user_generation"] and (
        str(row["owner_user_generation"]) != str(reviewer.get("userGeneration"))
    ):
        raise KeyError(row["id"])
    return flow


def reviewer_for_job(row) -> dict | None:
    """Rehydrate the generation-fenced reviewer used by the export worker."""
    if not row["owner_user_id"]:
        return None
    with get_connection() as db:
        generation = row["owner_user_generation"]
        if generation:
            account = db.execute(
                """SELECT id,user_id,user_generation,status,'teacher' AS account_type
                   FROM teacher_accounts WHERE user_id=? AND user_generation=? AND status='active'
                   UNION ALL
                   SELECT id,user_id,user_generation,status,'student' AS account_type
                   FROM student_accounts WHERE user_id=? AND user_generation=? AND status='active'
                   ORDER BY id DESC LIMIT 1""",
                (row["owner_user_id"], generation, row["owner_user_id"], generation),
            ).fetchone()
        else:
            account = db.execute(
                """SELECT id,user_id,user_generation,status,'teacher' AS account_type
                   FROM teacher_accounts WHERE user_id=? AND status='active'
                   UNION ALL
                   SELECT id,user_id,user_generation,status,'student' AS account_type
                   FROM student_accounts WHERE user_id=? AND status='active'
                   ORDER BY id DESC LIMIT 1""",
                (row["owner_user_id"], row["owner_user_id"]),
            ).fetchone()
    if account is None:
        return None
    return {
        "accountType": str(account["account_type"]), "accountId": int(account["id"]),
        "userId": str(account["user_id"]), "userGeneration": str(account["user_generation"]),
    }


def create_export_job(version_id: str, teacher_id: int | str, *, reviewer: dict | None = None):
    with get_connection() as db:
        db.execute("BEGIN IMMEDIATE")
        version = _authorized_version(db, version_id, teacher_id, reviewer)
        requester = _requester_key(teacher_id, reviewer)
        row = db.execute(
            """SELECT * FROM material_export_jobs
               WHERE COALESCE(owner_user_id, CAST(teacher_id AS TEXT))=? AND version_id=?
                 AND status IN ('pending','running')""",
            (requester, version_id),
        ).fetchone()
        if row is None:
            job_id = str(uuid.uuid4())
            unified_owner = reviewer.get("userId") if reviewer and reviewer.get("userId") else None
            db.execute(
                """INSERT INTO material_export_jobs
                   (id,teacher_id,owner_user_id,owner_user_generation,version_id,flow_name,status,created_at)
                   VALUES (?,?,?,?,?,?, 'pending',?)""",
                (
                    job_id, None if unified_owner else int(teacher_id), unified_owner,
                    reviewer.get("userGeneration") if unified_owner else None,
                    version_id, version["name"], utc_now_iso(),
                ),
            )
            row = db.execute("SELECT * FROM material_export_jobs WHERE id=?", (job_id,)).fetchone()
        return job_payload(row)


def list_export_jobs(teacher_id: int | str, *, reviewer: dict | None = None):
    with get_connection() as db:
        rows = db.execute(
            """SELECT * FROM material_export_jobs
               WHERE COALESCE(owner_user_id, CAST(teacher_id AS TEXT))=?
               ORDER BY CASE WHEN status IN ('pending','running') THEN 0 ELSE 1 END,
                        created_at DESC LIMIT 100""",
            (_requester_key(teacher_id, reviewer),),
        ).fetchall()
        result = []
        for row in rows:
            try:
                _authorize_job(db, row, teacher_id, reviewer)
            except KeyError:
                continue
            result.append(job_payload(row))
        return result


def owned_export_job(job_id: str, teacher_id: int | str, *, reviewer: dict | None = None):
    with get_connection() as db:
        row = db.execute(
            """SELECT * FROM material_export_jobs
               WHERE id=? AND COALESCE(owner_user_id, CAST(teacher_id AS TEXT))=?""",
            (job_id, _requester_key(teacher_id, reviewer)),
        ).fetchone()
        if row is None:
            raise KeyError(job_id)
        _authorize_job(db, row, teacher_id, reviewer)
        return dict(row)


def version_has_private_submissions(
    version_id: str, teacher_id: int | str, *, reviewer: dict | None = None,
) -> bool:
    with get_connection() as db:
        row = _authorized_version(db, version_id, teacher_id, reviewer)
        nodes = json.loads(row["config_snapshot"]).get("nodes", [])
        return any(isinstance(node, dict) and private_submission(node) for node in nodes)


def queue_safe_export_rebuild(
    job_id: str, teacher_id: int | str, finished_at: str, *, reviewer: dict | None = None,
) -> bool:
    with get_connection() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT * FROM material_export_jobs WHERE id=?", (job_id,)).fetchone()
        if row is None:
            raise KeyError(job_id)
        _authorize_job(db, row, teacher_id, reviewer)
        return db.execute(
            """UPDATE material_export_jobs SET status='pending',error=NULL,filename=NULL,
               finished_at=NULL,expires_at=NULL,seen_at=NULL
               WHERE id=? AND status='completed' AND finished_at=?""",
            (job_id, finished_at),
        ).rowcount == 1


def mark_export_seen(job_id: str, teacher_id: int | str, *, reviewer: dict | None = None):
    owned_export_job(job_id, teacher_id, reviewer=reviewer)
    with get_connection() as db:
        db.execute("UPDATE material_export_jobs SET seen_at=? WHERE id=?", (utc_now_iso(), job_id))


def record_export_access(job: dict, reviewer: dict | None, action: str = "workflow.export_downloaded"):
    """Write a small publisher/reviewer audit record without exposing submission data."""
    actor_id = str(reviewer["userId"]) if reviewer and reviewer.get("userId") else str(
        job.get("teacher_id") or job.get("owner_user_id")
    )
    now = utc_now_iso()
    payload = {
        "jobId": job["id"], "taskVersionId": job["version_id"],
        "actorUserId": actor_id,
        "actorGeneration": reviewer.get("userGeneration") if reviewer else None,
        "relation": "reviewer" if reviewer and reviewer.get("userId") else "publisher",
    }
    with get_connection() as db:
        db.execute(
            """INSERT INTO audit_logs(actor_id,action,entity_type,entity_id,after_data,created_at)
               VALUES (?,?, 'workflow_export', ?, ?, ?)""",
            (actor_id, action, job["id"], json.dumps(payload, ensure_ascii=False, sort_keys=True), now),
        )
