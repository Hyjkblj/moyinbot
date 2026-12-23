"""Versioned entity taxonomy shared with the MemoryAgent through its host gateway."""
from __future__ import annotations

import copy
import hashlib
import json
import re
import unicodedata
from functools import lru_cache
from pathlib import Path


class EntityGraphError(ValueError):
    def __init__(self, code: str, status: str = "invalid_request"):
        self.code = code
        self.status = status
        super().__init__(code)


def _canonical(value) -> bytes:
    # Registry and identity keys use ASCII object keys and integer numbers.
    # This restricted JSON domain has the same encoding under RFC 8785.
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"),
                      allow_nan=False).encode("utf-8")


def graph_digest(value) -> str:
    return hashlib.sha256(_canonical(value)).hexdigest()


@lru_cache(maxsize=1)
def _registry():
    path = Path(__file__).with_name("memory_entity_taxonomy.json")
    value = json.loads(path.read_text(encoding="utf-8"))
    return value, "sha256:" + graph_digest(value)


def taxonomy_snapshot() -> dict:
    value, taxonomy_hash = _registry()
    return {**copy.deepcopy(value), "taxonomyHash": taxonomy_hash}


def validate_taxonomy_scope(scope: dict, *, required: bool = False) -> bool:
    version, taxonomy_hash = scope.get("taxonomyVersion"), scope.get("taxonomyHash")
    if version is None and taxonomy_hash is None and not required:
        return False
    registry, expected_hash = _registry()
    if version != registry["taxonomyVersion"] or taxonomy_hash != expected_hash:
        raise EntityGraphError("entity_taxonomy_refresh_required", "stale_reference")
    return True


def normalize_name(value: str) -> str:
    normalized = " ".join(unicodedata.normalize("NFKC", value).split())
    return re.sub(r"[A-Z]", lambda match: match[0].lower(), normalized)


def entity_definition(entity_type: str) -> dict:
    registry, _ = _registry()
    for definition in registry["entityTypes"]:
        if definition["entityType"] == entity_type:
            return copy.deepcopy(definition)
    raise EntityGraphError("unknown_entity_type")


def source_anchor_definition(entity_type: str) -> dict | None:
    registry, _ = _registry()
    definition = next((item for item in registry["sourceAnchors"]
                       if item["entityType"] == entity_type), None)
    return copy.deepcopy(definition) if definition else None


def validate_entity(content: dict) -> dict:
    definition = entity_definition(content.get("entityType"))
    if content.get("entityKind") != definition["entityKind"]:
        raise EntityGraphError("entity_kind_type_mismatch")
    if content.get("entityType") == "student":
        raise EntityGraphError("student_entity_requires_host_identity")
    if not isinstance(content.get("name"), str) or not normalize_name(content["name"]):
        raise EntityGraphError("entity_name_required")
    for field in ("identifiers", "qualifiers"):
        values = content.get(field, {})
        if (not isinstance(values, dict) or len(values) > 16
                or any(not isinstance(key, str) or not 1 <= len(key) <= 128
                       or not isinstance(value, str) or not 1 <= len(value) <= 512
                       for key, value in values.items())):
            raise EntityGraphError("invalid_entity_identity_fields")
    identifier_keys = set(definition["stableIdentifierKeys"]) | set(definition["identifierScopeKeys"])
    if not content.get("identifiers", {}).keys() <= identifier_keys:
        raise EntityGraphError("unregistered_entity_identifier")
    if not content.get("qualifiers", {}).keys() <= set(definition["requiredIdentityQualifiers"]):
        raise EntityGraphError("unregistered_entity_identity_qualifier")
    return definition


def validate_relation(predicate: str, left_type: str, right_type: str, qualifiers: dict):
    registry, _ = _registry()
    definition = next((item for item in registry["relations"]
                       if item["predicate"] == predicate), None)
    if definition is None:
        raise EntityGraphError("unknown_entity_predicate")
    if [left_type, right_type] not in definition["endpoints"]:
        raise EntityGraphError("entity_relation_endpoint_type_mismatch")
    if (not isinstance(qualifiers, dict)
            or not qualifiers.keys() <= set(definition["identityQualifierKeys"])
            or any(not isinstance(value, str) or not 1 <= len(value) <= 512
                   for value in qualifiers.values())):
        raise EntityGraphError("invalid_relation_identity_qualifiers")
    required = definition.get("requiredQualifiersByTarget", {}).get(right_type, [])
    if not set(required) <= qualifiers.keys():
        raise EntityGraphError("relation_identity_qualifier_required")
    return definition


def parse_evidence_spans(value) -> list[dict]:
    if not isinstance(value, list) or not 1 <= len(value) <= 16:
        raise EntityGraphError("entity_evidence_spans_required")
    output = []
    for item in value:
        if (not isinstance(item, dict)
                or set(item) != {"sourceEvidenceRef", "span", "unit"}
                or not isinstance(item["sourceEvidenceRef"], str)
                or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,255}", item["sourceEvidenceRef"]) is None
                or item["unit"] != "unicode_codepoint"
                or not isinstance(item["span"], list) or len(item["span"]) != 2
                or any(type(offset) is not int for offset in item["span"])
                or not 0 <= item["span"][0] < item["span"][1]):
            raise EntityGraphError("invalid_entity_evidence_span")
        output.append(copy.deepcopy(item))
    if len({graph_digest(item) for item in output}) != len(output):
        raise EntityGraphError("duplicate_entity_evidence_span")
    return output
