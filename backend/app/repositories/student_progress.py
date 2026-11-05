"""Explainable progress snapshots and learning-flow risk assessments."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from statistics import median
from typing import Any

from app.core.database import get_connection
from app.domain.workflow_runtime import parse_datetime
from app.repositories.branch_state import resolve_routes
from app.repositories.flow_runtime_state import effective_deadline, version_config

MODEL_VERSION = "rules-v1"


def _now(value: datetime | None = None) -> datetime:
    current = value or datetime.now(UTC)
    if current.tzinfo is None:
        current = current.replace(tzinfo=UTC)
    return current.astimezone(UTC)


def _iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat()


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _parse(value: object) -> datetime | None:
    if not value:
        return None
    try:
        return parse_datetime(str(value))
    except (TypeError, ValueError):
        return None


def _snapshot_key(account_id: int, instance_id: str, as_of: datetime) -> str:
    rounded = as_of.replace(second=0, microsecond=0)
    rounded = rounded.replace(minute=(rounded.minute // 5) * 5)
    return f"{account_id}:{instance_id}:{rounded.isoformat()}"


def _assessment_key(account_id: int, as_of: datetime, owner_id: int | None = None) -> str:
    rounded = as_of.replace(second=0, microsecond=0)
    rounded = rounded.replace(minute=(rounded.minute // 5) * 5)
    scope = "all" if owner_id is None else str(owner_id)
    return f"{account_id}:{scope}:{rounded.isoformat()}"


def _instance_snapshot(
    connection: Any,
    row: Any,
    as_of: datetime,
) -> dict[str, Any]:
    account_id = int(row["student_account_id"])
    instance_id = str(row["instance_id"])
    version_id = str(row["flow_version_id"])
    config = version_config(connection, version_id)
    node_config = {
        str(node["id"]): node
        for node in config.get("nodes", [])
        if isinstance(node, dict) and node.get("id")
    }
    control_kinds = {"branch", "or_gate"}
    declared_required_keys = [
        key
        for key, node in node_config.items()
        if node.get("kind") not in control_kinds
    ]
    node_rows = connection.execute(
        """
        SELECT id, node_key, status, opened_at, submitted_at
        FROM node_instances
        WHERE flow_instance_id = ?
        """,
        (instance_id,),
    ).fetchall()
    nodes = {str(item["node_key"]): item for item in node_rows}
    _, route_skipped, _ = resolve_routes(connection, instance_id, config)
    required_keys = [key for key in declared_required_keys if key not in route_skipped]
    approved = sum(
        1 for key in required_keys if nodes.get(key) and nodes[key]["status"] == "approved"
    )
    total_required = len(required_keys)
    remaining = max(0, total_required - approved)

    overdue_hours = 0.0
    overdue_nodes: list[dict[str, Any]] = []
    for key in required_keys:
        node = nodes.get(key)
        if node is None or node["status"] in {"approved", "skipped"}:
            continue
        deadline = effective_deadline(connection, instance_id, version_id, key)
        deadline_dt = _parse(deadline)
        if deadline_dt is None or deadline_dt >= as_of:
            continue
        hours = max(0.0, (as_of - deadline_dt).total_seconds() / 3600)
        overdue_hours += hours
        overdue_nodes.append({"nodeKey": key, "deadlineAt": deadline, "overdueHours": round(hours, 3)})

    submissions = connection.execute(
        """
        SELECT s.status, s.submitted_at, n.opened_at, n.node_key
        FROM node_submissions s
        JOIN node_instances n ON n.id = s.node_instance_id
        WHERE n.flow_instance_id = ?
        ORDER BY s.submitted_at
        """,
        (instance_id,),
    ).fetchall()
    submissions = [item for item in submissions if str(item["node_key"]) in required_keys]
    submitted_times = [_parse(item["submitted_at"]) for item in submissions]
    submitted_times = [item for item in submitted_times if item is not None]
    pace_7d = sum(item >= as_of - timedelta(days=7) for item in submitted_times) / 7
    pace_30d = sum(item >= as_of - timedelta(days=30) for item in submitted_times) / 30
    durations: list[float] = []
    for item in submissions:
        opened = _parse(item["opened_at"])
        submitted = _parse(item["submitted_at"])
        if opened and submitted and submitted >= opened:
            durations.append((submitted - opened).total_seconds() / 3600)
    # ``audit_error`` means the audit service failed and is retriable; it is
    # kept in evidence but does not count as a student rejection.
    rejections = sum(str(item["status"]).lower() == "rejected" for item in submissions)
    rejection_rate = rejections / len(submissions) if submissions else 0.0
    evidence_count = (
        sum(1 for item in node_rows if item["opened_at"])
        + len(submissions)
        + (1 if row["last_active_at"] else 0)
    )
    confidence = min(1.0, evidence_count / 10)

    predicted_finish: datetime | None = None
    probability: float | None = None
    if remaining == 0:
        predicted_finish = as_of
        probability = 1.0
    elif pace_30d > 0:
        predicted_finish = as_of + timedelta(days=remaining / pace_30d)
        probability = min(0.95, max(0.05, pace_30d * 14 / max(1, remaining)))

    interval: dict[str, str] = {}
    if predicted_finish is not None and confidence > 0:
        width_days = max(1, round(3 / confidence))
        interval = {
            "lower": _iso(predicted_finish - timedelta(days=width_days)),
            "upper": _iso(predicted_finish + timedelta(days=width_days)),
        }
    return {
        "accountId": account_id,
        "flowInstanceId": instance_id,
        "flowVersionId": version_id,
        "flowName": str(row["flow_name"]),
        "asOf": _iso(as_of),
        "completedRequired": approved,
        "totalRequired": total_required,
        "remainingRequired": remaining,
        "pace7d": round(pace_7d, 4),
        "pace30d": round(pace_30d, 4),
        "medianSubmitHours": round(median(durations), 3) if durations else None,
        "overdueHours": round(overdue_hours, 3),
        "rejectionRate": round(rejection_rate, 4),
        "lastActiveAt": row["last_active_at"],
        "predictedFinishAt": _iso(predicted_finish) if predicted_finish else None,
        "completionProbability": round(probability, 4) if probability is not None else None,
        "confidenceInterval": interval,
        "modelVersion": MODEL_VERSION,
        "evidence": {
            "evidenceCount": evidence_count,
            "submissionCount": len(submissions),
            "rejectionCount": rejections,
            "overdueNodes": overdue_nodes,
        },
        "confidence": round(confidence, 4),
    }


def _instance_rows(
    connection: Any, account_id: int, owner_id: int | None = None
) -> list[Any]:
    return connection.execute(
        """
        SELECT i.id AS instance_id, i.flow_version_id, i.student_account_id,
               i.last_active_at, f.name AS flow_name
        FROM flow_instances i
        JOIN flow_versions v ON v.id = i.flow_version_id
        JOIN flows f ON f.id = v.flow_id
        JOIN student_accounts a ON a.id = i.student_account_id
        WHERE i.student_account_id = ?
          AND v.status = 'published' AND f.status = 'published'
          AND a.status = 'active' AND a.account_kind = 'normal'
          AND NOT EXISTS (
              SELECT 1 FROM flow_preview_sessions p WHERE p.flow_instance_id = i.id
          )
          AND EXISTS (
              SELECT 1 FROM flow_roster_entries r
              WHERE r.flow_id = f.id AND r.student_no = a.student_no
                AND r.name = a.name AND r.status = 'active'
          )
          AND (? IS NULL OR f.owner_id = ?)
        ORDER BY i.last_active_at DESC, i.id
        """,
        (account_id, owner_id, owner_id),
    ).fetchall()


def _risk_from_snapshots(snapshots: list[dict[str, Any]], as_of: datetime) -> dict[str, Any]:
    if not snapshots:
        return {
            "score": 0.0,
            "band": "insufficient",
            "factors": {"reason": "no_flow_evidence"},
            "evidenceCount": 0,
            "confidence": 0.0,
        }
    total = sum(int(item["totalRequired"]) for item in snapshots)
    remaining = sum(int(item["remainingRequired"]) for item in snapshots)
    overdue_hours = sum(float(item["overdueHours"]) for item in snapshots)
    rejection_rate = max(float(item["rejectionRate"]) for item in snapshots)
    last_active_values = [_parse(item.get("lastActiveAt")) for item in snapshots]
    last_active_values = [item for item in last_active_values if item is not None]
    inactivity_hours = (
        max(0.0, (as_of - max(last_active_values)).total_seconds() / 3600)
        if last_active_values
        else 0.0
    )
    evidence_count = sum(int(item["evidence"]["evidenceCount"]) for item in snapshots)
    missing = min(1.0, remaining / max(1, total))
    lateness = min(1.0, overdue_hours / 72)
    inactivity = min(1.0, inactivity_hours / 168)
    rejection = min(1.0, rejection_rate)
    score = 0.35 * lateness + 0.25 * inactivity + 0.20 * rejection + 0.20 * missing
    confidence = min(1.0, evidence_count / 10)
    if evidence_count < 2 or total == 0:
        band = "insufficient"
    elif score < 0.35:
        band = "low"
    elif score < 0.65:
        band = "medium"
    else:
        band = "high"
    return {
        "score": round(score, 4),
        "band": band,
        "factors": {
            "lateness": round(lateness, 4),
            "inactivity": round(inactivity, 4),
            "rejection": round(rejection, 4),
            "missing": round(missing, 4),
            "overdueHours": round(overdue_hours, 3),
            "inactivityHours": round(inactivity_hours, 3),
            "remainingRequired": remaining,
            "totalRequired": total,
        },
        "evidenceCount": evidence_count,
        "confidence": round(confidence, 4),
    }


def refresh_student_progress(
    account_id: int,
    as_of: datetime | None = None,
    *,
    owner_id: int | None = None,
) -> dict[str, Any]:
    current = _now(as_of)
    snapshots: list[dict[str, Any]] = []
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        for row in _instance_rows(connection, account_id, owner_id):
            snapshot = _instance_snapshot(connection, row, current)
            snapshots.append(snapshot)
            key = _snapshot_key(account_id, str(row["instance_id"]), current)
            connection.execute(
                """
                INSERT INTO student_progress_snapshots
                    (id, snapshot_key, account_id, flow_instance_id, flow_version_id, as_of,
                     completed_required, total_required, remaining_required, pace_7d, pace_30d,
                     median_submit_hours, overdue_hours, rejection_rate, last_active_at,
                     predicted_finish_at, completion_probability, confidence_interval_json,
                     model_version, evidence_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(snapshot_key) DO UPDATE SET
                    as_of = excluded.as_of,
                    completed_required = excluded.completed_required,
                    total_required = excluded.total_required,
                    remaining_required = excluded.remaining_required,
                    pace_7d = excluded.pace_7d,
                    pace_30d = excluded.pace_30d,
                    median_submit_hours = excluded.median_submit_hours,
                    overdue_hours = excluded.overdue_hours,
                    rejection_rate = excluded.rejection_rate,
                    last_active_at = excluded.last_active_at,
                    predicted_finish_at = excluded.predicted_finish_at,
                    completion_probability = excluded.completion_probability,
                    confidence_interval_json = excluded.confidence_interval_json,
                    evidence_json = excluded.evidence_json
                """,
                (
                    str(uuid.uuid4()),
                    key,
                    account_id,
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
                    _json({**snapshot["evidence"], "confidence": snapshot["confidence"]}),
                    current.isoformat(),
                ),
            )
        risk = _risk_from_snapshots(snapshots, current)
        assessment_key = _assessment_key(account_id, current, owner_id)
        expires_at = (current + timedelta(days=7)).isoformat()
        connection.execute(
            """
            INSERT INTO student_risk_assessments
                (id, assessment_key, account_id, scope_owner_id, as_of, score, band, factors_json,
                 evidence_count, confidence, expires_at, source_model_version,
                 created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(assessment_key) DO UPDATE SET
                as_of = excluded.as_of,
                score = excluded.score,
                band = excluded.band,
                factors_json = excluded.factors_json,
                evidence_count = excluded.evidence_count,
                confidence = excluded.confidence,
                expires_at = excluded.expires_at,
                source_model_version = excluded.source_model_version,
                updated_at = excluded.updated_at
            """,
            (
                str(uuid.uuid4()),
                assessment_key,
                account_id,
                owner_id,
                current.isoformat(),
                risk["score"],
                risk["band"],
                _json(risk["factors"]),
                risk["evidenceCount"],
                risk["confidence"],
                expires_at,
                MODEL_VERSION,
                current.isoformat(),
                current.isoformat(),
            ),
        )
    return {"accountId": account_id, "asOf": current.isoformat(), "snapshots": snapshots, "risk": risk}


def list_student_progress(account_id: int) -> dict[str, Any]:
    return refresh_student_progress(account_id)


def list_teacher_risk(
    teacher_id: int,
    *,
    is_super_admin: bool = False,
    band: str | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    bounded = max(1, min(int(limit), 500))
    with get_connection() as connection:
        rows = connection.execute(
            """
            SELECT DISTINCT a.id
            FROM student_accounts a
            JOIN flow_instances i ON i.student_account_id = a.id
            JOIN flow_versions v ON v.id = i.flow_version_id AND v.status = 'published'
            JOIN flows f ON f.id = v.flow_id AND f.status = 'published'
            WHERE a.status = 'active' AND a.account_kind = 'normal'
              AND (? = 1 OR f.owner_id = ?)
            ORDER BY a.id
            LIMIT ?
            """,
            (int(is_super_admin), teacher_id, 500),
        ).fetchall()
    result = [
        refresh_student_progress(
            int(row["id"]),
            owner_id=None if is_super_admin else teacher_id,
        )
        for row in rows
    ]
    if band:
        result = [item for item in result if item["risk"]["band"] == band]
    result.sort(key=lambda item: (item["risk"]["score"], item["accountId"]), reverse=True)
    return result[:bounded]


def review_risk_assessment(
    assessment_id: str,
    teacher_id: int,
    *,
    is_super_admin: bool,
    status: str,
    note: str,
) -> dict[str, Any]:
    if status not in {"confirmed", "dismissed"}:
        raise ValueError("风险复核状态无效")
    now = _now().isoformat()
    with get_connection() as connection:
        row = connection.execute(
            """
            SELECT r.*
            FROM student_risk_assessments r
            WHERE r.id = ?
              AND (? = 1 OR r.scope_owner_id = ?)
            """,
            (assessment_id, int(is_super_admin), teacher_id),
        ).fetchone()
        if row is None:
            raise KeyError(assessment_id)
        connection.execute(
            """
            UPDATE student_risk_assessments
            SET reviewer_teacher_id = ?, review_status = ?, review_note = ?,
                reviewed_at = ?, updated_at = ?
            WHERE id = ?
            """,
            (teacher_id, status, note.strip()[:1000], now, now, assessment_id),
        )
        updated = connection.execute(
            "SELECT * FROM student_risk_assessments WHERE id = ?", (assessment_id,)
        ).fetchone()
    return _risk_row(updated) if updated is not None else {"id": assessment_id}


def _risk_row(row: Any) -> dict[str, Any]:
    try:
        factors = json.loads(row["factors_json"] or "{}")
    except (TypeError, ValueError):
        factors = {}
    return {
        "id": str(row["id"]),
        "accountId": int(row["account_id"]),
        "scopeOwnerId": row["scope_owner_id"],
        "asOf": row["as_of"],
        "score": float(row["score"]),
        "band": str(row["band"]),
        "factors": factors,
        "evidenceCount": int(row["evidence_count"]),
        "confidence": float(row["confidence"]),
        "reviewStatus": str(row["review_status"]),
        "reviewNote": str(row["review_note"] or ""),
        "reviewerTeacherId": row["reviewer_teacher_id"],
        "reviewedAt": row["reviewed_at"],
        "expiresAt": row["expires_at"],
        "sourceModelVersion": row["source_model_version"],
    }
