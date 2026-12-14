"""Business identity context is typed, exact, and source-verifiable."""

from app.domain.memory_fact_semantics import (
    business_context,
    business_identifier,
    business_subject_type,
    canonical_entity_type,
    canonical_subject_identity,
    comparison_key,
    semantic_descriptor,
)
from app.domain.sequence_contract import digest
from app.repositories.memory_variable_projection import _verified_entity_identity


def _form_source(label, value, *, field_id="identifier"):
    return ({
        "eventType": "flow.node_submitted",
        "payload": {"payloadSnapshot": {field_id: value}},
    }, {
        "kind": "form",
        "infoFields": [{"id": field_id, "label": label, "type": "text"}],
    })


def _xlsx_source(label, value, *, sheet="项目清单", header_cell="B1", value_cell="B2"):
    def event(cell, item):
        return ({
            "eventId": "fragment-" + cell,
            "eventType": "flow.document_fragment",
            "sourceRef": {"submissionId": "submission-1"},
            "payload": {
                "fragment": {"value": item, "locator": {"format": "xlsx", "sheet": sheet, "cell": cell}},
                "document": {"attachmentEventRef": "attachment-1"},
            },
        }, {"kind": "file"})

    return [event(header_cell, label), event(value_cell, value)]


def _verified_entity_identifiers(entity_type, identifiers, sources):
    return {item["identifierKey"]: item["value"]
            for item in _verified_entity_identity(entity_type, identifiers, sources)}


def test_identifier_labels_are_explicit_and_scoped_to_an_entity_type():
    assert business_identifier("项目编号") == {
        "entityType": "project", "identifierKey": "project_id",
    }
    assert business_identifier("课题代码") == {
        "entityType": "project", "identifierKey": "project_id",
    }
    assert business_identifier("课程编号") == {
        "entityType": "course", "identifierKey": "course_id",
    }
    assert business_identifier("编号") is None
    assert business_subject_type("课题名称") == "project"
    assert business_subject_type("手机号") is None


def test_stored_entity_identifiers_are_canonical_and_preserve_leading_zeroes():
    identity = canonical_subject_identity("research_project", {
        "project_no": "P001", "项目代码": "P001",
    })

    assert identity == {"entityType": "project", "identifiers": {"project_id": "P001"}}
    assert canonical_entity_type("student") == "student"


def test_semantic_descriptor_keeps_verified_identity_and_its_source_references():
    descriptor = semantic_descriptor(
        {"category": "fact", "predicate": "project_name", "value": "海岬项目"},
        {"label": "项目名称", "entityRole": "project"},
        {"entityType": "research_project", "identifiers": {"project_no": "P001"},
         "evidenceRefs": ["source-1"]},
        dictionary_version="oa-v2",
    )

    assert descriptor["subjectIdentity"] == {
        "entityType": "project", "identifiers": {"project_id": "P001"}, "evidenceRefs": ["source-1"],
    }
    assert descriptor["identityStatus"] == "verified"
    assert descriptor["predicate"] == "project_name"
    assert descriptor["dictionaryVersion"] == "oa-v2"
    legacy = semantic_descriptor(
        {"category": "fact", "predicate": "project_name", "value": "海岬项目"},
        {"label": "项目名称", "entityRole": "project"},
    )
    assert legacy["dictionaryVersion"] == "oa-v1"


def test_comparison_keys_separate_projects_and_fence_unidentified_entities():
    descriptor = {
        "identityStatus": "verified", "predicate": "project_name", "entityRole": "project",
        "qualifiers": {}, "validTime": {}, "valueType": "text", "unitPolicy": "exact",
        "dictionaryVersion": "oa-v2",
    }
    first = canonical_subject_identity("project", {"project_id": "P001"})
    second = canonical_subject_identity("project", {"project_id": "P002"})

    first_key = digest(first)
    second_key = digest(second)
    assert comparison_key(descriptor, "fact-1", first_key) != comparison_key(descriptor, "fact-2", second_key)
    assert comparison_key(descriptor, "fact-1", "entity-a") != comparison_key(descriptor, "fact-2", "entity-b")
    assert comparison_key(descriptor, "fact-1", first_key) == comparison_key(descriptor, "fact-2", first_key)


def test_entity_identity_requires_exact_approved_form_field_evidence():
    entity_type = "project"
    identifiers = {"project_no": "P001"}

    verified = _verified_entity_identifiers(entity_type, identifiers, [_form_source("项目编号", "P001")])
    generic = _verified_entity_identifiers(entity_type, identifiers, [_form_source("编号", "P001")])
    mismatch = _verified_entity_identifiers(entity_type, identifiers, [_form_source("项目编号", "P002")])
    conflict = _verified_entity_identifiers(entity_type, identifiers, [
        _form_source("项目编号", "P001", field_id="identifier-a"),
        _form_source("项目编号", "P002", field_id="identifier-b"),
    ])

    assert verified == {"project_id": "P001"}
    assert generic == {}
    assert mismatch == {}
    assert conflict == {}


def test_entity_identity_requires_explicit_xlsx_label_and_matching_row():
    identifiers = {"project_id": "P001"}

    verified = _verified_entity_identifiers("project", identifiers, _xlsx_source("项目编号", "P001"))
    different_row = _verified_entity_identifiers(
        "project", identifiers, _xlsx_source("项目编号", "P001", header_cell="B1", value_cell="B5"),
    )
    generic = _verified_entity_identifiers("project", identifiers, _xlsx_source("编号", "P001"))

    assert verified == {"project_id": "P001"}
    assert different_row == {}
    assert generic == {}


def test_business_context_excludes_the_attribute_under_review_and_preserves_scope():
    entries = [
        {"entityType": "project", "identifierKey": "project_id", "value": "P001",
         "evidenceRefs": ["identifier-source"]},
        {"entityType": "course", "qualifierKey": "term", "value": "2026秋",
         "evidenceRefs": ["term-source"]},
    ]

    project = business_context(entries, "project", exclude="project_id")
    course = business_context(entries, "course", exclude="term")
    assert project is None
    assert course is None
    project = business_context(entries, "project")
    assert project["identifierNamespace"] == "project:project_id"
    assert project["evidenceByField"] == {"project_id": ["identifier-source"]}
