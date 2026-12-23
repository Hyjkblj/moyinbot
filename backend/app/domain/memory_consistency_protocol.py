"""Host-owned comparison obligations and outcomes for consistency protocol v3."""
from collections import defaultdict

from app.domain.sequence_contract import digest

PROTOCOL_VERSION = 3
_IDENTITIES = {"same_fact", "unrelated", "identity_unconfirmed"}
_COMPARISONS = {"match", "incompatible", "value_unresolved"}
_PAGE_KEYS = {"protocolVersion", "snapshotRef", "batchRef", "phase", "alignments", "decisions",
              "coveredPairs", "remainingPairs"}


def pair_ref(target_ref: str, observation_ref: str, candidate_ref: str | None = None) -> str:
    return digest([target_ref, observation_ref, candidate_ref])


def _unique_strings(value):
    if (not isinstance(value, list) or any(not isinstance(item, str) or not item for item in value)
            or len(set(value)) != len(value)):
        raise ValueError("Invalid comparison reference list")
    return set(value)


def validate_comparison_page(batch: dict, output: dict) -> dict:
    """Accept one explicit result or unfinished marker for every issued comparison."""
    # Extra keys a model volunteers are ignored; required keys and every reference
    # obligation below are still enforced.
    if not isinstance(output, dict) or not _PAGE_KEYS <= output.keys():
        raise ValueError("Invalid comparison page")
    header = ("protocolVersion", "snapshotRef", "batchRef", "phase")
    if (output["protocolVersion"] != PROTOCOL_VERSION
            or any(output[key] != batch[key] for key in header)
            or output["phase"] not in {"align", "compare"}):
        raise ValueError("Comparison page does not match its batch")
    alignment = output["phase"] == "align"
    field, unused = ("alignments", "decisions") if alignment else ("decisions", "alignments")
    issued = {pair["pairRef"]: pair for pair in batch["pairs"]}
    covered = _unique_strings(output["coveredPairs"])
    remaining = _unique_strings(output["remainingPairs"])
    if (len(issued) != len(batch["pairs"]) or covered & remaining
            or covered | remaining != issued.keys() or output[unused] != []
            or not isinstance(output[field], list)):
        raise ValueError("Invalid comparison coverage")
    seen = set()
    for row in output[field]:
        if not isinstance(row, dict) or not isinstance(row.get("pairRef"), str):
            raise ValueError("Invalid comparison result")
        ref = row["pairRef"]
        pair = issued.get(ref)
        if pair is None or ref in seen or ref not in covered or row.get("observationRef") != pair["observationRef"]:
            raise ValueError("Unissued or duplicate comparison")
        seen.add(ref)
        if alignment:
            if row.keys() != {"pairRef", "targetRefs", "observationRef", "identity"}:
                raise ValueError("Invalid alignment result")
            if (row["targetRefs"] != [pair["targetRef"]] or not isinstance(row["identity"], str)
                    or row["identity"] not in _IDENTITIES):
                raise ValueError("Invalid alignment target")
        else:
            if (row.keys() not in ({"pairRef", "targetRef", "observationRef", "candidateRef", "status"},
                                   {"pairRef", "targetRef", "observationRef", "candidateRef", "status", "valueSpan"})
                    or row["targetRef"] != pair["targetRef"]
                    or row["candidateRef"] != pair["candidateRef"]
                    or not isinstance(row["status"], str) or row["status"] not in _COMPARISONS):
                raise ValueError("Invalid comparison candidate")
            if "valueSpan" in row:
                span, value = row["valueSpan"], pair.get("observationValue")
                if (not isinstance(span, list) or len(span) != 2 or not isinstance(value, str)
                        or any(type(index) is not int for index in span)
                        or not 0 <= span[0] < span[1] <= len(value)):
                    raise ValueError("Invalid observation span")
                segment = value[span[0]:span[1]]
                if not segment.strip() or value.find(segment) != value.rfind(segment):
                    raise ValueError("Ambiguous observation span")
    if seen != covered:
        raise ValueError("Missing result for a covered comparison")
    return output


def evaluate_pairs(groups, observations, pages, confirmations, coverage, *, confirmation_scope=None) -> dict:
    """Aggregate validated pages and keep the entire job open if any work is missing."""
    result = {"outcome": "incomplete", "reasonCodes": [], "conflicts": [], "matchedRefs": [],
              "skippedPairs": [], "coverage": coverage,
              "snapshotFingerprint": pages[0]["snapshotRef"] if pages else ""}

    def incomplete(code):
        return {**result, "reasonCodes": [code]}

    if coverage.get("status") != "complete" or any(not group["membersComplete"] for group in groups):
        return incomplete("source_coverage_partial")
    target_index = {group["targetRef"]: group for group in groups}
    observation_index = {item["observationRef"]: item for item in observations}
    alignments, decisions = {}, {}
    for page in pages:
        if page["snapshotRef"] != result["snapshotFingerprint"]:
            return incomplete("stale_snapshot")
        for row in page["alignments"]:
            alignments[row["pairRef"]] = row
        for row in page["decisions"]:
            decisions[row["pairRef"]] = row
    field_statuses = defaultdict(set)
    confirmed = set(confirmations)
    by_fact = defaultdict(list)
    for ref, group in target_index.items():
        for obs in observation_index:
            obligation = pair_ref(ref, obs)
            alignment = alignments.get(obligation)
            if alignment is None:
                return incomplete("response_incomplete")
            if alignment["identity"] != "same_fact":
                if alignment["identity"] == "identity_unconfirmed":
                    result["skippedPairs"].append(obligation)
                    field_statuses[obs].add("unaligned")
                continue
            # Group independently by the host-established semantic identity. The source
            # label is never used to combine different entities or reporting periods.
            semantic_key = group.get("comparisonKey") or ref
            for candidate in group["candidates"]:
                decision = decisions.get(pair_ref(ref, obs, candidate["candidateRef"]))
                if decision is None:
                    return incomplete("response_incomplete")
                by_fact[obs, semantic_key].append(decision)
    if any(row["status"] == "value_unresolved" for rows in by_fact.values() for row in rows):
        return incomplete("comparison_unfinished")
    if result["skippedPairs"]:
        result["reasonCodes"].append("identity_unconfirmed")
    for (obs, semantic_key), rows in by_fact.items():
        matches = [row["candidateRef"] for row in rows if row["status"] == "match"]
        if matches:
            result["matchedRefs"].extend(matches)
            field_statuses[obs].add("matched")
            continue
        candidate_refs = sorted({row["candidateRef"] for row in rows})
        conflict_scope = [obs, semantic_key, candidate_refs]
        if confirmation_scope is not None:
            conflict_scope.append(confirmation_scope)
        item_ref = digest(conflict_scope)
        field_statuses[obs].add("conflict" if item_ref not in confirmed else "confirmed")
        if item_ref not in confirmed:
            result["conflicts"].append({"itemRef": item_ref, "observationRef": obs,
                                        "locator": observation_index[obs]["locator"],
                                        "candidateRefs": candidate_refs})
    result["matchedRefs"] = sorted(set(result["matchedRefs"]))
    if result["matchedRefs"]:
        result["reasonCodes"].append("matched_existing")
    if result["conflicts"]:
        result["outcome"] = "conflict"
        result["reasonCodes"].append("new_incompatible_value")
    else:
        result["outcome"] = "passed"
        if not result["reasonCodes"]:
            result["reasonCodes"].append("confirmed_current" if by_fact else "no_comparable_memory")
    priority = ("conflict", "confirmed", "matched", "unaligned")
    result["fieldResults"] = [
        {"locator": item["locator"], "label": item.get("label", ""),
         **({"excerpt": item["context"]["excerpt"]} if item.get("context", {}).get("excerpt") else {}),
         "status": next((status for status in priority if status in field_statuses[ref]), "no_comparable")}
        for ref, item in observation_index.items()
        if item.get("locator") and not item.get("context", {}).get("tableHeader")
    ]
    return result
