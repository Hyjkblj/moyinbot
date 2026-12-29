"""Durable JSON notification queue with transactional SQLite event ingestion."""
from __future__ import annotations

import hashlib
import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.core.database import get_connection
from app.core.extension_state import command, current_state, subject_key, subject_identity, validate_subject

RETRY_BASE_SECONDS = 30
RETRY_MAX_SECONDS = 6 * 60 * 60
_DEFERRED_AUDIT_PREFIX = "deferredAudits/"
_CANCELLED_AUDIT_PREFIX = "cancelledAudits/"


class OutboxConflictError(ValueError):
    pass


def _now():
    return datetime.now(UTC)


def _iso(value):
    return value.astimezone(UTC).isoformat()


def _event_key(subject, event_type, business_key):
    return hashlib.sha256(json.dumps([subject, event_type, business_key], separators=(",", ":")).encode()).hexdigest()


def _public(event_id, value):
    role, number = subject_identity(value["subjectKey"])
    lease = value.get("lease", {})
    canonical = {}
    try:
        with get_connection() as connection:
            row = connection.execute(
                f"SELECT user_id,user_generation FROM {role}_accounts WHERE id=?",
                (number,),
            ).fetchone()
        if row is not None and row["user_id"] and row["user_generation"]:
            canonical = {
                "moyin_user_id": str(row["user_id"]),
                "moyin_user_generation": str(row["user_generation"]),
            }
    except Exception:
        # JSON outbox reads must remain available during an older schema
        # bootstrap. The subject key still carries the account-generation fence.
        canonical = {}
    return {"id": event_id, "event_type": value["eventType"], "business_key": value["businessKey"],
        "account_role": role, "account_id": number, "payload": value["payload"], "status": value["status"],
        "subject_key": value["subjectKey"], **canonical,
        "attempts": value["attempts"], "max_attempts": value.get("maxAttempts", 8),
        "next_attempt_at": value["nextAttemptAt"], "lease_owner": lease.get("workerId"),
        "lease_until": lease.get("until"), "sent_at": value.get("sentAt"), "last_error": value.get("lastError"),
        "created_at": value["createdAt"], "updated_at": value["updatedAt"]}


def enqueue_event(event_type, business_key, account_role, account_id, payload, *,
                  available_at=None, max_attempts=8, connection=None):
    if not event_type or len(event_type) > 100 or not business_key or len(business_key) > 300:
        raise ValueError("通知事件标识无效")
    if not isinstance(payload, dict) or not 1 <= int(max_attempts) <= 100:
        raise ValueError("通知内容或重试配置无效")
    if connection is not None:
        subject = subject_key(account_role, account_id, connection)
        key = _event_key(subject, event_type, business_key)
        now = _iso(_now())
        existing = connection.execute("SELECT id FROM audit_logs WHERE action = 'extension.notification' AND entity_type = 'bot_event' AND entity_id = ? LIMIT 1", (key,)).fetchone()
        if existing is None:
            event = {"subjectKey": subject, "eventType": event_type, "businessKey": business_key,
                "payload": payload, "availableAt": _iso(available_at or _now()), "maxAttempts": max_attempts}
            connection.execute("INSERT INTO audit_logs (actor_id,action,entity_type,entity_id,after_data,created_at) VALUES ('system','extension.notification','bot_event',?,?,?)",
                (key, json.dumps(event, ensure_ascii=False, separators=(",", ":")), now))
        return {"id": key, "created_at": now, "updated_at": now, "created": existing is None}
    return enqueue_json_event(event_type, business_key, account_role, account_id, payload,
        available_at=_iso(available_at) if available_at else None, max_attempts=max_attempts)


def enqueue_event_for_user(event_type, business_key, user_id, user_generation, payload, *,
                           available_at=None, max_attempts=8, connection=None):
    """Enqueue a notification for a canonical user pair without a legacy FK."""
    if not isinstance(user_id, str) or not user_id or not isinstance(user_generation, str) or not user_generation:
        raise ValueError("统一用户代次无效")
    if connection is None:
        from app.core.database import get_connection
        with get_connection() as db:
            return enqueue_event_for_user(
                event_type, business_key, user_id, user_generation, payload,
                available_at=available_at, max_attempts=max_attempts, connection=db,
            )
    row = connection.execute(
        """SELECT 'student' AS role,id FROM student_accounts
           WHERE user_id=? AND user_generation=? AND status='active' AND account_kind='normal'
           UNION ALL SELECT 'teacher' AS role,id FROM teacher_accounts
           WHERE user_id=? AND user_generation=? AND status='active'""",
        (user_id, user_generation, user_id, user_generation),
    ).fetchall()
    if len(row) != 1:
        raise ValueError("统一用户不存在或代次不唯一")
    return enqueue_event(
        event_type, business_key, row[0]["role"], int(row[0]["id"]), payload,
        available_at=available_at, max_attempts=max_attempts, connection=connection,
    )


def _insert(subject, event_type, business_key, payload, available_at=None, max_attempts=8, event_id=None):
    tx = current_state()
    validate_subject(subject)
    dedupe = _event_key(subject, event_type, business_key)
    archived = tx.get("outboxDedupe/" + dedupe)
    if archived:
        return {"id": archived["eventId"], "status": archived["status"], "created": False, "archived": True}
    old = next(((key, row) for key, row in tx.scan("outbox/") if
        row["subjectKey"] == subject and row["eventType"] == event_type and row["businessKey"] == business_key), None)
    if old:
        return {**_public(old[0][7:], old[1]), "created": False}
    now = _iso(_now())
    event_id = event_id or dedupe
    value = {"subjectKey": subject, "eventType": event_type, "businessKey": business_key,
        "payload": payload, "status": "pending", "attempts": 0,
        "nextAttemptAt": available_at or now, "createdAt": now, "updatedAt": now}
    if max_attempts != 8:
        value["maxAttempts"] = max_attempts
    tx.put("outbox/" + event_id, value)
    return {**_public(event_id, value), "created": True}


@command
def enqueue_json_event(event_type, business_key, account_role, account_id, payload, *, available_at=None, max_attempts=8):
    return _insert(subject_key(account_role, account_id), event_type, business_key, payload, available_at, max_attempts)


@command
def ingest_business_events(limit=300):
    tx = current_state()
    cursor = int(tx.get("control/auditCursor", 0))

    def subject_state(subject: str) -> str:
        """Return active, temporarily inactive, or permanently stale.

        The generation in an audit event is the fence for its subject.  A
        disabled account keeps that generation and can be replayed later;
        deletion or account recreation changes the fence permanently.
        """
        try:
            role, number = subject_identity(subject)
        except (TypeError, ValueError):
            return "permanent"
        if tx.get("deletions/" + subject) is not None:
            return "permanent"
        with get_connection() as connection:
            row = connection.execute(
                f"SELECT status{', account_kind' if role == 'student' else ''}, created_at "
                f"FROM {role}_accounts WHERE id = ?", (number,)
            ).fetchone()
            if row is None:
                return "permanent"
            try:
                current = subject_key(
                    role, number, connection=connection,
                    allow_frozen=True, allow_inactive=True,
                )
            except ValueError:
                return "permanent"
        if current != subject:
            return "permanent"
        if role == "student" and row["account_kind"] != "normal":
            return "permanent"
        if row["status"] != "active":
            return "inactive"
        return "active"

    def cancel_audit(audit_id: int, action: str, event: dict[str, Any], reason: str) -> None:
        key = _CANCELLED_AUDIT_PREFIX + str(audit_id)
        if tx.get(key) is None:
            tx.put(key, {
                "auditId": int(audit_id), "action": action,
                "subjectKey": event.get("subjectKey"), "reason": reason,
                "createdAt": _iso(_now()),
            })

    def apply_audit(audit_id: int, action: str, event: dict[str, Any]) -> bool:
        subject = event["subjectKey"]
        state = subject_state(subject)
        if state == "inactive":
            # Keep the complete event until the same account generation is
            # active again.  The marker is durable before the global cursor
            # advances, so one disabled account cannot block other subjects.
            deferred_key = _DEFERRED_AUDIT_PREFIX + str(audit_id)
            if tx.get(deferred_key) is None:
                tx.put(deferred_key, {
                    "auditId": int(audit_id), "action": action,
                    "subjectKey": subject, "event": event,
                    "deferredAt": _iso(_now()),
                })
            return False
        if state == "permanent":
            cancel_audit(audit_id, action, event, "subject_changed")
            deferred_key = _DEFERRED_AUDIT_PREFIX + str(audit_id)
            if tx.get(deferred_key) is not None:
                tx.delete(deferred_key)
            return True
        if action == "extension.notification":
            _insert(
                subject, event["eventType"], event["businessKey"],
                event["payload"], event.get("availableAt"),
                event.get("maxAttempts", 8),
            )
        else:
            from app.repositories.student_companion import apply_personality_event
            role, number = subject_identity(subject)
            if role == "student":
                apply_personality_event(
                    number, event_type=event["eventType"],
                    source_ref=event["sourceRef"], reason=event["reason"],
                )
        deferred_key = _DEFERRED_AUDIT_PREFIX + str(audit_id)
        if tx.get(deferred_key) is not None:
            tx.delete(deferred_key)
        return True

    count = 0
    # Replay durable per-subject deferrals before reading newer SQL rows.  The
    # SQL cursor has already passed these IDs, so this is the only replay path.
    for key, deferred in sorted(tx.scan(_DEFERRED_AUDIT_PREFIX), key=lambda item: item[0]):
        event = deferred.get("event") or {}
        if apply_audit(
            int(deferred.get("auditId", key.rsplit("/", 1)[-1])),
            str(deferred.get("action", "")), event,
        ):
            tx.delete(key)
            count += 1

    with get_connection() as conn:
        rows = conn.execute("SELECT id,action,after_data FROM audit_logs WHERE id > ? ORDER BY id LIMIT ?", (cursor, max(1, min(limit, 1000)))).fetchall()
    for row in rows:
        if row["action"] in {"extension.notification", "extension.affect"}:
            event = json.loads(row["after_data"])
            if apply_audit(row["id"], row["action"], event):
                count += 1
    if rows:
        tx.put("control/auditCursor", rows[-1]["id"])
    return count


def _reminder_current(value):
    from app.repositories.personal_filling import FILLING_EVENT_TYPES, notification_target
    if value["eventType"] in FILLING_EVENT_TYPES:
        try:
            with get_connection() as connection:
                connection.execute("PRAGMA query_only=ON")
                connection.execute("BEGIN")
                notification_target(connection, value)
        except ValueError:
            return False
    payload = value["payload"]
    if value["eventType"] == "published":
        with get_connection() as conn:
            return conn.execute("SELECT 1 FROM flows f JOIN flow_versions v ON v.flow_id=f.id WHERE f.id=? AND v.id=? AND f.status='published' AND v.status='published'", (payload.get("flowId"), payload.get("flowVersionId"))).fetchone() is not None
    if value["eventType"] in {"review_approved", "review_rejected"}:
        with get_connection() as conn:
            return conn.execute("SELECT 1 FROM node_submissions s JOIN node_instances n ON n.id=s.node_instance_id WHERE s.id=? AND s.attempt_no=n.attempt_no AND s.status=?", (payload.get("submissionId"), payload.get("status"))).fetchone() is not None
    if value["eventType"] not in {"deadline_reminder", "deadline_overdue"}:
        return True
    from app.repositories.flow_runtime_state import effective_deadline
    with get_connection() as conn:
        row = conn.execute("SELECT n.status, n.node_key, i.id AS instance_id, i.flow_version_id, i.student_account_id FROM node_instances n JOIN flow_instances i ON i.id=n.flow_instance_id JOIN flow_versions v ON v.id=i.flow_version_id JOIN flows f ON f.id=v.flow_id WHERE n.id=? AND v.status='published' AND f.status='published'", (payload.get("nodeInstanceId"),)).fetchone()
        if row is None or row["status"] not in {"available", "draft", "in_progress", "rejected", "audit_error", "scheduled"}:
            return False
        if subject_key("student", row["student_account_id"], conn) != value["subjectKey"]:
            return False
        deadline = effective_deadline(conn, row["instance_id"], row["flow_version_id"], row["node_key"])
        if deadline != payload.get("deadlineAt"):
            return False
        if not deadline:
            return False
        due = datetime.fromisoformat(deadline.replace("Z", "+00:00"))
        if due.tzinfo is None:
            due = due.replace(tzinfo=UTC)
        return due > _now() if value["eventType"] == "deadline_reminder" else due <= _now()


def _allowed(event_id, value, platform, now):
    tx = current_state()
    preference = tx.get("subjects/" + value["subjectKey"] + "/notifications/" + platform)
    if not preference:
        return True
    if not preference["enabled"] or preference.get("optOutAt"):
        return False
    if preference["eventTypes"] and value["eventType"] not in preference["eventTypes"]:
        return False
    if int(preference["maxPerDay"]) <= 0:
        return False
    try:
        local = now.astimezone(ZoneInfo(preference.get("timezone") or "UTC"))
    except (ValueError, ZoneInfoNotFoundError):
        return False
    def minutes(text):
        if not text:
            return None
        try:
            hour, minute = map(int, text.split(":"))
            if 0 <= hour <= 23 and 0 <= minute <= 59:
                return hour * 60 + minute
        except (TypeError, ValueError):
            pass
        return None
    start, end = minutes(preference.get("quietStart")), minutes(preference.get("quietEnd"))
    if (preference.get("quietStart") and start is None) or (preference.get("quietEnd") and end is None):
        return False
    if start is not None and end is not None:
        current = local.hour * 60 + local.minute
        if (start <= current < end) if start < end else (current >= start or current < end):
            return False
    key = "quotas/" + value["subjectKey"] + "/" + platform + "/" + local.date().isoformat()
    quota = tx.get(key)
    if quota is None:
        day_start = _iso(local.replace(hour=0, minute=0, second=0, microsecond=0))
        baseline = [old_key[7:] for old_key, old in tx.scan("outbox/") if old["subjectKey"] == value["subjectKey"]
            and (old.get("sentAt", "") >= day_start or old.get("migrationInFlightAt", "") >= day_start)]
        quota = {"subjectKey": value["subjectKey"], "events": sorted(set(baseline)),
                 "expiresAt": _iso(now + timedelta(days=3))}
    if event_id not in quota["events"]:
        if len(quota["events"]) >= int(preference["maxPerDay"]):
            return False
        quota["events"].append(event_id)
        tx.put(key, quota)
    return True


@command
def claim_events(*, channel_id, worker_id, platform=None, limit=20, lease_seconds=120):
    tx = current_state()
    now = _now()
    result = []
    events = sorted(tx.scan("outbox/"), key=lambda item: (item[1]["nextAttemptAt"], item[1]["createdAt"], item[0]))
    for key, row in events:
        lease = row.get("lease", {})
        if row["status"] == "leased" and lease.get("until", "") <= _iso(now):
            row["status"] = "pending"
            row.pop("lease", None)
            tx.put(key, row)
        if row["status"] != "pending" or row["nextAttemptAt"] > _iso(now):
            continue
        try:
            role, number = subject_identity(row["subjectKey"])
            same = subject_key(role, number, allow_frozen=True, allow_inactive=True) == row["subjectKey"]
            if not same or tx.get("deletions/" + row["subjectKey"]):
                current = False
            else:
                try:
                    validate_subject(row["subjectKey"])
                except ValueError:
                    continue  # Disabled accounts retain their queue and memories.
                current = _reminder_current(row)
        except ValueError:
            current = False
        if not current:
            row.update(status="cancelled", lastError="source_changed", updatedAt=_iso(now))
            tx.put(key, row)
            continue
        if row["attempts"] >= row.get("maxAttempts", 8):
            row.update(status="dead_letter", lastError="max_attempts_exceeded", updatedAt=_iso(now))
            tx.put(key, row)
            continue
        binding = next(((bk[9:], b) for bk, b in tx.scan("bindings/") if
            b["subjectKey"] == row["subjectKey"] and b["status"] == "active" and b["channelId"] == channel_id
            and (platform is None or b["platform"] == platform)), None)
        if not binding:
            continue
        binding_id, bound = binding
        if not _allowed(key[7:], row, bound["platform"], now):
            continue
        token = uuid.uuid4().hex
        row.update(status="leased", attempts=row["attempts"] + 1, updatedAt=_iso(now))
        row["lease"] = {"workerId": worker_id, "token": token, "until": _iso(now + timedelta(seconds=max(15, min(int(lease_seconds), 900)))),
            "bindingId": binding_id, "bindingGeneration": bound["generation"]}
        tx.put(key, row)
        # The opaque transport id fences every claim, including old clients.
        item = _public(key[7:] + "." + token, row)
        item.update(eventKey=key[7:], leaseToken=token, bindingId=binding_id, platform=bound["platform"],
            channelId=channel_id, userId=bound["externalUserId"], boundAt=bound["boundAt"],
            bindingGeneration=bound["generation"])
        result.append(item)
        if len(result) >= max(1, min(int(limit), 100)):
            break
    return result


def _leased(handle, worker_id):
    event_id, dot, token = handle.rpartition(".")
    row = current_state().get("outbox/" + event_id)
    lease = (row or {}).get("lease", {})
    binding = current_state().get("bindings/" + lease.get("bindingId", ""))
    if not dot or not row or row["status"] != "leased" or lease.get("workerId") != worker_id or lease.get("token") != token or lease["until"] <= _iso(_now()) or not binding or binding["status"] != "active" or binding["generation"] != lease["bindingGeneration"]:
        raise OutboxConflictError("通知租约已失效或不属于当前领取")
    validate_subject(row["subjectKey"])
    if binding["subjectKey"] != row["subjectKey"]:
        raise OutboxConflictError("通知绑定主体已变化")
    return event_id, row


@command
def validate_delivery(event_id, worker_id, *, include_filling_context=False):
    key, value = _leased(event_id, worker_id)
    if not _reminder_current(value):
        raise OutboxConflictError("通知来源已变化")
    binding = current_state().get("bindings/" + value["lease"]["bindingId"])
    if not _allowed(key, value, binding["platform"], _now()):
        raise OutboxConflictError("通知偏好或静默时段已变化")
    result = {"valid": True, "eventKey": key}
    if include_filling_context:
        from app.repositories.personal_filling import notification_rules
        role, account_id = subject_identity(value["subjectKey"])
        with get_connection() as connection:
            rules = notification_rules(connection, value["payload"].get("flowId"),
                                       value["payload"].get("flowVersionId")) if role == "student" else {}
        result.update(subjectKey=value["subjectKey"], eventType=value["eventType"],
            payload=value["payload"], rules=rules,
            recipient={"bindingId": value["lease"]["bindingId"], "boundAt": binding["boundAt"],
                "bindingGeneration": binding["generation"], "accountRole": role, "accountId": account_id,
                "userId": binding["externalUserId"], "channelId": binding["channelId"],
                "platform": binding["platform"]})
    return result


@command
def ack_event(event_id, worker_id):
    event_id, value = _leased(event_id, worker_id)
    value.update(status="sent", sentAt=_iso(_now()), updatedAt=_iso(_now()))
    value.pop("lease", None)
    value.pop("lastError", None)
    current_state().put("outbox/" + event_id, value)
    return _public(event_id, value)


@command
def fail_event(event_id, worker_id, error, *, retryable=True):
    event_id, value = _leased(event_id, worker_id)
    retry = retryable and value["attempts"] < value.get("maxAttempts", 8)
    value.update(status="pending" if retry else "dead_letter", lastError=str(error)[:500], updatedAt=_iso(_now()))
    if retry:
        value["nextAttemptAt"] = _iso(_now() + timedelta(seconds=min(RETRY_MAX_SECONDS, RETRY_BASE_SECONDS * 2 ** min(value["attempts"] - 1, 12))))
    value.pop("lease", None)
    current_state().put("outbox/" + event_id, value)
    return _public(event_id, value)


def cancel_subject_events(subject, reason):
    tx = current_state()
    count = 0
    for key, value in tx.scan("outbox/"):
        if value["subjectKey"] == subject and value["status"] in {"pending", "leased"}:
            value.update(status="cancelled", lastError=reason, updatedAt=_iso(_now()))
            value.pop("lease", None)
            tx.put(key, value)
            count += 1
    return count


def prune_completed_events():
    tx = current_state()
    cutoff = _iso(_now() - timedelta(days=30))
    for key, value in tx.scan("outbox/"):
        if value["status"] not in {"sent", "cancelled", "dead_letter"} or value["updatedAt"] >= cutoff:
            continue
        dedupe = _event_key(value["subjectKey"], value["eventType"], value["businessKey"])
        tx.put("outboxDedupe/" + dedupe, {"subjectKey": value["subjectKey"], "eventId": key[7:],
                                       "status": value["status"]})
        tx.delete(key)


@command
def cancel_account_events(account_role, account_id, *, reason="account_revoked", connection=None):
    return cancel_subject_events(subject_key(account_role, account_id, allow_frozen=True), reason)


@command
def list_events(*, account_role, account_id, limit=50):
    subject = subject_key(account_role, account_id)
    values = [(key, row) for key, row in current_state().scan("outbox/") if row["subjectKey"] == subject]
    return [_public(key[7:], row) for key, row in sorted(values, key=lambda item: item[1]["createdAt"], reverse=True)[:max(1, min(limit, 200))]]
