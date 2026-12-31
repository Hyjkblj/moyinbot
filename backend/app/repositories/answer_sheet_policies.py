import json
from typing import Any

from app.core.database import get_connection
from app.domain.node_configuration import ANSWER_KEY
from app.repositories.node_configuration import save_node
from app.domain.answer_sheet import validate_private_answer_key
from app.repositories.answer_sheet_keys import (
    canonical_json,
    get_version_answer_key,
    grading_hash,
)
from app.services.security import utc_now_iso


class AnswerSheetPolicyConflictError(ValueError):
    pass


def _owner_scope(owner: int | str | dict[str, object]) -> tuple[str, tuple[object, ...]]:
    if isinstance(owner, dict) and owner.get("userId") and owner.get("userGeneration"):
        legacy = owner.get("userId") if owner.get("accountType") == "student" else owner.get("accountId", owner.get("id"))
        return (
            "((f.publisher_user_id=? AND f.publisher_user_generation=?) "
            "OR (f.publisher_user_id IS NULL AND f.owner_id=?))",
            (owner["userId"], owner["userGeneration"], str(legacy)),
        )
    return "f.owner_id=?", (str(owner),)


def _published_answer_sheet(
    connection: Any, flow_id: str, node_key: str, teacher_id: int | str | dict[str, object]
) -> tuple[Any, dict[str, Any]]:
    owner_predicate, owner_args = _owner_scope(teacher_id)
    version = connection.execute(
        f"""
        SELECT v.id, v.config_snapshot
        FROM flow_versions v
        JOIN flows f ON f.id = v.flow_id
        WHERE v.flow_id = ? AND {owner_predicate} AND f.kind = 'normal' AND f.status != 'archived'
          AND v.status = 'published'
        ORDER BY v.version_no DESC LIMIT 1
        """,
        (flow_id, *owner_args),
    ).fetchone()
    if version is None:
        raise KeyError(node_key)
    node = next(
        (
            item
            for item in json.loads(version["config_snapshot"]).get("nodes", [])
            if str(item.get("id")) == node_key and item.get("kind") == "answer_sheet"
        ),
        None,
    )
    if node is None:
        raise KeyError(node_key)
    return version, node


def _policy_view(
    connection: Any, flow_id: str, node_key: str, teacher_id: int | str | dict[str, object]
) -> dict[str, object]:
    version, _ = _published_answer_sheet(connection, flow_id, node_key, teacher_id)
    key = get_version_answer_key(connection, str(version["id"]), node_key)
    return {
        "flowId": flow_id,
        "nodeKey": node_key,
        "gradingKey": key["gradingKey"],
        "gradingHash": key["gradingHash"],
        "generation": key["generation"],
        "updatedAt": key["updatedAt"],
    }


def get_node_answer_key_policy(
    flow_id: str, node_key: str, teacher_id: int | str | dict[str, object]
) -> dict[str, object]:
    with get_connection() as connection:
        return _policy_view(connection, flow_id, node_key, teacher_id)


def update_node_answer_key_policy(
    flow_id: str,
    node_key: str,
    teacher_id: int | str | dict[str, object],
    expected_generation: int,
    grading_key: dict[str, Any],
) -> dict[str, object]:
    now = utc_now_iso()
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        version, published_node = _published_answer_sheet(
            connection, flow_id, node_key, teacher_id
        )
        current = get_version_answer_key(connection, str(version["id"]), node_key)
        if int(current["generation"]) != expected_generation:
            raise AnswerSheetPolicyConflictError(
                "标准答案已被其他修改更新，请重新打开节点后再试"
            )
        validate_private_answer_key(
            published_node, grading_key, require_publishable=True
        )
        next_hash = grading_hash(grading_key)
        if next_hash == current["gradingHash"]:
            return _policy_view(connection, flow_id, node_key, teacher_id)

        next_generation = expected_generation + 1
        legacy_teacher_id = int(teacher_id.get("accountId", teacher_id.get("id"))) if isinstance(teacher_id, dict) else int(teacher_id)
        save_node(connection, flow_id, node_key, {ANSWER_KEY: grading_key},
                  "answerKey", legacy_teacher_id, next_generation, now=now)

        connection.execute(
            """
            INSERT INTO audit_logs
                (actor_id, action, entity_type, entity_id,
                 before_data, after_data, created_at)
            VALUES (?, 'answer_sheet_key_updated', 'answer_sheet_key_policy', ?, ?, ?, ?)
            """,
            (
                str(teacher_id),
                f"{flow_id}:{node_key}",
                canonical_json(
                    {
                        "generation": current["generation"],
                        "gradingHash": current["gradingHash"],
                    }
                ),
                canonical_json(
                    {
                        "generation": next_generation,
                        "gradingHash": next_hash,
                    }
                ),
                now,
            ),
        )
        return _policy_view(connection, flow_id, node_key, teacher_id)
