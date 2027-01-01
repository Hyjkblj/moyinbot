"""Student business events and complete SQL month counts, without raw evidence."""
from __future__ import annotations

import calendar
import hashlib
import re
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from app.core.database import get_connection
from app.core.extension_state import command, current_state
from app.domain.sequence_contract import digest, timestamp
from app.repositories.cognitive_sequence import TASK_LABELS, _event, prefix
from app.repositories.student_insight_facts import (
    required_keys,
    valid_submissions,
    visible_contexts,
)
from app.repositories.student_progress import _now, _parse

SHANGHAI = ZoneInfo("Asia/Shanghai")
SCOPE = "current_visible_retained_valid_submissions"
ARCHIVE_SCAN_LIMIT = 10000


def month_bounds(month, as_of):
    month = month or as_of.astimezone(SHANGHAI).strftime("%Y-%m")
    if not isinstance(month, str) or not re.fullmatch(r"\d{4}-\d{2}", month):
        raise ValueError("月份须为 YYYY-MM")
    first = date.fromisoformat(month + "-01")
    count = calendar.monthrange(first.year, first.month)[1]
    following = first + timedelta(days=count)
    return month, datetime.combine(first, datetime.min.time(), SHANGHAI), datetime.combine(following, datetime.min.time(), SHANGHAI)


def _in_range(at, start, end, as_of):
    parsed = _parse(at)
    return bool(parsed and start <= parsed < end and parsed <= as_of)


def _canonical_account(account_id=None, *, user_id=None, user_generation=None):
    from app.repositories.personal_observation_scope import subject
    return int(subject(account_id, user_id=user_id, user_generation=user_generation).split(":", 2)[1])


def submission_activity(account_id=None, month=None, *, user_id=None, user_generation=None):
    account_id = _canonical_account(account_id, user_id=user_id, user_generation=user_generation)
    as_of = _now()
    month, start, end = month_bounds(month, as_of)
    counts = {}
    with get_connection() as connection:
        connection.execute("PRAGMA query_only=ON")
        connection.execute("BEGIN")
        for context in visible_contexts(connection, account_id, as_of, user_id=user_id, user_generation=user_generation):
            for item in valid_submissions(connection, context, start=start.isoformat(), end=end.isoformat()):
                day = _parse(item["submitted_at"]).astimezone(SHANGHAI).date().isoformat()
                counts[day] = counts.get(day, 0) + 1
    today = as_of.astimezone(SHANGHAI).date()
    days = [{"date": (start.date() + timedelta(days=offset)).isoformat(),
             "submissionCount": counts.get((start.date() + timedelta(days=offset)).isoformat(), 0)
             if start.date() + timedelta(days=offset) <= today else None}
            for offset in range((end.date() - start.date()).days)]
    covered = [d["date"] for d in days if d["submissionCount"] is not None]
    return {"month": month, "asOf": as_of.isoformat(), "timezone": "Asia/Shanghai", "scope": SCOPE,
            "coverageStart": covered[0] if covered else None, "coverageEnd": covered[-1] if covered else None,
            "partial": False, "days": days, "submissionCount": sum(counts.values()),
            "activeDays": sum(value > 0 for value in counts.values())}


def _review_records(connection, instance_id):
    """Extract exact identity, boolean conclusion and time only, never reports."""
    automatic = connection.execute("""SELECT j.id,j.submission_id,j.finished_at AS at,
            CASE WHEN json_valid(j.result_json) THEN json_extract(j.result_json,'$.passed') END AS passed,
            CASE WHEN json_valid(j.result_json) THEN json_type(j.result_json,'$.passed') END AS passed_type
        FROM audit_jobs j JOIN node_instances n ON n.id=j.node_instance_id
        JOIN node_submissions s ON s.id=j.submission_id AND s.node_instance_id=n.id
        WHERE n.flow_instance_id=? AND j.status='succeeded' AND j.finished_at IS NOT NULL""", (instance_id,)).fetchall()
    manual = connection.execute("""SELECT m.id,m.created_at AS at,
            CASE WHEN json_valid(m.evidence_snapshot) THEN json_extract(m.evidence_snapshot,'$.sources[0].submissionId') END AS submission_id,
            CASE WHEN json_valid(m.evidence_snapshot) THEN json_extract(m.evidence_snapshot,'$.passed') END AS passed,
            CASE WHEN json_valid(m.evidence_snapshot) THEN json_type(m.evidence_snapshot,'$.passed') END AS passed_type
        FROM audit_manual_reviews m JOIN node_instances n
            ON n.id=m.node_instance_id AND n.flow_instance_id=m.flow_instance_id AND n.node_key=m.node_key
        JOIN node_submissions s ON s.node_instance_id=n.id
            AND s.id=CASE WHEN json_valid(m.evidence_snapshot)
                THEN json_extract(m.evidence_snapshot,'$.sources[0].submissionId') END
        WHERE m.flow_instance_id=?""", (instance_id,)).fetchall()
    grouped = {}
    for item in [*automatic, *manual]:
        if item["passed_type"] not in {"true", "false"} or not _parse(item["at"]):
            continue
        grouped.setdefault(item["submission_id"], []).append({"at": _parse(item["at"]).isoformat(),
                                                             "passed": bool(item["passed"])})
    for items in grouped.values():
        items.sort(key=lambda item: _parse(item["at"]))
    return grouped


def _sql_events(connection, contexts, account_id, start, end, as_of):
    events = []
    for context in contexts:
        row = context["row"]
        reviews = _review_records(connection, row["instance_id"]) if row["instance_id"] else {}
        for item in valid_submissions(connection, context):
            node = context["nodes"][item["node_key"]]
            submission_id = digest([account_id, "public-submission", item["id"]])
            submitted_at = _parse(item["submitted_at"])
            at = submitted_at.isoformat()
            linked = [r for r in reviews.get(item["id"], [])
                      if submitted_at <= _parse(r["at"]) <= as_of]
            steps = [{"title": "正式提交", "at": at}] + [
                {"title": "审核步骤通过" if r["passed"] else "审核退回", "at": r["at"]} for r in linked]
            base = {"flowId": row["flow_id"], "flowName": row["flow_name"],
                    "nodeId": item["node_instance_id"], "nodeName": node.get("title") or "任务节点",
                    "submissionId": submission_id, "attemptNo": item["attempt_no"],
                    "status": item["status"], "steps": steps[:1] + steps[-19:] if len(steps) > 20 else steps,
                    "hasMoreSteps": len(steps) > 20}
            if _in_range(at, start, end, as_of):
                events.append({**base, "id": digest([submission_id, "submitted"]), "at": at,
                               "kind": "submission", "title": "正式提交"})
            if linked and _in_range(linked[-1]["at"], start, end, as_of):
                status = item["status"] if item["status"] in {"approved", "rejected"} else "reviewing"
                events.append({**base, "id": digest([submission_id, "reviewed"]), "at": linked[-1]["at"],
                    "kind": "review", "status": status,
                    "title": {"approved": "审核通过", "rejected": "审核退回"}.get(status, "审核进度更新")})
    return events


@command
def archived_operation_projection(account_id=None, start_at=None, end_at=None, as_of_at=None, *,
                                  user_id=None, user_generation=None):
    """Allowlisted operations only; canonical SQL owns submits and reviews."""
    account_id = _canonical_account(account_id, user_id=user_id, user_generation=user_generation)
    from app.repositories.personal_observation_scope import subject as resolve_subject
    subject = resolve_subject(account_id, user_id=user_id, user_generation=user_generation)
    start, end, as_of = _parse(start_at), _parse(end_at), _parse(as_of_at)
    with get_connection() as connection:
        connection.execute("PRAGMA query_only=ON")
        connection.execute("BEGIN")
        contexts = visible_contexts(connection, account_id, as_of, user_id=user_id, user_generation=user_generation)
    by_node = {stored["id"]: (context, key) for context in contexts
               for key, stored in context["stored"].items() if key in required_keys(context)}
    by_instance = {context["row"]["instance_id"]: context for context in contexts if context["row"]["instance_id"]}
    by_flow = {context["row"]["flow_id"]: context for context in contexts}
    base = prefix(subject)
    after = base + "timeline/" + end.astimezone(UTC).isoformat() + "/"
    items, inspected, partial = [], 0, False
    while True:
        page = current_state().scan(base + "timeline/", after=after, limit=200, reverse=True)
        if not page:
            break
        for key, summary in page:
            at = _parse(summary["occurredAt"])
            after = key
            inspected += 1
            if inspected > ARCHIVE_SCAN_LIMIT:
                return {"items": items, "partial": True}
            if at is None:
                partial = True
                continue
            if at < start:
                return {"items": items, "partial": partial}
            if not _in_range(at.isoformat(), start, end, as_of):
                continue
            entry = current_state().get(base + "events/" + hashlib.sha256(summary["eventId"].encode()).hexdigest())
            event_type = (entry or {}).get("eventType", "")
            if not event_type.endswith(".completed") or event_type not in TASK_LABELS:
                continue  # Sync snapshots, chat and client edits never become business submits.
            event = _event(subject, entry)
            context = event.get("context", {})
            node_id = context.get("nodeInstanceId")
            instance_id = context.get("flowInstanceId") or context.get("flow_instance_id")
            flow_id = context.get("flowId")
            if event_type == "task.enter_flow.completed":
                result = event.get("payload", {}).get("result")
                if isinstance(result, dict):
                    instance_id = result.get("id") or instance_id
            pair = by_node.get(node_id)
            visible = pair[0] if pair else by_instance.get(instance_id) or by_flow.get(flow_id)
            if (node_id and not pair) or (instance_id and instance_id not in by_instance) or (flow_id and flow_id not in by_flow):
                continue  # Withdrawn, skipped and deleted tasks disclose no retained names.
            if visible and ((instance_id and instance_id != visible["row"]["instance_id"])
                            or (flow_id and flow_id != visible["row"]["flow_id"])):
                continue
            if event_type == "task.submit_node.completed" and visible:
                continue  # One canonical row per formal submission; request retries aren't new attempts.
            node = visible["nodes"].get(pair[1]) if pair else None
            items.append({"id": digest([subject, "operation", summary["eventId"]]),
                "at": at.isoformat(), "title": TASK_LABELS[event_type], "kind": "operation",
                "flowId": visible["row"]["flow_id"] if visible else None,
                "flowName": visible["row"]["flow_name"] if visible else None,
                "nodeId": node_id if pair else None, "nodeName": node.get("title") if node else None,
                "submissionId": None, "attemptNo": None, "status": "recorded", "steps": [],
                "hasMoreSteps": False})
        if len(page) < 200:
            break
    return {"items": items, "partial": partial}


def insights_timeline(account_id=None, *, month=None, day=None, kind=None, before=None, limit=30,
                      user_id=None, user_generation=None, all_retained=False):
    account_id = _canonical_account(account_id, user_id=user_id, user_generation=user_generation)
    as_of = _now()
    month, start, end = month_bounds(month, as_of)
    if all_retained:
        start, end = datetime.min.replace(tzinfo=UTC), as_of + timedelta(microseconds=1)
    if day is not None:
        if not isinstance(day, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day) or not day.startswith(month + "-"):
            raise ValueError("日期须在所选月份内")
        start = datetime.combine(date.fromisoformat(day), datetime.min.time(), SHANGHAI)
        end = start + timedelta(days=1)
    if kind not in {None, "submission", "review", "operation"}:
        raise ValueError("时间线类型无效")
    if before is not None and (not isinstance(before, list) or len(before) != 3
            or not isinstance(before[0], str) or type(before[1]) is not int or before[1] != 0
            or not isinstance(before[2], str) or not re.fullmatch(r"[a-f0-9]{64}", before[2])):
        raise ValueError("时间线游标无效")
    if before is not None:
        before = [timestamp(before[0]), 0, before[2]]
    with get_connection() as connection:
        connection.execute("PRAGMA query_only=ON")
        connection.execute("BEGIN")
        contexts = visible_contexts(connection, account_id, as_of, user_id=user_id, user_generation=user_generation)
        items = _sql_events(connection, contexts, [user_id, user_generation] if user_id else account_id, start, end, as_of)
    archived = archived_operation_projection(account_id, start.isoformat(), end.isoformat(), as_of.isoformat(),
                                             user_id=user_id, user_generation=user_generation)
    items.extend(archived["items"])
    if kind:
        items = [item for item in items if item["kind"] == kind]
    if before:
        items = [item for item in items if (item["at"], item["id"]) < (before[0], before[2])]
    items.sort(key=lambda item: (item["at"], item["id"]), reverse=True)
    size = max(1, min(int(limit), 100))
    chosen = items[:size]
    last = chosen[-1] if chosen else None
    return {"items": chosen, "month": month, "date": day, "asOf": as_of.isoformat(),
            "scope": SCOPE, "partial": archived["partial"],
            "nextCursor": [last["at"], 0, last["id"]] if last and len(items) > size else None}
