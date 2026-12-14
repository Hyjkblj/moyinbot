"""Explicit, fingerprinted migration. Published flows use isolated definition copies."""

from copy import deepcopy
import json

from app.core.database import get_connection
from app.domain.answer_sheet_context import content_hash
from app.domain.answer_sheet_rules import SourceCatalog, upstream_forms, validate_rules
from app.repositories.answer_sheet_keys import get_draft_answer_keys
from app.repositories.workflows import copy_flow_definition, get_flow
from app.services.answer_sheet_authoring import node_in
from app.services.security import utc_now_iso

RECEIPT = "answerSheetMigration"


class MigrationConflict(ValueError):
    pass


def convert(config: dict, node_id: str) -> tuple[dict, list[str]]:
    candidate = deepcopy(config)
    node = node_in(candidate, node_id)
    sheet = node["answerSheet"]
    if "displayRules" in sheet:
        return candidate, []
    rules = {"conditionVersion": 1, "visibleWhen": {}}
    blockers = []
    for question in sheet["questions"]:
        old = question.get("condition")
        if not old:
            continue
        if "expression" in old or old.get("source") not in {"question", "form_field"}:
            blockers.append(f"{question['id']} 的旧表达式需要教师重写")
            continue
        if old.get("operator") not in {"equals", "contains"}:
            blockers.append(f"{question['id']} 的否定条件涉及空值语义变化，需要教师重写并确认")
            continue
        ref = {"kind": old["source"]}
        if old["source"] == "question":
            ref["questionId"] = old.get("questionId")
        else:
            ref.update(nodeId=old.get("nodeId"), fieldId=old.get("fieldId"))
        rules["visibleWhen"][question["id"]] = {
            "source": ref,
            "operator": old["operator"],
            "value": old.get("value"),
        }
    if blockers:
        return candidate, blockers
    forms = upstream_forms(candidate, node_id)
    try:
        catalog = SourceCatalog(sheet["questions"], forms)
        for target, tree in rules["visibleWhen"].items():
            if catalog.resolve(tree["source"], target).kind in {"text", "textarea"}:
                raise ValueError("文本来源涉及 Unicode 规范化差异，需要教师重写并确认")
        validate_rules(rules, catalog)
    except ValueError as exc:
        return candidate, [str(exc)]
    for question in sheet["questions"]:
        question.pop("condition", None)
    sheet.update(displayRules=rules, displaySources=forms)
    return candidate, []


def fingerprint(config: dict, keys: dict) -> str:
    # Private authoring receipts do not change migration semantics.
    from app.domain.node_configuration import public_config

    return content_hash({"config": public_config(config), "keys": keys})


def scan(config: dict, node_id: str, key: dict | None) -> dict:
    from app.domain.answer_sheet import validate_private_answer_key

    try:
        original = node_in(config, node_id)["answerSheet"]
        converted, blockers = convert(config, node_id)
        validate_private_answer_key(node_in(converted, node_id), key, require_publishable=True)
    except ValueError as exc:
        return {"blockers": [str(exc)], "questionIds": [], "conditionalIds": []}
    return {
        "blockers": blockers,
        "questionIds": [q["id"] for q in original["questions"]],
        "conditionalIds": [q["id"] for q in original["questions"] if q.get("condition")],
    }


def report(flow_id: str, node_id: str, teacher_id: int) -> dict:
    flow = get_flow(flow_id, teacher_id)
    config = flow["draftConfig"]
    node = node_in(config, node_id)
    draft_scan = scan(config, node_id, flow["answerSheetKeys"].get(node_id))
    blockers = draft_scan["blockers"]
    published_scan = None
    if flow["publishedVersionId"]:
        from app.repositories.answer_sheet_keys import get_version_answer_key

        try:
            with get_connection() as connection:
                key = get_version_answer_key(connection, flow["publishedVersionId"], node_id)[
                    "gradingKey"
                ]
            published_scan = scan(flow["config"], node_id, key)
        except ValueError as exc:
            published_scan = {"blockers": [str(exc)], "questionIds": [], "conditionalIds": []}
    current = node["answerSheet"]
    receipt = flow.get("answerSheetMigrations", {}).get(node_id)
    can_rollback = bool(
        receipt
        and not receipt.get("rolledBackAt")
        and not flow["publishedVersionId"]
        and content_hash(current) == receipt.get("convertedSheetHash")
        and content_hash(flow["answerSheetKeys"].get(node_id)) == receipt.get("answerKeyHash")
    )
    return {
        "fingerprint": fingerprint(config, flow["answerSheetKeys"]),
        "alreadyMigrated": "displayRules" in current,
        "blockers": blockers,
        "canApply": not blockers and "displayRules" not in current,
        "questionIds": [q["id"] for q in current["questions"]],
        "conditionalIds": [q["id"] for q in current["questions"] if q.get("condition")],
        "publishedVersionId": flow["publishedVersionId"],
        "publishedSnapshotHash": content_hash(flow["config"])
        if flow["publishedVersionId"]
        else None,
        "publishedQuestionIds": [
            q["id"]
            for n in flow["config"]["nodes"]
            if n["id"] == node_id
            for q in n.get("answerSheet", {}).get("questions", [])
        ],
        "publishedScan": published_scan,
        "strategy": "copy" if flow["publishedVersionId"] else "draft",
        "receipt": receipt,
        "canRollback": can_rollback,
    }


def apply(flow_id: str, node_id: str, teacher_id: int, expected: str, name: str) -> dict:
    from app.domain.workflow import validate_flow_config
    from app.repositories.published_node_parameters import stored_draft
    from app.services.answer_sheet_authoring import checked_config

    def existing(connection):
        rows = connection.execute(
            "SELECT id, draft_config FROM flows WHERE owner_id=? AND kind='normal' AND status!='archived'",
            (str(teacher_id),),
        ).fetchall()
        for row in rows:
            for node in json.loads(row["draft_config"]).get("nodes", []):
                receipt = node.get(RECEIPT, {})
                if (
                    node.get("id") == node_id
                    and receipt.get("sourceFlowId") == flow_id
                    and receipt.get("sourceHash") == expected
                    and not receipt.get("rolledBackAt")
                ):
                    return row["id"]
        return None

    with get_connection() as connection:
        result_id = existing(connection)
    if result_id:
        return get_flow(result_id, teacher_id)
    initial = report(flow_id, node_id, teacher_id)
    if initial["fingerprint"] != expected:
        raise MigrationConflict("流程草稿或答案已变化，请重新生成迁移报告")
    if not initial["canApply"]:
        raise ValueError("；".join(initial["blockers"]) or "答题卡已经采用新版规则")

    def update(connection, target_id):
        # Recheck source after asset copying, inside the copy's write transaction.
        prior = existing(connection)
        if prior:
            raise MigrationConflict("此迁移已完成，请刷新流程列表")
        source = connection.execute(
            "SELECT * FROM flows WHERE id=? AND owner_id=? AND kind='normal' AND status!='archived'",
            (flow_id, str(teacher_id)),
        ).fetchone()
        if source is None:
            raise KeyError(flow_id)
        original = json.loads(source["draft_config"])
        from app.repositories.published_node_parameters import apply_node_parameters
        from app.services.node_models import apply_published_node_models

        apply_node_parameters(connection, flow_id, original)
        apply_published_node_models(connection, flow_id, original)
        keys = get_draft_answer_keys(connection, flow_id)
        if fingerprint(original, keys) != expected:
            raise MigrationConflict("流程草稿或答案已变化，请重新生成迁移报告")
        published = connection.execute(
            "SELECT 1 FROM flow_versions WHERE flow_id=? AND status='published'",
            (flow_id,),
        ).fetchone()
        if target_id == flow_id and published:
            raise MigrationConflict("流程已发布，请重新生成报告并创建迁移副本")
        target = connection.execute(
            "SELECT draft_config FROM flows WHERE id=?", (target_id,)
        ).fetchone()
        candidate, blockers = convert(json.loads(target["draft_config"]), node_id)
        if blockers:
            raise ValueError("；".join(blockers))
        checked_config(candidate, node_id, keys[node_id])
        validate_flow_config(candidate)
        receipt = {
            "sourceFlowId": flow_id,
            "sourceHash": expected,
            "sourceVersionId": initial["publishedVersionId"],
            "originalSheet": deepcopy(node_in(original, node_id)["answerSheet"]),
            "originalSheetHash": content_hash(node_in(original, node_id)["answerSheet"]),
            "convertedSheetHash": content_hash(node_in(candidate, node_id)["answerSheet"]),
            "answerKeyHash": content_hash(keys[node_id]),
            "confirmedBy": teacher_id,
            "confirmedAt": utc_now_iso(),
        }
        node_in(candidate, node_id)[RECEIPT] = receipt
        connection.execute(
            "UPDATE flows SET draft_config=?, updated_at=? WHERE id=?",
            (stored_draft(connection, target_id, candidate), utc_now_iso(), target_id),
        )
        connection.execute(
            """INSERT INTO audit_logs(actor_id,action,entity_type,entity_id,before_data,after_data,created_at)
               VALUES(?, 'answer_sheet_migrated', 'workflow', ?, ?, ?, ?)""",
            (
                str(teacher_id),
                target_id,
                json.dumps({"sourceHash": expected}),
                json.dumps(receipt),
                utc_now_iso(),
            ),
        )

    if initial["strategy"] == "copy":
        try:
            result_id = copy_flow_definition(
                flow_id,
                name.strip() or (get_flow(flow_id, teacher_id)["name"][:100] + "·规则迁移"),
                teacher_id,
                str(teacher_id),
                str(teacher_id),
                finalize=update,
            )
        except MigrationConflict:
            with get_connection() as connection:
                result_id = existing(connection)
            if not result_id:
                raise
    else:
        with get_connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            prior = existing(connection)
            if prior:
                result_id = prior
            else:
                update(connection, flow_id)
                result_id = flow_id
    return get_flow(result_id, teacher_id)


def rollback(flow_id: str, node_id: str, teacher_id: int, expected: str) -> dict:
    from app.domain.workflow import validate_flow_config
    from app.repositories.published_node_parameters import stored_draft

    # Ownership and public response use the same teacher boundary as migration.
    get_flow(flow_id, teacher_id)
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            "SELECT draft_config FROM flows WHERE id=? AND owner_id=? AND kind='normal' AND status!='archived'",
            (flow_id, str(teacher_id)),
        ).fetchone()
        if row is None:
            raise KeyError(flow_id)
        config = json.loads(row["draft_config"])
        node = node_in(config, node_id)
        receipt = node.get(RECEIPT)
        if not receipt:
            raise ValueError("此答题卡没有迁移记录")
        if receipt.get("rolledBackAt"):
            return get_flow(flow_id, teacher_id)
        keys = get_draft_answer_keys(connection, flow_id)
        from app.repositories.published_node_parameters import apply_node_parameters
        from app.services.node_models import apply_published_node_models

        apply_node_parameters(connection, flow_id, config)
        apply_published_node_models(connection, flow_id, config)
        if fingerprint(config, keys) != expected:
            raise MigrationConflict("流程草稿或答案已变化，请重新生成迁移报告")
        if connection.execute(
            "SELECT 1 FROM flow_versions WHERE flow_id=? AND status!='preview'", (flow_id,)
        ).fetchone():
            raise MigrationConflict("此流程已有发布版本，请使用迁移记录中的原流程和原版本回退")
        if (
            content_hash(node["answerSheet"]) != receipt["convertedSheetHash"]
            or content_hash(keys.get(node_id)) != receipt["answerKeyHash"]
        ):
            raise MigrationConflict("迁移后题目或答案已编辑，请保留当前内容并手工核对原始版本")
        original = receipt["originalSheet"]
        if content_hash(original) != receipt["originalSheetHash"]:
            raise MigrationConflict("原始配置校验失败")
        node["answerSheet"] = deepcopy(original)
        node.pop("answerSheetAuthoring", None)
        receipt["rolledBackAt"] = utc_now_iso()
        receipt["rolledBackBy"] = teacher_id
        validate_flow_config(config)
        connection.execute(
            "UPDATE flows SET draft_config=?, updated_at=? WHERE id=?",
            (stored_draft(connection, flow_id, config), utc_now_iso(), flow_id),
        )
        connection.execute(
            """INSERT INTO audit_logs(actor_id,action,entity_type,entity_id,after_data,created_at)
               VALUES(?, 'answer_sheet_migration_rolled_back', 'workflow', ?, ?, ?)""",
            (str(teacher_id), flow_id, json.dumps(receipt), utc_now_iso()),
        )
    return get_flow(flow_id, teacher_id)
