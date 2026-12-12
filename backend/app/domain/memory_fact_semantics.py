"""Conservative semantic identities derived from host-verified source context."""
from app.domain.memory_semantic_parts import label_for, normalize_predicate
from app.domain.sequence_contract import digest

DICTIONARY_VERSION = "oa-v1"
_IDENTIFIERS = {"student_no", "id_card_number", "phone_number"}
# These attributes need an explicit qualified context before cross-source grouping.
_SCOPE_REQUIRED = {"assessment_score", "assessment_count", "gpa", "total_credits", "thesis_category"}
_SCOPE_KEYS = {"courseId", "examId", "assessmentId", "term", "period", "campus", "programId"}


def semantic_descriptor(content: dict, source_context: dict) -> dict:
    label = source_context.get("label") or content.get("predicate") or ""
    raw_predicate = content.get("predicate") or ""
    role = source_context.get("entityRole", "unknown")
    predicate = normalize_predicate(label) or normalize_predicate(raw_predicate)
    scope = source_context.get("qualifiers") or {}
    qualifiers = {key: value for key, value in scope.items() if key in _SCOPE_KEYS and value is not None}
    value = content.get("value")
    verified = bool(predicate and role != "unknown" and (predicate not in _SCOPE_REQUIRED or qualifiers))
    if predicate in _IDENTIFIERS:
        value_type = "identifier"
    else:
        value_type = ("boolean" if isinstance(value, bool) else "number" if isinstance(value, (int, float))
                      else "text[]" if isinstance(value, list) else "text")
    return {
        "predicate": predicate if verified else raw_predicate,
        "label": label or label_for(predicate) or raw_predicate,
        "entityRole": role, "qualifiers": qualifiers,
        "validTime": source_context.get("validTime") or {},
        "valueType": value_type, "unitPolicy": source_context.get("unitPolicy", "exact"),
        "identityStatus": "verified" if verified else "unresolved",
        "dictionaryVersion": DICTIONARY_VERSION,
    }


def comparison_key(descriptor: dict, source_identity: str) -> str:
    if descriptor["identityStatus"] != "verified":
        return digest([source_identity, descriptor["predicate"]])
    return digest({key: descriptor[key] for key in (
        "predicate", "entityRole", "qualifiers", "validTime", "valueType", "unitPolicy", "dictionaryVersion",
    )})
