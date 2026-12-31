"""Class issuance using existing roster, credential and audit tables only."""

from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
from collections import defaultdict
from datetime import UTC, datetime

from app.core.database import get_connection
from app.core.extension_state import (
    StateConflict,
    command,
    current_state,
    subject_identity,
    subject_key,
)
from app.services.bot_integration import (
    BIND_CODE_ALPHABET,
    bind_code_is_active,
    issue_code_hash,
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
                  a.id AS account_id, a.name AS account_name, a.status, a.account_kind,
                  a.user_id, a.user_generation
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
    tx = current_state()
    members = {row["account_id"] for row in rows if row["account_id"] is not None}
    for key, row in tx.scan("bindCodes/"):
        role, number = subject_identity(row["subjectKey"])
        if role == "student" and number in members and not row.get("usedAt") and bind_code_is_active(row["expiresAt"], now):
            if subject_key(role, number, connection, allow_inactive=True) == row["subjectKey"]:
                codes[number].append(row["codeId"])
    for key, row in tx.scan("bindings/"):
        role, number = subject_identity(row["subjectKey"])
        if role == "student" and number in members and row["status"] == "active":
            if subject_key(role, number, connection, allow_inactive=True) == row["subjectKey"]:
                bindings[number].append(key[9:] + ":" + row["generation"])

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
        elif not row["user_id"] or not row["user_generation"]:
            reason = "账号尚未完成统一用户映射"
        else:
            from app.repositories.users import resolve_mapping

            try:
                resolve_mapping(
                    row["user_id"], row["user_generation"],
                    subject_key("student", row["account_id"], connection),
                )
            except (StateConflict, ValueError):
                reason = "统一用户映射已失效"
        item = {
            "studentNo": row["student_no"], "name": row["name"],
            "accountId": row["account_id"], "eligible": reason is None,
            "userId": row["user_id"], "userGeneration": row["user_generation"],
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


@command
def preview_class_bind_codes(class_name: str) -> dict[str, object]:
    with get_connection() as connection:
        # One consistent snapshot across roster, credentials and bindings.
        connection.execute("BEGIN")
        return _preview(connection, class_name)


def issue_class_bind_codes(class_name: str, *, digest: str, request_id: str, teacher_id: int, issuer_user_id=None, issuer_generation=None, management_record=None):
    preview = preview_class_bind_codes(class_name)
    raw_codes = {str(item["accountId"]): "".join(secrets.choice(BIND_CODE_ALPHABET) for _ in range(16))
                 for item in preview["items"] if item["eligible"]}
    result = issue_class_hashes(class_name, digest=digest, request_id=request_id, teacher_id=teacher_id,
        hashes={key: hashlib.sha256(value.encode()).hexdigest() for key, value in raw_codes.items()},
        issuer_user_id=issuer_user_id, issuer_generation=issuer_generation, management_record=management_record)
    for item in result["items"]:
        item["code"] = raw_codes[str(item["accountId"])]
        item["command"] = "/moyin bind " + item["code"]
    return result


@command
def issue_class_hashes(class_name, *, digest, request_id, teacher_id, hashes, issuer_user_id=None, issuer_generation=None, management_record=None):
    tx = current_state()
    from app.services.bot_integration import binding_code_audit_actor, binding_code_issuer
    from app.services.bot_integration import BotIntegrationError
    try:
        issuer = binding_code_issuer(teacher_id, issuer_user_id, issuer_generation, management_record)
    except BotIntegrationError as exc:
        raise ClassBindCodeError(str(exc)) from exc
    audit_actor = binding_code_audit_actor(issuer, issuer_user_id, issuer_generation)
    request_key = "classRequests/" + hashlib.sha256((issuer + ":" + request_id).encode()).hexdigest()
    if tx.get(request_key):
        raise ClassBindCodeError("该发码请求已完成，原码无法再次读取；请重新预览后生成新码")
    with get_connection() as connection:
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
        code_hash = hashes.get(str(item["accountId"]))
        if not code_hash or len(code_hash) != 64:
            raise ClassBindCodeError("发码数据不完整，请重新预览")
        try:
            result = issue_code_hash(account_role="student", account_id=item["accountId"],
                created_by_teacher_id=teacher_id, code_hash=code_hash,
                issuer_user_id=issuer_user_id, issuer_generation=issuer_generation,
                target_user_id=item["userId"], target_user_generation=item["userGeneration"],
                management_record=management_record)
        except BotIntegrationError as exc:
            raise ClassBindCodeError("目标用户代次已变化，请重新预览并重试") from exc
        items.append({**result, "accountId": item["accountId"], "studentNo": item["studentNo"], "name": item["name"]})
    tx.put(request_key, {"subjectKey": issuer, "at": datetime.now(UTC).isoformat()})
    write_bot_audit("bot.bind_codes.class_created", actor_id=audit_actor, entity_id=request_id,
        details={"className": class_name, "issuedCount": len(items), "codeIds": [i["codeId"] for i in items]})
    return {"requestId": request_id, "className": class_name, "total": preview["total"],
        "issuedCount": len(items), "skippedCount": len(skipped), "items": items, "skipped": skipped}


@command
def revoke_unused_codes(code_ids: list[str], *, teacher_id: int, issuer_user_id=None, issuer_generation=None, management_record=None) -> int:
    from app.services.bot_integration import binding_code_audit_actor, binding_code_issuer
    issuer = binding_code_issuer(teacher_id, issuer_user_id, issuer_generation, management_record)
    audit_actor = binding_code_audit_actor(issuer, issuer_user_id, issuer_generation)
    tx = current_state()
    ids = set(code_ids)
    count = 0
    for key, value in tx.scan("bindCodes/"):
        if value["codeId"] in ids and not value.get("usedAt"):
            tx.delete(key)
            count += 1
    write_bot_audit("bot.bind_codes.revoked", actor_id=audit_actor, entity_id="unused-codes",
        details={"revokedCount": count})
    return count
