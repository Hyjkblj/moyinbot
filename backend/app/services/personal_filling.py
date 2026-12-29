"""Ephemeral deterministic references for leased notices and real student forms."""

from __future__ import annotations

import json
import logging
import re
import time
from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

from app.core.database import get_connection
from app.core.extension_state import subject_identity
from app.domain.form_fields import normalize_form_fields
from app.repositories.personal_filling import (
    FillingHistoryUnavailable,
    FillingRulesConflict,
    FillingTargetUnavailable,
    digest,
    notification_target,
    source_record,
    student_filling_context,
    student_filling_target,
)

logger = logging.getLogger(__name__)
SHANGHAI = ZoneInfo("Asia/Shanghai")
MAX_FIELDS = 20
QUERY_SECONDS = 2.0


def _day(value: object) -> date:
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise ValueError("业务日期须为 YYYY-MM-DD")
    return date.fromisoformat(value)


def _timestamp(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("提交时间缺少时区")
    return parsed.astimezone(UTC)


def _answer(node: dict, payload: dict, field_id: str) -> str:
    field = next(field for field in normalize_form_fields(node.get("infoFields", []))
                 if field["id"] == field_id)
    value = payload.get(field["answerKey"])
    if not isinstance(value, str) or not value.strip() or len(value) > 256:
        raise ValueError("来源字段缺失或不是有界文本")
    if any(ord(char) < 32 or char in "\x85\u2028\u2029" for char in value):
        raise ValueError("来源字段不是单行原值")
    return value.strip()


def _evaluate(connection, context: dict, rule: dict, now: datetime, signatures: list, deadline: float) -> dict:
    _, account_id = subject_identity(context["subjectKey"])
    rules_owner = context["rules"]
    owner_id = rules_owner.get("ownerAccountId")
    if owner_id is None:
        try:
            _, owner_id = subject_identity(rules_owner["subjectKey"])
        except (KeyError, TypeError, ValueError):
            owner_id = (context.get("targetIdentity") or {}).get("owner_id")
    expected_user = (rules_owner.get("ownerUserId"), rules_owner.get("ownerUserGeneration"))
    start, end = _day(rule["periodStart"]), _day(rule["periodEnd"])
    records = []
    event_dates = {}
    for source in rule["sources"]:
        if time.monotonic() > deadline:
            raise TimeoutError("填写参考计算超时")
        record, signature = source_record(connection, account_id, source,
                                          **({"user_id": context["userId"], "user_generation": context["userGeneration"]}
                                             if context.get("userId") else {}))
        signatures.append(signature)
        source_user = (signature.get("ownerUserId"), signature.get("ownerUserGeneration"))
        if all(isinstance(value, str) and value for value in expected_user):
            same_canonical_owner = source_user == expected_user
            same_legacy_owner = (
                source_user == (None, None)
                and owner_id is not None
                and str(signature["ownerId"]) == str(owner_id)
            )
            if not (same_canonical_owner or same_legacy_owner):
                raise FillingHistoryUnavailable("填写参考来源的所属权限已变化")
        elif owner_id is None or str(signature["ownerId"]) != str(owner_id):
            raise FillingHistoryUnavailable("填写参考来源的所属权限已变化")
        if record is None:
            continue
        payload = json.loads(record["payload_snapshot"])
        if not isinstance(payload, dict):
            raise TypeError("来源快照无效")
        submitted = _timestamp(record["submitted_at"])
        business_day = (_day(_answer(record["node"], payload, source["dateFieldId"]))
                        if source.get("dateFieldId") else submitted.astimezone(SHANGHAI).date())
        if submitted > now or business_day > now.astimezone(SHANGHAI).date():
            raise ValueError("来源日期处于未来，需核对")
        event_key = None
        if rule["operation"] == "count_distinct_events":
            event_key = _answer(record["node"], payload, source["eventKeyFieldId"])
            if len(event_key) > 128:
                raise ValueError("事件编号过长")
            if event_key in event_dates and event_dates[event_key] != business_day:
                raise ValueError("同一事件编号的日期互相矛盾")
            event_dates[event_key] = business_day
        if not start <= business_day < end:
            continue
        value = (_answer(record["node"], payload, source["valueFieldId"])
                 if rule["operation"] == "latest_value" else None)
        records.append({
            "flowId": record["flowId"], "flowVersionId": source["flowVersionId"],
            "nodeKey": source["nodeKey"], "nodeInstanceId": record["node_instance_id"],
            "submissionId": record["submission_id"], "attemptNo": record["attempt_no"],
            "submittedAt": record["submitted_at"], "businessDate": business_day.isoformat(),
            "value": value, "eventKey": event_key,
        })
    scope = f"{rule['periodLabel']}，{rule['scopeLabel']}（{start} 至 {end}，不含结束日）"
    if not records:
        return {"status": "insufficient_evidence", "suggestedValue": None,
                "basis": f"{scope}：当前无有效通过记录，不能据此填 0。", "evidenceCount": 0}
    if rule["operation"] == "count_distinct_events":
        unique = {item["eventKey"]: item for item in records}
        evidence = sorted(unique.values(), key=lambda item: (item["businessDate"], item["submissionId"]))
        value = str(len(unique))
        basis = (f"{scope}：按业务日期、事件编号去重后的有效通过登记 {value} 条"
                 f"（当前提交 {len(records)} 份）；仅含配置来源中现存记录，不含未登记或已删除记录。")
    else:
        records.sort(key=lambda item: (item["businessDate"], _timestamp(item["submittedAt"])), reverse=True)
        latest = records[0]
        ties = [item for item in records if (item["businessDate"], _timestamp(item["submittedAt"])) ==
                (latest["businessDate"], _timestamp(latest["submittedAt"]))]
        if len({item["value"] for item in ties}) != 1:
            raise ValueError("最新记录存在相互矛盾的原值")
        evidence, value = [latest], latest["value"]
        if rule["unit"] and not re.fullmatch(
            r"[+-]?(?:\d+(?:\.\d+)?|\.\d+)(?:\s*" + re.escape(rule["unit"]) + r")?", value,
        ):
            raise ValueError("历史原值单位与配置不一致，不能直接作为本次建议")
        time_basis = "业务日期" if rule["sources"][0].get("dateFieldId") else "提交日期"
        basis = (f"{scope}：按{time_basis}取最近有效通过记录（{latest['businessDate']}）的原值；"
                 "不是相加累计值，请核对本次实际情况。")
    return {"status": "ready", "suggestedValue": value, "unit": rule["unit"],
            "operation": rule["operation"], "basis": basis,
            "evidence": evidence[:3], "evidenceCount": len(evidence),
            "evidenceHasMore": len(evidence) > 3, "coverage": "current_retained_registered_records"}


def _field_items(connection, context: dict, fields: list[dict], now: datetime, deadline: float) -> tuple[list, list]:
    """Shared field evaluation; authorization remains with each entry wrapper."""
    items, signatures = [], []
    rules = context.get("rules") or {}
    mapped = {(rule["targetNodeKey"], rule["targetFieldId"]): rule for rule in rules.get("rules", [])}
    for target_field in fields[:MAX_FIELDS]:
        if time.monotonic() > deadline:
            raise TimeoutError("填写参考计算超时")
        field = target_field["field"]
        item = {"nodeTitle": target_field["nodeTitle"], "fieldLabel": field["label"],
                "nodeKey": target_field["nodeKey"], "fieldId": field["id"],
                "status": "unmapped", "suggestedValue": None,
                "basis": "暂无已核对的历史字段规则，请按实际情况填写。"}
        rule = mapped.get((target_field["nodeKey"], field["id"]))
        if rule:
            try:
                if rule["targetSchemaHash"] != target_field["schemaHash"]:
                    raise FillingRulesConflict("待填字段含义已变化")
                item.update(_evaluate(connection, context, rule, now, signatures, deadline))
            except (FillingTargetUnavailable, FillingHistoryUnavailable):
                raise
            except (ValueError, KeyError, StopIteration, TypeError):
                item.update(status="conflict", suggestedValue=None,
                            basis="历史字段规则、日期或记录有冲突，暂不建议数字，请按实际情况填写。")
        items.append(item)
    return items, signatures


def build_filling_preview(context: dict) -> tuple[dict, str]:
    """Bounded notification snapshot; no model calls or JSON writer lock."""
    now, started = datetime.now(UTC), time.monotonic()
    with get_connection() as connection:
        connection.execute("PRAGMA query_only=ON")
        connection.execute("PRAGMA busy_timeout=1000")
        connection.set_progress_handler(lambda: int(time.monotonic() - started > QUERY_SECONDS), 1000)
        connection.execute("BEGIN")
        target = notification_target(connection, context, now=now)
        fields = target["fields"] if target else []
        items, signatures = _field_items(connection, context, fields, now, started + QUERY_SECONDS)
    preview = {"status": "ready" if items else "empty", "eventKey": context["eventKey"],
               "asOf": now.isoformat(), "items": items, "hasMore": len(fields) > MAX_FIELDS}
    return preview, digest({"subject": context["subjectKey"], "target": target,
                            "rules": context.get("rules") or {}, "sources": signatures})


def _student_preview_snapshot(context: dict, field_ids: list[str] | None, deadline: float) -> tuple[dict, str]:
    now = datetime.now(UTC)
    with get_connection() as connection:
        connection.execute("PRAGMA query_only=ON")
        connection.execute("PRAGMA busy_timeout=1000")
        connection.set_progress_handler(lambda: int(time.monotonic() > deadline), 1000)
        connection.execute("BEGIN")
        target = student_filling_target(connection, context, field_ids, now=now)
        fields = target["fields"]
        items, signatures = _field_items(connection, context, fields, now, deadline)
    if time.monotonic() > deadline:
        raise TimeoutError("填写参考计算超时")
    visible_keys = {"fieldId", "fieldLabel", "status", "suggestedValue", "unit", "operation", "basis"}
    preview = {key: target[key] for key in (
        "instanceId", "flowVersionId", "nodeInstanceId", "nodeKey", "attemptNo",
    )}
    preview.update(status="ready" if items else "empty", asOf=now.isoformat(),
                   items=[{key: value for key, value in item.items() if key in visible_keys} for item in items],
                   hasMore=len(fields) > MAX_FIELDS)
    return preview, digest({"subject": context["subjectKey"], "target": target,
                            "rules": context.get("rules") or {}, "sources": signatures})


def student_filling_preview(node_instance_id: str, account_id: int, field_ids: list[str] | None = None, *,
                            user_id=None, user_generation=None) -> dict:
    """Read current references without any Bot binding, notification or writes."""
    return student_filling_snapshot(node_instance_id, account_id, field_ids,
                                    **({"user_id": user_id, "user_generation": user_generation} if user_id else {}))[0]


def student_filling_snapshot(node_instance_id: str, account_id: int,
                             field_ids: list[str] | None = None, *, user_id=None, user_generation=None) -> tuple[dict, str]:
    """Internal Chat revalidation token; never serialize source identities to browsers."""
    kwargs = {"user_id": user_id, "user_generation": user_generation} if user_id else {}
    context = student_filling_context(node_instance_id, account_id, **kwargs)
    deadline = time.monotonic() + QUERY_SECONDS
    _, fingerprint = _student_preview_snapshot(context, field_ids, deadline)
    preview, current_fingerprint = _student_preview_snapshot(context, field_ids, deadline)
    if fingerprint != current_fingerprint:
        raise FillingTargetUnavailable("填写参考来源已变化，请刷新后重试")
    if context != student_filling_context(node_instance_id, account_id, **kwargs):
        raise FillingTargetUnavailable("账号、节点或填写参考规则已变化，请刷新后重试")
    return preview, current_fingerprint


def validate_with_filling_preview(event_id: str, worker_id: str, *, channel_id: str, platform: str) -> dict:
    from app.repositories.bot_outbox import OutboxConflictError, validate_delivery

    context = validate_delivery(event_id, worker_id, include_filling_context=True)
    if context["recipient"]["channelId"] != channel_id or context["recipient"]["platform"] != platform:
        raise OutboxConflictError("通知不属于当前 Worker 渠道或平台")
    preview = {"status": "unavailable", "eventKey": context["eventKey"], "items": [], "hasMore": False}
    try:
        _, fingerprint = build_filling_preview(context)
        second, current_fingerprint = build_filling_preview(context)
        if fingerprint != current_fingerprint:
            raise FillingTargetUnavailable("填写参考来源已变化，请重新领取后再发送")
        preview = second
    except FillingTargetUnavailable as exc:
        raise OutboxConflictError(str(exc)) from exc
    except FillingHistoryUnavailable:
        # An inaccessible old form is not authority to reveal any old answer,
        # nor a reason to suppress an independently authorized new task notice.
        preview = {"status": "unavailable", "eventKey": context["eventKey"], "items": [], "hasMore": False}
    except Exception:  # noqa: BLE001 -- Optional enrichment; final authorization is outside this block.
        # Private answers and exception payloads never enter logs/the outbox.
        logger.warning("Personal filling preview unavailable; retaining base notification")
    # Optional computation failures cannot bypass lease, binding, source or
    # preference checks. No history query runs under the JSON writer's lock.
    final_context = validate_delivery(event_id, worker_id, include_filling_context=True)
    if context != final_context:
        raise OutboxConflictError("通知身份、目标或填写参考规则已变化")
    return {"valid": True, "eventKey": context["eventKey"],
            "recipient": context["recipient"], "fillingPreview": preview}
