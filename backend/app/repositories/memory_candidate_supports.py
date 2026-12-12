"""Independent source sets for values in the existing Memory store."""
from app.core.extension_state import command, current_state
from app.domain.sequence_contract import digest, now


def _prefix(subject, memory_ref):
    return f"subjects/{subject}/memoryAgent/candidateSupports/{memory_ref}/"


def supports_for(subject, memory_ref):
    return [value for _, value in current_state().scan(_prefix(subject, memory_ref))]


@command(read_only=True)
def candidate_state(subject_response=None):
    """Expose the epoch for callers that only need to compare snapshots."""
    return None


def prepare_candidate_supports(candidate, evidence):
    """Keep the cited fragments together as one support, with stable roots."""
    rows, roots, derived = [], set(), False
    value = candidate["content"]["value"]
    for ref in sorted(candidate["evidenceRefs"]):
        item = evidence[ref]
        event = item["event"]
        source, payload = event.get("sourceRef", {}), event.get("payload", {})
        if event.get("sessionType") != "moyin_flow_task" or not source.get("submissionId"):
            return None
        document = payload.get("document", {})
        attachment = payload.get("attachment", {})
        locator = payload.get("fragment", {}).get("locator")
        if not locator:
            answers = payload.get("payloadSnapshot", {})
            field = candidate["content"].get("predicate")
            derived_from = candidate["content"].get("qualifiers", {}).get("sourcePredicate")
            field = derived_from if derived_from in answers else field
            locator = {"field": field} if field in answers else None
            derived |= any(isinstance(entry, dict) and entry.get("fieldId") == field
                           for entry in payload.get("memoryDerivedFields", []))
        asset_hash = document.get("sha256") or attachment.get("sha256")
        roots.add(digest([asset_hash, locator]) if asset_hash else digest([source["submissionId"], locator]))
        rows.append({"eventRef": ref, "eventHash": item["eventHash"], "sessionRef": item["sessionRef"],
                     "watermark": item["sourceWatermark"], "sourceVersion": item["sourceVersion"],
                     "submissionId": source["submissionId"], "locator": locator})
    if not rows:
        return None
    value_hash = digest(value)
    support_id = digest([value_hash, [(row["submissionId"], row["eventHash"], row["locator"]) for row in rows]])
    return {"supportId": support_id, "evidence": rows, "valueHash": value_hash,
            "provenanceRoots": sorted(roots), "independence": "derived" if derived else "unknown"}


def merge_support(subject, memory_ref, support):
    if support is None:
        return
    tx = current_state()
    key = _prefix(subject, memory_ref) + support["supportId"]
    if tx.get(key) is None:
        tx.put(key, {**support, "acceptedAt": now()})
        _touch_projection(subject)


@command
def touch_projection(subject):
    """RPC entry point; internal writers call the pure helper below."""
    return _touch_projection(subject)


def _touch_projection(subject):
    tx = current_state()
    key = f"subjects/{subject}/memoryAgent/candidateEpoch"
    tx.put(key, int(tx.get(key, 0)) + 1)


def candidate_epoch(subject):
    """Pure read used inside other owner commands; not an RPC entry point."""
    tx = current_state()
    return digest([tx.get(f"subjects/{subject}/contentRendering/memoryRevision", 0),
                   tx.get(f"subjects/{subject}/memoryAgent/candidateEpoch", 0)])
