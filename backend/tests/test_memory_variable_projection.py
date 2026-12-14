"""Historical entity context is derived from its own approved source evidence."""
from app.repositories import memory_variable_projection as projection


class MemoryState:
    def __init__(self, records):
        self.records = records

    def get(self, key, default=None):
        return self.records.get(key, default)

    def scan(self, prefix, *, after=None, limit=None):
        rows = sorted((key, value) for key, value in self.records.items()
                      if key.startswith(prefix) and (after is None or key > after))
        return rows[:limit] if limit is not None else rows


def _candidate_page(monkeypatch, verified_identifier):
    subject = "student:1:generation"
    fact_key = f"subjects/{subject}/memories/fact-1"
    entity_key = f"subjects/{subject}/memories/entity-1"
    fact = {
        "sourceType": "business_event", "subjectKey": subject, "status": "active", "version": 1,
        "memoryType": "semantic", "allowedUses": ["oa_consistency"],
        "content": {"category": "fact", "predicate": "project_name", "value": "海岬项目",
                    "subjectMemoryRef": "entity-1", "qualifiers": {}},
    }
    entity = {
        "sourceType": "business_event", "subjectKey": subject, "status": "active", "version": 1,
        "memoryType": "semantic", "allowedUses": ["oa_consistency"],
        "content": {"category": "entity", "entityType": "project", "name": "海岬项目",
                    "identifiers": {"project_no": "P001"}},
    }
    state = MemoryState({fact_key: fact, entity_key: entity})
    monkeypatch.setattr(projection, "current_state", lambda: state)
    monkeypatch.setattr(projection.supports, "candidate_epoch", lambda _subject: "epoch-1")

    def supports_for(_subject, memory_ref):
        return [{"supportId": memory_ref + "-support", "evidence": []}]

    monkeypatch.setattr(projection.supports, "supports_for", supports_for)
    node_for_identifier = {"kind": "form", "title": "项目登记", "infoFields": [
        {"id": "project_no", "label": "项目编号", "type": "text"},
    ]}
    node_for_fact = {"kind": "form", "title": "项目登记", "infoFields": [
        {"id": "project_name", "label": "项目名称", "type": "text"},
    ]}

    def authorized(_connection, _subject, _target, support, _cache, *, context_version=0):
        is_entity = support["supportId"].startswith("entity-")
        event = {
            "eventId": support["supportId"], "eventType": "flow.node_submitted",
            "sourceRef": {"submissionId": "submission-1", "flowId": "flow-1", "flowVersionId": "version-1"},
            "payload": {"payloadSnapshot": {"project_no": verified_identifier if is_entity else "P001",
                                             "project_name": "海岬项目"}},
        }
        return [(event, node_for_identifier if is_entity else node_for_fact,
                 {"flow_title": "项目登记"})]

    monkeypatch.setattr(projection, "_support_events", authorized)
    return projection.candidate_page(None, subject, {"student_account_id": 1}, context_version=1)


def test_candidate_subject_identifier_is_included_only_when_source_label_and_value_match(monkeypatch):
    verified = _candidate_page(monkeypatch, "P001")
    unsupported = _candidate_page(monkeypatch, "P002")

    assert verified["coverage"] == "complete"
    identity = verified["items"][0]["descriptor"]["subjectIdentity"]
    assert identity["entityType"] == "project"
    assert identity["identifiers"] == {"project_id": "P001"}
    assert identity["evidenceRefs"] == ["entity-1-support"]
    assert identity["identifierNamespace"] == "project:project_id"
    assert unsupported["items"][0]["descriptor"]["subjectIdentity"]["identifiers"] == {}
    assert unsupported["items"][0]["comparisonKey"] != verified["items"][0]["comparisonKey"]
