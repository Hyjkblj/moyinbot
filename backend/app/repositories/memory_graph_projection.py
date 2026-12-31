"""本人记忆图谱的只读投影。

图谱没有自己的写入存储。这里在一次只读 owner 事务中把 Memory、MemoryRelation、
Session JSONL 和 SQL 采用事件拼成 v1 读模型，并用内容摘要形成可复用的快照令牌。
"""
from __future__ import annotations

import base64
import copy
import hashlib
import hmac
import json
import math
import re
from datetime import UTC, datetime, timedelta
from typing import Any

from app.core.database import get_connection
from app.core.extension_state import (
    StateConflict,
    _auth_key,
    command,
    current_state,
    state_root,
    subject_key,
)
from app.domain.memory_entity_graph import taxonomy_snapshot
from app.repositories import memory_agent_queries, memory_flow_sessions, unified_memory_sources
from app.repositories.flow_instances import _draft_value_hash
from app.repositories.memory_agent_queries import _eligible

POLICY_VERSION = "session-relatedness-v1"
PAGE_DEFAULT = 100
PAGE_MAX = 200
_REF = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,255}\Z")
_ACTIVE_MEMORY_STATUSES = {"active", "proposed"}
_GRAPH_EVENT_TYPES = {
    "memory.revision_committed", "memory.prefill_applied", "memory.prefill_replaced",
    "memory.reference_accepted", "memory.source_invalidated",
}


class GraphProjectionError(ValueError):
    def __init__(self, code: str, status: int = 404):
        self.code = code
        self.status = status
        super().__init__(code)


def _parse_time(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(UTC)


def _ref(value: Any) -> bool:
    return isinstance(value, str) and _REF.fullmatch(value) is not None


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _hash(value: Any) -> str:
    return hashlib.sha256(_json(value).encode("utf-8")).hexdigest()


def _token_key(identity: str, purpose: str) -> bytes:
    key = _auth_key(state_root())
    return hmac.new(key, f"moyin-memory-graph:{purpose}:{identity}".encode(), hashlib.sha256).digest()


def _snapshot_token(state_hash: str, identity: str, as_of: str) -> str:
    claims = {"version": 1, "identity": identity, "stateHash": state_hash,
              "asOf": as_of, "expires": (datetime.now(UTC) + timedelta(minutes=15)).isoformat()}
    body = base64.urlsafe_b64encode(_json(claims).encode()).decode().rstrip("=")
    signature = hmac.new(_token_key(identity, "snapshot"), body.encode(), hashlib.sha256).hexdigest()
    return body + "." + signature


def _snapshot_claims(snapshot_id: str, identity: str) -> dict[str, Any]:
    try:
        body, signature = snapshot_id.split(".")
        expected = hmac.new(_token_key(identity, "snapshot"), body.encode(), hashlib.sha256).hexdigest()
        claims = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
        expires = _parse_time(claims.get("expires"))
        if (not hmac.compare_digest(signature, expected) or claims.get("version") != 1
                or claims.get("identity") != identity or not isinstance(claims.get("stateHash"), str)
                or not isinstance(claims.get("asOf"), str) or expires is None or expires <= datetime.now(UTC)):
            raise ValueError
        if _parse_time(claims["asOf"]) is None:
            raise ValueError
        return claims
    except (ValueError, TypeError, KeyError, json.JSONDecodeError):
        raise GraphProjectionError("snapshot_refresh_required", 409)


def _error(code: str, *, retryable: bool = False) -> dict[str, Any]:
    return {"schemaVersion": 1, "error": {"code": code, "retryable": retryable}}


def _empty_stats() -> dict[str, int]:
    return {
        "sessionCount": 0, "entityCount": 0, "candidateEntityCount": 0,
        "relationCount": 0, "candidateRelationCount": 0, "contextReferenceCount": 0,
    }


def _coverage(status: str, sources: list[str] | None = None) -> dict[str, Any]:
    return {"status": status, "sources": sorted(set(sources or []))}


def _memory_ref_from_key(key: str) -> str:
    return key.rsplit("/", 1)[-1]


def _session_meta(
    account_id: int | None,
    connection,
    session_id: str,
    flow_name: str | None = None,
    *,
    user_id: str | None = None,
    user_generation: str | None = None,
):
    scope = memory_flow_sessions._session_scope(
        connection, account_id, session_id,
        user_id=user_id, user_generation=user_generation,
    )
    if scope is None:
        return None
    subject, flow, identity = scope
    session_ref, path = memory_flow_sessions._session_path(flow, subject)
    expected = memory_flow_sessions._meta(session_ref, subject, flow)
    if user_id is None and user_generation is None:
        from app.repositories.flow_roster import RosterAccessError, assert_student_roster_access
        try:
            assert_student_roster_access(connection, flow["flowId"], account_id)
        except RosterAccessError:
            return None
    version_ids = memory_flow_sessions._flow_version_ids(connection, flow)
    try:
        records, partial_tail = memory_flow_sessions._load_ledger(path, expected, version_ids=version_ids)
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return {
            "sessionRef": session_ref, "meta": expected, "events": [], "status": "unknown",
            "coverage": "partial", "watermark": 0, "sessionHash": None,
            "flowName": flow_name, "flow": flow, "identity": identity,
        }
    if not records:
        return {
            "sessionRef": session_ref, "meta": expected, "events": [], "status": "unknown",
            "coverage": "partial", "watermark": 0, "sessionHash": None,
            "flowName": flow_name, "flow": flow, "identity": identity,
        }
    raw_events = records[1:]
    from app.repositories.memory_document_sources import approved_event
    events = []
    for event in raw_events:
        if "memory_extraction" not in event.get("allowedUses", []):
            continue
        if not _eligible(event):
            continue
        if event.get("eventType", "").startswith("flow.") and not approved_event(event, connection=connection):
            continue
        events.append(event)
    status_row = connection.execute("SELECT status FROM flow_instances WHERE id=?", (session_id,)).fetchone()
    status = str(status_row["status"]) if status_row else "active"
    return {
        "sessionRef": session_ref, "meta": records[0], "events": events,
        "status": status, "coverage": "partial" if partial_tail is not None else "complete",
        "watermark": len(raw_events), "sessionHash": _hash(records), "flowName": flow_name,
        "flow": flow, "identity": identity,
    }


def _load_sessions(
    account_id: int | None,
    identity: str,
    memory_rows: list[dict[str, Any]],
    connection,
    *,
    user_id: str | None = None,
    user_generation: str | None = None,
):
    sessions: dict[str, dict[str, Any]] = {}
    if user_id is not None or user_generation is not None:
        rows = connection.execute(
            """SELECT i.id, f.name FROM flow_instances i
               JOIN flow_versions v ON v.id=i.flow_version_id
               JOIN flows f ON f.id=v.flow_id
               WHERE (
                   (
                       i.student_account_id=?
                       AND (
                           i.assignment_id IS NULL
                           OR EXISTS (
                               SELECT 1 FROM flow_roster_entries r
                               WHERE r.id=i.assignment_id AND r.flow_id=v.flow_id
                                 AND r.status='active' AND r.binding_state='bound'
                                 AND r.receiver_user_id=? AND r.receiver_user_generation=?
                           )
                       )
                   ) OR (
                       i.student_account_id IS NULL
                       AND i.receiver_user_id=? AND i.receiver_user_generation=?
                       AND EXISTS (
                           SELECT 1 FROM flow_roster_entries r
                           WHERE r.id=i.assignment_id AND r.flow_id=v.flow_id
                             AND r.status='active' AND r.binding_state='bound'
                             AND r.receiver_user_id=i.receiver_user_id
                             AND r.receiver_user_generation=i.receiver_user_generation
                       )
                   )
               ) ORDER BY i.started_at, i.id""",
            (account_id, user_id, user_generation, user_id, user_generation),
        ).fetchall()
    else:
        rows = connection.execute(
            """SELECT i.id, f.name FROM flow_instances i
               JOIN flow_versions v ON v.id=i.flow_version_id
               JOIN flows f ON f.id=v.flow_id
               WHERE i.student_account_id=? ORDER BY i.started_at, i.id""", (account_id,),
        ).fetchall()
    for row in rows:
        item = _session_meta(
            account_id, connection, str(row["id"]), row["name"],
            user_id=user_id, user_generation=user_generation,
        )
        if item:
            sessions[item["sessionRef"]] = item
    # Web conversations are stored by the StuBuddy owner, rather than in the
    # flow ledger. Resolve only sources referenced by this student's memories.
    for ref in sorted({ref for row in memory_rows for ref in row.get("sourceSessionRefs", [])
                       if _ref(ref) and ref.startswith("stubuddy-")}):
        if account_id is None and (user_id is None or user_generation is None):
            break
        try:
            from app.repositories import stubuddy
            meta, raw_events, partial = stubuddy.source_records(identity, ref)
            person = ({"userId": user_id, "accountGeneration": user_generation}
                      if user_id is not None and user_generation is not None else
                      {"userId": str(account_id), "accountGeneration": identity.rsplit(":", 1)[-1]})
            taxonomy = taxonomy_snapshot()
            scope = {"taskId": "student-graph-read", "operationId": "student-graph-read",
                     "taskKind": "extract", "purpose": "memory_extraction",
                     "subject": person,
                     "authorizedSessionRefs": [ref], "sourceWatermarks": {ref: len(raw_events)},
                     "taxonomyVersion": taxonomy["taxonomyVersion"], "taxonomyHash": taxonomy["taxonomyHash"],
                     "callBudget": {"maxCalls": 1, "maxReferences": 64, "maxResultBytes": 32768}}
            snapshot = memory_agent_queries.load_session(scope, ref, connection=connection)
            sessions[ref] = {"sessionRef": ref, "meta": meta,
                "events": [event for event in snapshot["events"] if _eligible(event)],
                "status": "active", "coverage": "partial" if partial else snapshot["coverage"],
                "watermark": len(raw_events), "sessionHash": snapshot["sessionHash"],
                "flowName": "StuBuddy 对话", "flow": {}, "identity": identity}
        except (memory_agent_queries.MemoryAccessError, OSError, ValueError, KeyError, TypeError):
            continue
    for row in memory_rows:
        if row.get("sourceType") != "unified_task_extraction":
            continue
        for ref in row.get("sourceSessionRefs", []):
            if ref in sessions or not _ref(ref) or not ref.startswith(unified_memory_sources.SESSION_PREFIX):
                continue
            scope = {
                "taskId": "graph-read", "operationId": "graph-read", "taskKind": "extract",
                "purpose": "memory_extraction", "subject": row.get("sourceSubject"),
                "authorizedSessionRefs": [ref], "sourceWatermarks": {ref: 1},
                "callBudget": {"maxCalls": 1, "maxReferences": 64, "maxResultBytes": 32768},
            }
            try:
                if memory_agent_queries.authorize_scope(scope, connection=connection) != identity:
                    continue
                snapshot = memory_agent_queries.load_session(scope, ref, connection=connection)
            except memory_agent_queries.MemoryAccessError:
                continue
            meta = snapshot["meta"]
            sessions[ref] = {"sessionRef": ref, "meta": meta, "events": snapshot["events"],
                             "status": "active", "coverage": snapshot["coverage"], "watermark": 1,
                             "sessionHash": snapshot["sessionHash"], "flowName": meta["displayName"],
                             "flow": meta["flow"], "identity": identity}
    # Existing Memory records may point at an older, still-authorized Session. Keep
    # the ref in the projection and mark it partial until its source can be read.
    for memory in memory_rows:
        for session_ref in memory.get("sourceSessionRefs", []):
            if (not _ref(session_ref) or session_ref in sessions
                    or session_ref.startswith(unified_memory_sources.SESSION_PREFIX)):
                continue
            sessions[session_ref] = {
                "sessionRef": session_ref, "meta": {"sessionType": "unknown"}, "events": [],
                "status": "unknown", "coverage": "partial", "watermark": 0,
                "sessionHash": None, "flowName": None, "flow": None, "identity": identity,
            }
    return sessions


def _event_index(sessions: dict[str, dict[str, Any]]):
    events: dict[str, dict[str, Any]] = {}
    for session_ref, session in sessions.items():
        for event in session["events"]:
            event_id = event.get("eventId")
            if isinstance(event_id, str):
                events[event_id] = {"event": event, "sessionRef": session_ref}
    return events


def _node_key(record_ref: str, record: dict[str, Any]) -> tuple[str, str] | None:
    graph = record.get("entityGraph")
    content = record.get("content")
    if not isinstance(graph, dict) or not isinstance(content, dict) or content.get("category") != "entity":
        return None
    if graph.get("projectionRole") == "source_anchor" or content.get("entityType") == "moyin_form_submission":
        return None
    if graph.get("identityStatus") == "confirmed" and _ref(graph.get("entityRef")):
        return "entity", graph["entityRef"]
    candidate = graph.get("candidateRef") or record_ref
    return ("candidateEntity", candidate) if _ref(candidate) else None


def _evidence_ref(span: dict[str, Any]) -> str:
    return "evidence-" + _hash({key: span.get(key) for key in (
        "sessionRef", "sourceEventRef", "sourceRevisionHash", "locator", "span", "unit",
    )})


def _record_evidence_refs(record: dict[str, Any]) -> list[str]:
    graph = record.get("entityGraph") if isinstance(record.get("entityGraph"), dict) else {}
    spans = graph.get("evidenceSpans", [])
    return sorted({_evidence_ref(span) for span in spans if isinstance(span, dict)})


def _source_value(event: dict[str, Any], locator: dict[str, Any]) -> Any:
    path = locator.get("path")
    if not isinstance(path, list) or not path or len(path) > 12:
        return None
    value: Any = event
    for key in path:
        if not isinstance(key, str) or not isinstance(value, dict) or key not in value:
            return None
        value = value[key]
    return value if isinstance(value, (str, int, float, bool)) else None


def _literal_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _graph_evidence(record: dict[str, Any], account_id: int | None, identity: str,
                    sessions: dict[str, dict[str, Any]], *, connection=None,
                    verified_cache: dict[tuple, dict[str, dict[str, Any]] | None] | None = None,
                    source_read_cache: dict | None = None,
                    verify_memory_digests: bool = True,
                    user_id: str | None = None,
                    user_generation: str | None = None):
    graph = record.get("entityGraph")
    if not isinstance(graph, dict) or not isinstance(graph.get("evidenceSpans"), list) or not graph["evidenceSpans"]:
        return None
    source_sessions = sorted({ref for ref in [*record.get("sourceSessionRefs", []),
                                                *graph.get("sourceSessionRefs", [])] if _ref(ref)})
    if not source_sessions or len(source_sessions) > 64:
        return None
    watermarks = record.get("sourceWatermarks") if isinstance(record.get("sourceWatermarks"), dict) else {}
    if any(ref not in sessions for ref in source_sessions):
        return None
    if all(ref.startswith(unified_memory_sources.SESSION_PREFIX) for ref in source_sessions):
        person = sessions[source_sessions[0]]["meta"]["subject"]
    elif account_id is not None and subject_key("student", account_id, connection) == identity:
        person = {"userId": str(account_id), "accountGeneration": identity.rsplit(":", 1)[-1]}
    elif (isinstance(user_id, str) and user_id and isinstance(user_generation, str)
          and user_generation):
        person = {"userId": user_id, "accountGeneration": user_generation}
    else:
        return None
    scope_watermarks = {ref: watermarks.get(ref, sessions[ref]["watermark"]) for ref in source_sessions}
    if any(type(value) is not int or value < 0 for value in scope_watermarks.values()):
        return None
    scope = {
        "taskId": "student-graph-read", "operationId": "student-graph-read",
        "taskKind": "extract", "purpose": "memory_extraction",
        "subject": person,
        "authorizedSessionRefs": source_sessions, "sourceWatermarks": scope_watermarks,
        "callBudget": {"maxCalls": 1, "maxReferences": 64, "maxResultBytes": 32768},
    }
    evidence_refs = record.get("evidenceRefs")
    if not isinstance(evidence_refs, list) or not 1 <= len(evidence_refs) <= 64:
        return None
    cache_key = (tuple(source_sessions), tuple(sorted(set(evidence_refs))),
                 tuple(sorted(scope_watermarks.items())))
    if verified_cache is not None and cache_key in verified_cache:
        evidence = verified_cache[cache_key]
        if evidence is None:
            return None
    else:
        evidence = None
    try:
        if evidence is None:
            evidence = memory_agent_queries.collect_evidence(
                scope, evidence_refs, source_sessions, read_cache=source_read_cache, connection=connection)
    except (memory_agent_queries.MemoryAccessError, OSError, ValueError, TypeError, KeyError):
        if verified_cache is not None:
            verified_cache[cache_key] = None
        return None
    if verified_cache is not None:
        verified_cache[cache_key] = evidence
    evidence_digests = record.get("evidenceDigests", {})
    event_index: dict[str, dict[str, Any]] = {}
    for span in graph["evidenceSpans"]:
        if not isinstance(span, dict):
            return None
        source_event = span.get("sourceEventRef")
        session_ref = span.get("sessionRef")
        indexed = evidence.get(source_event)
        if (indexed is None or indexed["sessionRef"] != session_ref or session_ref not in source_sessions
                or verify_memory_digests and evidence_digests.get(source_event) != indexed["eventHash"]
                or span.get("sourceRevisionHash") != indexed["eventHash"]):
            return None
        locator = span.get("locator")
        offsets = span.get("span")
        source_value = _source_value(indexed["event"], locator) if isinstance(locator, dict) else None
        if (source_value is None or span.get("unit") != "unicode_codepoint"
                or not isinstance(offsets, list) or len(offsets) != 2
                or type(offsets[0]) is not int or type(offsets[1]) is not int
                or offsets[0] < 0 or offsets[1] <= offsets[0]
                or offsets[1] > len(_literal_text(source_value))
                or span.get("contentHash") != _hash(source_value)):
            return None
        stable = {key: span[key] for key in (
            "sessionRef", "sourceEventRef", "sourceRevisionHash", "locator", "contentHash",
        )}
        stable["span"] = offsets
        if span.get("stableEvidenceKey") != _hash(stable):
            return None
        event_index[source_event] = {"event": indexed["event"], "sessionRef": session_ref}
    return event_index


def _source_sessions(record: dict[str, Any]) -> list[str]:
    graph = record.get("entityGraph") if isinstance(record.get("entityGraph"), dict) else {}
    values = graph.get("sourceSessionRefs") or record.get("sourceSessionRefs") or []
    return sorted({value for value in values if _ref(value)})


def _relation_source_sessions(relation: dict[str, Any]) -> list[str]:
    graph = relation.get("entityGraph") if isinstance(relation.get("entityGraph"), dict) else {}
    values = graph.get("sourceSessionRefs") or relation.get("sourceSessionRefs") or []
    return sorted({value for value in values if _ref(value)})


def _node_item(record_ref: str, record: dict[str, Any], event_index: dict[str, dict[str, Any]]) -> dict[str, Any] | None:
    key = _node_key(record_ref, record)
    if key is None:
        return None
    kind, ref = key
    content = record.get("content", {})
    graph = record.get("entityGraph", {})
    evidence = _record_evidence_refs(record)
    return {
        "kind": "entity" if kind == "entity" else "candidateEntity",
        ("entityRef" if kind == "entity" else "candidateRef"): ref,
        "entityKind": content.get("entityKind"), "entityType": content.get("entityType"),
        "label": content.get("name"),
        "classificationStatus": graph.get("classificationStatus", "unclassified"),
        "identityStatus": graph.get("identityStatus", "confirmed" if kind == "entity" else "candidate"),
        "memoryStatus": record.get("status"), "memoryRef": record_ref,
        "sourceSessionRefs": _source_sessions(record), "evidenceRefs": evidence,
    }


def _support_summary(spans: list[dict[str, Any]], event_index: dict[str, dict[str, Any]]) -> dict[str, Any]:
    evidence_keys = {span.get("stableEvidenceKey") or _hash(span) for span in spans if isinstance(span, dict)}
    source_events = {span.get("sourceEventRef") for span in spans if isinstance(span, dict) and _ref(span.get("sourceEventRef"))}
    sessions = {span.get("sessionRef") for span in spans if isinstance(span, dict) and _ref(span.get("sessionRef"))}
    times = []
    missing_time = False
    for event_ref in source_events:
        item = event_index.get(event_ref)
        at = _parse_time(item["event"].get("occurredAt")) if item else None
        if at:
            times.append(at)
        else:
            missing_time = True
    return {
        "distinctEvidenceCount": len(evidence_keys), "distinctSourceEventCount": len(source_events),
        "distinctSessionCount": len(sessions),
        "lastSupportedAt": max(times).isoformat() if times else None,
        "coverage": "partial" if missing_time or not times and source_events else "complete",
    }


def _relation_item(ref: str, relation: dict[str, Any], nodes_by_memory: dict[str, dict[str, Any]],
                  event_index: dict[str, dict[str, Any]]) -> dict[str, Any] | None:
    left = nodes_by_memory.get(relation.get("leftMemoryRef"))
    right = nodes_by_memory.get(relation.get("rightMemoryRef"))
    graph = relation.get("entityGraph")
    if left is None or right is None or not isinstance(graph, dict):
        return None
    value: dict[str, Any] = {
        "kind": "relation", "relationRef": ref,
        "predicate": relation.get("predicate"), "identityQualifiers": graph.get("identityQualifiers", {}),
        "relationStatus": graph.get("relationStatus", "candidate"),
        "sourceSessionRefs": sorted(set(graph.get("sourceSessionRefs", relation.get("sourceSessionRefs", [])))),
        "evidenceRefs": _record_evidence_refs(relation),
        "supportSummary": _support_summary(graph.get("evidenceSpans", []), event_index),
    }
    for prefix, node in (("from", left), ("to", right)):
        value[prefix + ("EntityRef" if node["kind"] == "entity" else "CandidateRef")] = \
            node.get("entityRef") or node.get("candidateRef")
    return value


def _evidence_detail(span: dict[str, Any], event_index: dict[str, dict[str, Any]]) -> dict[str, Any] | None:
    event_ref = span.get("sourceEventRef")
    indexed = event_index.get(event_ref)
    if indexed is None or indexed["sessionRef"] != span.get("sessionRef"):
        return None
    locator = span.get("locator")
    value = _source_value(indexed["event"], locator) if isinstance(locator, dict) else None
    offsets = span.get("span")
    if not isinstance(offsets, list) or len(offsets) != 2 or value is None:
        return None
    text = _literal_text(value)
    start, end = offsets
    if type(start) is not int or type(end) is not int or start < 0 or end <= start or end > len(text):
        return None
    return {
        "evidenceRef": _evidence_ref(span), "sourceSessionRef": indexed["sessionRef"],
        "sourceEventRef": event_ref, "sourceRevision": span["sourceRevisionHash"],
        "locator": locator, "span": offsets, "unit": "unicode_codepoint",
        "excerpt": text[start:end],
    }


def _context_refs(sessions: dict[str, dict[str, Any]], memories: dict[str, dict[str, Any]],
                  nodes_by_memory: dict[str, dict[str, Any]], relations: dict[str, dict[str, Any]],
                  event_index: dict[str, dict[str, Any]]):
    contexts: dict[str, list[dict[str, Any]]] = {ref: [] for ref in sessions}
    accepted_events: list[dict[str, Any]] = []
    for target_ref, session in sessions.items():
        field_state: dict[str, dict[str, Any]] = {}
        events = sorted(session["events"], key=lambda event: event.get("sessionSeq", 0))
        for event in events:
            event_type = event.get("eventType")
            if event_type not in {"memory.prefill_applied", "memory.prefill_replaced", "memory.reference_accepted"}:
                continue
            payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
            memory_refs = [ref for ref in payload.get("memoryRefs", []) if _ref(ref)]
            source_refs = [ref for ref in payload.get("sourceSessionRefs", []) if _ref(ref)]
            event_id = event.get("eventId")
            if not source_refs or not isinstance(event_id, str):
                continue
            fields = payload.get("fields", [])
            if event_type == "memory.prefill_replaced":
                for field in fields:
                    if not isinstance(field, dict):
                        continue
                    field_id = field.get("fieldId")
                    old = field_state.get(field_id)
                    if old and (not field.get("memoryRef") or old["memoryRef"] == field["memoryRef"]):
                        field_state.pop(field_id, None)
                continue
            if event_type == "memory.reference_accepted":
                # The final submitted lineage supersedes matching draft prefill.
                field_state.clear()
            for field in fields:
                if (not isinstance(field, dict) or not _ref(field.get("fieldId"))
                        or not _ref(field.get("memoryRef"))):
                    continue
                memory_sources = sorted(set(memories.get(field["memoryRef"], {}).get("sourceSessionRefs", [])))
                field_source = field.get("sourceSessionRef")
                if field_source in source_refs and field_source in memory_sources:
                    source_ref = field_source
                elif len(memory_sources) == 1 and memory_sources[0] in source_refs:
                    source_ref = memory_sources[0]
                else:
                    continue
                field_state[field["fieldId"]] = {
                    "fieldId": field["fieldId"],
                    "memoryRef": field["memoryRef"],
                    "memoryRevision": field.get("memoryRevision"),
                    "sourceSessionRef": source_ref,
                    "useKind": "accepted" if event_type == "memory.reference_accepted" else "prefill",
                    "eventRefs": [event_id],
                    "relationRefs": payload.get("relationRefs", []),
                }
            if event_type == "memory.reference_accepted" and memory_refs:
                accepted_by_source: dict[str, list[dict[str, Any]]] = {}
                for field in fields:
                    if not isinstance(field, dict) or field.get("memoryRef") not in memory_refs:
                        continue
                    memory_sources = sorted(set(memories.get(field["memoryRef"], {}).get("sourceSessionRefs", [])))
                    field_source = field.get("sourceSessionRef")
                    if field_source in source_refs and field_source in memory_sources:
                        source_ref = field_source
                    elif len(memory_sources) == 1 and memory_sources[0] in source_refs:
                        source_ref = memory_sources[0]
                    else:
                        continue
                    accepted_by_source.setdefault(source_ref, []).append(field)
                for source_ref, accepted_fields in accepted_by_source.items():
                    accepted_events.append({
                        "event": event, "targetSessionRef": target_ref,
                        "sourceSessionRefs": [source_ref],
                        "memoryRefs": sorted({field["memoryRef"] for field in accepted_fields}),
                        "fields": accepted_fields,
                    })
                for source_ref in source_refs:
                    if source_ref != target_ref and source_ref in sessions and source_ref not in accepted_by_source:
                        accepted_events.append({
                            "event": event, "targetSessionRef": target_ref,
                            "sourceSessionRefs": [source_ref], "memoryRefs": memory_refs,
                            "fields": fields, "unverifiedLineage": True,
                        })
        grouped: dict[tuple[str, str, Any], dict[str, Any]] = {}
        node_refs_by_source: dict[str, set[str]] = {}
        relation_refs_by_source: dict[str, set[str]] = {}
        for field in field_state.values():
            node = nodes_by_memory.get(field["memoryRef"])
            if node:
                source_refs_for_graph = node_refs_by_source.setdefault(field["sourceSessionRef"], set())
                source_refs_for_graph.add(node.get("entityRef") or node.get("candidateRef"))
            relation_refs_by_source.setdefault(field["sourceSessionRef"], set()).update(field["relationRefs"])
        for field in field_state.values():
            key = (field["sourceSessionRef"], field["memoryRef"], field["memoryRevision"])
            group = grouped.setdefault(key, {**field, "fieldIds": [], "eventRefs": [], "relationRefs": []})
            group["fieldIds"].append(field.get("fieldId"))
            group["eventRefs"].extend(field["eventRefs"])
            group["relationRefs"].extend(field["relationRefs"])
        for (source_ref, memory_ref, revision), group in grouped.items():
            node = nodes_by_memory.get(memory_ref)
            node_refs = []
            if node:
                node_refs.append({"kind": "entity" if node["kind"] == "entity" else "candidateEntity",
                                  ("entityRef" if node["kind"] == "entity" else "candidateRef"):
                                  node.get("entityRef") or node.get("candidateRef")})
            relation_refs = []
            available_refs = node_refs_by_source.get(source_ref, set())
            for relation_ref in relation_refs_by_source.get(source_ref, set()):
                relation = relations.get(relation_ref)
                if not relation:
                    continue
                endpoints = {value for key, value in relation.items()
                             if key in {"fromEntityRef", "fromCandidateRef", "toEntityRef", "toCandidateRef"}}
                if len(endpoints) == 2 and endpoints <= available_refs:
                    relation_refs.append(relation_ref)
            context_key = _hash([target_ref, source_ref, memory_ref, revision])
            contexts[target_ref].append({
                "contextRef": "context-" + context_key, "memoryRef": memory_ref,
                "memoryRevision": revision, "sourceSessionRef": source_ref,
                "eventRefs": sorted(set(group["eventRefs"])), "useKind": group["useKind"],
                "nodeRefs": node_refs, "relationRefs": sorted(relation_refs),
                "countsAsEntityOccurrence": False, "countsAsEntityEvidence": False,
            })
    for items in contexts.values():
        items.sort(key=lambda item: item["contextRef"])
    return contexts, accepted_events


def _accepted_is_valid(item: dict[str, Any], memories: dict[str, dict[str, Any]], connection,
                       account_id: int | None, *, user_id: str | None = None,
                       user_generation: str | None = None) -> bool:
    event = item["event"]
    payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
    target = payload.get("target") if isinstance(payload.get("target"), dict) else {}
    submission_id = target.get("submissionId")
    node_id = target.get("nodeInstanceId")
    if not _ref(submission_id) or not _ref(node_id):
        return False
    if account_id is None:
        if (not isinstance(user_id, str) or not user_id
                or not isinstance(user_generation, str) or not user_generation):
            return False
        owner_predicate = "i.student_account_id IS NULL AND i.receiver_user_id=? AND i.receiver_user_generation=?"
        owner_params = (user_id, user_generation)
    else:
        owner_predicate = "i.student_account_id=?"
        owner_params = (int(account_id),)
    row = connection.execute(
        f"""SELECT s.payload_snapshot, s.memory_fill_json, s.status, s.attempt_no,
                  n.attempt_no AS current_attempt_no, n.attempt_reset_no,
                  i.id AS flow_instance_id
           FROM node_submissions s
           JOIN node_instances n ON n.id=s.node_instance_id
           JOIN flow_instances i ON i.id=n.flow_instance_id
           WHERE s.id=? AND n.id=? AND {owner_predicate}""",
        (submission_id, node_id, *owner_params),
    ).fetchone()
    if (row is None or row["status"] in {"rejected", "deleted", "cancelled", "superseded"}
            or row["attempt_no"] != row["current_attempt_no"]
            or row["attempt_no"] <= row["attempt_reset_no"]
            or row["flow_instance_id"] != target.get("flowInstanceId")
            or row["attempt_no"] != target.get("attemptNo")):
        return False
    try:
        snapshot = json.loads(row["payload_snapshot"])
        fill = json.loads(row["memory_fill_json"])
    except (TypeError, json.JSONDecodeError):
        return False
    if not isinstance(snapshot, dict) or not isinstance(fill, dict):
        return False
    fields = item.get("fields", [])
    if not isinstance(fields, list) or not fields:
        return False
    file_metadata = fill.get("file") if isinstance(fill.get("file"), dict) else None
    uploaded_file = None
    if file_metadata is not None:
        if (not isinstance(target.get("fileSha256"), str)
                or target.get("fileSha256") != file_metadata.get("fileSha256")):
            return False
        if account_id is None:
            uploaded_file = connection.execute(
                """SELECT sha256 FROM receiver_uploaded_files
                   WHERE submission_id=? AND node_instance_id=?
                     AND receiver_user_id=? AND receiver_user_generation=?""",
                (submission_id, node_id, user_id, user_generation),
            ).fetchone()
        else:
            uploaded_file = connection.execute(
                """SELECT sha256 FROM student_uploaded_files
                   WHERE submission_id=? AND node_instance_id=? AND student_account_id=?""",
                (submission_id, node_id, int(account_id)),
            ).fetchone()
        if uploaded_file is None or uploaded_file["sha256"] != target.get("fileSha256"):
            return False

    for field in fields:
        if (not isinstance(field, dict) or not _ref(field.get("fieldId"))
                or not _ref(field.get("memoryRef")) or field.get("memoryRef") not in item["memoryRefs"]):
            return False
        line = fill.get(field["fieldId"])
        if not isinstance(line, dict) or line.get("memoryRef") is None:
            line = next((entry for entry in (file_metadata or {}).get("items", [])
                         if isinstance(entry, dict) and entry.get("fieldId") == field["fieldId"]), None)
        if not isinstance(line, dict) or line.get("memoryRef") not in item["memoryRefs"]:
            return False
        if (line.get("memoryRef") != field["memoryRef"]
                or line.get("memoryRevision", line.get("revision", 1)) != field.get("memoryRevision")
                or line.get("valueHash") != field.get("valueHash")):
            return False
        source_refs = line.get("sourceRefs", [])
        origin = field.get("sourceSessionRef")
        if (not isinstance(source_refs, list) or len(source_refs) != 1 or origin != source_refs[0]
                or origin not in item["sourceSessionRefs"]):
            return False
        answer_key = line.get("answerKey")
        if isinstance(answer_key, str) and answer_key in snapshot:
            value = snapshot[answer_key]
            if _draft_value_hash(value) != field.get("valueHash"):
                return False
        elif file_metadata is None or uploaded_file is None:
            return False
        record = memories.get(line.get("memoryRef"))
        if (record is None or record.get("version") != line.get("memoryRevision", record.get("version"))
                or record.get("version") != field.get("memoryRevision")):
            return False
    return True


def _layout_transition(use: float, pressure: bool, previous: str) -> str:
    if pressure and use >= 0.60 or pressure and previous == "colliding" and use >= 0.45:
        return "colliding"
    if use >= 0.60 or previous in {"associated", "colliding"} and use >= 0.55:
        return "associated"
    if use >= 0.25 or previous in {"approaching", "associated", "colliding"} and use >= 0.20:
        return "approaching"
    return "separated"


def _declared_dependency(first: dict[str, Any], second: dict[str, Any], connection) -> float | None:
    """Read only explicit cross-flow source bindings from published definitions."""
    first_version = (first.get("flow") or {}).get("flowVersionId")
    second_version = (second.get("flow") or {}).get("flowVersionId")
    if not _ref(first_version) or not _ref(second_version):
        return None
    rows = connection.execute(
        "SELECT id, config_snapshot FROM flow_versions WHERE id IN (?, ?)",
        (first_version, second_version),
    ).fetchall()
    if len(rows) != 2:
        return None
    try:
        snapshots = {str(row["id"]): json.loads(row["config_snapshot"]) for row in rows}
    except (TypeError, json.JSONDecodeError):
        return None
    for current_version, snapshot in snapshots.items():
        nodes = snapshot.get("nodes") if isinstance(snapshot, dict) else None
        if not isinstance(nodes, list):
            return None
        for node in nodes:
            if not isinstance(node, dict):
                continue
            mappings = []
            memory_fill = node.get("memoryFill")
            if isinstance(memory_fill, dict) and isinstance(memory_fill.get("fields"), list):
                mappings.extend(memory_fill["fields"])
            for field in node.get("infoFields", []) if isinstance(node.get("infoFields"), list) else []:
                if isinstance(field, dict) and isinstance(field.get("sourceForm"), dict):
                    mappings.append(field)
            for mapping in mappings:
                source = mapping.get("sourceForm") if isinstance(mapping, dict) else None
                if (isinstance(source, dict) and source.get("flowVersionId") in {first_version, second_version}
                        and source.get("flowVersionId") != current_version):
                    return 1.0
    return 0.0


def _replay_layout(groups: list[dict[str, Any]], evaluated: datetime, coverage: str) -> str:
    if coverage != "complete":
        return "unknown"

    timed_groups = []
    for group in groups:
        occurred_at = _parse_time(group["event"].get("occurredAt"))
        recorded_at = _parse_time(group["event"].get("recordedAt"))
        if occurred_at is not None and recorded_at is not None and occurred_at <= evaluated and recorded_at <= evaluated:
            timed_groups.append((recorded_at, group["eventRef"], occurred_at,
                                 float(group.get("weight", 0.25))))
    timed_groups.sort(key=lambda item: (item[0], item[1]))
    replay_start = max(evaluated - timedelta(days=180),
                       timed_groups[0][0] if timed_groups else evaluated)
    known = [item for item in timed_groups if item[0] <= replay_start]
    previous = "separated"

    def update(at: datetime, state: str) -> str:
        active = [item for item in known if item[2] <= at]
        contribution = sum(weight * 2 ** (-max(0.0, (at - occurred).total_seconds() / 86400) / 30)
                           for _recorded, _ref, occurred, weight in active)
        use = 1 - math.exp(-contribution / 2)
        recent = [item for item in active if at - timedelta(days=30) <= item[2] <= at]
        dates = {item[2].date() for item in recent}
        pressure = len(recent) >= 3 and len(dates) >= 2
        return _layout_transition(use, pressure, state)

    previous = update(replay_start, previous)
    checkpoints = set()
    checkpoint = datetime.combine(replay_start.date(), datetime.min.time(), UTC) + timedelta(days=1)
    while checkpoint <= evaluated:
        checkpoints.add(checkpoint)
        checkpoint += timedelta(days=1)
    event_times = {item[0] for item in timed_groups if item[0] > replay_start}
    for at in sorted(event_times | checkpoints | {evaluated}):
        for item in (entry for entry in timed_groups if entry[0] == at):
            if item in known:
                continue
            known.append(item)
            previous = update(at, previous)
        if at in checkpoints or at == evaluated:
            previous = update(at, previous)
    return previous


def _relatedness(sessions: dict[str, dict[str, Any]], nodes: dict[str, dict[str, Any]], accepted_events: list[dict[str, Any]],
                 memories: dict[str, dict[str, Any]], event_index: dict[str, dict[str, Any]], connection,
                 account_id: int | None, evaluated: datetime, *, user_id: str | None = None,
                 user_generation: str | None = None):
    canonical_by_session: dict[str, set[str]] = {ref: set() for ref in sessions}
    weights: dict[str, float] = {}
    taxonomy = taxonomy_snapshot()
    type_weights = {
        item["entityType"]: float(item["relatednessWeight"])
        for item in taxonomy["entityTypes"]
        if isinstance(item.get("entityType"), str)
        and isinstance(item.get("relatednessWeight"), (int, float))
    }
    for node in nodes.values():
        if node["kind"] != "entity":
            continue
        ref = node.get("entityRef")
        weights[ref] = type_weights.get(node.get("entityType"), 1.0)
        for session_ref in node.get("sourceSessionRefs", []):
            canonical_by_session.setdefault(session_ref, set()).add(ref)
    result: dict[tuple[str, str], dict[str, Any]] = {}
    groups: dict[tuple[str, str, str, str], dict[str, Any]] = {}
    invalid_pairs: set[tuple[str, str]] = set()
    accepted_event_statuses: dict[str, str] = {}
    for item in accepted_events:
        target = item["targetSessionRef"]
        event = item["event"]
        payload = event.get("payload") or {}
        target_info = payload.get("target") if isinstance(payload.get("target"), dict) else {}
        attempt = str(target_info.get("attemptNo", ""))
        for source in item["sourceSessionRefs"]:
            if source == target or source not in sessions:
                continue
            first, second = sorted((source, target))
            event_ref = item["event"].get("eventId")
            if item.get("pending"):
                invalid_pairs.add((first, second))
                if isinstance(event_ref, str):
                    accepted_event_statuses[event_ref] = "pending"
                continue
            if not _accepted_is_valid(
                    item, memories, connection, account_id=account_id,
                    user_id=user_id, user_generation=user_generation):
                invalid_pairs.add((first, second))
                if isinstance(event_ref, str):
                    accepted_event_statuses[event_ref] = "unverified"
                continue
            if isinstance(event_ref, str):
                accepted_event_statuses[event_ref] = "active"
            key = (first, second, attempt, str(target_info.get("submissionId", "")))
            group = groups.setdefault(key, {"source": source, "target": target, "event": event,
                                             "memoryRefs": set(item["memoryRefs"]),
                                             "eventRef": event.get("eventId")})
            group["memoryRefs"].update(item["memoryRefs"])
    by_pair: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for group in groups.values():
        first, second = sorted((group["source"], group["target"]))
        by_pair.setdefault((first, second), []).append(group)
    overlap_pairs: set[tuple[str, str]] = set()
    for entity_ref, weight in weights.items():
        if weight <= 0:
            continue
        members = sorted(session_ref for session_ref, refs in canonical_by_session.items()
                         if entity_ref in refs)
        for index, first in enumerate(members):
            overlap_pairs.update((first, second) for second in members[index + 1:])

    all_pairs = {
        (left, right)
        for index, left in enumerate(sorted(sessions))
        for right in sorted(sessions)[index + 1:]
    }
    session_pairs = all_pairs | overlap_pairs | set(by_pair) | invalid_pairs
    for pair in sorted(session_pairs):
        groups_for_pair = by_pair.get(pair, [])
        first, second = pair
        directional = {"sourceToTarget": 0, "targetToSource": 0}
        contributions = 0.0
        support_refs: list[str] = []
        time_coverage = "complete"
        for group in groups_for_pair:
            direction = "sourceToTarget" if group["source"] == first else "targetToSource"
            directional[direction] += 1
            support_refs.append(group["eventRef"])
            occurred_at = _parse_time(group["event"].get("occurredAt"))
            recorded_at = _parse_time(group["event"].get("recordedAt"))
            if occurred_at is None or recorded_at is None or occurred_at > evaluated or recorded_at > evaluated:
                time_coverage = "partial"
                continue
            weight_values = []
            for memory_ref in group["memoryRefs"]:
                record = memories.get(memory_ref)
                content = record.get("content") if isinstance(record, dict) else None
                if isinstance(content, dict) and content.get("category") == "entity":
                    weight_values.append(type_weights.get(content.get("entityType"), 0.25))
                elif isinstance(content, dict) and content.get("category") == "fact":
                    predicate = content.get("predicate")
                    weight_values.append(0.25 if predicate in {
                        "student_name", "student_id", "teacher_name", "teacher_id",
                    } else 1.0)
                else:
                    weight_values.append(0.25)
            weight = sum(weight_values) / len(weight_values) if weight_values else 0.25
            group["weight"] = weight
            age_days = (evaluated - occurred_at).total_seconds() / 86400
            contributions += weight * 2 ** (-age_days / 30)
        use = 1 - math.exp(-contributions / 2)
        accepted_count = len(groups_for_pair)
        left_set, right_set = canonical_by_session.get(first, set()), canonical_by_session.get(second, set())
        union = left_set | right_set
        union_weight = sum(weights.get(ref, 1.0) for ref in union)
        overlap = (sum(weights.get(ref, 1.0) for ref in left_set & right_set) / union_weight
                   if union_weight else 0.0)
        relatedness_coverage = "complete" if (
            sessions.get(first, {}).get("coverage") == "complete"
            and sessions.get(second, {}).get("coverage") == "complete"
        ) else "partial"
        declared_dependency = _declared_dependency(sessions[first], sessions[second], connection)
        if relatedness_coverage == "complete" and declared_dependency is not None:
            relatedness_status = "estimated"
            relatedness_score: float | None = round(0.8 * overlap + 0.2 * declared_dependency, 6)
            entity_overlap: float | None = round(overlap, 6)
        else:
            relatedness_status = "unknown"
            relatedness_score = None
            declared_dependency = declared_dependency if relatedness_coverage == "complete" else None
            entity_overlap = None
        use_coverage = "complete" if time_coverage == "complete" and relatedness_coverage == "complete" \
            and pair not in invalid_pairs else "partial"
        layout = _replay_layout(groups_for_pair, evaluated, use_coverage)
        result[pair] = {
            "relationRef": "session-relation-" + _hash(pair), "fromSessionRef": first, "toSessionRef": second,
            "contentRelatedness": {"status": relatedness_status, "score": relatedness_score,
                                    "components": {"entityOverlap": entity_overlap,
                                                   "relationOverlap": None,
                                                   "declaredDependency": declared_dependency},
                                    "evidenceRefs": [], "coverage": _coverage(relatedness_coverage)},
            "directionalUseCount": directional, "acceptedUseCount": accepted_count,
            "useStrength": round(use, 6), "policyVersion": POLICY_VERSION,
            "supportEventRefs": sorted(set(support_refs)), "evaluatedAt": evaluated.isoformat(),
            "coverage": _coverage(use_coverage), "layoutState": layout,
        }
    return result, accepted_event_statuses


def _build_projection(account_id: int | None, *, as_of: datetime | None = None, unified_session=None):
    evaluated = as_of or datetime.now(UTC)
    evaluated_text = evaluated.isoformat()
    tx = current_state()
    with get_connection() as connection:
        connection.execute("BEGIN")
        if unified_session is not None:
            from fastapi import HTTPException

            from app.repositories.users import resolve_mapping
            from app.services.user_identity import recheck_user_session

            identity = unified_session["subjectKey"]
            try:
                recheck_user_session(connection, unified_session)
                resolve_mapping(unified_session["userId"], unified_session["userGeneration"], identity)
            except HTTPException as exc:
                raise GraphProjectionError("session_required", exc.status_code) from exc
            except StateConflict as exc:
                raise GraphProjectionError("snapshot_refresh_required", 409) from exc
            account_id = unified_session["accountId"] if unified_session["accountType"] == "student" else None
        else:
            identity = subject_key("student", account_id, connection)
        canonical_user_id = unified_session.get("userId") if unified_session is not None else None
        canonical_user_generation = unified_session.get("userGeneration") if unified_session is not None else None
        if tx.get(f"subjects/{identity}/profile", {}).get("enabled", True) is False:
            raise GraphProjectionError("memory_disabled", 403)
        prefix = f"subjects/{identity}/memories/"
        memory_rows = []
        memories: dict[str, dict[str, Any]] = {}
        for key, row in tx.scan(prefix):
            ref = _memory_ref_from_key(key)
            if not isinstance(row, dict) or row.get("status") not in _ACTIVE_MEMORY_STATUSES:
                continue
            if row.get("validUntil") and (_parse_time(row["validUntil"]) or datetime.max.replace(tzinfo=UTC)) <= datetime.now(UTC):
                continue
            row = copy.deepcopy(row)
            row["memoryRef"] = ref
            memories[ref] = row
            memory_rows.append(row)
        sessions = _load_sessions(
            account_id, identity, memory_rows, connection,
            user_id=canonical_user_id, user_generation=canonical_user_generation,
        )
        for ref, row in tuple(memories.items()):
            if (row.get("sourceType") == "unified_task_extraction"
                    and not set(row.get("sourceSessionRefs", ())) <= sessions.keys()):
                del memories[ref]
        event_index = _event_index(sessions)
        graph_events = []
        for _key, event in tx.scan(f"subjects/{identity}/memoryAgent/graphEvents/"):
            if (isinstance(event, dict) and event.get("sessionRef") in sessions
                    and event.get("eventType") in _GRAPH_EVENT_TYPES and _ref(event.get("eventId"))):
                event_index[event["eventId"]] = {"event": event, "sessionRef": event["sessionRef"]}
                graph_events.append(event)
        graph_memory_refs: set[str] = set()
        graph_coverage_partial = False
        graph_partial_sessions: set[str] = set()
        evidence_spans: dict[str, dict[str, Any]] = {}
        verified_evidence: dict[tuple, dict[str, dict[str, Any]] | None] = {}
        source_read_cache: dict = {}
        for ref, row in memories.items():
            content = row.get("content") if isinstance(row.get("content"), dict) else {}
            graph = row.get("entityGraph")
            if content.get("category") not in {"entity", "fact"} or not isinstance(graph, dict):
                continue
            verified = _graph_evidence(
                row, account_id, identity, sessions, connection=connection,
                verified_cache=verified_evidence, source_read_cache=source_read_cache,
                user_id=canonical_user_id, user_generation=canonical_user_generation,
            )
            if verified is None:
                graph_coverage_partial = True
                graph_partial_sessions.update(_source_sessions(row))
                continue
            graph_memory_refs.add(ref)
            event_index.update(verified)
            for span in row["entityGraph"].get("evidenceSpans", []):
                if isinstance(span, dict):
                    evidence_spans[_evidence_ref(span)] = span
        nodes_by_memory: dict[str, dict[str, Any]] = {}
        nodes_by_ref: dict[str, dict[str, Any]] = {}
        attributes: dict[str, list[dict[str, Any]]] = {}
        for ref, row in memories.items():
            if ref not in graph_memory_refs:
                continue
            node = _node_item(ref, row, event_index)
            if node:
                nodes_by_memory[ref] = node
                nodes_by_ref[node.get("entityRef") or node.get("candidateRef")] = node
        for ref, row in memories.items():
            if ref not in graph_memory_refs:
                continue
            content = row.get("content") if isinstance(row.get("content"), dict) else {}
            if content.get("category") != "fact":
                continue
            subject_ref = content.get("subjectMemoryRef")
            subject_node = nodes_by_memory.get(subject_ref)
            if not subject_node:
                continue
            attribute = {
                "attributeRef": "attribute-" + _hash([ref, row.get("version")]), "memoryRef": ref,
                "revision": int(row.get("version", 1)), "predicate": content.get("predicate"),
                "value": content.get("value"), "qualifiers": content.get("qualifiers", {}),
                "status": row.get("status"), "evidenceRefs": _record_evidence_refs(row),
            }
            key = subject_node.get("entityRef") or subject_node.get("candidateRef")
            attributes.setdefault(key, []).append(attribute)
        relations: dict[str, dict[str, Any]] = {}
        for key, relation in tx.scan(f"subjects/{identity}/memoryAgent/relations/"):
            if not isinstance(relation, dict) or relation.get("status") in {"deleted", "invalidated"}:
                continue
            relation_graph = relation.get("entityGraph")
            if not isinstance(relation_graph, dict):
                continue
            relation_record = {**relation, "sourceSessionRefs": relation_graph.get("sourceSessionRefs", []),
                               "entityGraph": relation_graph}
            if _graph_evidence(
                    relation_record, account_id, identity, sessions, connection=connection,
                    verified_cache=verified_evidence, source_read_cache=source_read_cache,
                    verify_memory_digests=False, user_id=canonical_user_id,
                    user_generation=canonical_user_generation) is None:
                graph_coverage_partial = True
                graph_partial_sessions.update(_source_sessions(relation_record))
                continue
            for span in relation_graph.get("evidenceSpans", []):
                if isinstance(span, dict):
                    evidence_spans[_evidence_ref(span)] = span
            item = _relation_item(_memory_ref_from_key(key), relation, nodes_by_memory, event_index)
            if item:
                relations[item["relationRef"]] = item
        evidence_details = {
            ref: detail for ref, span in evidence_spans.items()
            if (detail := _evidence_detail(span, event_index)) is not None
        }
        evidence_refs_by_event: dict[str, list[str]] = {}
        for ref, detail in evidence_details.items():
            evidence_refs_by_event.setdefault(detail["sourceEventRef"], []).append(ref)
        for refs in evidence_refs_by_event.values():
            refs.sort()
        contexts, accepted = _context_refs(sessions, memories, nodes_by_memory, relations, event_index)
        if canonical_user_id is not None and canonical_user_generation is not None:
            sql_pending = connection.execute(
                """SELECT event_id, flow_instance_id, event_type, occurred_at, created_at, payload_json
                   FROM memory_flow_event_outbox
                   WHERE status='pending' AND user_id=? AND user_generation=?""",
                (canonical_user_id, canonical_user_generation),
            ).fetchall()
        else:
            sql_pending = connection.execute(
                """SELECT event_id, flow_instance_id, event_type, occurred_at, created_at, payload_json
                   FROM memory_flow_event_outbox WHERE student_account_id=? AND status='pending'""",
                (account_id,),
            ).fetchall()
        pending_flow_ids = {row["flow_instance_id"] for row in sql_pending}
        sql_graph_revision = None if canonical_user_id is not None else connection.execute(
            "SELECT graph_revision FROM student_memory_graph_revisions WHERE student_account_id=?",
            (account_id,),
        ).fetchone()
        owner_graph_pending = [
            (key, row) for key, row in tx.scan("memorySessions/flowOutbox/graph/")
            if isinstance(row, dict) and row.get("subjectKey") == identity
        ]
        pending_session_refs = {
            ref for ref, session in sessions.items()
            if (session.get("flow") or {}).get("flowInstanceId") in pending_flow_ids
        }
        pending_session_refs.update(
            row.get("sessionRef") for _key, row in owner_graph_pending
            if _ref(row.get("sessionRef"))
        )
        target_sessions_by_flow = {
            session.get("flow", {}).get("flowInstanceId"): session_ref
            for session_ref, session in sessions.items()
            if (session.get("flow") or {}).get("flowInstanceId")
        }
        pending_event_refs: set[str] = set()
        for row in sql_pending:
            if row["event_type"] != "memory.reference_accepted":
                continue
            target_ref = target_sessions_by_flow.get(row["flow_instance_id"])
            try:
                payload = json.loads(row["payload_json"])
            except (TypeError, json.JSONDecodeError):
                continue
            if target_ref is None or not isinstance(payload, dict):
                continue
            pending_event_refs.add(row["event_id"])
            pending_item = {"eventId": row["event_id"], "eventType": row["event_type"],
                            "occurredAt": row["occurred_at"], "recordedAt": row["created_at"],
                            "payload": payload}
            for source_ref in payload.get("sourceSessionRefs", []):
                if _ref(source_ref) and source_ref != target_ref:
                    accepted.append({"event": pending_item, "targetSessionRef": target_ref,
                                     "sourceSessionRefs": [source_ref],
                                     "memoryRefs": payload.get("memoryRefs", []),
                                     "fields": payload.get("fields", []), "pending": True})
        for _key, pending in owner_graph_pending:
            if (pending.get("eventType") != "memory.reference_accepted"
                    or pending.get("operationId") in pending_event_refs):
                continue
            target_ref = pending.get("sessionRef")
            payload = pending.get("payload")
            if not _ref(target_ref) or not isinstance(payload, dict):
                continue
            event_ref = pending.get("operationId")
            pending_event_refs.add(event_ref)
            pending_item = {"eventId": event_ref, "eventType": pending["eventType"],
                            "occurredAt": pending.get("occurredAt"),
                            "recordedAt": pending.get("occurredAt"), "payload": payload}
            for source_ref in payload.get("sourceSessionRefs", []):
                if _ref(source_ref) and source_ref != target_ref:
                    accepted.append({"event": pending_item, "targetSessionRef": target_ref,
                                     "sourceSessionRefs": [source_ref],
                                     "memoryRefs": payload.get("memoryRefs", []),
                                     "fields": payload.get("fields", []), "pending": True})
        graph_partial_sessions.update(pending_session_refs)
        for session_ref in graph_partial_sessions:
            if session_ref in sessions:
                sessions[session_ref]["coverage"] = "partial"

        session_graphs: dict[str, dict[str, Any]] = {}
        for session_ref, session in sessions.items():
            session_graphs[session_ref] = {"sessionRef": session_ref, "entityRefs": [], "candidateRefs": [],
                "relationRefs": [], "contextRefs": [], "sessionWatermark": session["watermark"],
                "coverage": _coverage(session["coverage"], ["session_jsonl"] +
                                       (["memory_owner", "sql_outbox"] if session_ref in graph_partial_sessions else [])),
                "taxonomyVersion": taxonomy_snapshot()["taxonomyVersion"], "projectionRevision": ""}
        for node in nodes_by_memory.values():
            for session_ref in node.get("sourceSessionRefs", []):
                graph = session_graphs.setdefault(session_ref, {"sessionRef": session_ref, "entityRefs": [], "candidateRefs": [],
                    "relationRefs": [], "contextRefs": [], "sessionWatermark": 0, "coverage": _coverage("partial", ["memory_owner"]),
                    "taxonomyVersion": taxonomy_snapshot()["taxonomyVersion"], "projectionRevision": ""})
                field = "entityRefs" if node["kind"] == "entity" else "candidateRefs"
                ref = node.get("entityRef") or node.get("candidateRef")
                if ref not in graph[field]:
                    graph[field].append(ref)
        for relation in relations.values():
            for session_ref in _relation_source_sessions(relation):
                graph = session_graphs.setdefault(session_ref, {"sessionRef": session_ref, "entityRefs": [], "candidateRefs": [],
                    "relationRefs": [], "contextRefs": [], "sessionWatermark": 0, "coverage": _coverage("partial", ["memory_owner"]),
                    "taxonomyVersion": taxonomy_snapshot()["taxonomyVersion"], "projectionRevision": ""})
                if relation["relationRef"] not in graph["relationRefs"]:
                    graph["relationRefs"].append(relation["relationRef"])
        for session_ref, items in contexts.items():
            if session_ref not in session_graphs:
                session_graphs[session_ref] = {"sessionRef": session_ref, "entityRefs": [], "candidateRefs": [],
                    "relationRefs": [], "contextRefs": [], "sessionWatermark": sessions[session_ref]["watermark"],
                    "coverage": _coverage("partial", ["session_jsonl"]), "taxonomyVersion": taxonomy_snapshot()["taxonomyVersion"],
                    "projectionRevision": ""}
            session_graphs[session_ref]["contextRefs"] = items
        for graph in session_graphs.values():
            for key in ("entityRefs", "candidateRefs", "relationRefs"):
                graph[key] = sorted(set(graph[key]))
            graph["projectionRevision"] = _hash({key: graph[key] for key in ("entityRefs", "candidateRefs", "relationRefs", "contextRefs")})
        node_values = sorted(nodes_by_ref.values(), key=lambda item: (item["kind"], item.get("entityRef") or item.get("candidateRef")))
        session_relations, accepted_event_statuses = _relatedness(
            sessions, nodes_by_ref, accepted, memories, event_index, connection, account_id, evaluated,
            user_id=canonical_user_id, user_generation=canonical_user_generation)
        stats = _empty_stats()
        stats["sessionCount"] = len(session_graphs)
        stats["entityCount"] = sum(1 for node in node_values if node["kind"] == "entity")
        stats["candidateEntityCount"] = sum(1 for node in node_values if node["kind"] == "candidateEntity")
        stats["relationCount"] = sum(1 for item in relations.values() if item["relationStatus"] == "confirmed")
        stats["candidateRelationCount"] = sum(1 for item in relations.values() if item["relationStatus"] == "candidate")
        stats["contextReferenceCount"] = sum(len(items) for items in contexts.values())
        coverage_status = "partial" if (sql_pending or owner_graph_pending or graph_coverage_partial
                          or any(item["coverage"] != "complete" for item in sessions.values())) else "complete"
        if canonical_user_id is not None and canonical_user_generation is not None:
            submission_rows = connection.execute(
                """SELECT s.id,s.status,s.attempt_no,s.payload_snapshot,s.memory_fill_json,s.submitted_at,
                          n.attempt_no AS current_attempt_no,n.attempt_reset_no,i.id AS flow_instance_id
                   FROM node_submissions s JOIN node_instances n ON n.id=s.node_instance_id
                   JOIN flow_instances i ON i.id=n.flow_instance_id
                   WHERE i.receiver_user_id=? AND i.receiver_user_generation=? ORDER BY s.id""",
                (canonical_user_id, canonical_user_generation),
            ).fetchall()
        else:
            submission_rows = connection.execute(
                """SELECT s.id,s.status,s.attempt_no,s.payload_snapshot,s.memory_fill_json,s.submitted_at,
                          n.attempt_no AS current_attempt_no,n.attempt_reset_no,i.id AS flow_instance_id
                   FROM node_submissions s JOIN node_instances n ON n.id=s.node_instance_id
                   JOIN flow_instances i ON i.id=n.flow_instance_id
                   WHERE i.student_account_id=? ORDER BY s.id""",
                (account_id,),
            ).fetchall()
        source_state = {
            "identity": identity, "taxonomyHash": taxonomy_snapshot()["taxonomyHash"],
            "policyVersion": POLICY_VERSION,
            "memoryRevision": tx.get(f"subjects/{identity}/contentRendering/memoryRevision", 0),
            "graphSourceRevision": tx.get(f"subjects/{identity}/contentRendering/graphSourceRevision", 0),
            "privacyFenceRevision": tx.get(f"subjects/{identity}/contentRendering/privacyFenceRevision", 0),
            "sqlGraphRevision": int(sql_graph_revision["graph_revision"]) if sql_graph_revision else 0,
            "memories": [(ref, row.get("version"), _hash(row)) for ref, row in sorted(memories.items())],
            "relations": [(ref, row.get("version"), _hash(row)) for ref, row in sorted(relations.items())],
            "sessions": [(ref, item.get("sessionHash"), item.get("watermark")) for ref, item in sorted(sessions.items())],
            "graphEvents": sorted(_hash(event) for event in graph_events),
            "pendingSql": [row["event_id"] for row in sql_pending],
            "pendingOwnerGraph": [key for key, _row in owner_graph_pending],
            "submissions": [_hash(dict(row)) for row in submission_rows],
        }
        source_state_hash = _hash(source_state)
        projection = {
            "asOf": evaluated_text, "sourceStateHash": source_state_hash,
            "taxonomyVersion": taxonomy_snapshot()["taxonomyVersion"],
            "taxonomyHash": taxonomy_snapshot()["taxonomyHash"], "coverage": _coverage(coverage_status, ["memory_owner", "session_jsonl", "sql_outbox"]),
            "stats": stats, "nodes": {key: value for key, value in ((node.get("entityRef") or node.get("candidateRef"), node) for node in node_values)},
            "relations": relations, "memories": memories, "attributes": attributes, "sessions": sessions,
            "sessionGraphs": session_graphs, "sessionRelations": session_relations, "events": event_index,
            "evidenceDetails": evidence_details, "evidenceRefsByEvent": evidence_refs_by_event,
            "acceptedEventStatuses": accepted_event_statuses,
        }
        return projection


def _verify_snapshot(projection: dict[str, Any], snapshot_id: str | None, required: bool):
    if required and not isinstance(snapshot_id, str):
        raise GraphProjectionError("snapshot_required", 400)
    if snapshot_id is not None and snapshot_id != projection["snapshotId"]:
        raise GraphProjectionError("snapshot_refresh_required", 409)


def _cursor(snapshot_id: str, identity: str, action: str, offset: int, filter_value: Any) -> str:
    payload = {"snapshot": snapshot_id, "identity": identity, "action": action, "offset": offset,
               "filter": _hash(filter_value), "expires": (datetime.now(UTC) + timedelta(minutes=15)).isoformat()}
    body = base64.urlsafe_b64encode(_json(payload).encode()).decode().rstrip("=")
    return body + "." + hmac.new(_token_key(identity, "cursor"), body.encode(), hashlib.sha256).hexdigest()


def _offset(cursor: str | None, snapshot_id: str, identity: str, action: str, filter_value: Any) -> int:
    if cursor is None:
        return 0
    try:
        body, signature = cursor.split(".")
        expected = hmac.new(_token_key(identity, "cursor"), body.encode(), hashlib.sha256).hexdigest()
        payload = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
        if not hmac.compare_digest(signature, expected) or payload.get("snapshot") != snapshot_id \
                or payload.get("identity") != identity or payload.get("action") != action \
                or payload.get("filter") != _hash(filter_value) or _parse_time(payload.get("expires")) <= datetime.now(UTC):
            raise ValueError
        offset = payload.get("offset")
        if type(offset) is not int or offset < 0:
            raise ValueError
        return offset
    except (ValueError, TypeError, KeyError, json.JSONDecodeError):
        raise GraphProjectionError("stale_cursor", 409)


def _envelope(projection: dict[str, Any], data: dict[str, Any], *, next_cursor: str | None = None):
    value = {"schemaVersion": 1, "snapshotId": projection["snapshotId"], "asOf": projection["asOf"],
             "taxonomyVersion": projection["taxonomyVersion"], "coverage": projection["coverage"],
             "stats": projection["stats"], "data": data, "nextCursor": next_cursor}
    return value


def _page_rows(rows: list[Any], *, projection: dict[str, Any], identity: str, action: str,
               cursor: str | None, limit: int, filters: dict[str, Any]) -> tuple[list[Any], str | None]:
    bound_filters = {**filters, "limit": limit}
    offset = _offset(cursor, projection["snapshotId"], identity, action, bound_filters) if cursor else 0
    page = rows[offset:offset + limit]
    next_cursor = None
    if offset + len(page) < len(rows):
        next_cursor = _cursor(projection["snapshotId"], identity, action,
                              offset + len(page), bound_filters)
    return page, next_cursor


def _session_summary(session_ref: str, projection: dict[str, Any]) -> dict[str, Any]:
    graph = projection["sessionGraphs"].get(session_ref) or {"entityRefs": [], "candidateRefs": [], "relationRefs": [], "contextRefs": [], "sessionWatermark": 0, "coverage": _coverage("partial")}
    session = projection["sessions"].get(session_ref) or {}
    relations = [projection["relations"][ref] for ref in graph["relationRefs"] if ref in projection["relations"]]
    last_event = max((_parse_time(e.get("occurredAt")) for e in session.get("events", []) if _parse_time(e.get("occurredAt"))), default=None)
    return {
        "sessionRef": session_ref, "sessionType": session.get("meta", {}).get("sessionType", "unknown"),
        "displayName": session.get("flowName") or session.get("meta", {}).get("sessionType", "Session"),
        "status": session.get("status", "unknown"), "sessionWatermark": graph.get("sessionWatermark", 0),
        "coverage": graph.get("coverage", _coverage("partial")),
        "entityCount": len(graph.get("entityRefs", [])), "candidateEntityCount": len(graph.get("candidateRefs", [])),
        "relationCount": sum(1 for item in relations if item.get("relationStatus") == "confirmed"),
        "candidateRelationCount": sum(1 for item in relations if item.get("relationStatus") == "candidate"),
        "contextReferenceCount": len(graph.get("contextRefs", [])), "lastEventAt": last_event.isoformat() if last_event else None,
        "eventCount": len(session.get("events", [])),
    }


def _node_relations(ref: str, projection: dict[str, Any]) -> list[dict[str, Any]]:
    output = []
    for relation in projection["relations"].values():
        endpoints = [value for key, value in relation.items() if key in {"fromEntityRef", "fromCandidateRef", "toEntityRef", "toCandidateRef"}]
        if ref in endpoints:
            output.append(relation)
    return sorted(output, key=lambda item: item["relationRef"])


def _node_detail(ref: str, projection: dict[str, Any], candidate: bool) -> dict[str, Any]:
    node = projection["nodes"].get(ref)
    if node is None or (candidate and node["kind"] != "candidateEntity") or (not candidate and node["kind"] != "entity"):
        raise GraphProjectionError("resource_not_found", 404)
    relations = _node_relations(ref, projection)
    confirmed_neighbors = set()
    candidate_neighbors = set()
    for relation in relations:
        relation_neighbors = set()
        for key in ("fromEntityRef", "fromCandidateRef", "toEntityRef", "toCandidateRef"):
            value = relation.get(key)
            if value and value != ref:
                relation_neighbors.add(value)
        if relation["relationStatus"] == "confirmed":
            confirmed_neighbors.update(relation_neighbors)
        else:
            candidate_neighbors.update(relation_neighbors)
    detail = copy.deepcopy(node)
    detail.pop("memoryRef", None)
    return {"node": detail, "attributes": projection["attributes"].get(ref, []), "evidenceRefs": node.get("evidenceRefs", []),
            "neighborSummary": {"confirmedNeighborCount": len(confirmed_neighbors),
                                "candidateNeighborCount": len(candidate_neighbors),
                                "candidateEdgeCount": sum(1 for item in relations if item["relationStatus"] == "candidate")}}


def _activity(projection: dict[str, Any], session_ref: str | None):
    rows = []
    for source_ref, item in projection["events"].items():
        event = item["event"]
        if event.get("eventType") not in _GRAPH_EVENT_TYPES:
            continue
        if session_ref and item["sessionRef"] != session_ref:
            continue
        payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
        evidence_refs = set()
        for source_event_ref in payload.get("evidenceRefs", []):
            if _ref(source_event_ref):
                evidence_refs.update(projection.get("evidenceRefsByEvent", {}).get(source_event_ref, []))
                if source_event_ref in projection.get("evidenceDetails", {}):
                    evidence_refs.add(source_event_ref)
        for memory_ref in payload.get("memoryRefs", []):
            record = projection.get("memories", {}).get(memory_ref)
            if record:
                evidence_refs.update(_record_evidence_refs(record))
        accepted = event.get("eventType") == "memory.reference_accepted"
        status = projection.get("acceptedEventStatuses", {}).get(source_ref, "unverified") if accepted else "active"
        rows.append({"eventRef": source_ref, "eventType": event.get("eventType"), "sessionRef": item["sessionRef"],
                     "occurredAt": event.get("occurredAt"), "recordedAt": event.get("recordedAt"), "actor": event.get("actor"),
                     "status": status, "memoryRefs": payload.get("memoryRefs", []),
                     "sourceSessionRefs": payload.get("sourceSessionRefs", []), "target": payload.get("target"),
                     "evidenceRefs": sorted(evidence_refs),
                     "countsAsAcceptedUse": accepted and status == "active"})
    return sorted(rows, key=lambda row: (row.get("recordedAt") or "", row["eventRef"]), reverse=True)


def _graph_revision_stamp(account_id: int, identity: str, connection) -> dict[str, Any]:
    try:
        if subject_key("student", account_id, connection) != identity:
            raise GraphProjectionError("snapshot_refresh_required", 409)
    except ValueError as exc:
        raise GraphProjectionError("snapshot_refresh_required", 409) from exc
    tx = current_state()
    if tx.get(f"subjects/{identity}/profile", {}).get("enabled", True) is False:
        raise GraphProjectionError("memory_disabled", 403)
    owner_source = int(tx.get(f"subjects/{identity}/contentRendering/graphSourceRevision", 0))
    owner_privacy = int(tx.get(f"subjects/{identity}/contentRendering/privacyFenceRevision", 0))
    row = connection.execute(
        "SELECT graph_revision, privacy_fence_revision FROM student_memory_graph_revisions WHERE student_account_id=?",
        (int(account_id),),
    ).fetchone()
    sql_source = int(row["graph_revision"]) if row else 0
    sql_privacy = int(row["privacy_fence_revision"]) if row else 0
    return {
        "ownerSourceRevision": owner_source,
        "ownerPrivacyFenceRevision": owner_privacy,
        "sqlSourceRevision": sql_source,
        "sqlPrivacyFenceRevision": sql_privacy,
        "privacyFenceRevision": f"{owner_privacy}:{sql_privacy}",
    }


def _bootstrap_data(projection: dict[str, Any]) -> dict[str, Any]:
    sessions = []
    context_sessions: dict[str, list[str]] = {}
    for session_ref, graph in projection["sessionGraphs"].items():
        for context in graph.get("contextRefs", []):
            for node_ref in context.get("nodeRefs", []):
                ref = node_ref.get("entityRef") or node_ref.get("candidateRef")
                if _ref(ref):
                    context_sessions.setdefault(ref, []).append(session_ref)
        summary = _session_summary(session_ref, projection)
        summary["graphNodeCount"] = len(set(graph.get("entityRefs", [])
                                                  + graph.get("candidateRefs", [])
                                                  + [node_ref.get("entityRef") or node_ref.get("candidateRef")
                                                     for context in graph.get("contextRefs", [])
                                                     for node_ref in context.get("nodeRefs", [])]))
        sessions.append(summary)
    nodes = []
    for node in projection["nodes"].values():
        ref = node.get("entityRef") or node.get("candidateRef")
        nodes.append({**node, "contextSessionRefs": sorted(set(context_sessions.get(ref, [])))})
    return {
        "sessions": sorted(sessions, key=lambda item: item["sessionRef"]),
        "sessionRelations": [projection["sessionRelations"][key]
                             for key in sorted(projection["sessionRelations"])],
        "nodes": nodes,
        "relations": list(projection["relations"].values()),
        "activity": _activity(projection, None)[:20],
    }


def _bootstrap_response(projection: dict[str, Any], stamp: dict[str, Any], *, status: str) -> dict[str, Any]:
    refresh_at = datetime.now(UTC) + timedelta(seconds=30)
    valid_until = [_parse_time(row.get("validUntil")) for row in projection["memories"].values()
                   if isinstance(row, dict) and row.get("validUntil")]
    refresh_deadlines = [value for value in valid_until if value is not None and value > datetime.now(UTC)]
    if refresh_deadlines:
        refresh_at = min(refresh_at, min(refresh_deadlines))
    manifest = {
        "snapshotId": projection["snapshotId"],
        "asOf": projection["asOf"],
        "sourceStateHash": projection["sourceStateHash"],
        "sourceRevision": stamp,
        "sourceWatermarks": {ref: item.get("watermark", 0)
                              for ref, item in sorted(projection["sessions"].items())},
        "taxonomyHash": projection["taxonomyHash"],
        "policyVersion": POLICY_VERSION,
        "coverage": projection["coverage"],
        "stats": projection["stats"],
        "builtAt": datetime.now(UTC).isoformat(),
        "refreshAfter": refresh_at.isoformat(),
        "requiresLiveSourceValidation": any(
            item.get("meta", {}).get("sessionType") not in {"moyin_flow_task", "stubuddy_chat"}
            for item in projection["sessions"].values()
        ),
    }
    return {
        "schemaVersion": 1,
        "status": status,
        "snapshotId": manifest["snapshotId"],
        "asOf": manifest["asOf"],
        "builtFromRevision": manifest["sourceStateHash"],
        "sourceRevision": stamp,
        "privacyFenceRevision": stamp["privacyFenceRevision"],
        "taxonomyHash": manifest["taxonomyHash"],
        "policyVersion": POLICY_VERSION,
        "coverage": projection["coverage"],
        "stats": projection["stats"],
        "data": _bootstrap_data(projection),
        "_manifest": manifest,
    }


def _cached_bootstrap(cache: dict[str, Any], stamp: dict[str, Any], *, status: str) -> dict[str, Any]:
    manifest = cache["manifest"]
    return {
        "schemaVersion": 1,
        "status": status,
        "snapshotId": manifest["snapshotId"],
        "asOf": manifest["asOf"],
        "builtFromRevision": manifest["sourceStateHash"],
        "sourceRevision": manifest["sourceRevision"],
        "privacyFenceRevision": manifest["sourceRevision"]["privacyFenceRevision"],
        "taxonomyHash": manifest["taxonomyHash"],
        "policyVersion": manifest["policyVersion"],
        "coverage": manifest["coverage"],
        "stats": manifest["stats"],
        "data": cache["data"],
        "currentSourceRevision": stamp,
    }


def _same_source_revision(left: dict[str, Any], right: dict[str, Any]) -> bool:
    if not isinstance(left, dict) or not isinstance(right, dict):
        return False
    return all(left.get(key) == right.get(key) for key in (
        "ownerSourceRevision", "sqlSourceRevision", "ownerPrivacyFenceRevision",
        "sqlPrivacyFenceRevision", "privacyFenceRevision",
    ))


def _queue_graph_projection_dirty(tx, subject: str, stamp: dict[str, Any]) -> bool:
    subject_hash = hashlib.sha256(subject.encode()).hexdigest()
    dirty_key = "memoryGraphProjection/dirty/" + subject_hash
    previous = tx.get(dirty_key, {})
    if (isinstance(previous, dict)
            and previous.get("sourceRevision") == stamp["ownerSourceRevision"]
            and previous.get("privacyFenceRevision") == stamp["ownerPrivacyFenceRevision"]):
        return False
    tx.put(dirty_key, {
        "subjectKey": subject,
        "sourceRevision": stamp["ownerSourceRevision"],
        "privacyFenceRevision": stamp["ownerPrivacyFenceRevision"],
        "attempts": int(previous.get("attempts", 0)) if isinstance(previous, dict) else 0,
        "nextAttemptAt": datetime.now(UTC).isoformat(),
        "lease": None,
    })
    return True


@command(read_only=True)
def read_graph_bootstrap(account_id: int, force_refresh: bool = False) -> dict[str, Any]:
    """Read one bounded graph response from a private rebuildable snapshot."""
    from app.repositories.student_memory_graph_cache import publish_snapshot, read_snapshot

    if type(account_id) is not int or account_id < 1:
        raise GraphProjectionError("invalid_request", 400)
    with get_connection() as connection:
        identity = subject_key("student", int(account_id), connection)
        try:
            cached = read_snapshot(identity)
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            cached = None

        # SQLite writers can commit while the owner reads the JSON file.
        stamp = _graph_revision_stamp(account_id, identity, connection)

        if cached and not force_refresh:
            manifest = cached["manifest"]
            cached_revision = manifest.get("sourceRevision", {})
            privacy_matches = (isinstance(cached_revision, dict)
                               and cached_revision.get("privacyFenceRevision") == stamp["privacyFenceRevision"])
            taxonomy_matches = manifest.get("taxonomyHash") == taxonomy_snapshot()["taxonomyHash"]
            policy_matches = manifest.get("policyVersion") == POLICY_VERSION
            refresh_after = _parse_time(manifest.get("refreshAfter"))
            refresh_due = refresh_after is None or refresh_after <= datetime.now(UTC)
            live_validation = manifest.get("requiresLiveSourceValidation", True)
            if privacy_matches and taxonomy_matches and policy_matches and not refresh_due and not live_validation:
                if _same_source_revision(cached_revision, stamp):
                    return _cached_bootstrap(cached, stamp, status="ready")
                # Additive sources may be displayed while the worker prepares the next file.
                return _cached_bootstrap(cached, stamp, status="stale")

        for attempt in range(2):
            build_stamp = _graph_revision_stamp(account_id, identity, connection)
            projection = _build_projection(account_id)
            projection["snapshotId"] = _snapshot_token(
                projection["sourceStateHash"], identity, projection["asOf"])
            built = _bootstrap_response(projection, build_stamp, status="ready")
            after = _graph_revision_stamp(account_id, identity, connection)
            if _same_source_revision(build_stamp, after):
                built["sourceRevision"] = after
                built["_manifest"]["sourceRevision"] = after
                publish_snapshot(identity, built["_manifest"], built["data"])
                built.pop("_manifest", None)
                return built
            if build_stamp["privacyFenceRevision"] != after["privacyFenceRevision"]:
                if attempt == 0:
                    continue
                raise GraphProjectionError("snapshot_refresh_required", 409)
            built["status"] = "stale"
            built["currentSourceRevision"] = after
            built.pop("_manifest", None)
            return built
        raise GraphProjectionError("snapshot_refresh_required", 409)


@command(read_only=True)
def read_graph_bootstrap_user(user_id: str, user_generation: str) -> dict[str, Any]:
    """Build a graph bootstrap for a canonical user without a legacy FK."""
    if not isinstance(user_id, str) or not user_id or not isinstance(user_generation, str) or not user_generation:
        raise GraphProjectionError("session_required", 409)
    with get_connection() as connection:
        rows = connection.execute(
            """SELECT 'student' AS account_type,id FROM student_accounts
               WHERE user_id=? AND user_generation=? AND status='active' AND account_kind='normal'
               UNION ALL SELECT 'teacher' AS account_type,id FROM teacher_accounts
               WHERE user_id=? AND user_generation=? AND status='active'""",
            (user_id, user_generation, user_id, user_generation),
        ).fetchall()
    if len(rows) != 1:
        raise GraphProjectionError("session_required", 409)
    session = {
        "userId": user_id, "userGeneration": user_generation,
        "accountType": rows[0]["account_type"], "accountId": int(rows[0]["id"]),
        "subjectKey": f"{rows[0]['account_type']}:{int(rows[0]['id'])}:placeholder",
    }
    with get_connection() as connection:
        from app.core.extension_state import subject_key
        session["subjectKey"] = subject_key(session["accountType"], session["accountId"], connection)
    return read_graph_projection(None, "bootstrap", unified_session=session)


@command
def queue_graph_projection_refresh(account_id: int) -> bool:
    identity = subject_key("student", int(account_id))
    with get_connection() as connection:
        current = _graph_revision_stamp(int(account_id), identity, connection)
    return _queue_graph_projection_dirty(current_state(), identity, current)


@command(read_only=True)
def list_graph_projection_dirty(limit: int = 50) -> list[dict[str, Any]]:
    """Return durable graph rebuild markers for the background worker."""
    maximum = max(1, min(int(limit), 200))
    output = []
    now = datetime.now(UTC)
    for _key, value in current_state().scan("memoryGraphProjection/dirty/"):
        if not isinstance(value, dict) or not isinstance(value.get("subjectKey"), str):
            continue
        next_attempt = _parse_time(value.get("nextAttemptAt"))
        if next_attempt is not None and next_attempt > now:
            continue
        output.append({"subjectKey": value["subjectKey"],
                       "sourceRevision": int(value.get("sourceRevision", 0)),
                       "privacyFenceRevision": int(value.get("privacyFenceRevision", 0)),
                       "nextAttemptAt": value.get("nextAttemptAt")})
        if len(output) >= maximum:
            break
    return output


@command
def defer_graph_projection_dirty(subject: str) -> None:
    key = "memoryGraphProjection/dirty/" + hashlib.sha256(subject.encode()).hexdigest()
    marker = current_state().get(key)
    if not isinstance(marker, dict):
        return
    marker["attempts"] = min(int(marker.get("attempts", 0)) + 1, 8)
    marker["nextAttemptAt"] = (datetime.now(UTC) + timedelta(seconds=min(2 ** marker["attempts"], 60))).isoformat()
    current_state().put(key, marker)


@command
def discover_graph_projection_subjects() -> int:
    """Index graph-bearing students and queue missing or outdated snapshots."""
    tx = current_state()
    from app.repositories.student_memory_graph_cache import read_snapshot, remove_snapshot

    subjects = set()
    for key, row in tx.scan("subjects/"):
        if not isinstance(row, dict) or not isinstance(row.get("entityGraph"), dict):
            continue
        parts = key.split("/", 2)
        if len(parts) == 3 and parts[1].startswith(("student:", "teacher:")) \
                and (parts[2].startswith("memories/") or parts[2].startswith("memoryAgent/relations/")):
            subjects.add(parts[1])
    queued = 0
    with get_connection() as connection:
        for subject in sorted(subjects):
            try:
                role, account_text, _generation = subject.split(":", 2)
                account_id = int(account_text)
                if role != "student" or subject_key("student", account_id, connection) != subject:
                    continue
            except (ValueError, TypeError):
                continue

            subject_hash = hashlib.sha256(subject.encode()).hexdigest()
            tx.put("memoryGraphProjection/subjects/" + subject_hash, {"subjectKey": subject})
            try:
                stamp = _graph_revision_stamp(account_id, subject, connection)
            except GraphProjectionError:
                remove_snapshot(subject)
                continue
            try:
                cached = read_snapshot(subject)
            except (OSError, ValueError, TypeError, json.JSONDecodeError):
                cached = None

            manifest = cached.get("manifest", {}) if isinstance(cached, dict) else {}
            refresh_after = _parse_time(manifest.get("refreshAfter"))
            outdated = (
                cached is None
                or manifest.get("taxonomyHash") != taxonomy_snapshot()["taxonomyHash"]
                or manifest.get("policyVersion") != POLICY_VERSION
                or not _same_source_revision(manifest.get("sourceRevision", {}), stamp)
                or refresh_after is None
                or refresh_after <= datetime.now(UTC)
            )
            if outdated and _queue_graph_projection_dirty(tx, subject, stamp):
                queued += 1

    tx.put("memoryGraphProjection/discoveryCompleted", {
        "at": datetime.now(UTC).isoformat(), "queued": queued,
    })
    return queued


@command
def queue_expired_graph_projection_refresh(limit: int = 200) -> int:
    """Queue due, missing, or mismatched snapshots for proactive rebuilding."""
    tx = current_state()
    from app.repositories.student_memory_graph_cache import read_snapshot, remove_snapshot

    maximum = max(1, min(int(limit), 500))
    cursor_key = "memoryGraphProjection/refreshScanCursor"
    cursor = tx.get(cursor_key, "")
    subjects = tx.scan("memoryGraphProjection/subjects/", after=cursor or None, limit=maximum)
    if not subjects and cursor:
        subjects = tx.scan("memoryGraphProjection/subjects/", limit=maximum)
    if not subjects:
        tx.put(cursor_key, "")
        return 0

    now = datetime.now(UTC)
    taxonomy_hash = taxonomy_snapshot()["taxonomyHash"]
    queued = 0
    with get_connection() as connection:
        for _key, item in subjects:
            subject = item.get("subjectKey") if isinstance(item, dict) else None
            if not isinstance(subject, str):
                continue
            try:
                role, account_text, _generation = subject.split(":", 2)
                account_id = int(account_text)
                if role != "student" or subject_key("student", account_id, connection) != subject:
                    remove_snapshot(subject)
                    tx.delete(_key)
                    continue
            except (ValueError, TypeError):
                remove_snapshot(subject)
                tx.delete(_key)
                continue

            try:
                stamp = _graph_revision_stamp(account_id, subject, connection)
            except GraphProjectionError:
                remove_snapshot(subject)
                continue
            try:
                cached = read_snapshot(subject)
            except (OSError, ValueError, TypeError, json.JSONDecodeError):
                cached = None

            manifest = cached.get("manifest", {}) if isinstance(cached, dict) else {}
            refresh_after = _parse_time(manifest.get("refreshAfter"))
            outdated = (
                cached is None
                or manifest.get("taxonomyHash") != taxonomy_hash
                or manifest.get("policyVersion") != POLICY_VERSION
                or not _same_source_revision(manifest.get("sourceRevision", {}), stamp)
                or refresh_after is None
                or refresh_after <= now + timedelta(seconds=10)
            )
            if outdated and _queue_graph_projection_dirty(tx, subject, stamp):
                queued += 1

    tx.put(cursor_key, subjects[-1][0] if len(subjects) == maximum else "")
    return queued


@command
def acknowledge_graph_projection_dirty(subject: str, source_revision: int,
                                       privacy_fence_revision: int) -> bool:
    """Clear a marker only when it still describes the published build."""
    if (not isinstance(subject, str)
            or not subject.startswith(("student:", "teacher:"))
            or len(subject.split(":", 2)) != 3
            or not all(subject.split(":", 2))):
        raise GraphProjectionError("invalid_request", 400)
    key = "memoryGraphProjection/dirty/" + hashlib.sha256(subject.encode()).hexdigest()
    marker = current_state().get(key)
    if (not isinstance(marker, dict)
            or int(marker.get("sourceRevision", -1)) != int(source_revision)
            or int(marker.get("privacyFenceRevision", -1)) != int(privacy_fence_revision)):
        return False
    current_state().delete(key)
    return True


def claim_sql_graph_projection_dirty(limit: int = 20) -> list[dict[str, Any]]:
    maximum = max(1, min(int(limit), 100))
    with get_connection() as connection:
        rows = connection.execute(
            """SELECT dirty.student_account_id, dirty.graph_revision, student.created_at
               FROM student_memory_graph_dirty dirty
               JOIN student_accounts student ON student.id=dirty.student_account_id
               WHERE student.status='active' AND student.account_kind='normal'
               ORDER BY dirty.updated_at, dirty.student_account_id LIMIT ?""",
            (maximum,),
        ).fetchall()
        output = []
        for row in rows:
            generation = hashlib.sha256(str(row["created_at"]).encode()).hexdigest()[:24]
            output.append({"accountId": int(row["student_account_id"]),
                           "subjectKey": f"student:{int(row['student_account_id'])}:{generation}",
                           "sqlRevision": int(row["graph_revision"])})
        return output


def acknowledge_sql_graph_projection_dirty(account_id: int, expected_revision: int) -> bool:
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        cursor = connection.execute(
            """DELETE FROM student_memory_graph_dirty
               WHERE student_account_id=? AND graph_revision=?""",
            (int(account_id), int(expected_revision)),
        )
        connection.commit()
        return cursor.rowcount == 1


@command(read_only=True)
def read_graph_projection(account_id: int | None, resource: str = "overview", *, snapshot_id: str | None = None,
                          session_ref: str | None = None, resource_ref: str | None = None,
                          cursor: str | None = None, limit: int = PAGE_DEFAULT,
                          event_session_ref: str | None = None, unified_session=None) -> dict[str, Any]:
    if ((unified_session is None and (type(account_id) is not int or account_id < 1))
            or not isinstance(resource, str)):
        raise GraphProjectionError("invalid_request", 400)
    limit = max(1, min(int(limit), PAGE_MAX))
    identity = unified_session["subjectKey"] if unified_session is not None else subject_key("student", account_id)
    if current_state().get(f"subjects/{identity}/profile", {}).get("enabled", True) is False:
        raise GraphProjectionError("memory_disabled", 403)
    claims = _snapshot_claims(snapshot_id, identity) if snapshot_id is not None else None
    snapshot_as_of = _parse_time(claims["asOf"]) if claims else None
    projection = _build_projection(account_id, as_of=snapshot_as_of, unified_session=unified_session)
    if claims:
        if claims["stateHash"] != projection["sourceStateHash"]:
            raise GraphProjectionError("snapshot_refresh_required", 409)
        projection["snapshotId"] = snapshot_id
    else:
        projection["snapshotId"] = _snapshot_token(
            projection["sourceStateHash"], identity, projection["asOf"])
    _verify_snapshot(projection, snapshot_id, resource not in {"overview", "bootstrap"})
    if resource == "bootstrap":
        stamp = {"privacyFenceRevision": current_state().get(
            f"subjects/{identity}/contentRendering/privacyFenceRevision", 0)}
        result = _bootstrap_response(projection, stamp, status="ready")
        result.pop("_manifest")
        return result
    if resource == "overview":
        sessions = [_session_summary(ref, projection) for ref in sorted(projection["sessionGraphs"])]
        relations = [projection["sessionRelations"][key] for key in sorted(projection["sessionRelations"])]
        all_items = [("session", item["sessionRef"], item) for item in sessions] + [("relation", item["relationRef"], item) for item in relations]
        page, next_cursor = _page_rows(
            all_items, projection=projection, identity=identity, action=resource,
            cursor=cursor, limit=limit, filters={})
        data_sessions = [item for kind, _, item in page if kind == "session"]
        data_relations = [item for kind, _, item in page if kind == "relation"]
        return _envelope(projection, {"sessions": data_sessions, "sessionRelations": data_relations}, next_cursor=next_cursor)
    if resource == "session_graph":
        if not _ref(session_ref) or session_ref not in projection["sessionGraphs"]:
            raise GraphProjectionError("resource_not_found")
        graph = projection["sessionGraphs"][session_ref]
        items: list[dict[str, Any]] = []
        for ref in graph["entityRefs"] + graph["candidateRefs"]:
            node = projection["nodes"].get(ref)
            if node:
                items.append(copy.deepcopy(node))
        items.extend(projection["relations"][ref] for ref in graph["relationRefs"] if ref in projection["relations"])
        for context in graph["contextRefs"]:
            for node_ref in context["nodeRefs"]:
                ref = node_ref.get("entityRef") or node_ref.get("candidateRef")
                node = projection["nodes"].get(ref)
                if node:
                    items.append(copy.deepcopy(node))
            items.extend(projection["relations"][ref] for ref in context["relationRefs"]
                         if ref in projection["relations"])
        seen = set()
        items = [item for item in items if not ((item.get("entityRef") or item.get("candidateRef") or item.get("relationRef")) in seen or seen.add(item.get("entityRef") or item.get("candidateRef") or item.get("relationRef")))]
        items.sort(key=lambda item: (item["kind"], item.get("entityRef") or item.get("candidateRef") or item.get("relationRef")))
        page, next_cursor = _page_rows(
            items, projection=projection, identity=identity, action=resource,
            cursor=cursor, limit=limit, filters={"sessionRef": session_ref})
        return _envelope(projection, {"sessionGraph": graph, "items": page}, next_cursor=next_cursor)
    if resource == "session":
        if not _ref(session_ref) or session_ref not in projection["sessionGraphs"]:
            raise GraphProjectionError("resource_not_found")
        events = _activity(projection, session_ref)
        return _envelope(projection, {"session": _session_summary(session_ref, projection), "sessionGraph": projection["sessionGraphs"][session_ref],
                                     "activitySummary": {"lastEventAt": _session_summary(session_ref, projection)["lastEventAt"], "eventCount": len(events)}})
    if resource == "activity":
        rows = _activity(projection, event_session_ref)
        page, next_cursor = _page_rows(
            rows, projection=projection, identity=identity, action=resource,
            cursor=cursor, limit=limit, filters={"sessionRef": event_session_ref})
        return _envelope(projection, {"items": page}, next_cursor=next_cursor)
    if resource in {"entity", "candidate"}:
        detail = _node_detail(resource_ref or "", projection, resource == "candidate")
        detail["attributes"], next_cursor = _page_rows(
            detail["attributes"], projection=projection, identity=identity, action=resource,
            cursor=cursor, limit=limit, filters={"resourceRef": resource_ref})
        return _envelope(projection, detail, next_cursor=next_cursor)
    if resource in {"entity_relations", "candidate_relations"}:
        candidate = resource.startswith("candidate")
        _node_detail(resource_ref or "", projection, candidate)
        relations = _node_relations(resource_ref or "", projection)
        page, next_cursor = _page_rows(
            relations, projection=projection, identity=identity, action=resource,
            cursor=cursor, limit=limit, filters={"resourceRef": resource_ref})
        return _envelope(projection, {"items": page}, next_cursor=next_cursor)
    if resource == "relation":
        relation = projection["relations"].get(resource_ref or "")
        if relation is None:
            raise GraphProjectionError("resource_not_found")
        return _envelope(projection, {"relation": relation})
    if resource == "memory":
        memory = projection["memories"].get(resource_ref or "")
        if memory is None:
            raise GraphProjectionError("resource_not_found")
        valid_until = _parse_time(memory.get("validUntil"))
        if (memory.get("status") not in _ACTIVE_MEMORY_STATUSES
                or valid_until is not None and valid_until <= _parse_time(projection["asOf"])):
            raise GraphProjectionError("resource_not_found")
        node = _node_item(resource_ref, memory, projection["events"])
        node_ref = (node.get("entityRef") or node.get("candidateRef")) if node else None
        value = {"memoryRef": resource_ref, "memoryRevision": memory.get("version", 1),
                 "memoryType": memory.get("memoryType"), "contentCategory": (memory.get("content") or {}).get("category"),
                 "memoryStatus": memory.get("status"), "eligibility": memory.get("allowedUses", []),
                 "graphNodeRefs": [{"kind": node["kind"], ("entityRef" if node["kind"] == "entity" else "candidateRef"): node_ref}]
                 if node else []}
        attributes = projection["attributes"].get(node_ref, []) if node_ref else []
        page, next_cursor = _page_rows(
            attributes, projection=projection, identity=identity, action=resource,
            cursor=cursor, limit=limit, filters={"resourceRef": resource_ref})
        return _envelope(projection, {"memory": value, "attributes": page,
                                     "evidenceRefs": _record_evidence_refs(memory)}, next_cursor=next_cursor)
    if resource == "evidence":
        evidence = projection["evidenceDetails"].get(resource_ref or "")
        if evidence is None:
            raise GraphProjectionError("resource_not_found")
        return _envelope(projection, {"evidence": evidence})
    raise GraphProjectionError("invalid_request", 400)


__all__ = [
    "GraphProjectionError",
    "acknowledge_graph_projection_dirty",
    "acknowledge_sql_graph_projection_dirty",
    "claim_sql_graph_projection_dirty",
    "discover_graph_projection_subjects",
    "list_graph_projection_dirty",
    "queue_graph_projection_refresh",
    "read_graph_bootstrap",
    "read_graph_projection",
]
