"""Read candidate pages for a claimed first-party consistency job."""
from contextlib import closing

from app.core.database import get_connection
from app.core.extension_state import command, current_state
from app.domain.memory_fact_semantics import comparison_key, semantic_descriptor
from app.domain.sequence_contract import digest, encode
from app.repositories import memory_agent_queries as queries
from app.repositories import memory_candidate_supports as supports
from app.repositories import memory_document_sources as documents
from app.repositories import memory_source_access as access
from app.repositories.memory_consistency_sources import _entity_value, _project

PAGE_SIZE = 64
MAX_PAGE_BYTES = 28 * 1024


def _legacy_support(record):
    refs = record.get("evidenceRefs")
    sessions = record.get("sourceSessionRefs")
    watermarks = record.get("sourceWatermarks")
    hashes = record.get("evidenceDigests")
    if (not refs or not sessions or not isinstance(watermarks, dict) or not isinstance(hashes, dict)
            or len(refs) > 64 or len(sessions) > 12 or set(sessions) != watermarks.keys()
            or any(ref not in hashes for ref in refs)):
        return None
    return {"supportId": digest([refs, hashes]), "evidence": [
        {"eventRef": ref, "eventHash": hashes[ref]} for ref in refs], "watermarks": watermarks}


def _support_events(connection, subject, target, support, cache):
    rows = support["evidence"]
    watermarks = support.get("watermarks") or {row["sessionRef"]: row["watermark"] for row in rows}
    scopes, events = {}, {}
    for session, watermark in watermarks.items():
        scope = {"taskId": "oa-consistency", "operationId": "oa-consistency", "taskKind": "extract",
                 "purpose": "memory_extraction",
                 "subject": {"userId": str(target["student_account_id"]),
                             "accountGeneration": subject.rsplit(":", 1)[-1]},
                 "authorizedSessionRefs": [session], "sourceWatermarks": {session: watermark},
                 "callBudget": {"maxCalls": 1, "maxReferences": 64, "maxResultBytes": 32768}}
        key = (session, watermark)
        try:
            if key not in cache:
                snapshot = queries.load_session(scope, session, connection=connection, retained_oa=True)
                if snapshot["coverage"] != "complete":
                    raise queries.MemoryAccessError("unavailable")
                cache[key] = snapshot
            snapshot = cache[key]
        except queries.MemoryAccessError as exc:
            if exc.status == "forbidden":
                return None
            raise
        scopes[session] = (scope, snapshot)
        events.update((event["eventId"], event) for event in snapshot["events"] if queries._eligible(event))
    authorized = []
    for row in rows:
        ref = row["eventRef"]
        event = events.get(ref)
        if event is None:
            sessions = [row["sessionRef"]] if row.get("sessionRef") else scopes.keys()
            for session in sessions:
                scope, snapshot = scopes[session]
                try:
                    item = documents.resolve_fragment(scope, ref, {session: snapshot},
                                                      connection=connection, retained_oa=True)
                except queries.MemoryAccessError as exc:
                    if exc.status == "stale_reference":
                        return None
                    raise
                if item is not None:
                    event = item["event"]
                    break
        if event is None:
            return None
        if digest(event) != row["eventHash"]:
            raise queries.MemoryAccessError("stale_reference")
        source = access.approved_source(connection, target, event["sourceRef"], purpose="oa_consistency")
        if source is None:
            return None
        node = source[0]
        if event["eventType"] == documents.FRAGMENT_TYPE:
            if (node["kind"] != "file" or not event["payload"].get("document", {}).get("originalName", "").lower().endswith(".xlsx")):
                return None
        elif node["kind"] != "form" or event["eventType"] not in {"flow.node_submitted", "flow.node_approved"}:
            return None
        authorized.append((event, node))
    return authorized


def _candidate(connection, subject, target, memory_ref, record, cache):
    content = record.get("content")
    if (record.get("sourceType") != "business_event" or record.get("status") not in {"active", "proposed"}
            or record.get("subjectKey", subject) != subject or not isinstance(content, dict)
            or content.get("category") != "fact" or "oa_consistency" in record.get("archivedUses", [])
            or not set(record.get("allowedUses", [])).intersection({"memory_extraction", "oa_consistency"})):
        return None
    at = queries._time(queries.now())
    if ((record.get("validFrom") and queries._time(record["validFrom"]) > at)
            or (record.get("validUntil") and queries._time(record["validUntil"]) <= at)):
        return None
    value = _entity_value(content.get("value"))
    if value is None:
        return None
    legacy = _legacy_support(record)
    evidence_sets = supports.supports_for(subject, memory_ref)
    if legacy is not None and not evidence_sets:
        evidence_sets.append(legacy)
    witnesses = []
    descriptor = None
    entity_role = "unknown"
    entity_ref = content.get("subjectMemoryRef")
    if queries._ref(entity_ref):
        entity = current_state().get(f"subjects/{subject}/memories/{entity_ref}", {}).get("content", {})
        entity_role = entity.get("entityType", "unknown") if isinstance(entity, dict) else "unknown"
    for evidence_set in evidence_sets:
        try:
            authorized = _support_events(connection, subject, target, evidence_set, cache)
        except queries.MemoryAccessError as exc:
            if exc.status == "forbidden":
                continue
            raise
        if not authorized:
            continue
        evidence, node = authorized[0]
        if not any(event["eventType"] in {"flow.node_submitted", documents.FRAGMENT_TYPE} for event, _ in authorized):
            continue
        label = _project(content, node) or {}
        candidate_descriptor = semantic_descriptor(content, {
            "label": label.get("fieldLabel", label.get("label")), "entityRole": entity_role,
            "qualifiers": content.get("qualifiers"),
            "validTime": {"until": record.get("validUntil")} if record.get("validUntil") else {},
        })
        if descriptor is not None and candidate_descriptor != descriptor:
            # Keep the original source qualification when different supports use different labels.
            candidate_descriptor = descriptor
        descriptor = candidate_descriptor
        witnesses.append(digest([evidence_set["supportId"], [digest(event) for event, _ in authorized]]))
    if descriptor is None:
        return None
    return {"candidateRef": memory_ref, "revision": record.get("version", 1), "value": value,
            "descriptor": descriptor, "supportRefs": sorted(set(witnesses)),
            "comparisonKey": comparison_key(descriptor, memory_ref)}


def candidate_page(connection, subject, target, *, after=None, limit=PAGE_SIZE):
    epoch = supports.candidate_epoch(subject)
    prefix = f"subjects/{subject}/memories/"
    limit = min(PAGE_SIZE, max(1, int(limit)))
    if after is not None and not after.startswith(prefix):
        raise ValueError("Candidate cursor does not belong to this subject")
    rows = current_state().scan(prefix, after=after, limit=limit + 1)
    entries, cache, errors = [], {}, []
    consumed, size = after, 0
    for key, record in rows[:limit]:
        try:
            value = _candidate(connection, subject, target, key.rsplit("/", 1)[-1], record, cache)
        except (OSError, queries.MemoryAccessError) as exc:
            errors.append(getattr(exc, "status", "unavailable"))
            value = None
        if value is not None:
            length = len(encode(value))
            if length > MAX_PAGE_BYTES:
                errors.append("candidate_too_large")
            elif size + length > MAX_PAGE_BYTES:
                break
            else:
                size += length
                entries.append(value)
        consumed = key
    more = bool(rows and consumed != rows[-1][0])
    return {"items": entries, "epoch": epoch, "nextCursor": consumed if more else None,
            "coverage": "partial" if errors else "complete", "issues": sorted(set(errors))}


@command(read_only=True)
def read_candidate_page(job_id, attempt, cursor=None, expected_epoch=None):
    from app.repositories.memory_consistency import _active_attempt, snapshot

    with closing(get_connection()) as connection, connection:
        connection.execute("BEGIN")
        data = snapshot(connection, job_id)
        if not _active_attempt(data, attempt) or data["policy"].get("schemaVersion") != 3:
            return None
        epoch = supports.candidate_epoch(data["subject"])
        if expected_epoch is not None and epoch != expected_epoch:
            raise ValueError("Candidate snapshot has changed")
        return candidate_page(connection, data["subject"], data["row"], after=cursor)
