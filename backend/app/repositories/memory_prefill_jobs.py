"""Durable, silent jobs that prepare student form drafts before node entry."""

import json
import secrets
import uuid
from datetime import UTC, datetime, timedelta

from app.core.database import get_connection
from app.domain.form_fields import normalize_form_fields
from app.repositories.flow_runtime_state import is_preview_instance
from app.services.security import utc_now_iso

LEASE_SECONDS = 90


def _has_missing_text_field(node: dict, draft_payload: dict) -> bool:
    return any(
        field["type"] in {"text", "textarea"} and field["answerKey"] not in draft_payload
        for field in normalize_form_fields(node.get("infoFields", []))
    )


def _enqueue_locked(connection, node_instance_id: str, student_account_id: int, attempt_no: int, now: str) -> None:
    job = connection.execute(
        """SELECT id,status FROM memory_prefill_jobs
           WHERE node_instance_id=? AND student_account_id=? AND attempt_no=?""",
        (node_instance_id, student_account_id, attempt_no),
    ).fetchone()
    if job and job["status"] in {"queued", "running"}:
        return
    if job:
        connection.execute(
            """UPDATE memory_prefill_jobs SET status='queued',attempts=0,
               lease_token=NULL,lease_until=NULL,updated_at=? WHERE id=?""",
            (now, job["id"]),
        )
        return
    connection.execute(
        """INSERT INTO memory_prefill_jobs
           (id,node_instance_id,student_account_id,attempt_no,status,created_at,updated_at)
           VALUES (?,?,?,?, 'queued', ?, ?)""",
        (str(uuid.uuid4()), node_instance_id, student_account_id, attempt_no, now, now),
    )


def enqueue(node_instance_ids: list[str], student_account_id: int) -> None:
    if not node_instance_ids:
        return
    now = utc_now_iso()
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        for node_instance_id in dict.fromkeys(node_instance_ids):
            row = connection.execute(
                """SELECT n.attempt_no FROM node_instances n
                   JOIN flow_instances i ON i.id=n.flow_instance_id
                   WHERE n.id=? AND i.student_account_id=?
                     AND n.status IN ('available','draft','rejected')""",
                (node_instance_id, student_account_id),
            ).fetchone()
            if row is None:
                continue
            _enqueue_locked(connection, node_instance_id, student_account_id, int(row["attempt_no"]), now)


def enqueue_available(connection, instance_id: str, student_account_id: int, config: dict) -> None:
    if is_preview_instance(connection, instance_id):
        return
    account = connection.execute(
        "SELECT account_kind FROM student_accounts WHERE id=? AND status='active'",
        (student_account_id,),
    ).fetchone()
    if account is None or account["account_kind"] != "normal":
        return
    nodes = {node["id"]: node for node in config.get("nodes", [])}
    now = utc_now_iso()
    rows = connection.execute(
        """SELECT n.id,n.node_key,n.attempt_no,n.status,d.payload AS draft_payload
           FROM node_instances n LEFT JOIN node_drafts d ON d.node_instance_id=n.id
           WHERE n.flow_instance_id=? AND n.status IN ('available','draft','rejected')""",
        (instance_id,),
    ).fetchall()
    for row in rows:
        node = nodes.get(row["node_key"])
        if (not node or node.get("kind") != "form"
                or not _has_missing_text_field(node, json_load(row["draft_payload"]))):
            continue
        _enqueue_locked(connection, row["id"], student_account_id, int(row["attempt_no"]), now)


def json_load(raw: str | None) -> dict:
    if not isinstance(raw, str) or not raw:
        return {}
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def claim_next() -> dict | None:
    now = datetime.now(UTC)
    now_text = now.isoformat()
    lease_until = (now + timedelta(seconds=LEASE_SECONDS)).isoformat()
    lease_token = secrets.token_urlsafe(24)
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            """SELECT id FROM memory_prefill_jobs
               WHERE status='queued' OR (status='running' AND lease_until<=?)
               ORDER BY created_at,id LIMIT 1""",
            (now_text,),
        ).fetchone()
        if row is None:
            return None
        changed = connection.execute(
            """UPDATE memory_prefill_jobs SET status='running',attempts=attempts+1,
               lease_token=?,lease_until=?,updated_at=? WHERE id=?
               AND (status='queued' OR (status='running' AND lease_until<=?))""",
            (lease_token, lease_until, now_text, row["id"], now_text),
        ).rowcount
        if changed != 1:
            return None
        job = dict(connection.execute(
            "SELECT * FROM memory_prefill_jobs WHERE id=?", (row["id"],),
        ).fetchone())
        job["leaseToken"] = lease_token
        return job


def finish(job: dict, status: str) -> bool:
    if status not in {"queued", "completed", "failed"}:
        raise ValueError("记忆预填作业状态无效")
    now = utc_now_iso()
    with get_connection() as connection:
        return connection.execute(
            """UPDATE memory_prefill_jobs SET status=?,lease_token=NULL,lease_until=NULL,updated_at=?
               WHERE id=? AND status='running' AND lease_token=?""",
            (status, now, job["id"], job["leaseToken"]),
        ).rowcount == 1
