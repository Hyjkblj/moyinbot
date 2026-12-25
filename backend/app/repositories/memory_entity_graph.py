"""Prepare graph metadata through the existing Memory patch transaction."""
from __future__ import annotations

from app.core.extension_state import current_state
from app.domain import memory_entity_graph as contract
from app.domain.memory_semantic_parts import verified_part
from app.repositories import memory_agent_queries as queries
from app.repositories.memory_entity_evidence import resolve_spans


def _issued_memory(scope, subject, reference):
    issued = current_state().get(
        f"subjects/{subject}/memoryAgent/issued/" + queries.digest(scope), {})
    revision = issued.get("memories", {}).get(reference, scope.get("expectedRevisions", {}).get(reference))
    if revision is None:
        raise contract.EntityGraphError("unissued_memory_reference", "forbidden")
    record = queries.memory_record(scope, reference)
    if record is None or record["revision"] != revision:
        raise contract.EntityGraphError("entity_reference_changed", "stale_reference")
    return record


def _issued_entity(scope, subject, reference):
    record = _issued_memory(scope, subject, reference)
    content = record.get("content")
    if not isinstance(content, dict) or content.get("category") != "entity":
        raise contract.EntityGraphError("entity_reference_required")
    contract.validate_entity(content)
    return record


def _is_source_anchor(entity_type):
    return contract.source_anchor_definition(entity_type)


def prepare_graph_patch(patch, scope, subject, evidence):
    graph_fields = any(
        "evidenceSpans" in item or (isinstance(item.get("content"), dict)
                                    and "entityKind" in item["content"])
        for item in patch["memories"]
    ) or any("evidenceSpans" in item or "identityQualifiers" in item for item in patch["relations"])
    enabled = contract.validate_taxonomy_scope(scope, required=graph_fields)
    if not enabled:
        return {}, {}
    taxonomy = contract.taxonomy_snapshot()
    metadata = {}
    local_entities = {}
    local_candidates = {candidate["localRef"]: candidate for candidate in patch["memories"]}
    for candidate in patch["memories"]:
        content = candidate["content"]
        if not isinstance(content, dict) or content.get("category") not in {"entity", "fact"}:
            raise contract.EntityGraphError("typed_graph_memory_required")
        spans = resolve_spans(scope, subject, candidate.get("evidenceSpans"), evidence,
                              candidate["evidenceRefs"],
                              literal=(None if content["category"] == "entity"
                                       and _is_source_anchor(content.get("entityType"))
                                       else content.get("name") if content["category"] == "entity"
                                       else content["value"]))
        graph = {"taxonomyVersion": taxonomy["taxonomyVersion"],
                 "taxonomyHash": taxonomy["taxonomyHash"],
                 "evidenceSpans": spans}
        if content["category"] == "entity":
            if len(candidate["sourceSessionRefs"]) != 1:
                raise contract.EntityGraphError("candidate_requires_single_source_session")
            source_anchor = _is_source_anchor(content.get("entityType"))
            if source_anchor:
                anchor = source_anchor
                if (content.get("name") != "Approved form submission"
                        or not isinstance(content.get("identifiers"), dict)
                        or set(content["identifiers"]) != {"submission"}
                        or not isinstance(content["identifiers"].get("submission"), str)):
                    raise contract.EntityGraphError("invalid_source_anchor")
                matching_events = [evidence[ref]["event"] for ref in candidate["evidenceRefs"]
                                   if ref in evidence
                                   and evidence[ref]["sessionRef"] == candidate["sourceSessionRefs"][0]
                                   and evidence[ref]["event"].get("eventType") in {"flow.node_submitted", "task.completed"}
                                   and evidence[ref]["event"].get("sourceRef", {}).get("submissionId")
                                   == content["identifiers"]["submission"]]
                if not matching_events or anchor.get("modelWritable") is not False:
                    raise contract.EntityGraphError("source_anchor_submission_mismatch", "forbidden")
                graph["projectionRole"] = "source_anchor"
                metadata[candidate["localRef"]] = graph
                local_entities[candidate["localRef"]] = candidate
                continue
            contract.validate_entity(content)
            # Identifier text is a proposal until a trusted business adapter verifies it.
            # The first contract phase preserves these objects as local candidates.
            graph.update({"identityKeyVersion": taxonomy["identityKeyVersion"],
                          "identityStatus": "candidate",
                          "projectionRole": "entity"})
            graph["candidateKey"] = contract.graph_digest([
                subject, taxonomy["taxonomyVersion"], content,
                candidate["sourceSessionRefs"][0],
                sorted(span["stableEvidenceKey"] for span in spans),
            ])
            local_entities[candidate["localRef"]] = candidate
        metadata[candidate["localRef"]] = graph

    for candidate in patch["memories"]:
        content = candidate["content"]
        graph = metadata[candidate["localRef"]]
        if content["category"] == "entity" and graph.get("projectionRole") != "source_anchor":
            graph["classificationStatus"] = _classification(content, graph["evidenceSpans"], patch)

    for candidate in patch["memories"]:
        content = candidate["content"]
        spans = metadata[candidate["localRef"]]["evidenceSpans"]
        if content["category"] == "fact":
            if content.get("subjectMemoryRef"):
                entity = _issued_memory(scope, subject, content["subjectMemoryRef"])
                entity_content = entity.get("content")
                if (not isinstance(entity_content, dict) or entity_content.get("category") != "entity"):
                    raise contract.EntityGraphError("fact_requires_entity_subject")
                source_anchor = _is_source_anchor(entity_content.get("entityType"))
                if not source_anchor:
                    contract.validate_entity(entity_content)
                same_session = bool({span["sessionRef"] for span in spans}.intersection(
                    entity.get("sourceSessionRefs", [])))
                if (source_anchor and not same_session
                        or not source_anchor and entity.get("entityGraph", {}).get("identityStatus") != "confirmed"
                        and not same_session):
                    raise contract.EntityGraphError("external_candidate_is_read_only", "forbidden")
            elif content.get("subjectLocalRef") not in local_entities:
                raise contract.EntityGraphError("fact_requires_entity_subject")
        if candidate.get("expectedMemoryRef") and content["category"] == "entity":
            existing = _issued_entity(scope, subject, candidate["expectedMemoryRef"])
            if existing.get("entityGraph", {}).get("candidateKey") != metadata[candidate["localRef"]].get("candidateKey"):
                raise contract.EntityGraphError("candidate_identity_changed", "conflict")

    relation_metadata = {}
    for relation in patch["relations"]:
        endpoints = []
        for endpoint in (relation["leftMemoryRef"], relation["rightMemoryRef"]):
            candidate = local_candidates.get(endpoint)
            if candidate:
                if candidate["content"].get("category") != "entity":
                    raise contract.EntityGraphError("relation_requires_entity_endpoints")
                record = candidate
            else:
                record = _issued_entity(scope, subject, endpoint)
            content = record.get("content") if record else None
            if not isinstance(content, dict) or content.get("category") != "entity":
                raise contract.EntityGraphError("relation_requires_entity_endpoints")
            contract.entity_definition(content.get("entityType"))
            endpoints.append(record)
        qualifiers = relation.get("identityQualifiers", {})
        definition = contract.validate_relation(relation["predicate"],
            endpoints[0]["content"]["entityType"], endpoints[1]["content"]["entityType"], qualifiers)
        spans = resolve_spans(scope, subject, relation.get("evidenceSpans"), evidence,
                              relation["evidenceRefs"])
        relation_sessions = {span["sessionRef"] for span in spans}
        relation_events = {span["sourceEventRef"] for span in spans}
        for endpoint in endpoints:
            graph = metadata.get(endpoint.get("localRef"), endpoint.get("entityGraph", {}))
            if graph.get("identityStatus") != "confirmed":
                if not relation_sessions.intersection(endpoint.get("sourceSessionRefs", [])):
                    raise contract.EntityGraphError("external_candidate_is_read_only", "forbidden")
                entity_events = {span["sourceEventRef"] for span in graph.get("evidenceSpans", [])}
                if not relation_events.intersection(entity_events):
                    raise contract.EntityGraphError("relation_needs_shared_source_event", "insufficient_evidence")
        relation_predicates = taxonomy.get("relationEvidencePredicates", {})
        mapped_predicates = relation_predicates.get(relation["predicate"], [])
        field_mapping = any(span.get("semanticPredicate") in mapped_predicates for span in spans)
        rationale = relation.get("rationale")
        if not field_mapping and (not isinstance(rationale, str) or not 1 <= len(rationale.strip()) <= 1000):
            raise contract.EntityGraphError("relation_evidence_rationale_required", "insufficient_evidence")
        relation_metadata[relation["localRef"]] = {
            "taxonomyVersion": taxonomy["taxonomyVersion"], "taxonomyHash": taxonomy["taxonomyHash"],
            "relationStatus": "candidate", "directed": definition["directed"],
            "identityQualifiers": qualifiers, "evidenceSpans": spans,
            "sourceSessionRefs": sorted(relation_sessions),
        }
    return metadata, relation_metadata


def _classification(content, spans, patch):
    taxonomy = contract.taxonomy_snapshot()
    predicates = taxonomy.get("classificationEvidencePredicates", {})
    if any(span.get("semanticPredicate") in predicates.get(content["entityType"], set())
           for span in spans):
        return "confirmed"
    if content["entityType"] == "academic_program":
        memories = {item["localRef"]: item for item in patch["memories"]}
        for part in memories.values():
            part_content = part.get("content")
            qualifiers = part_content.get("qualifiers", {}) if isinstance(part_content, dict) else {}
            parent = memories.get(qualifiers.get("derivedFrom")) if isinstance(qualifiers, dict) else None
            parent_content = parent.get("content") if parent else None
            if (not isinstance(part_content, dict) or part_content.get("category") != "fact"
                    or part_content.get("predicate") != "major_name"
                    or qualifiers.get("sourcePredicate") != "class_name"
                    or part_content.get("value") != content.get("name")
                    or not isinstance(parent_content, dict) or parent_content.get("predicate") != "class_name"
                    or part["evidenceRefs"] != parent["evidenceRefs"]
                    or part["sourceSessionRefs"] != parent["sourceSessionRefs"]
                    or not verified_part(part_content, parent_content.get("value"))):
                continue
            return "confirmed"
    return "candidate"
