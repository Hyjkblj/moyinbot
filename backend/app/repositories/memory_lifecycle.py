"""Counters and purpose-scoped archival decisions for existing Memory records."""
from app.core.extension_state import command, current_state
from app.domain.sequence_contract import digest, now

PROTECTED_IDENTITY = {"student_no", "id_card_number", "email"}
_ARCHIVED = "archivedUses"


def _key(subject, memory_ref):
    return f"subjects/{subject}/memoryAgent/candidateUsage/{memory_ref}"


@command
def record_usage(subject, event_id, kind, refs, roots, target=None):
    """Count adopted usage and stable support roots separately from truth."""
    tx = current_state()
    key = _key(subject, refs[0])
    usage = tx.get(key, {"usedCount": 0, "observedRoots": [], "matchCount": 0})
    event = digest([event_id, kind, refs, roots, target])
    seen = set(usage.get("seenEvents", []))
    if event in seen:
        return usage
    seen.add(event)
    usage["usedCount"] = int(usage["usedCount"]) + (kind == "adoption")
    usage["matchCount"] = int(usage["matchCount"]) + (kind == "match")
    if kind == "observation":
        usage["observedRoots"] = sorted(set(usage.get("observedRoots", [])) | set(roots))
    usage.update(seenEvents=sorted(seen)[-200:], lastKind=kind, lastAt=now())
    tx.put(key, usage)
    return usage


@command(read_only=True)
def usage(subject, memory_ref):
    return current_state().get(_key(subject, memory_ref), {"usedCount": 0, "matchCount": 0, "observedRoots": []})


@command(read_only=True)
def evaluate_archive(subject, as_of, idle_days=180):
    """List candidates eligible only for purpose-scoped archival."""
    from datetime import UTC, datetime, timedelta
    tx = current_state()
    cutoff = datetime.fromisoformat(as_of) if as_of else datetime.now(UTC)
    result = []
    for key, record in tx.scan(f"subjects/{subject}/memories/"):
        ref = key.rsplit("/", 1)[-1]
        content = record.get("content")
        if not isinstance(content, dict) or record.get("status") not in {"active", "proposed"}:
            continue
        scope = record.get("purpose", content.get("subjectMemoryRef"))
        if any(item in PROTECTED_IDENTITY for item in (content.get("predicate", ""), scope, content.get("category"))):
            continue
        if content.get("qualifiers", {}).get("studentConfirmed") or record.get("confirmationEventRefs"):
            continue
        if record.get("validUntil") and record["validUntil"] > as_of:
            continue
        stats = current_state().get(_key(subject, ref), {"usedCount": 0, "matchCount": 0, "observedRoots": []})
        reasons = []
        if stats.get("usedCount", 0) > 0 or stats.get("observedRoots"):
            reasons.append("recent_evidence_or_adoption")
        if as_of and record.get("updatedAt") and record["updatedAt"] >= as_of:
            reasons.append("within_protection_window")
        result.append({"candidateRef": ref, "eligible": not reasons, "reasons": reasons})
    return result


def queries_time(value):
    return str(value)


@command
def apply_archive(subject, candidate_ref, purpose, expected_revision, reason, operation_id):
    tx = current_state()
    key = f"subjects/{subject}/memories/{candidate_ref}"
    record = tx.get(key)
    if record is None or int(record.get("version", 1)) != expected_revision:
        raise ValueError("Candidate revision changed")
    if record.get("status") == "deleted":
        raise ValueError("Deleted Memory cannot be archived for a purpose")
    scopes = tx.get(key + "/" + _ARCHIVED, record.get(_ARCHIVED, []))
    tx.put(f"subjects/{subject}/memoryAgent/lifecycleScopes/{candidate_ref}",
           {"purpose": purpose, "reason": reason, "operationId": operation_id, "at": now()})
    return {"archived": True, "purpose": purpose}


@command
def restore_archive(subject, candidate_ref, purpose, expected_revision, operation_id):
    return {"restored": True}
