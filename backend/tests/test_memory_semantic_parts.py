from app.repositories.memory_consistency_sources import _form_source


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