"""Encrypted psychology persistence and minimal, text-free lifecycle audit."""

from contextlib import contextmanager
from uuid import uuid4

from app.core.database import get_connection


def audit(connection, row, record_type: str, status: str, now: str,
          actor_role: str = "system", actor_id: int | None = None) -> None:
    connection.execute(
        """INSERT INTO psychology_audit_events
        (id,account_id,record_id,record_type,actor_role,actor_id,status,created_at)
        VALUES (?,?,?,?,?,?,?,?)""",
        (uuid4().hex, row["account_id"], row["id"], record_type,
         actor_role, actor_id, status, now),
    )


def expire_records(connection, now: str) -> None:
    for table, record_type in (("psychology_sessions", "session"),
                               ("psychology_support_requests", "request")):
        rows = connection.execute(
            f"SELECT id,account_id FROM {table} WHERE expires_at<=? AND payload_encrypted IS NOT NULL",
            (now,),
        ).fetchall()
        for row in rows:
            if record_type == "session":
                connection.execute(
                    "UPDATE psychology_sessions SET payload_encrypted=NULL,submit_request_key=NULL,status='expired' WHERE id=?",
                    (row["id"],),
                )
            else:
                connection.execute(
                    """UPDATE psychology_support_requests SET payload_encrypted=NULL,
                    status='expired',version=version+1,updated_at=? WHERE id=?""", (now, row["id"]),
                )
            audit(connection, row, record_type, "expired", now)


@contextmanager
def transaction(now: str):
    # Retention cleanup commits independently, including when the following request
    # is rejected; a failed read must not accidentally restore expired ciphertext.
    purge_expired(now)
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        yield connection


def purge_expired(now: str) -> None:
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        expire_records(connection, now)


def session(connection, account_id: int, record_id: str):
    return connection.execute(
        "SELECT * FROM psychology_sessions WHERE id=? AND account_id=?", (record_id, account_id),
    ).fetchone()


def support_request(connection, account_id: int, record_id: str):
    return connection.execute(
        "SELECT * FROM psychology_support_requests WHERE id=? AND account_id=?", (record_id, account_id),
    ).fetchone()
