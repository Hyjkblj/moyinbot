"""Project the receiver's current formal task response into a MemoryAgent Session."""

import json
from contextlib import closing, nullcontext

from app.core.database import get_connection
from app.core.extension_state import current_state

SESSION_TYPE = "moyin_unified_task"
SESSION_PREFIX = "unified-task-"


def source_records(subject, user, session_ref, *, connection=None):
    from app.repositories.memory_agent_queries import MemoryAccessError

    event_id = session_ref.removeprefix(SESSION_PREFIX)
    record = current_state().get(f"subjects/{subject}/unifiedMemory/events/{event_id}")
    if not record or any(record.get(key) != value for key, value in {
        "eventId": event_id, "subjectUserId": user["userId"],
        "subjectGeneration": user["accountGeneration"], "actorUserId": user["userId"],
        "eventType": "task.completed", "taskRelation": "receiver", "acceptanceKind": "self_submitted",
    }.items()):
        raise MemoryAccessError("forbidden")
    with (closing(get_connection()) if connection is None else nullcontext(connection)) as db:
        row = db.execute(
            """SELECT f.name, n.node_key, s.payload_snapshot
               FROM unified_memory_event_delivery d
               JOIN audit_logs a ON a.id=d.audit_id AND a.action='task.completed'
                   AND a.entity_type='unified_task_event' AND a.entity_id=:eventId
               JOIN node_submissions s ON s.id=:submissionId AND s.status='approved'
                   AND s.acceptance_kind='self_submitted' AND s.attempt_no=:attemptNo
               JOIN node_instances n ON n.id=s.node_instance_id AND n.id=:nodeInstanceId
                   AND n.status='approved' AND n.attempt_no=s.attempt_no AND n.attempt_reset_no<s.attempt_no
               JOIN flow_instances i ON i.id=n.flow_instance_id AND i.id=:instanceId
                   AND i.status='completed' AND i.completed_at=:occurredAt
                   AND i.receiver_user_id=d.user_id AND i.receiver_user_generation=d.user_generation
               JOIN flow_versions v ON v.id=i.flow_version_id AND v.id=:taskVersionId AND v.status='published'
               JOIN flows f ON f.id=v.flow_id AND f.id=:taskId AND f.status='published' AND f.authoring_mode='simple'
               JOIN flow_roster_entries r ON r.id=i.assignment_id AND r.id=:assignmentId AND r.flow_id=f.id
                   AND r.binding_state='bound' AND r.status='active' AND r.received_at IS NOT NULL
                   AND r.assignment_revision=:assignmentRevision
                   AND r.receiver_user_id=d.user_id AND r.receiver_user_generation=d.user_generation
               WHERE d.user_id=:subjectUserId AND d.user_generation=:subjectGeneration
                   AND d.session_ref=:sessionRef""",
            record,
        ).fetchone()
    if row is None:
        raise MemoryAccessError("forbidden")
    payload = json.loads(row["payload_snapshot"])
    response = payload.get("response") if isinstance(payload, dict) else None
    if not isinstance(response, str) or not response.strip():
        raise MemoryAccessError("insufficient_evidence")
    timestamp = record["occurredAt"]
    flow = {"flowId": record["taskId"], "flowVersionId": record["taskVersionId"],
            "flowInstanceId": record["instanceId"]}
    meta = {"recordType": "session_meta", "schemaVersion": 1, "sessionId": session_ref,
            "sessionType": SESSION_TYPE, "subject": user, "purpose": "memory_extraction",
            "status": "active", "createdAt": timestamp, "flow": flow, "displayName": row["name"]}
    event = {
        "recordType": "session_event", "schemaVersion": 1, "sessionType": SESSION_TYPE,
        "sessionId": session_ref, "sessionSeq": 1, "eventId": event_id, "eventType": "flow.node_submitted",
        "legacyEventType": "task.completed",
        "occurredAt": timestamp, "recordedAt": timestamp, "actor": subject.split(":", 1)[0],
        "sourceRef": {"system": "moyin", "entityType": "node_submission", **flow,
                      "nodeKey": row["node_key"], "nodeInstanceId": record["nodeInstanceId"],
                      "submissionId": record["submissionId"], "attemptNo": record["attemptNo"],
                      "acceptanceKind": "self_submitted"},
        "payload": {"payloadSnapshot": {"response": response}},
        "allowedUses": ["memory_extraction"], "quality": {"sourceConfirmed": True, "time": "source"},
    }
    return meta, event
