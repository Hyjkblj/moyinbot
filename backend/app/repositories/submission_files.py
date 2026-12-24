"""Read submission files regardless of whether the receiver had a student account."""

from typing import Any

_COLUMNS = """id, submission_id, node_instance_id, original_name, content_type, size_bytes,
               storage_key, sha256, etag, page_count, display_order, created_at"""


def rows(connection: Any, submission_id: str, *, order: str = "created_at, id") -> list[Any]:
    """Return all files bound to one submission, preserving the legacy order by default."""

    if order not in {"created_at, id", "display_order, created_at, id"}:
        raise ValueError("invalid file order")
    return connection.execute(
        f"""SELECT {_COLUMNS} FROM student_uploaded_files WHERE submission_id = ?
            UNION ALL
            SELECT {_COLUMNS} FROM receiver_uploaded_files WHERE submission_id = ?
            ORDER BY {order}""",
        (submission_id, submission_id),
    ).fetchall()


def by_id(connection: Any, file_id: str) -> Any:
    """Resolve one source file handle from either receiver storage."""

    return connection.execute(
        f"""SELECT {_COLUMNS} FROM student_uploaded_files WHERE id = ?
            UNION ALL
            SELECT {_COLUMNS} FROM receiver_uploaded_files WHERE id = ?
            LIMIT 1""",
        (file_id, file_id),
    ).fetchone()
