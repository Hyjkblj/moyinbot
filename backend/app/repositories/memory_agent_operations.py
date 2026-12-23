"""Validate evidence-backed proposals and commit them in the JSON owner transaction."""
import copy
import re
import uuid
from datetime import UTC, datetime, timedelta

from app.core.extension_state import current_state
from app.domain import memory_entity_graph as entity_graph
from app.domain.memory_entity_graph import EntityGraphError
from app.domain.memory_semantic_parts import verified_part
from app.domain.sequence_contract import digest, encode, now
from app.repositories import memory_agent_jobs as jobs
from app.repositories import memory_agent_queries as queries
from app.repositories import memory_candidate_supports as supports
from app.repositories.student_companion import (
    ALLOWED_MEMORY_TYPES,
    _check_capacity,
    _content,
    _retire_memory_parts,
)

_REF = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,255}\Z")
_FORBIDDEN_CONTENT = {
    "userid", "studentid", "accountgeneration", "bindinggeneration", "memoryid", "entityid",
    "owner", "status", "approved", "confirmed", "path", "url", "storagekey", "subjectkey",
}
_CANDIDATE_KEYS = {"localRef", "memoryType", "content", "evidenceRefs", "sourceSessionRefs",
                   "expectedMemoryRef", "expectedRevision", "validFrom", "validUntil", "evidenceSpans"}


def _require(condition, status="invalid_request"):
    if not condition:
        raise queries.MemoryAccessError(status)


def _object(value, allowed, required=()):
    _require(isinstance(value, dict) and value.keys() <= set(allowed) and set(required) <= value.keys())
    return value


def _reference(value):
    _require(isinstance(value, str) and _REF.fullmatch(value) is not None)
    return value


def _refs(values, minimum=1):
    _require(isinstance(values, list) and minimum <= len(values) <= 64)
    for value in values:
        _reference(value)
    _require(len(values) == len(set(values)))
    return values


def _date(value):
    _require(isinstance(value, str) and len(value) <= 64)
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as error:
        raise queries.MemoryAccessError("invalid_request") from error
    _require(parsed.tzinfo is not None)
    return parsed.astimezone(UTC).isoformat()


def _content_fields(value, depth=0):
    _require(depth < 16)
    if isinstance(value, dict):
        _require(not any(key.casefold().replace("_", "") in _FORBIDDEN_CONTENT for key in value))
        for item in value.values():
            _content_fields(item, depth + 1)
    elif isinstance(value, list):
        _require(len(value) <= 100)
        for item in value:
            _content_fields(item, depth + 1)


def _typed_content(value):
    _content_fields(value)
    value = _content(value)
    if not isinstance(value, dict) or "category" not in value:
        return value
    category = value["category"]
    _require(category in {"entity", "object", "fact"})
    if category in {"entity", "object"}:
        _object(value, ("category", "entityKind", "entityType", "name", "aliases", "identifiers", "qualifiers"),
                ("category", "entityType", "name"))
        _require(isinstance(value["entityType"], str)
                 and re.fullmatch(r"[a-z][a-z0-9_]{0,63}", value["entityType"]) is not None)
        _require(isinstance(value["name"], str) and 0 < len(value["name"]) <= 512)
        value["category"] = "entity"
        if "identifiers" in value:
            _require(isinstance(value["identifiers"], dict) and len(value["identifiers"]) <= 32)
            _require(all(isinstance(item, str) and 0 < len(item) <= 512 for item in value["identifiers"].values()))
    else:
        _object(value, ("category", "subjectMemoryRef", "subjectLocalRef", "predicate", "value", "qualifiers", "aliases"),
                ("category", "predicate", "value"))
        _require(isinstance(value["predicate"], str) and 0 < len(value["predicate"]) <= 128)
        _require(("subjectMemoryRef" in value) != ("subjectLocalRef" in value))
        _reference(value.get("subjectMemoryRef", value.get("subjectLocalRef")))
    if "aliases" in value:
        _require(isinstance(value["aliases"], list) and len(value["aliases"]) <= 32)
        _require(all(isinstance(item, str) and 0 < len(item) <= 256 for item in value["aliases"]))
    if "qualifiers" in value:
        _require(isinstance(value["qualifiers"], dict) and len(value["qualifiers"]) <= 32)
    return value


def _entity_key(content, graph=None):
    _require(isinstance(content, dict) and content.get("category") == "entity", "invalid_request")
    if graph and graph.get("candidateKey"):
        return graph["candidateKey"]
    return digest([content["entityType"], content.get("identifiers") or content["name"]])


def _base(subject):
    return f"subjects/{subject}/memoryAgent/"


def prune_expired_validations(subject=None):
    tx = current_state()
    at = now()
    prefix = _base(subject) if subject else "subjects/"
    for key, value in tx.scan(prefix):
        if ("/memoryAgent/validations/" in key or "/memoryAgent/issued/" in key) and value.get("expiresAt", "") <= at:
            tx.delete(key)
            tx.checkpoint_requested = True


def _memory_state(subject):
    # A conservative revision fence also detects a concurrent duplicate creation.
    return digest(current_state().scan(f"subjects/{subject}/memories/"))


def _comparison_key(content, local_entities, scope):
    if not isinstance(content, dict) or content.get("category") != "fact":
        return None
    subject = content.get("subjectMemoryRef")
    if subject:
        record = queries.memory_record(scope, subject)
        _require(record is not None, "forbidden")
        subject = _entity_key(record["content"], record.get("entityGraph"))
    if content.get("subjectLocalRef"):
        subject = (local_entities or {}).get(content["subjectLocalRef"])
    if not subject or not content.get("predicate"):
        return None
    return digest([subject, content["predicate"], content.get("qualifiers", {})])


def _content_key(memory_type, content, local_entities, scope):
    comparison = _comparison_key(content, local_entities, scope)
    if comparison:
        content = {key: value for key, value in content.items() if key not in {"subjectMemoryRef", "subjectLocalRef"}}
        content = {**content, "comparison": comparison}
    return digest([memory_type, content])


def _evidence(scope, refs, sessions=None, *, require_issued=True):
    found = queries.collect_evidence(scope, refs, sessions)
    _require(all(item.get("evidenceEligible") for item in found.values()), "insufficient_evidence")
    _require(len(found) == len(refs), "insufficient_evidence")
    if require_issued:
        subject = queries.authorize_scope(scope)
        issued = current_state().get(_base(subject) + "issued/" + digest(scope), {})
        _require(issued.get("expiresAt", "") > now(), "stale_reference")
        for ref, item in found.items():
            expected = issued.get("evidence", {}).get(ref)
            _require(expected is not None, "forbidden")
            _require(expected == {"eventHash": item["eventHash"], "sourceVersion": item["sourceVersion"]}, "stale_reference")
    return found


def _recheck_evidence(scope, hashes):
    try:
        evidence = _evidence(scope, list(hashes), require_issued=False)
    except queries.MemoryAccessError as error:
        if error.status == "insufficient_evidence":
            raise queries.MemoryAccessError("stale_reference") from error
        raise
    _require({ref: item["eventHash"] for ref, item in evidence.items()} == hashes, "stale_reference")
    return evidence


def _check_part(candidate, originals):
    content = candidate["content"]
    if not isinstance(content, dict) or content.get("category") != "fact":
        return
    qualifiers = content.get("qualifiers", {})
    if not {"sourcePredicate", "derivedFrom"}.intersection(qualifiers):
        return
    parent = originals.get(_reference(qualifiers.get("derivedFrom")))
    source = parent and parent["content"]
    _require(isinstance(source, dict) and source.get("category") == "fact"
             and not source.get("qualifiers", {}).get("derivedFrom")
             and source["predicate"] == qualifiers.get("sourcePredicate")
             and all(source.get(k) == content.get(k) for k in ("subjectMemoryRef", "subjectLocalRef"))
             and all(candidate.get(k) == parent.get(k) for k in (
                 "memoryType", "sourceSessionRefs", "evidenceRefs", "validFrom", "validUntil"))
             and verified_part(content, source["value"]), "insufficient_evidence")


def _evaluate(patch, scope, subject):
    patch = copy.deepcopy(patch)
    _object(patch, ("baseRevisions", "memories", "relations", "continuations"),
            ("baseRevisions", "memories", "relations", "continuations"))
    _require(len(encode(patch)) <= 48 * 1024, "limit_exceeded")
    _require(isinstance(patch["baseRevisions"], dict) and len(patch["baseRevisions"]) <= 64)
    for ref, revision in patch["baseRevisions"].items():
        _reference(ref)
        record = queries.memory_record(scope, ref)
        _require(record is not None, "forbidden")
        _require(type(revision) is int and revision >= 1)
        _require(record["version"] == revision, "stale_reference")
    for ref, revision in scope.get("expectedRevisions", {}).items():
        record = queries.memory_record(scope, ref)
        _require(record is not None and record["revision"] == revision, "stale_reference")
    for key, maximum in (("memories", 20), ("relations", 20), ("continuations", 10)):
        _require(isinstance(patch[key], list) and len(patch[key]) <= maximum)
    _require(any(patch[key] for key in ("memories", "relations", "continuations")))

    evidence = {}
    prepared = []
    local_entities = {}
    refs = {item.get("localRef") for item in patch["memories"] if isinstance(item, dict)}
    _require(len(refs) == len(patch["memories"]))
    for candidate in patch["memories"]:
        _object(candidate, _CANDIDATE_KEYS, ("localRef", "memoryType", "content", "evidenceRefs", "sourceSessionRefs"))
        _reference(candidate["localRef"])
        _require(candidate["memoryType"] in ALLOWED_MEMORY_TYPES)
        content = candidate["content"] = _typed_content(candidate["content"])
        if isinstance(content, dict) and content.get("category") == "entity":
            _require(isinstance(content.get("entityType"), str)
                     and re.fullmatch(r"[a-z][a-z0-9_]{0,63}", content["entityType"]) is not None)
            _require(isinstance(content.get("name"), str) and 0 < len(content["name"]) <= 512)
            local_entities[candidate["localRef"]] = _entity_key(content)

    for relation in patch["relations"]:
        _object(relation, ("localRef", "leftMemoryRef", "rightMemoryRef", "predicate", "evidenceRefs",
                           "evidenceSpans", "identityQualifiers", "rationale"),
                ("localRef", "leftMemoryRef", "rightMemoryRef", "predicate", "evidenceRefs"))
    graph_fields = any(
        "evidenceSpans" in item or (isinstance(item.get("content"), dict)
                                    and "entityKind" in item["content"])
        for item in patch["memories"]
    ) or any("evidenceSpans" in item or "identityQualifiers" in item for item in patch["relations"])
    try:
        graph_enabled = entity_graph.validate_taxonomy_scope(scope, required=graph_fields)
    except EntityGraphError as error:
        raise queries.MemoryAccessError(error.status, error.code) from error
    from app.repositories.memory_entity_graph import prepare_graph_patch
    if graph_enabled:
        for candidate in patch["memories"]:
            evidence.update(_evidence(scope, _refs(candidate["evidenceRefs"]),
                                      _refs(candidate["sourceSessionRefs"])))
        for relation in patch["relations"]:
            evidence.update(_evidence(scope, _refs(relation["evidenceRefs"])))
        try:
            graph_metadata, graph_relations = prepare_graph_patch(patch, scope, subject, evidence)
        except EntityGraphError as error:
            raise queries.MemoryAccessError(error.status, error.code) from error
    else:
        graph_metadata, graph_relations = {}, {}
    for local_ref, graph in graph_metadata.items():
        if graph.get("candidateKey"):
            local_entities[local_ref] = graph["candidateKey"]

    originals = {candidate["localRef"]: candidate for candidate in patch["memories"]}
    old_records = current_state().scan(f"subjects/{subject}/memories/")
    seen_content = {}
    seen_keys = {}
    seen_intervals = {}
    update_targets = set()
    for candidate in patch["memories"]:
        _check_part(candidate, originals)
        sessions = _refs(candidate["sourceSessionRefs"])
        candidate_refs = _refs(candidate["evidenceRefs"])
        if not graph_enabled:
            evidence.update(_evidence(scope, candidate_refs, sessions))
        from app.repositories.memory_document_sources import approved_event, supported_value
        candidate_events = [evidence[ref]["event"] for ref in candidate_refs]
        _require(all(approved_event(event, completed_only=True) for event in candidate_events), "stale_reference")
        if any(event.get("eventType") == "flow.document_fragment" for event in candidate_events):
            _require(isinstance(candidate["content"], dict)
                     and candidate["content"].get("category") in {"entity", "fact"}, "insufficient_evidence")
        if any(event.get("eventType") == "attachment.registered" for event in candidate_events):
            _require(any(event.get("eventType") == "flow.document_fragment" for event in candidate_events),
                     "insufficient_evidence")
        if isinstance(candidate["content"], dict):
            literal = candidate["content"].get("value", candidate["content"].get("name"))
            _require(supported_value(literal, candidate_events),
                     "insufficient_evidence")
        # A chat-bound extraction can read chat even when the proposal only cites OA.
        from_chat = bool(scope.get("bindingRef")) or any(
            evidence[ref]["event"].get("sessionType") in {"astrbot_chat", "stubuddy_chat"} for ref in candidate_refs
        )
        oa_fact = (not from_chat and candidate["memoryType"] == "fact"
                   and isinstance(content := candidate["content"], dict) and content.get("category") == "fact"
                   and all(event.get("sessionType") == "moyin_flow_task" for event in candidate_events))
        support = supports.prepare_candidate_supports(candidate, evidence) if oa_fact else None
        record = None
        target = candidate.get("expectedMemoryRef")
        if target is not None:
            _reference(target)
            record = queries.memory_record(scope, target)
            _require(record is not None, "forbidden")
            _require(not from_chat or record.get("sourceType") != "business_event", "forbidden")
            revision = candidate.get("expectedRevision")
            _require(type(revision) is int and revision >= 1)
            _require(record["version"] == revision, "stale_reference")
            _require(patch["baseRevisions"].get(target) == revision, "stale_reference")
            _require(record["memoryType"] == candidate["memoryType"], "conflict")
            _require(target not in update_targets, "conflict")
            update_targets.add(target)
            _require((record.get("status") != "active" and support is None) or (
                record["content"] == candidate["content"] and all(
                    candidate.get(field) == record.get(field) for field in ("validFrom", "validUntil") if field in candidate)), "conflict")
        else:
            _require("expectedRevision" not in candidate)

        content = candidate["content"]
        if isinstance(content, dict) and content.get("category") == "fact":
            _require(isinstance(content.get("predicate"), str) and 0 < len(content["predicate"]) <= 128)
            _require("value" in content)
            _require(bool(content.get("subjectMemoryRef")) != bool(content.get("subjectLocalRef")))
            if content.get("subjectLocalRef"):
                _require(content["subjectLocalRef"] in local_entities, "insufficient_evidence")
            if content.get("subjectMemoryRef"):
                _reference(content["subjectMemoryRef"])
                _require(queries.memory_record(scope, content["subjectMemoryRef"]) is not None, "forbidden")
        start = _date(candidate["validFrom"]) if "validFrom" in candidate else None
        end = _date(candidate["validUntil"]) if candidate.get("validUntil") else None
        _require(not start or not end or start < end)
        graph = graph_metadata.get(candidate["localRef"])
        content_key = (digest(["entityGraph", graph["candidateKey"]])
                       if graph and graph.get("candidateKey") else
                       _content_key(candidate["memoryType"], content, local_entities, scope))
        comparison = _comparison_key(content, local_entities, scope)
        value_hash = digest(content.get("value")) if comparison else None
        if comparison and support is None:
            _require(comparison not in seen_keys or seen_keys[comparison] == value_hash, "conflict")
            seen_keys[comparison] = value_hash
        duplicate = seen_content.get(content_key)
        interval = [start, end]
        if duplicate:
            _require(seen_intervals[content_key] == interval, "ambiguous")
        for key, previous in old_records:
            if previous.get("status") not in {"active", "proposed"}:
                continue
            if previous.get("validUntil") and previous["validUntil"] <= now():
                continue
            previous_ref = key.rsplit("/", 1)[-1]
            if previous_ref == target:
                continue
            # Recheck historical evidence before using it as a duplicate/conflict authority.
            try:
                visible = queries.memory_record(scope, previous_ref)
            except queries.MemoryAccessError as error:
                if error.status not in {"forbidden", "stale_reference", "insufficient_evidence"}:
                    raise
                continue
            if visible is None:
                continue
            previous_graph = previous.get("entityGraph", {})
            previous_key = (digest(["entityGraph", previous_graph["candidateKey"]])
                            if previous_graph.get("candidateKey") else
                            _content_key(previous["memoryType"], previous["content"], {}, scope))
            if previous_key == content_key:
                _require(all(candidate.get(field) == previous.get(field) for field in ("validFrom", "validUntil") if field in candidate), "ambiguous")
                duplicate = previous_ref
            if support is None and comparison and previous.get("comparisonKey") == comparison:
                _require(digest(previous["content"].get("value")) == value_hash, "conflict")
        if record is not None and record["content"] == content and all(
                candidate.get(field) == record.get(field) for field in ("validFrom", "validUntil") if field in candidate):
            duplicate = target
        source_type = ("unified_task_extraction" if scope["subject"]["userId"].startswith("u_")
                       else "chat_extraction" if from_chat else "business_event")
        item = {**copy.deepcopy(candidate), "outcome": "duplicate" if duplicate else "accepted",
                "sourceType": source_type}
        if duplicate:
            item["duplicateRef"] = duplicate
        if support is not None:
            item["sourceSupport"] = support
        if comparison:
            item["comparisonKey"] = comparison
        if graph:
            item["entityGraph"] = graph
        prepared.append(item)
        seen_content.setdefault(content_key, candidate["localRef"])
        seen_intervals.setdefault(content_key, interval)

    relation_local_refs = set()
    for relation in patch["relations"]:
        _object(relation, ("localRef", "leftMemoryRef", "rightMemoryRef", "predicate", "evidenceRefs",
                           "evidenceSpans", "identityQualifiers", "rationale"),
                ("localRef", "leftMemoryRef", "rightMemoryRef", "predicate", "evidenceRefs"))
        _reference(relation["localRef"])
        _require(relation["localRef"] not in refs | relation_local_refs)
        relation_local_refs.add(relation["localRef"])
        _require(isinstance(relation["predicate"], str)
                 and re.fullmatch(r"[a-z][a-z0-9_]{0,63}", relation["predicate"]) is not None)
        _require(relation["leftMemoryRef"] != relation["rightMemoryRef"])
        for endpoint in (relation["leftMemoryRef"], relation["rightMemoryRef"]):
            _reference(endpoint)
            _require(endpoint in refs or queries.memory_record(scope, endpoint) is not None, "forbidden")
        if not graph_enabled:
            evidence.update(_evidence(scope, _refs(relation["evidenceRefs"])))
    for continuation in patch["continuations"]:
        _object(continuation, ("fromSessionRef", "toSessionRef", "relation", "eventRange", "evidenceRefs"),
                ("fromSessionRef", "toSessionRef", "relation", "evidenceRefs"))
        source, target = (queries.load_session(scope, continuation[key]) for key in ("fromSessionRef", "toSessionRef"))
        _require(source["meta"]["sessionId"] != target["meta"]["sessionId"])
        _require(continuation["relation"] in {"continue_same_thread", "related_only"})
        if continuation["relation"] == "continue_same_thread":
            left, right = source["meta"].get("chat", {}), target["meta"].get("chat", {})
            _require(right.get("boundary") == "idle", "forbidden")
            _require(all(left.get(key) == right.get(key) and left.get(key) for key in
                         ("bindingId", "bindingGeneration", "platformId", "peerKey")), "forbidden")
            _require(right.get("previousEpisodeId") == source["meta"]["sessionId"], "insufficient_evidence")
        if "eventRange" in continuation:
            event_range = _object(continuation["eventRange"], ("fromSeq", "throughSeq"), ("fromSeq", "throughSeq"))
            _require(all(type(value) is int for value in event_range.values()))
            _require(1 <= event_range["fromSeq"] <= event_range["throughSeq"] <= source["asOfSessionSeq"])
        evidence.update(_evidence(scope, _refs(continuation["evidenceRefs"]),
                                  [continuation["fromSessionRef"], continuation["toSessionRef"]]))
    prepared_relations = [{**relation, **({"entityGraph": graph_relations[relation["localRef"]]}
                           if relation["localRef"] in graph_relations else {})}
                          for relation in patch["relations"]]
    return prepared, evidence, prepared_relations


def validate_patch(input_value, scope):
    subject = queries.authorize_scope(scope)
    prepared, evidence, _ = _evaluate(input_value, scope, subject)
    tx = current_state()
    _require(len(tx.scan(_base(subject) + "validations/", limit=65)) < 64, "limit_exceeded")
    validation_ref = uuid.uuid4().hex
    patch_hash = digest(input_value)
    tx.put(_base(subject) + "validations/" + validation_ref, {
        "subjectKey": subject, "scopeHash": digest(scope), "patch": copy.deepcopy(input_value),
        "sourceSessionRefs": sorted({item["sessionRef"] for item in evidence.values()}),
        "validationHash": patch_hash, "memoryStateHash": _memory_state(subject),
        "evidenceHashes": {ref: item["eventHash"] for ref, item in evidence.items()},
        "createdAt": now(), "expiresAt": (datetime.now(UTC) + timedelta(minutes=15)).isoformat(),
    })
    return queries.result("ok", {"validatedPatchRef": validation_ref, "validationHash": patch_hash,
                                   "outcomes": [_validation_outcome(row) for row in prepared]},
                          evidence_refs=list(evidence),
                          source_versions=sorted({item["sourceVersion"] for item in evidence.values()}))


def commit_patch(input_value, scope):
    subject = queries.authorize_scope(scope)
    _object(input_value, ("validatedPatchRef", "validationHash", "operationId"),
            ("validatedPatchRef", "validationHash", "operationId"))
    _reference(input_value["validatedPatchRef"])
    _require(input_value["operationId"] == scope["operationId"], "forbidden")
    tx = current_state()
    jobs.persist_pending_commit(scope, input_value)
    receipt_key = _base(subject) + "operations/" + digest(input_value["operationId"])
    receipt = tx.get(receipt_key)
    if receipt is not None:
        _require(receipt["validatedPatchRef"] == input_value["validatedPatchRef"], "conflict")
        _require(receipt["validationHash"] == input_value["validationHash"], "conflict")
        _require(receipt["scopeHash"] == digest(scope), "forbidden")
        _recheck_evidence(scope, receipt["evidenceHashes"])
        return queries.result("ok", copy.deepcopy(receipt["receipt"]), evidence_refs=list(receipt["evidenceHashes"]))
    validation = tx.get(_base(subject) + "validations/" + input_value["validatedPatchRef"])
    _require(validation is not None, "stale_reference")
    _require(validation["scopeHash"] == digest(scope), "forbidden")
    _require(validation["validationHash"] == input_value["validationHash"], "conflict")
    _require(validation["expiresAt"] > now(), "stale_reference")
    _require(validation["memoryStateHash"] == _memory_state(subject), "stale_reference")
    _recheck_evidence(scope, validation["evidenceHashes"])
    prepared, evidence, prepared_relations = _evaluate(validation["patch"], scope, subject)
    _require({ref: item["eventHash"] for ref, item in evidence.items()} == validation["evidenceHashes"], "stale_reference")
    saved_changes, saved_deleted = copy.deepcopy(tx.changes), set(tx.deleted)
    try:
        receipt_data = _apply(subject, prepared, validation["patch"], evidence, scope,
                              input_value["validationHash"], prepared_relations)
        tx.put(receipt_key, {"subjectKey": subject, "scopeHash": digest(scope),
                             "validatedPatchRef": input_value["validatedPatchRef"],
                             "validationHash": input_value["validationHash"],
                             "evidenceHashes": validation["evidenceHashes"], "receipt": receipt_data})
        tx.delete(_base(subject) + "validations/" + input_value["validatedPatchRef"])
    except BaseException:
        tx.changes, tx.deleted = saved_changes, saved_deleted
        raise
    return queries.result("ok", receipt_data, evidence_refs=list(evidence),
                          source_versions=sorted({item["sourceVersion"] for item in evidence.values()}))


def _validation_outcome(row):
    graph = row.get("entityGraph")
    if not graph or "identityStatus" not in graph:
        return {"localRef": row["localRef"], "outcome": row["outcome"]}
    return {"localRef": row["localRef"],
            "outcome": "link_existing" if row["outcome"] == "duplicate" else "create_candidate",
            "classificationStatus": graph["classificationStatus"],
            "identityStatus": graph["identityStatus"]}


def _apply(subject, prepared, patch, evidence, scope, validation_hash, prepared_relations):
    tx = current_state()
    at = now()
    local_refs = {}
    revisions = {}
    memory_changes = []
    graph_sessions = set()
    graph_evidence_refs = set()
    for candidate in prepared:
        if candidate["outcome"] == "duplicate":
            ref = local_refs.get(candidate["duplicateRef"], candidate["duplicateRef"])
            local_refs[candidate["localRef"]] = ref
            old = tx.get(f"subjects/{subject}/memories/" + ref)
            if old:
                revisions[ref] = old["version"]
            continue
        ref = candidate.get("expectedMemoryRef") or str(uuid.uuid4())
        local_refs[candidate["localRef"]] = ref
    for candidate in prepared:
        if candidate["outcome"] == "duplicate":
            continue
        ref = local_refs[candidate["localRef"]]
        key = f"subjects/{subject}/memories/" + ref
        old = tx.get(key)
        content = copy.deepcopy(candidate["content"])
        if isinstance(content, dict) and content.get("subjectLocalRef"):
            content["subjectMemoryRef"] = local_refs[content.pop("subjectLocalRef")]
        refs = candidate["evidenceRefs"]
        record = {
            "memoryType": candidate["memoryType"], "content": content,
            "sourceType": candidate["sourceType"],
            "sourceRef": refs[0], "status": "proposed", "confidence": 0.0,
            "consentScope": "memory_extraction", "allowedUses": ["memory_extraction"],
            "validFrom": candidate.get("validFrom", at), "validUntil": candidate.get("validUntil"),
            "createdAt": old["createdAt"] if old else at, "updatedAt": at,
            "version": int(old["version"]) + 1 if old else 1,
            "evidenceRefs": refs, "sourceSessionRefs": candidate["sourceSessionRefs"],
            "evidenceDigests": {item: evidence[item]["eventHash"] for item in refs},
            "sourceVersions": sorted({evidence[item]["sourceVersion"] for item in refs}),
            "sourceWatermarks": {evidence[item]["sessionRef"]: evidence[item]["sourceWatermark"] for item in refs},
            "aliases": content.get("aliases", []) if isinstance(content, dict) else [], "conflicts": [],
        }
        if candidate.get("comparisonKey"):
            record["comparisonKey"] = candidate["comparisonKey"]
        if candidate["sourceType"] == "unified_task_extraction":
            record["sourceSubject"] = scope["subject"]
        if candidate.get("entityGraph"):
            record["entityGraph"] = copy.deepcopy(candidate["entityGraph"])
            if record["entityGraph"].get("candidateKey"):
                record["entityGraph"]["candidateRef"] = ref
        if isinstance(content, dict) and content.get("category") == "fact":
            parent = content.get("qualifiers", {}).get("derivedFrom")
            if parent:
                record["derivedFromMemoryRef"] = local_refs[parent]
        if old and old["content"] != content:
            _retire_memory_parts(subject, ref, "superseded", at)
        _check_capacity(subject, ref, record)
        tx.put(key, record)
        revisions[ref] = record["version"]
        if candidate.get("entityGraph"):
            change = "created" if old is None else "updated"
            memory_changes.append({"memoryRef": ref, "revision": record["version"], "change": change})
            graph_sessions.update(candidate.get("sourceSessionRefs", []))
            graph_evidence_refs.update(refs)
    for candidate in prepared:
        support = candidate.get("sourceSupport")
        if support is not None:
            memory_ref = local_refs[candidate["localRef"]]
            support_key = _base(subject) + "candidateSupports/" + memory_ref + "/" + support["supportId"]
            is_new_support = tx.get(support_key) is None
            supports.merge_support(subject, local_refs[candidate["localRef"]], support)
            if is_new_support and candidate.get("entityGraph"):
                record = tx.get(f"subjects/{subject}/memories/" + memory_ref)
                memory_changes.append({"memoryRef": memory_ref, "revision": record["version"], "change": "supported"})
                graph_sessions.update(candidate.get("sourceSessionRefs", []))
                graph_evidence_refs.update(candidate.get("evidenceRefs", []))
    for ref in local_refs.values():
        if ref not in revisions:
            record = tx.get(f"subjects/{subject}/memories/" + ref)
            _require(record is not None, "stale_reference")
            revisions[ref] = record["version"]
    relation_refs = []
    relation_changes = []
    for relation in prepared_relations:
        row = {**copy.deepcopy(relation), "subjectKey": subject, "status": "proposed", "createdAt": at}
        for side in ("leftMemoryRef", "rightMemoryRef"):
            row[side] = local_refs.get(row[side], row[side])
        _require(row["leftMemoryRef"] != row["rightMemoryRef"], "invalid_request")
        ref, changed = _save_relation(subject, row, at)
        relation_refs.append(ref)
        if changed and row.get("entityGraph"):
            saved = tx.get(_base(subject) + "relations/" + ref)
            relation_changes.append({"relationRef": ref, "revision": saved.get("version", 1),
                                     "change": "created" if saved.get("version", 1) == 1 else "supported"})
            graph_sessions.update(row["entityGraph"].get("sourceSessionRefs", []))
            graph_evidence_refs.update(row.get("evidenceRefs", []))
    for continuation in patch["continuations"]:
        ref = str(uuid.uuid4())
        tx.put(_base(subject) + "continuations/" + ref, {
            **copy.deepcopy(continuation), "subjectKey": subject, "status": "proposed", "createdAt": at,
        })
        relation_refs.append(ref)
    result = {"operationStatus": "committed", "operationId": scope["operationId"],
            "validationHash": validation_hash, "memoryRefs": list(dict.fromkeys(local_refs.values())),
            "revisions": revisions, "relationRefs": list(dict.fromkeys(relation_refs)), "committedAt": at}
    if (memory_changes or relation_changes) and graph_sessions:
        from app.repositories.memory_flow_sessions import queue_memory_graph_event
        queue_memory_graph_event(subject, sorted(graph_sessions), "memory.revision_committed",
            scope["operationId"], at, {
                "operationId": scope["operationId"],
                "memoryChanges": memory_changes,
                "relationChanges": relation_changes,
                "memoryRefs": sorted({item["memoryRef"] for item in memory_changes}),
                "relationRefs": sorted({item["relationRef"] for item in relation_changes}),
                "evidenceRefs": sorted(graph_evidence_refs),
                "sourceSessionRefs": sorted(graph_sessions),
            })
    return result


def _save_relation(subject, row, at):
    tx = current_state()
    graph = row.get("entityGraph")
    if not graph:
        ref = str(uuid.uuid4())
        tx.put(_base(subject) + "relations/" + ref, row)
        return ref, True
    identity = digest([subject, graph["taxonomyVersion"], row["leftMemoryRef"],
                       row["rightMemoryRef"], row["predicate"], graph["identityQualifiers"]])
    index_key = _base(subject) + "relationIdentity/" + identity
    ref = tx.get(index_key) or str(uuid.uuid4())
    old = tx.get(_base(subject) + "relations/" + ref)
    support = {item["stableEvidenceKey"]: item for item in graph["evidenceSpans"]}
    if old:
        previous_support = {item["stableEvidenceKey"]: item for item in old["entityGraph"]["evidenceSpans"]}
        merged_support = {**previous_support, **support}
        changed = (set(merged_support) != set(previous_support)
                   or set(row["evidenceRefs"]) - set(old.get("evidenceRefs", [])) != set())
        if not changed:
            return ref, False
        support = merged_support
        row["createdAt"] = old["createdAt"]
        row["evidenceRefs"] = sorted(set(old["evidenceRefs"]) | set(row["evidenceRefs"]))
    row["entityGraph"]["evidenceSpans"] = sorted(support.values(), key=lambda item: item["stableEvidenceKey"])
    row["entityGraph"]["sourceSessionRefs"] = sorted({item["sessionRef"] for item in support.values()})
    row["version"] = int(old.get("version", 1)) + 1 if old else 1
    row["updatedAt"] = at
    tx.put(_base(subject) + "relations/" + ref, row)
    tx.put(index_key, ref)
    return ref, True
