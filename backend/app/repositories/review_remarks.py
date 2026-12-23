from app.core.database import get_connection

DEFAULT_REMARKS = (
    "材料齐全，符合要求。",
    "请按模板补全后重新提交。",
    "请核对签名与日期后重新提交。",
)


def list_review_remarks(teacher_id: int | str):
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        for index, text in enumerate(DEFAULT_REMARKS):
            connection.execute(
                "INSERT OR IGNORE INTO teacher_review_remarks (teacher_id, owner_user_id, default_index, content) VALUES (?, ?, ?, ?)",
                (teacher_id if isinstance(teacher_id, int) else None,
                 teacher_id if isinstance(teacher_id, str) else None, index, text),
            )
        return [dict(row) for row in connection.execute(
            "SELECT id, content FROM teacher_review_remarks WHERE COALESCE(owner_user_id, CAST(teacher_id AS TEXT)) = CAST(? AS TEXT) AND content != '' ORDER BY id", (teacher_id,)
        )]


def save_review_remark(teacher_id: int | str, content: str, remark_id: int | None = None):
    with get_connection() as connection:
        if remark_id is None:
            remark_id = connection.execute(
                "INSERT INTO teacher_review_remarks (teacher_id, owner_user_id, content) VALUES (?, ?, ?)",
                (teacher_id if isinstance(teacher_id, int) else None,
                 teacher_id if isinstance(teacher_id, str) else None, content),
            ).lastrowid
        else:
            changed = connection.execute(
                "UPDATE teacher_review_remarks SET content = ? WHERE id = ? AND COALESCE(owner_user_id, CAST(teacher_id AS TEXT)) = CAST(? AS TEXT) AND content != ''",
                (content, remark_id, teacher_id),
            )
            if changed.rowcount != 1:
                raise KeyError(remark_id)
    return {"id": remark_id, "content": content}


def delete_review_remark(teacher_id: int | str, remark_id: int):
    with get_connection() as connection:
        # Retain the default slot so a deleted built-in remark is not seeded again.
        changed = connection.execute(
            "UPDATE teacher_review_remarks SET content = '' WHERE id = ? AND COALESCE(owner_user_id, CAST(teacher_id AS TEXT)) = CAST(? AS TEXT) AND content != ''",
            (remark_id, teacher_id),
        )
        if changed.rowcount != 1:
            raise KeyError(remark_id)
