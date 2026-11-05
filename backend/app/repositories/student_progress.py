"""Frozen workflow facts, bounded refresh jobs and scoped teacher review."""

from __future__ import annotations

import json
import logging
import uuid
from datetime import UTC, datetime, timedelta
from statistics import median
from typing import Any

from app.core.database import get_connection
from app.domain.flow_deadlines import resolve_deadlines
from app.domain.workflow_runtime import parse_datetime
from app.repositories.branch_state import resolve_routes
from app.repositories.flow_runtime_state import version_config

MODEL_VERSION = "rules-v2"
CACHE_SECONDS = 300
logger = logging.getLogger(__name__)

# Match the student's flow list: active roster, normal account and the latest
# published version. A LEFT JOIN retains students who have never entered.
_VISIBLE = """
    FROM student_accounts a
    JOIN flow_roster_entries r ON r.student_no = a.student_no AND r.name = a.name
                              AND r.status = 'active'
    JOIN flows f ON f.id = r.flow_id AND f.status = 'published' AND f.kind = 'normal'
    JOIN flow_versions v ON v.flow_id = f.id AND v.status = 'published'
        AND v.version_no = (SELECT MAX(vv.version_no) FROM flow_versions vv
                           WHERE vv.flow_id = f.id AND vv.status = 'published')
    LEFT JOIN flow_instances i ON i.student_account_id = a.id AND i.flow_version_id = v.id
    WHERE a.status = 'active' AND a.account_kind = 'normal'
      AND NOT EXISTS (SELECT 1 FROM flow_preview_sessions p WHERE p.flow_instance_id = i.id)
"""


def _now(value: datetime | None = None) -> datetime:
    current = value or datetime.now(UTC)
    return current.replace(tzinfo=UTC) if current.tzinfo is None else current.astimezone(UTC)


def _parse(value: object) -> datetime | None:
    try:
        return parse_datetime(str(value)) if value else None
    except (TypeError, ValueError):
        return None


def _observation_time(value: datetime | None = None) -> datetime:
    """Only freeze currently observable state; this is not historical replay."""
    current = _now()
    if value is not None and abs((_now(value) - current).total_seconds()) > 30:
        raise ValueError("只能冻结当前业务状态，不能从实时数据库回填历史预测")
    return current


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _bucket(as_of: datetime) -> str:
    return as_of.replace(minute=as_of.minute // 5 * 5, second=0, microsecond=0).isoformat()


def _visible_rows(connection: Any, account_id: int | None = None, owner_id: int | None = None):
    return connection.execute(
        """SELECT a.id AS student_account_id, a.student_no, a.name AS student_name,
                  i.id AS instance_id, i.last_active_at, i.started_at, i.completed_at,
                  v.id AS flow_version_id, v.published_at,
                  f.id AS flow_id, f.name AS flow_name, f.owner_id
        """
        + _VISIBLE
        + """
          AND (? IS NULL OR a.id = ?) AND (? IS NULL OR f.owner_id = ?)
        ORDER BY a.id, f.id
        """,
        (account_id, account_id, owner_id, owner_id),
    ).fetchall()


def _instance_snapshot(connection: Any, row: Any, as_of: datetime) -> dict[str, Any]:
    instance_id = row["instance_id"]
    config = version_config(connection, row["flow_version_id"])
    declared = {str(n["id"]) for n in config["nodes"] if n.get("kind") not in {"branch", "or_gate"}}
    node_rows = (
        connection.execute(
            "SELECT * FROM node_instances WHERE flow_instance_id = ?",
            (instance_id,),
        ).fetchall()
        if instance_id
        else []
    )
    nodes = {str(n["node_key"]): n for n in node_rows}
    skipped = resolve_routes(connection, instance_id, config)[1] if instance_id else set()
    required = declared - skipped
    # Snapshot construction reads runtime state without advancing it.
    approved = {
        k
        for k in required
        if k in nodes
        and nodes[k]["status"] == "approved"
        and (_parse(nodes[k]["approved_at"]) or as_of) <= as_of
    }
    deadlines = resolve_deadlines(config)
    overrides = (
        connection.execute(
            "SELECT node_key, deadline_at FROM node_deadline_overrides WHERE flow_instance_id = ?",
            (instance_id,),
        ).fetchall()
        if instance_id
        else []
    )
    deadlines.update({r["node_key"]: r["deadline_at"] for r in overrides})
    overdue = []
    for key in sorted(required - approved):
        deadline = _parse(deadlines.get(key))
        if deadline is not None and deadline <= as_of:
            overdue.append(
                {
                    "nodeKey": key,
                    "deadlineAt": deadline.isoformat(),
                    "overdueHours": round((as_of - deadline).total_seconds() / 3600, 3),
                }
            )
    raw_submissions = (
        connection.execute(
            """SELECT s.id, s.status, s.submitted_at, n.opened_at, n.node_key
           FROM node_submissions s JOIN node_instances n ON n.id = s.node_instance_id
           WHERE n.flow_instance_id = ? ORDER BY s.submitted_at, s.id""",
            (instance_id,),
        ).fetchall()
        if instance_id
        else []
    )
    submissions = [
        s
        for s in raw_submissions
        if s["node_key"] in required
        and (when := _parse(s["submitted_at"])) is not None
        and when <= as_of
    ]
    # A rejected attempt or repeated amendment must not accelerate completion.
    completion_times = {}
    for key in approved:
        when = _parse(nodes[key]["approved_at"])
        if when is None:
            when = max(
                (
                    _parse(s["submitted_at"])
                    for s in submissions
                    if s["node_key"] == key and s["status"] == "approved"
                ),
                default=None,
            )
        if when is not None and when <= as_of:
            completion_times[key] = when
    pace7 = sum(t >= as_of - timedelta(days=7) for t in completion_times.values()) / 7
    pace30 = sum(t >= as_of - timedelta(days=30) for t in completion_times.values()) / 30
    durations = [
        (submitted - opened).total_seconds() / 3600
        for s in submissions
        if (opened := _parse(s["opened_at"])) is not None
        and (submitted := _parse(s["submitted_at"])) is not None
        and opened <= submitted
    ]
    rejected = sum(s["status"] == "rejected" for s in submissions)
    last_active = _parse(row["last_active_at"])
    if last_active and last_active > as_of:
        last_active = None
    # Automatic downstream opening is not independent evidence of student activity.
    evidence_count = len(submissions) + bool(last_active) + len(overdue)
    remaining = len(required - approved)
    estimate = None
    if remaining == 0:
        estimate = row["completed_at"] or as_of.isoformat()
    elif pace30 > 0:
        estimate = (as_of + timedelta(days=remaining / pace30)).isoformat()
    return {
        "accountId": int(row["student_account_id"]),
        "flowId": row["flow_id"],
        "flowInstanceId": instance_id,
        "flowVersionId": row["flow_version_id"],
        "flowName": row["flow_name"],
        "asOf": as_of.isoformat(),
        "featureCutoffAt": as_of.isoformat(),
        "horizonDays": 14,
        "progressState": "not_started"
        if not instance_id
        else ("completed" if remaining == 0 else "in_progress"),
        "declaredRequired": len(declared),
        "completedRequired": len(approved),
        "totalRequired": len(required),
        "remainingRequired": remaining,
        "pace7d": round(pace7, 4),
        "pace30d": round(pace30, 4),
        "medianSubmitHours": round(median(durations), 3) if durations else None,
        "overdueHours": round(sum(n["overdueHours"] for n in overdue), 3),
        "rejectionRate": round(rejected / len(submissions), 4) if submissions else 0,
        "lastActiveAt": last_active.isoformat() if last_active else None,
        "predictedFinishAt": estimate,
        # The old 14-day ratio and +/- N days were uncalibrated heuristics.
        # Retain the contract but do not present them as measured probabilities.
        "completionProbability": 1.0 if remaining == 0 and instance_id else None,
        "confidenceInterval": {},
        "predictionKind": "observed_completion" if remaining == 0 and instance_id else "heuristic",
        "coldStart": len(completion_times) < 3,
        "calibrated": False,
        "modelVersion": MODEL_VERSION,
        "evidence": {
            "evidenceCount": evidence_count,
            "submissionCount": len(submissions),
            "rejectionCount": rejected,
            "overdueNodes": overdue,
        },
        "confidence": round(min(1, evidence_count / 10), 4),
    }


def _risk_from_snapshots(snapshots: list[dict[str, Any]], as_of: datetime) -> dict[str, Any]:
    unfinished = [s for s in snapshots if s["remainingRequired"] > 0]
    total = sum(s["totalRequired"] for s in snapshots)
    remaining = sum(s["remainingRequired"] for s in snapshots)
    overdue = sum(s["overdueHours"] for s in unfinished)
    # Recent work on a different flow must not mask a long-inactive one.
    inactive = max(
        (
            max(0, (as_of - when).total_seconds() / 3600)
            for s in unfinished
            if (when := _parse(s["lastActiveAt"])) is not None
        ),
        default=0,
    )
    submissions = sum(s["evidence"]["submissionCount"] for s in unfinished)
    rejections = sum(s["evidence"]["rejectionCount"] for s in unfinished)
    evidence = sum(s["evidence"]["evidenceCount"] for s in snapshots)
    components = {
        "lateness": min(1, overdue / 72),
        "inactivity": min(1, inactive / 168),
        "rejection": rejections / submissions if submissions else 0,
        "missing": remaining / total if total else 0,
    }
    weights = {"lateness": 0.35, "inactivity": 0.25, "rejection": 0.20, "missing": 0.20}
    score = round(sum(components[k] * weights[k] for k in components), 4)
    band = (
        "insufficient"
        if evidence < 2 or not total
        else ("low" if score < 0.35 else "medium" if score < 0.65 else "high")
    )
    return {
        "score": score,
        "band": band,
        "evidenceCount": evidence,
        "confidence": round(min(1, evidence / 10), 4),
        "factors": {
            **components,
            "weights": weights,
            "overdueHours": overdue,
            "inactivityHours": round(inactive, 3),
            "remainingRequired": remaining,
            "totalRequired": total,
            "observedAt": as_of.isoformat(),
        },
    }


def _freeze_snapshot(connection: Any, snapshot: dict[str, Any]) -> dict[str, Any]:
    key = f"{snapshot['accountId']}:{snapshot['flowVersionId']}:{MODEL_VERSION}:{_bucket(_parse(snapshot['asOf']))}"
    existing = connection.execute(
        "SELECT id, payload_json FROM student_progress_snapshots WHERE snapshot_key = ?",
        (key,),
    ).fetchone()
    if existing:
        return json.loads(existing["payload_json"])
    snapshot = {**snapshot, "snapshotId": str(uuid.uuid4())}
    connection.execute(
        """INSERT INTO student_progress_snapshots
           (id, snapshot_key, account_id, flow_instance_id, flow_version_id, as_of,
            completed_required, total_required, remaining_required, pace_7d, pace_30d,
            median_submit_hours, overdue_hours, rejection_rate, last_active_at,
            predicted_finish_at, completion_probability, confidence_interval_json,
            model_version, evidence_json, created_at, payload_json)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            snapshot["snapshotId"],
            key,
            snapshot["accountId"],
            snapshot["flowInstanceId"],
            snapshot["flowVersionId"],
            snapshot["asOf"],
            snapshot["completedRequired"],
            snapshot["totalRequired"],
            snapshot["remainingRequired"],
            snapshot["pace7d"],
            snapshot["pace30d"],
            snapshot["medianSubmitHours"],
            snapshot["overdueHours"],
            snapshot["rejectionRate"],
            snapshot["lastActiveAt"],
            snapshot["predictedFinishAt"],
            snapshot["completionProbability"],
            _json(snapshot["confidenceInterval"]),
            MODEL_VERSION,
            _json(snapshot["evidence"]),
            snapshot["asOf"],
            _json(snapshot),
        ),
    )
    return snapshot


def _risk_row(row: Any) -> dict[str, Any]:
    return {
        "id": row["id"],
        "accountId": row["account_id"],
        "scopeOwnerId": row["scope_owner_id"],
        "asOf": row["as_of"],
        "score": row["score"],
        "band": row["band"],
        "factors": json.loads(row["factors_json"]),
        "evidenceCount": row["evidence_count"],
        "confidence": row["confidence"],
        "reviewStatus": row["review_status"],
        "reviewNote": row["review_note"],
        "reviewerTeacherId": row["reviewer_teacher_id"],
        "reviewedAt": row["reviewed_at"],
        "expiresAt": row["expires_at"],
        "sourceModelVersion": row["source_model_version"],
        "sourceRefs": json.loads(row["source_refs_json"]),
    }


def _freeze_risk(
    connection: Any,
    account_id: int,
    snapshots: list[dict[str, Any]],
    as_of: datetime,
    owner_id: int | None,
) -> dict[str, Any]:
    key = f"{account_id}:{owner_id or 'all'}:{MODEL_VERSION}:{_bucket(as_of)}"
    existing = connection.execute(
        "SELECT * FROM student_risk_assessments WHERE assessment_key = ?",
        (key,),
    ).fetchone()
    if existing:
        return _risk_row(existing)
    risk = _risk_from_snapshots(snapshots, as_of)
    refs = [
        {
            "snapshotId": s["snapshotId"],
            "flowId": s["flowId"],
            "flowVersionId": s["flowVersionId"],
            "flowInstanceId": s["flowInstanceId"],
        }
        for s in snapshots
    ]
    assessment_id = str(uuid.uuid4())
    connection.execute(
        """INSERT INTO student_risk_assessments
           (id, assessment_key, account_id, scope_owner_id, as_of, score, band, factors_json,
            evidence_count, confidence, expires_at, source_model_version, created_at,
            updated_at, source_refs_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            assessment_id,
            key,
            account_id,
            owner_id,
            as_of.isoformat(),
            risk["score"],
            risk["band"],
            _json(risk["factors"]),
            risk["evidenceCount"],
            risk["confidence"],
            (as_of + timedelta(days=7)).isoformat(),
            MODEL_VERSION,
            as_of.isoformat(),
            as_of.isoformat(),
            _json(refs),
        ),
    )
    return _risk_row(
        connection.execute(
            "SELECT * FROM student_risk_assessments WHERE id = ?",
            (assessment_id,),
        ).fetchone()
    )


def _refresh(connection: Any, account_id: int, current: datetime, owner_id: int | None = None):
    rows = _visible_rows(connection, account_id, owner_id)
    snapshots = [
        _freeze_snapshot(connection, _instance_snapshot(connection, row, current)) for row in rows
    ]
    risk = _freeze_risk(connection, account_id, snapshots, current, owner_id)
    if owner_id is None:
        for owner in {int(row["owner_id"]) for row in rows}:
            owner_versions = {r["flow_version_id"] for r in rows if int(r["owner_id"]) == owner}
            _freeze_risk(
                connection,
                account_id,
                [s for s in snapshots if s["flowVersionId"] in owner_versions],
                current,
                owner,
            )
    return {
        "accountId": account_id,
        "asOf": current.isoformat(),
        "snapshots": snapshots,
        "risk": risk,
    }


def refresh_student_progress(
    account_id: int, as_of: datetime | None = None, *, owner_id: int | None = None
) -> dict[str, Any]:
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        return _refresh(connection, account_id, _observation_time(as_of), owner_id)


def list_student_progress(account_id: int) -> dict[str, Any]:
    """Read cache or calculate current facts without writing during a GET."""
    current = _now()
    with get_connection() as connection:
        connection.execute("BEGIN")
        rows = _visible_rows(connection, account_id)
        snapshots = []
        for row in rows:
            cached = connection.execute(
                """SELECT payload_json FROM student_progress_snapshots
                   WHERE account_id = ? AND flow_version_id = ? AND model_version = ?
                     AND as_of <= ? ORDER BY as_of DESC LIMIT 1""",
                (account_id, row["flow_version_id"], MODEL_VERSION, current.isoformat()),
            ).fetchone()
            snapshot = (
                json.loads(cached["payload_json"]) if cached and cached["payload_json"] else None
            )
            if (
                not snapshot
                or (current - _parse(snapshot["asOf"])).total_seconds() >= CACHE_SECONDS
                or snapshot["flowInstanceId"] != row["instance_id"]
            ):
                snapshot = _instance_snapshot(connection, row, current)
            snapshots.append(snapshot)
    return {"accountId": account_id, "asOf": current.isoformat(), "snapshots": snapshots}


def refresh_progress_batch(now: datetime | None = None, batch_size: int = 25) -> int:
    """Resume a persisted cursor; one bounded write transaction per batch."""
    current = _observation_time(now)
    bounded = max(1, min(batch_size, 100))
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        state = connection.execute(
            "SELECT * FROM student_progress_refresh_state WHERE id = 1"
        ).fetchone()
        if state and state["completed_at"]:
            if (current - _parse(state["completed_at"])).total_seconds() < CACHE_SECONDS:
                return 0
            after = 0
        else:
            after = state["after_account_id"] if state else 0
        accounts = connection.execute(
            "SELECT DISTINCT a.id " + _VISIBLE + " AND a.id > ? ORDER BY a.id LIMIT ?",
            (after, bounded),
        ).fetchall()
        for account in accounts:
            connection.execute("SAVEPOINT progress_account")
            try:
                _refresh(connection, int(account["id"]), current)
            except Exception:
                connection.execute("ROLLBACK TO progress_account")
                logger.exception(
                    "Progress projection failed for %s; retry next cycle", account["id"]
                )
            finally:
                connection.execute("RELEASE progress_account")
        completed_at = current.isoformat() if len(accounts) < bounded else None
        cursor = int(accounts[-1]["id"]) if accounts else after
        connection.execute(
            """INSERT INTO student_progress_refresh_state(id, after_account_id, completed_at, updated_at)
               VALUES (1, ?, ?, ?) ON CONFLICT(id) DO UPDATE SET
               after_account_id = excluded.after_account_id, completed_at = excluded.completed_at,
               updated_at = excluded.updated_at""",
            (cursor, completed_at, current.isoformat()),
        )
    return len(accounts)


def _refs_visible(connection: Any, row: Any, owner_id: int | None) -> bool:
    """Revalidate current access, including revoke, transfer and new publication."""
    refs = json.loads(row["source_refs_json"])
    visible = {
        r["flow_version_id"]: r["instance_id"]
        for r in _visible_rows(connection, int(row["account_id"]), owner_id)
    }
    return bool(refs) and {r["flowVersionId"]: r["flowInstanceId"] for r in refs} == visible


def list_teacher_risk_page(
    teacher_id: int,
    *,
    is_super_admin: bool = False,
    band: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> dict[str, Any]:
    bounded = max(1, min(int(limit), 500))
    current = _now()
    owner = None if is_super_admin else teacher_id
    scope = "r.scope_owner_id IS NULL" if owner is None else "r.scope_owner_id = ?"
    args = () if owner is None else (owner,)
    with get_connection() as connection:
        connection.execute("BEGIN")
        visible = _visible_rows(connection, owner_id=owner)
        accounts = {int(r["student_account_id"]): r for r in visible}
        # Use the frozen score for sorting before paging. No refresh/write lock
        # and no truncation at the first 500 student IDs.
        risks = connection.execute(
            """SELECT r.* FROM student_risk_assessments r WHERE """
            + scope
            + """
               AND r.source_model_version = ? AND r.as_of <= ?
               AND NOT EXISTS (
                   SELECT 1 FROM student_risk_assessments newer
                   WHERE newer.account_id = r.account_id
                     AND newer.scope_owner_id IS r.scope_owner_id
                     AND newer.source_model_version = r.source_model_version
                     AND newer.as_of <= ? AND newer.as_of > r.as_of
               )""",
            (*args, MODEL_VERSION, current.isoformat(), current.isoformat()),
        ).fetchall()
        by_account = {r["account_id"]: r for r in risks}
        versions_by_account: dict[int, dict[str, Any]] = {}
        for item in visible:
            versions_by_account.setdefault(int(item["student_account_id"]), {})[
                item["flow_version_id"]
            ] = item["instance_id"]
        items = []
        for account_id, account in accounts.items():
            row = by_account.get(account_id)
            refs = json.loads(row["source_refs_json"]) if row else []
            usable = (
                bool(refs)
                and _parse(row["expires_at"]) > current
                and {r["flowVersionId"]: r["flowInstanceId"] for r in refs}
                == versions_by_account[account_id]
            )
            risk = (
                _risk_row(row)
                if usable
                else {
                    "id": None,
                    "band": "insufficient",
                    "score": 0,
                    "confidence": 0,
                    "evidenceCount": 0,
                    "reviewStatus": "pending",
                    "factors": {},
                }
            )
            if band is not None and risk["band"] != band:
                continue
            items.append(
                {
                    "accountId": account_id,
                    "studentNo": account["student_no"],
                    "name": account["student_name"],
                    "risk": risk,
                    "refreshPending": not usable
                    or (current - _parse(row["as_of"])).total_seconds() >= CACHE_SECONDS,
                }
            )
        items.sort(key=lambda item: (-item["risk"]["score"], item["accountId"]))
        page = items[max(0, offset) : max(0, offset) + bounded]
        # Reading factors and recording access are separate operations so a GET
        # does not create snapshots or recalculate scores.
    if page:
        with get_connection() as connection:
            connection.executemany(
                """INSERT INTO audit_logs(actor_id, action, entity_type, entity_id, after_data, created_at)
                   VALUES (?, 'student_risk_view', 'student_risk_assessments', ?, '{}', ?)""",
                [
                    (str(teacher_id), item["risk"]["id"], current.isoformat())
                    for item in page
                    if item["risk"]["id"]
                ],
            )
    return {"items": page, "total": len(items), "limit": bounded, "offset": max(0, offset)}


def list_teacher_risk(
    teacher_id: int, *, is_super_admin: bool = False, band: str | None = None, limit: int = 100
) -> list[dict[str, Any]]:
    return list_teacher_risk_page(
        teacher_id, is_super_admin=is_super_admin, band=band, limit=limit
    )["items"]


def review_risk_assessment(
    assessment_id: str, teacher_id: int, *, is_super_admin: bool, status: str, note: str
) -> dict[str, Any]:
    if status not in {"confirmed", "dismissed"}:
        raise ValueError("风险复核状态无效")
    current = _now()
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            "SELECT * FROM student_risk_assessments WHERE id = ? AND (? = 1 OR scope_owner_id = ?)",
            (assessment_id, int(is_super_admin), teacher_id),
        ).fetchone()
        if row is None or not _refs_visible(connection, row, row["scope_owner_id"]):
            raise KeyError(assessment_id)
        if _parse(row["expires_at"]) <= current:
            raise ValueError("评估已过期，请等待最新评估后复核")
        connection.execute(
            """UPDATE student_risk_assessments SET reviewer_teacher_id = ?, review_status = ?,
               review_note = ?, reviewed_at = ?, updated_at = ? WHERE id = ?""",
            (
                teacher_id,
                status,
                note.strip()[:1000],
                current.isoformat(),
                current.isoformat(),
                assessment_id,
            ),
        )
        connection.execute(
            """INSERT INTO audit_logs(actor_id, action, entity_type, entity_id,
               before_data, after_data, reason, created_at)
               VALUES (?, 'student_risk_review', 'student_risk_assessments', ?, ?, ?, ?, ?)""",
            (
                str(teacher_id),
                assessment_id,
                _json({"status": row["review_status"]}),
                _json({"status": status}),
                note.strip()[:1000],
                current.isoformat(),
            ),
        )
        return _risk_row(
            connection.execute(
                "SELECT * FROM student_risk_assessments WHERE id = ?",
                (assessment_id,),
            ).fetchone()
        )
