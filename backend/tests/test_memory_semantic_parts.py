import json
from unittest.mock import Mock

import pytest

from app.repositories import memory_consistency_sources as sources
from app.repositories.memory_consistency_sources import _form_source
from app.services.excel_memory_worker import _select


def _node():
    return ({"kind": "form", "title": "表单填写",
             "infoFields": [{"id": "k1", "label": "专业班级名", "type": "text"}]},
            {"node_key": "form-1", "flow_title": "流程", "submitted_at": "2026-12-01T00:00:00Z"})


def _ledger(value):
    return {"e1": {"eventType": "flow.node_submitted",
                   "payload": {"payloadSnapshot": {"k1": value}},
                   "sourceRef": {"submissionId": "s1"}}}


def test_form_source_uses_qualifier_label_over_internal_predicate(monkeypatch):
    content = {"category": "fact", "predicate": "field-1796314991673-duhmfml0",
               "value": "24软件工程3班", "qualifiers": {"label": "专业班级名"}}
    item = _form_source(None, content, {"sourceRef": {"submissionId": "s1"}}, _node(),
                        _ledger("24软件工程3班"), {"s1": {"k1": "24软件工程3班"}})
    assert item is not None
    assert item["label"] == "专业班级名"


def test_form_source_matches_field_by_qualifier_label():
    content = {"category": "fact", "predicate": "field-unknown",
               "value": "24软件工程3班", "qualifiers": {"label": "专业班级名"}}
    item = _form_source(None, content, {"sourceRef": {"submissionId": "s1"}}, _node(),
                        _ledger("24软件工程3班"), {"s1": {"k1": "24软件工程3班"}})
    assert item is not None
    assert item["fieldId"] == "k1"


def test_derived_major_requires_the_full_class_in_both_authorized_sources():
    original = "24软件工程3班"
    qualifiers = {"sourcePredicate": "k1", "derivedFrom": "class1", "span": [2, 6]}

    def read(*, submitted=original, stored=original, **changes):
        content = {"category": "fact", "predicate": "major_name", "value": "软件工程",
                   "qualifiers": {**qualifiers, **changes}}
        return _form_source(None, content, {"sourceRef": {"submissionId": "s1"}}, _node(),
                            _ledger(submitted), {"s1": {"k1": stored}})

    item = read()
    assert (item["fieldId"], item["label"], item["value"]) == ("k1", "专业名称", "软件工程")
    assert read(sourcePredicate="class_name") == item
    assert read(stored="24软件工程4班") is None
    assert read(span=[2, 5]) is None
    assert read(sourcePredicate="other") is None
    assert read(derivedFrom="") is None
    assert read(submitted=original * 2, stored=original * 2) is None


def test_prefill_drops_only_the_entity_repeating_the_same_field_answer():
    entity = {"sourceRefs": ["session"], "submissionId": "s1", "fieldId": "k1",
              "label": "专业班级名", "value": "24软件工程3班", "memoryKind": "entity"}
    fact = {**entity, "label": "班级", "memoryKind": "fact"}
    others = [
        {**entity, "sourceRefs": ["other-session"]},
        {**entity, "submissionId": "s2"},
        {**entity, "fieldId": "k2"},
        {**entity, "label": "专业名称"},
        {**entity, "value": "24网络工程3班"},
        {**fact, "value": "24网络工程4班"},
    ]
    assert sources._prefill_candidates([fact, entity, *others]) == [fact, *others]
    assert sources._prefill_candidates([entity, *others, fact]) == [*others, fact]


@pytest.mark.parametrize("purpose", ["form_prefill", "workbook_prefill"])
def test_prefill_counts_verified_answers_before_limiting_candidates(monkeypatch, tmp_path, purpose):
    original = "24软件工程3班"
    event = {**_ledger(original)["e1"], "eventId": "e1", "actor": "student",
             "quality": {"sourceConfirmed": True, "time": "source"}}
    ledger = tmp_path / "sessions" / "flow" / "session.jsonl"
    ledger.parent.mkdir(parents=True)
    ledger.write_text(json.dumps(event), encoding="utf-8")
    monkeypatch.setattr(sources.queries, "state_root", lambda: tmp_path)
    monkeypatch.setattr(sources.queries, "load_session", lambda *a, **kw: {"events": [event], "sourceVersion": "v1"})
    monkeypatch.setattr(sources, "subject_key", lambda *a: "student:1")
    monkeypatch.setattr(sources, "_approved_source", lambda *a: _node())
    connection = Mock()
    connection.execute.return_value.fetchone.return_value = {"payload_snapshot": json.dumps({"k1": original})}
    base = {"sourceType": "business_event", "status": "active", "version": 1,
            "sourceSessionRefs": ["session"], "sourceWatermarks": {"session": 1},
            "evidenceRefs": ["e1"], "evidenceDigests": {"e1": sources.digest(event)}}
    records = [
        ("a", {**base, "content": {"category": "entity", "entityType": "class", "name": original}}),
        ("b", {**base, "content": {"category": "fact", "predicate": "major_name", "value": "软件工程",
                                  "subjectMemoryRef": "a", "qualifiers": {
                                      "derivedFrom": "c", "sourcePredicate": "k1", "span": [2, 6]}}}),
        ("c", {**base, "content": {"category": "fact", "predicate": "k1", "value": original,
                                  "subjectMemoryRef": "a"}}),
    ]
    state = Mock()
    state.scan.return_value = records
    monkeypatch.setattr(sources, "current_state", lambda: state)

    def read(mode=purpose):
        target = {"student_account_id": 1, "flow_id": "target"}
        return sources.read_global_variable_collection(connection, "student:1", target, purpose=mode)

    audit = read("audit")
    assert [item["memoryRef"] for item in audit["items"]] == ["a", "b", "c"]
    assert audit["items"][2]["subjectRef"] == "m1"
    monkeypatch.setattr(sources, "MAX_CANDIDATES", 2)
    snapshot = read()
    assert snapshot["complete"] and read() == snapshot
    assert [(item["ref"], item["memoryRef"], item["value"]) for item in snapshot["items"]] == [
        ("m1", "b", "软件工程"), ("m2", "c", original)]
    assert read("audit")["coverage"] == "partial"

    records[0][1]["version"] += 1
    refreshed = read()
    assert refreshed["items"] == snapshot["items"]
    assert refreshed["fingerprint"] != snapshot["fingerprint"]
    monkeypatch.setattr(sources, "MAX_CANDIDATES", 1)
    assert read()["coverage"] == "partial"
    records[1][1]["status"] = "superseded"
    records[2][1]["evidenceDigests"] = {"e1": "stale"}
    remaining = read()
    assert remaining["complete"] and [item["memoryRef"] for item in remaining["items"]] == ["a"]


@pytest.mark.parametrize("label", ["班级名", "班级名称", "班级", "所在班级", "专业班级名", "class_name"])
def test_workbook_major_requires_a_unique_component_and_consistent_sources(label):
    fields = [{"fieldId": "A2", "fieldLabel": "所学专业", "dataType": "text"}]
    items = [{"ref": "m1", "label": label, "value": "24软件工程3班"}]

    def select(value, *refs):
        return _select(fields, items, {"values": {"A2": {"status": "resolved", "value": value}},
                                       "dependencies": {"A2": list(refs)}})

    assert select("软件工程", "m1") == [{"fieldId": "A2", "value": "软件工程"}]
    assert not select("24软件工程3班", "m1")
    assert not select("网络工程", "m1")
    items.append({"ref": "m2", "label": label, "value": "24网络工程3班"})
    assert not select("软件工程", "m1")
    assert not select("软件工程", "m1", "m2")
