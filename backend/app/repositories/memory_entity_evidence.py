"""Host-issued, source-bound Unicode spans for the versioned graph contract."""
from __future__ import annotations

import copy
import json

from app.core.extension_state import current_state
from app.domain.memory_entity_graph import graph_digest, parse_evidence_spans
from app.repositories import memory_agent_queries as queries


def _source_fields(event):
    payload = event.get("payload", {})
    if not isinstance(payload, dict):
        return []
    fields = []
    if isinstance(payload.get("payloadSnapshot"), dict):
        fields.extend((value, {"path": ["payload", "payloadSnapshot", key], "fieldId": key})
                      for key, value in payload["payloadSnapshot"].items())
    if isinstance(payload.get("text"), str):
        fields.append((payload["text"], {"path": ["payload", "text"]}))
    fragment = payload.get("fragment")
    if isinstance(fragment, dict):
        key = "text" if isinstance(fragment.get("text"), str) else "value"
        fields.append((fragment.get(key), {"path": ["payload", "fragment", key],
                                           "documentLocator": fragment.get("locator", {})}))
    return [(value, locator) for value, locator in fields
            if isinstance(value, (str, int, float, bool))]


def literal_text(value):
    return value if isinstance(value, str) else json.dumps(
        value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def issue_source_spans(response, scope, evidence, issued):
    """Called within the existing issued-reference transaction, after page bounding."""
    fields = response.get("data", {}).get("structuredForm", {}).get("fields", [])
    semantics = {field["key"]: field["predicate"] for field in fields}
    old = copy.deepcopy(issued.get("sourceEvidence", {}))
    output = []
    for evidence_ref, source in evidence.items():
        for value, locator in _source_fields(source["event"]):
            text = literal_text(value)
            if not text:
                continue
            stable = {"sessionRef": source["sessionRef"], "sourceEventRef": evidence_ref,
                      "sourceRevisionHash": source["eventHash"], "locator": locator,
                      "contentHash": graph_digest(value)}
            token = "span-" + graph_digest([queries.digest(scope), stable])
            record = {**stable, "evidenceRef": evidence_ref,
                      "sourceVersion": source["sourceVersion"],
                      "sourceWatermark": source["sourceWatermark"]}
            semantic = semantics.get(locator.get("fieldId"))
            if semantic and source["event"]["eventId"] == response["data"]["structuredForm"]["eventId"]:
                record["semanticPredicate"] = semantic
            old[token] = record
            output.append({"sourceEvidenceRef": token, "evidenceRef": evidence_ref,
                           "locator": locator, "unit": "unicode_codepoint",
                           "codePointLength": len(text),
                           **({"semanticPredicate": semantic} if "semanticPredicate" in record else {})})
    maximum = scope["callBudget"]["maxReferences"]
    truncated = False
    while output and (len(set(issued["evidence"]) | set(issued.get("memories", {})) | set(old)) > maximum
                      or len(queries.canonical({**response, "data": {
                          **response.get("data", {}), "sourceEvidence": output,
                          "sourceEvidenceCoverage": "complete"}})) > queries.MAX_RESPONSE_BYTES):
        removed = output.pop()
        token = removed["sourceEvidenceRef"]
        if token not in issued.get("sourceEvidence", {}):
            old.pop(token, None)
        truncated = True
    if len(set(issued["evidence"]) | set(issued.get("memories", {})) | set(old)) > maximum:
        raise queries.MemoryAccessError("limit_exceeded")
    issued["sourceEvidence"] = old
    response.setdefault("data", {})["sourceEvidence"] = output
    response["data"]["sourceEvidenceCoverage"] = "partial" if truncated else "complete"
    if truncated:
        response["status"], response["coverage"] = "partial", "partial"


def resolve_spans(scope, subject, proposed, evidence, allowed_refs, *, literal=None):
    proposed = parse_evidence_spans(proposed)
    issued = current_state().get(
        f"subjects/{subject}/memoryAgent/issued/" + queries.digest(scope), {})
    if issued.get("expiresAt", "") <= queries.now():
        raise queries.MemoryAccessError("stale_reference")
    output = []
    matched = literal is None
    for item in proposed:
        record = issued.get("sourceEvidence", {}).get(item["sourceEvidenceRef"])
        if not isinstance(record, dict) or record["evidenceRef"] not in allowed_refs:
            raise queries.MemoryAccessError("forbidden", "unissued_source_evidence")
        source = evidence[record["evidenceRef"]]
        if (source["sessionRef"] != record["sessionRef"]
                or source["eventHash"] != record["sourceRevisionHash"]
                or source["sourceVersion"] != record["sourceVersion"]
                or source["sourceWatermark"] != record["sourceWatermark"]):
            raise queries.MemoryAccessError("stale_reference")
        pairs = [(value, locator) for value, locator in _source_fields(source["event"])
                 if locator == record["locator"] and graph_digest(value) == record["contentHash"]]
        if len(pairs) != 1:
            raise queries.MemoryAccessError("stale_reference")
        text = literal_text(pairs[0][0])
        start, end = item["span"]
        if end > len(text):
            raise queries.MemoryAccessError("insufficient_evidence", "source_span_out_of_bounds")
        if literal is not None and text[start:end] == literal_text(literal):
            matched = True
        stable = {key: record[key] for key in (
            "sessionRef", "sourceEventRef", "sourceRevisionHash", "locator", "contentHash")}
        stable["span"] = [start, end]
        output.append({**{key: copy.deepcopy(value) for key, value in record.items()
                          if key != "evidenceRef"},
                       **{key: value for key, value in item.items() if key != "sourceEvidenceRef"},
                       "stableEvidenceKey": graph_digest(stable)})
    if not matched:
        raise queries.MemoryAccessError("insufficient_evidence", "source_span_literal_mismatch")
    return output
