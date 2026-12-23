"""Teacher-owned persistent export queue."""
import json
import uuid

from app.core.database import get_connection
from app.domain.memory_consistency import private_submission
from app.services.security import utc_now_iso


def job_payload(row):
    return {
        "id": row["id"], "versionId": row["version_id"], "flowName": row["flow_name"],
        "status": row["status"], "error": row["error"], "filename": row["filename"],
        "createdAt": row["created_at"], "finishedAt": row["finished_at"],
        "expiresAt": row["expires_at"], "seen": row["seen_at"] is not None,
    }


def create_export_job(version_id: str, teacher_id: int | str):
    with get_connection() as db:
        db.execute("BEGIN IMMEDIATE")
        version = db.execute("""SELECT f.name FROM flow_versions v JOIN flows f ON f.id = v.flow_id
            WHERE v.id = ? AND v.status = 'published' AND f.owner_id = ?""",
            (version_id, str(teacher_id))).fetchone()
        if version is None:
            raise KeyError(version_id)
        row = db.execute("""SELECT * FROM material_export_jobs WHERE COALESCE(owner_user_id, CAST(teacher_id AS TEXT)) = CAST(? AS TEXT) AND version_id = ?
            AND status IN ('pending', 'running')""", (teacher_id, version_id)).fetchone()
        if row is None:
            job_id = str(uuid.uuid4())
            db.execute("""INSERT INTO material_export_jobs
                (id, teacher_id, owner_user_id, version_id, flow_name, status, created_at)
                VALUES (?, ?, ?, ?, ?, 'pending', ?)""",
                (job_id, teacher_id if isinstance(teacher_id, int) else None,
                 teacher_id if isinstance(teacher_id, str) else None, version_id, version["name"], utc_now_iso()))
            row = db.execute("SELECT * FROM material_export_jobs WHERE id = ?", (job_id,)).fetchone()
        return job_payload(row)


def list_export_jobs(teacher_id: int | str):
    with get_connection() as db:
        return [job_payload(row) for row in db.execute("""SELECT j.* FROM material_export_jobs j
            JOIN flow_versions v ON v.id = j.version_id JOIN flows f ON f.id = v.flow_id
            WHERE COALESCE(j.owner_user_id, CAST(j.teacher_id AS TEXT)) = CAST(? AS TEXT) AND f.owner_id = ?
            ORDER BY CASE WHEN j.status IN ('pending', 'running') THEN 0 ELSE 1 END, j.created_at DESC
            LIMIT 100""", (teacher_id, str(teacher_id)))]


def owned_export_job(job_id: str, teacher_id: int | str):
    with get_connection() as db:
        row = db.execute("""SELECT j.* FROM material_export_jobs j
            JOIN flow_versions v ON v.id = j.version_id JOIN flows f ON f.id = v.flow_id
            WHERE j.id = ? AND COALESCE(j.owner_user_id, CAST(j.teacher_id AS TEXT)) = CAST(? AS TEXT) AND f.owner_id = ?""",
            (job_id, teacher_id, str(teacher_id))).fetchone()
        if row is None:
            raise KeyError(job_id)
        return dict(row)


def version_has_private_submissions(version_id: str, teacher_id: int | str) -> bool:
    with get_connection() as db:
        row = db.execute("""SELECT v.config_snapshot FROM flow_versions v
            JOIN flows f ON f.id = v.flow_id
            WHERE v.id = ? AND f.owner_id = ?""", (version_id, str(teacher_id))).fetchone()
        if row is None:
            raise KeyError(version_id)
        nodes = json.loads(row["config_snapshot"]).get("nodes", [])
        return any(isinstance(node, dict) and private_submission(node) for node in nodes)


def queue_safe_export_rebuild(job_id: str, teacher_id: int | str, finished_at: str) -> bool:
    with get_connection() as db:
        db.execute("BEGIN IMMEDIATE")
        return db.execute("""UPDATE material_export_jobs SET status='pending', error=NULL,
            filename=NULL, finished_at=NULL, expires_at=NULL, seen_at=NULL
            WHERE id=? AND COALESCE(owner_user_id, CAST(teacher_id AS TEXT))=CAST(? AS TEXT) AND status='completed' AND finished_at=?""",
            (job_id, teacher_id, finished_at)).rowcount == 1


def mark_export_seen(job_id: str, teacher_id: int | str):
    owned_export_job(job_id, teacher_id)
    with get_connection() as db:
        db.execute("UPDATE material_export_jobs SET seen_at = ? WHERE id = ? AND COALESCE(owner_user_id, CAST(teacher_id AS TEXT)) = CAST(? AS TEXT)",
                   (utc_now_iso(), job_id, teacher_id))
