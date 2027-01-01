"""Current workflow facts calculated from the live OA runtime."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from statistics import median
from typing import Any

from app.repositories.flow_roster import student_roster_match_sql
from app.core.database import get_connection
from app.domain.flow_deadlines import resolve_deadlines
from app.domain.workflow_runtime import parse_datetime
from app.repositories.branch_state import resolve_routes
from app.repositories.flow_runtime_state import version_config

MODEL_VERSION = "rules-v2"
# Match the student's flow list: active roster, normal account and the latest
# published version. A LEFT JOIN retains students who have never entered.
_VISIBLE = f"""
    FROM student_accounts a
    JOIN flow_roster_entries r ON {student_roster_match_sql()}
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
        "accountId": int(row["student_account_id"]) if "student_account_id" in row.keys()
            and row["student_account_id"] is not None else None,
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


def list_student_progress(account_id: int) -> dict[str, Any]:
    """Calculate current OA facts without a persisted progress cache."""
    current = _now()
    with get_connection() as connection:
        rows = _visible_rows(connection, account_id)
        snapshots = [_instance_snapshot(connection, row, current) for row in rows]
    return {"accountId": account_id, "asOf": current.isoformat(), "snapshots": snapshots}
