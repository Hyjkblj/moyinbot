import pytest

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
