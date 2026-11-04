"""Class issuance using existing roster, credential and audit tables only."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections import defaultdict
from datetime import UTC, datetime

from app.core.database import get_connection
from app.services.bot_integration import (
    bind_code_is_active,
    issue_bind_code_in_connection,
    write_bot_audit,
)

MAX_CLASS_SIZE = 1000


class ClassBindCodeError(ValueError):
    def __init__(self, message: str, status_code: int = 409):
        super().__init__(message)
        self.status_code = status_code


def _preview(connection: sqlite3.Connection, class_name: str) -> dict[str, object]:
    # Match the account by unique student_no first, so stale names can be
    # reported rather than silently borrowing another student's identity.
    rows = connection.execute(
        """SELECT r.id AS roster_id, r.student_no, r.name,
                  a.id AS account_id, a.name AS account_name, a.status, a.account_kind
           FROM registration_allowlist r
           LEFT JOIN student_accounts a ON a.student_no = r.student_no AND r.student_no <> ''
           WHERE r.class_name = ? ORDER BY r.student_no, r.id LIMIT ?""",
        (class_name, MAX_CLASS_SIZE + 1),
    ).fetchall()
    if not rows:
        raise ClassBindCodeError("未找到该班级名单", 404)
    if len(rows) > MAX_CLASS_SIZE:
        raise ClassBindCodeError("单次最多为 1000 名学生发码，请先拆分班级名单", 422)

    now = datetime.now(UTC)
    codes: dict[int, list[str]] = defaultdict(list)
    bindings: dict[int, list[str]] = defaultdict(list)
    for row in connection.execute(
        """SELECT c.id, c.account_id, c.expires_at
           FROM bot_bind_codes c JOIN student_accounts a ON a.id = c.account_id
           JOIN registration_allowlist r ON r.student_no = a.student_no
           WHERE r.class_name = ? AND c.account_role = 'student' AND c.used_at IS NULL""",
        (class_name,),
    ):
        if bind_code_is_active(row["expires_at"], now):
            codes[row["account_id"]].append(row["id"])
    for row in connection.execute(
        """SELECT b.id, b.account_id FROM wecom_identity_bindings b
           JOIN student_accounts a ON a.id = b.account_id
           JOIN registration_allowlist r ON r.student_no = a.student_no
           WHERE r.class_name = ? AND b.account_role = 'student' AND b.status = 'active'""",
        (class_name,),
    ):
        bindings[row["account_id"]].append(row["id"])

    items = []
    snapshot = []
    for row in rows:
        reason = None
        if not row["student_no"] or not row["name"]:
            reason = "名单缺少学号或姓名"
        elif row["account_id"] is None:
            reason = "学生尚未注册"
        elif row["account_name"] != row["name"]:
            reason = "名单姓名与注册账号不一致"
        elif row["account_kind"] != "normal":
            reason = "预览账号不能绑定"
        elif row["status"] != "active":
            reason = "学生账号已停用"
        item = {
            "studentNo": row["student_no"], "name": row["name"],
            "accountId": row["account_id"], "eligible": reason is None,
            "reason": reason, "existingCodeCount": len(codes[row["account_id"]]),
            "bindingCount": len(bindings[row["account_id"]]),
        }
        items.append(item)
        snapshot.append({
            "roster": dict(row), "codes": sorted(codes[row["account_id"]]),
            "bindings": sorted(bindings[row["account_id"]]),
        })
    eligible = [item for item in items if item["eligible"]]
    digest = hashlib.sha256(json.dumps(
        [class_name, snapshot], ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode()).hexdigest()
    return {
        "className": class_name, "total": len(items), "eligibleCount": len(eligible),
        "skippedCount": len(items) - len(eligible), "items": items, "digest": digest,
        "existingCodeCount": sum(item["existingCodeCount"] for item in eligible),
        "existingBindingCount": sum(item["bindingCount"] for item in eligible),
    }


def preview_class_bind_codes(class_name: str) -> dict[str, object]:
    with get_connection() as connection:
        # One consistent snapshot across roster, credentials and bindings.
        connection.execute("BEGIN")
        return _preview(connection, class_name)


def issue_class_bind_codes(
    class_name: str, *, digest: str, request_id: str, teacher_id: int
) -> dict[str, object]:
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        if connection.execute(
            "SELECT 1 FROM audit_logs WHERE action = 'bot.bind_codes.class_created' "
            "AND entity_type = 'bot_integration' AND entity_id = ?", (request_id,),
        ).fetchone():
            raise ClassBindCodeError("该发码请求已完成，原码无法再次读取；请重新预览后生成新码")
        preview = _preview(connection, class_name)
        if preview["digest"] != digest:
            raise ClassBindCodeError("该班级名单、账号或绑定码状态已变化，请重新预览并确认")
        if not preview["eligibleCount"]:
            raise ClassBindCodeError("该班级暂无符合条件的已注册学生")
        items, skipped = [], []
        for item in preview["items"]:
            if not item["eligible"]:
                skipped.append(item)
                continue
            result = issue_bind_code_in_connection(
                connection, account_role="student", account_id=item["accountId"],
                created_by_teacher_id=teacher_id,
            )
            items.append({
                **result, "accountId": item["accountId"],
                "studentNo": item["studentNo"], "name": item["name"],
                "command": f"/moyin bind {result['code']}",
            })
        write_bot_audit(
            "bot.bind_codes.class_created", actor_id=f"teacher:{teacher_id}",
            entity_id=request_id,
            details={"className": class_name, "issuedCount": len(items),
                     "skippedCount": len(skipped), "codeIds": [item["codeId"] for item in items]},
            connection=connection,
        )
        return {
            "requestId": request_id, "className": class_name, "total": preview["total"],
            "issuedCount": len(items), "skippedCount": len(skipped),
            "items": items, "skipped": skipped,
        }


def revoke_unused_codes(code_ids: list[str], *, teacher_id: int) -> int:
    ids = sorted(set(code_ids))
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        now = datetime.now(UTC)
        rows = connection.execute(
            f"SELECT id, expires_at FROM bot_bind_codes WHERE id IN ({','.join('?' for _ in ids)}) "
            "AND account_role = 'student' AND used_at IS NULL", ids,
        ).fetchall()
        active_ids = [row["id"] for row in rows if bind_code_is_active(row["expires_at"], now)]
        connection.executemany(
            "UPDATE bot_bind_codes SET expires_at = ? WHERE id = ? AND used_at IS NULL",
            [(now.isoformat(), code_id) for code_id in active_ids],
        )
        write_bot_audit(
            "bot.bind_codes.revoked", actor_id=f"teacher:{teacher_id}",
            entity_id="unused-codes", details={"codeIds": active_ids, "revokedCount": len(active_ids)},
            connection=connection,
        )
        return len(active_ids)
