"""Read candidate pages for a claimed first-party consistency job."""
from contextlib import closing

from openpyxl.utils.cell import coordinate_to_tuple

from app.core.database import get_connection
from app.core.extension_state import command, current_state
from app.domain.form_fields import normalize_form_fields
from app.domain.memory_fact_semantics import (
    ALIGNMENT_CONTEXT_DICTIONARY_VERSION,
    business_attribute_key,
    business_context,
    business_identifier,
    business_qualifier,
    canonical_entity_type,
    canonical_subject_identity,
    comparison_key,
    observed_attribute,
    semantic_descriptor,
    student_attribute_key,
    workbook_context_labels,
)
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


def _support_events(connection, subject, target, support, cache, *, context_version=0):
    rows = support["evidence"]
    watermarks = support.get("watermarks") or {row["sessionRef"]: row["watermark"] for row in rows}
    scopes, events = {}, {}
    if target.get("student_account_id") is None:
        source_user_id = target.get("receiver_user_id")
        source_generation = target.get("receiver_user_generation")
        if (not isinstance(source_user_id, str) or not source_user_id
                or not isinstance(source_generation, str) or not source_generation):
            return None
    else:
        source_user_id = str(target["student_account_id"])
        source_generation = subject.rsplit(":", 1)[-1]
    for session, watermark in watermarks.items():
        scope = {"taskId": "oa-consistency", "operationId": "oa-consistency", "taskKind": "extract",
                 "purpose": "memory_extraction",
                 "subject": {"userId": source_user_id, "accountGeneration": source_generation},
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
                    if exc.status == "stale_reference" and context_version == 0:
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
        authorized.append((event, node, source[1]))
    return authorized


def _identifier_source_entries(sources, *, fact_value=None, fact_label=None):
    entries = []
    fragment_groups = {}
    fact_key = business_attribute_key(fact_label)
    for event, node, *_ in sources:
        if event.get("eventType") == "flow.node_submitted" and node.get("kind") == "form":
            payload = event.get("payload", {}).get("payloadSnapshot")
            if not isinstance(payload, dict):
                continue
            fields = normalize_form_fields(node.get("infoFields", []))
            if fact_label is not None:
                matching_fields = [field for field in fields
                                   if fact_label in {field["label"], field["id"]}
                                   or (fact_key is not None and business_attribute_key(field["label"]) == fact_key)]
                if len(matching_fields) != 1 or payload.get(matching_fields[0]["answerKey"]) != fact_value:
                    continue
            for field in fields:
                identifier = business_identifier(field["label"]) or business_qualifier(field["label"])
                value = payload.get(field["answerKey"])
                if (identifier and field.get("type") in {"text", "textarea"}
                        and (type(value) is int or isinstance(value, str)) and str(value).strip()):
                    entries.append({**identifier, "value": str(value),
                                    "evidenceRefs": [event.get("eventId") or digest(
                                        [event, {"fieldId": field["id"]}])]})
        elif event.get("eventType") == documents.FRAGMENT_TYPE:
            payload = event.get("payload", {})
            fragment = payload.get("fragment")
            locator = fragment.get("locator") if isinstance(fragment, dict) else None
            document = payload.get("document", {})
            if (not isinstance(locator, dict) or locator.get("format") != "xlsx"
                    or not isinstance(locator.get("sheet"), str) or not isinstance(locator.get("cell"), str)):
                continue
            key = (event["sourceRef"]["submissionId"], document.get("attachmentEventRef"), locator["sheet"])
            position = coordinate_to_tuple(locator["cell"])
            fragment_groups.setdefault(key, {}).setdefault(position, {})[event["eventId"]] = (fragment, event)

    for grouped in fragment_groups.values():
        cells = {}
        for position, parts in grouped.items():
            if len(parts) == 1:
                fragment, event = next(iter(parts.values()))
                cells[position] = (fragment.get("displayValue", fragment.get("value")), event)
        table_labels = workbook_context_labels({position: value for position, (value, _) in cells.items()})
        fact_rows = {position[0] for position, (label, _) in table_labels.items()
                     if (label == fact_label or (fact_key is not None and business_attribute_key(label) == fact_key))
                     and str(cells[position][0]) == str(fact_value)}
        for position, (value, event) in cells.items():
            if not (type(value) is int or isinstance(value, str) and value.strip()):
                continue
            row, column = position
            placement = table_labels.get(position)
            if placement is None and fact_label is None:
                header = (row - 1, column)
                # Single-column identifier evidence can be used for an explicitly linked entity.
                if header in cells and (row - 1, column - 1) not in cells and (row - 1, column + 1) not in cells:
                    placement = (cells[header][0], header)
            if placement is None or (fact_label is not None and fact_rows != {row}):
                continue
            label, header = placement
            identifier = business_identifier(label) or business_qualifier(label)
            if identifier:
                entries.append({**identifier, "value": str(value),
                                "evidenceRefs": [event.get("eventId") or digest(event),
                                                cells[header][1].get("eventId") or digest(cells[header][1])]})
    return entries


def _verified_entity_identity(entity_type, identifiers, sources, qualifiers=None):
    identity = canonical_subject_identity(entity_type, identifiers, qualifiers)
    if identity is None:
        return []
    expected = {**identity["identifiers"], **identity.get("qualifiers", {})}
    entries = _identifier_source_entries(sources)
    verified = []
    for key, value in expected.items():
        matches = [item for item in entries
                   if item["entityType"] == entity_type and (item.get("identifierKey") or item.get("qualifierKey")) == key]
        if {item["value"] for item in matches} == {str(value)}:
            verified.extend(matches)
    return verified


def _bounded_evidence_refs(refs, limit=16):
    ordered = sorted({ref for ref in refs if isinstance(ref, str) and ref})
    return {"evidenceRefs": ordered[:limit], "evidenceRefCount": len(ordered),
            "evidenceRefDigest": digest(ordered)}


def _verified_subject_context(connection, subject, target, entity_ref, cache, context_cache):
    if entity_ref in context_cache:
        return context_cache[entity_ref]
    record = current_state().get(f"subjects/{subject}/memories/{entity_ref}")
    allowed_uses = record.get("allowedUses") if isinstance(record, dict) else None
    if (not isinstance(record, dict) or record.get("sourceType") != "business_event"
            or record.get("status") not in {"active", "proposed"}
            or record.get("subjectKey", subject) != subject
            or not isinstance(allowed_uses, list)
            or not set(allowed_uses).intersection({"memory_extraction", "oa_consistency"})
            or (isinstance(record.get("archivedUses"), list)
                and "oa_consistency" in record["archivedUses"])):
        context_cache[entity_ref] = None
        return None
    content = record.get("content")
    entity_type = canonical_entity_type(content.get("entityType")) if isinstance(content, dict) else None
    if not entity_type or content.get("category") != "entity":
        context_cache[entity_ref] = None
        return None
    try:
        at = queries._time(queries.now())
        if ((record.get("validFrom") and queries._time(record["validFrom"]) > at)
                or (record.get("validUntil") and queries._time(record["validUntil"]) <= at)):
            context_cache[entity_ref] = None
            return None
    except (TypeError, ValueError):
        context_cache[entity_ref] = None
        return None

    evidence_sets = supports.supports_for(subject, entity_ref)
    legacy = _legacy_support(record)
    if legacy is not None and not evidence_sets:
        evidence_sets.append(legacy)
    authorized_sources = []
    for evidence_set in evidence_sets:
        try:
            authorized = _support_events(connection, subject, target, evidence_set, cache, context_version=1)
        except queries.MemoryAccessError as exc:
            if exc.status == "forbidden":
                continue
            raise
        if authorized:
            authorized_sources.extend(authorized)
    if not authorized_sources:
        context_cache[entity_ref] = None
        return None
    entries = _verified_entity_identity(
        entity_type, content.get("identifiers"), authorized_sources, content.get("qualifiers"),
    )
    result = entity_type, entries
    context_cache[entity_ref] = result
    return result


def _candidate(connection, subject, target, memory_ref, record, cache, *, context_version=0,
               entity_context_cache=None):
    content = record.get("content")
    allowed_uses = record.get("allowedUses")
    archived_uses = record.get("archivedUses")
    if (record.get("sourceType") != "business_event" or record.get("status") not in {"active", "proposed"}
            or record.get("subjectKey", subject) != subject or not isinstance(content, dict)
            or content.get("category") != "fact"
            or not isinstance(allowed_uses, list)
            or not set(allowed_uses).intersection({"memory_extraction", "oa_consistency"})
            or (isinstance(archived_uses, list) and "oa_consistency" in archived_uses)):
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
    source_contexts = {}
    descriptor = None
    entity_role = "unknown"
    subject_context = None
    linked_identity = None
    fact_sources = []
    entity_ref = content.get("subjectMemoryRef")
    if queries._ref(entity_ref):
        entity_record = current_state().get(f"subjects/{subject}/memories/{entity_ref}", {})
        entity = entity_record.get("content", {}) if isinstance(entity_record, dict) else {}
        entity_role = entity.get("entityType", "unknown") if isinstance(entity, dict) else "unknown"
        if context_version == 1:
            linked_identity = _verified_subject_context(
                connection, subject, target, entity_ref, cache,
                entity_context_cache if entity_context_cache is not None else {},
            )
            entity_role = linked_identity[0] if linked_identity else "unknown"
    for evidence_set in evidence_sets:
        try:
            authorized = _support_events(connection, subject, target, evidence_set, cache, context_version=context_version)
        except queries.MemoryAccessError as exc:
            if exc.status == "forbidden":
                continue
            raise
        if not authorized:
            continue
        _, node, _ = authorized[0]
        if not any(event["eventType"] in {"flow.node_submitted", documents.FRAGMENT_TYPE}
                   for event, *_ in authorized):
            continue
        label = _project(content, node) or {}
        if descriptor is None:
            descriptor = {
                "label": label.get("fieldLabel", label.get("label")), "entityRole": entity_role,
                "qualifiers": content.get("qualifiers"),
                "validTime": {"until": record.get("validUntil")} if record.get("validUntil") else {},
            }
        if context_version == 1:
            fact_sources.extend(authorized)
        witnesses.append(digest([evidence_set["supportId"], [digest(event) for event, *_ in authorized]]))
    if descriptor is None:
        return None

    subject_identity_key = None
    if context_version == 1:
        entity_type, excluded_field = observed_attribute(descriptor["label"])
        if entity_type is None and linked_identity is not None:
            entity_type = linked_identity[0]
        entries = list(linked_identity[1]) if linked_identity and linked_identity[0] == entity_type else []
        entries.extend(_identifier_source_entries(fact_sources, fact_value=value, fact_label=descriptor["label"]))
        for event, source_node, row in fact_sources:
            source_ref = event["sourceRef"]
            row = dict(row)
            location = event.get("payload", {}).get("fragment", {}).get("locator")
            source_context = {
                "flowId": row.get("flow_id"),
                "flowTitle": row.get("flow_title"),
                "nodeTitle": source_node.get("title", source_ref.get("nodeKey")),
                "flowVersionId": source_ref.get("publishedFlowVersionId", source_ref.get("flowVersionId")),
                **({"locator": location} if location else {}),
            }
            key = digest(source_context)
            source_contexts.setdefault(key, (source_context, set()))[1].add(event["eventId"])
        subject_context = business_context(entries, entity_type, exclude=excluded_field)
        if subject_context is None and linked_identity is not None and entity_type:
            subject_context = {"entityType": entity_type, "identifiers": {}}
        if subject_context and subject_context["identifiers"]:
            namespace = subject_context["identifierNamespace"]
            evidence_has_namespace = "namespace" in subject_context["evidenceByField"]
            if not evidence_has_namespace:
                flow_ids = {scope["flowId"] for scope, _ in source_contexts.values()}
                if linked_identity and linked_identity[0] == entity_type and linked_identity[1]:
                    namespace = ["entity", entity_ref]
                else:
                    namespace = ["flow", next(iter(flow_ids))] if len(flow_ids) == 1 and None not in flow_ids else memory_ref
            subject_identity_key = digest([entity_type, namespace, subject_context["identifiers"],
                                           subject_context.get("qualifiers")])
        elif subject_context and subject_context.get("qualifiers"):
            reference_scope = entity_ref or memory_ref
            subject_identity_key = digest([entity_type, reference_scope, subject_context["qualifiers"]])
        elif entity_role in {"student", "student_self"}:
            subject_identity_key = digest(["student", subject])
        elif (linked_identity is not None and linked_identity[0] == entity_type
              and entity_type in {"project", "course", "exam", "assessment", "program"}):
            subject_identity_key = digest(["entity-reference", entity_ref])
        else:
            subject_identity_key = digest(["fact", memory_ref])
        # Only evidence-backed scopes participate in new grouping.
        descriptor["qualifiers"] = (subject_context or {}).get("qualifiers", {})
    descriptor = semantic_descriptor(
        content, descriptor, subject_context,
        **({"dictionary_version": ALIGNMENT_CONTEXT_DICTIONARY_VERSION} if context_version == 1 else {}),
    )
    if context_version == 1 and entity_role == "moyin_form_submission":
        # A form-submission anchor is not a business subject. For a student's
        # form field, the stable comparison subject is the student plus the
        # canonical attribute; otherwise two values of the same field look like
        # two unrelated facts and a changed value is never surfaced as a conflict.
        attribute = student_attribute_key(descriptor["label"]) or descriptor["label"]
        subject_identity_key = digest(["student-attribute", subject, attribute])
        descriptor["entityRole"] = "student"
        descriptor["studentAttribute"] = attribute
        descriptor.pop("subjectIdentity", None)
    if source_contexts:
        ordered_contexts = [
            {**source_contexts[key][0], **_bounded_evidence_refs(source_contexts[key][1])}
            for key in sorted(source_contexts)
        ]
        descriptor.update(sourceContextCount=len(ordered_contexts), sourceContextDigest=digest(ordered_contexts),
                          sourceContexts=ordered_contexts[:8])
    return {"candidateRef": memory_ref, "revision": record.get("version", 1), "value": value,
            "descriptor": descriptor, "supportRefs": sorted(set(witnesses)),
            "comparisonKey": comparison_key(descriptor, memory_ref, subject_identity_key)}


def candidate_page(connection, subject, target, *, after=None, limit=PAGE_SIZE, context_version=0):
    epoch = supports.candidate_epoch(subject)
    prefix = f"subjects/{subject}/memories/"
    limit = min(PAGE_SIZE, max(1, int(limit)))
    if after is not None and not after.startswith(prefix):
        raise ValueError("Candidate cursor does not belong to this subject")
    rows = current_state().scan(prefix, after=after, limit=limit + 1)
    entries, cache, entity_context_cache, errors = [], {}, {}, []
    consumed, size = after, 0
    for key, record in rows[:limit]:
        try:
            value = _candidate(connection, subject, target, key.rsplit("/", 1)[-1], record, cache,
                               context_version=context_version, entity_context_cache=entity_context_cache)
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


def candidate_fingerprint(candidates):
    groups = {}
    for candidate in candidates:
        groups.setdefault(candidate["comparisonKey"], []).append(candidate)
    return digest([[key, groups[key]] for key in sorted(groups)])


def read_candidate_fingerprint(connection, data):
    candidates, cursor = [], None
    while True:
        page = candidate_page(connection, data["subject"], data["row"], after=cursor, context_version=1)
        if page["coverage"] != "complete":
            return None
        candidates.extend(page["items"])
        cursor = page["nextCursor"]
        if cursor is None:
            return candidate_fingerprint(candidates)


@command(read_only=True)
def finish_context_audit(job_id, attempt, target_fingerprint, expected_epoch, candidate_fingerprint, evaluation):
    """Keep the owner lock through source verification and the terminal SQL write."""
    from app.repositories.audit_jobs import _persist_v3_audit
    from app.services.security import utc_now_iso

    return _persist_v3_audit(job_id, attempt, target_fingerprint, expected_epoch, candidate_fingerprint,
                             evaluation, utc_now_iso(), verify_context=True)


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
        return candidate_page(connection, data["subject"], data["row"], after=cursor,
                              context_version=int(data["policy"].get("alignmentContextVersion", 0)))
