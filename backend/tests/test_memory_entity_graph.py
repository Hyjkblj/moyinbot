"""Targeted regressions for the graph contract through the actual host gateway."""
import copy
import json
from types import SimpleNamespace

import pytest
import test_memory_agent_gateway as fixtures

from app.domain.memory_entity_graph import normalize_name, taxonomy_snapshot
from app.services.memory_agent_gateway import execute_request

query_state = fixtures.query_state


def call(env, action, value, *, scope=None):
    return execute_request({"action": action, "input": value, "scope": scope or env.scope})


@pytest.fixture
def graph_env(query_state):
    tx, (first, second) = query_state
    records = [json.loads(line) for line in first["path"].read_text(encoding="utf-8").splitlines()]
    records[1]["payload"]["text"] = "24软件工程3班"
    records[2]["payload"]["text"] = "两个实体分别出现，但本事件没有关系依据"
    first["path"].write_text("\n".join(json.dumps(row, ensure_ascii=False) for row in records) + "\n",
                            encoding="utf-8")
    taxonomy = taxonomy_snapshot()
    scope = {**copy.deepcopy(first["scope"]), "taxonomyVersion": taxonomy["taxonomyVersion"],
             "taxonomyHash": taxonomy["taxonomyHash"]}
    env = SimpleNamespace(tx=tx, scope=scope, first=first, second=second, subject=first["subject"],
                          event_ref=records[1]["eventId"], session_ref=first["sid"])
    page = call(env, "get_session_events", {"sessionRef": env.session_ref, "fromSeq": 1, "throughSeq": 1})
    assert page["status"] == "ok", page
    env.token = page["data"]["sourceEvidence"][0]["sourceEvidenceRef"]
    return env


def span(env, start, end):
    return {"sourceEvidenceRef": env.token, "span": [start, end], "unit": "unicode_codepoint"}


def patch_for(env):
    evidence = {"evidenceRefs": [env.event_ref], "sourceSessionRefs": [env.session_ref]}
    return {"baseRevisions": {}, "continuations": [], "memories": [
        {"localRef": "class", "memoryType": "fact", **evidence,
         "content": {"category": "entity", "entityKind": "group", "entityType": "class_group",
                     "name": "24软件工程3班", "identifiers": {}, "qualifiers": {}},
         "evidenceSpans": [span(env, 0, 8)]},
        {"localRef": "program", "memoryType": "fact", **evidence,
         "content": {"category": "entity", "entityKind": "academic_object",
                     "entityType": "academic_program", "name": "软件工程",
                     "identifiers": {}, "qualifiers": {}},
         "evidenceSpans": [span(env, 2, 6)]},
    ], "relations": [{"localRef": "class-program", "leftMemoryRef": "class",
                      "rightMemoryRef": "program", "predicate": "belongs_to_program",
                      "identityQualifiers": {}, "evidenceRefs": [env.event_ref],
                      "evidenceSpans": [span(env, 0, 8)],
                      "rationale": "来源班名包含专业片段，仅提议候选关联。"}]}


def commit(env, patch):
    validation = call(env, "validate_memory_patch", patch)
    assert validation["status"] == "ok", validation
    handle = {"validatedPatchRef": validation["data"]["validatedPatchRef"],
              "validationHash": validation["data"]["validationHash"],
              "operationId": env.scope["operationId"]}
    response = call(env, "commit_memory_patch", handle)
    assert response["status"] == "ok", response
    return validation, handle, response


def test_taxonomy_is_host_owned_and_version_fenced(graph_env):
    env = graph_env
    response = call(env, "get_entity_taxonomy", {})
    assert response["data"] == taxonomy_snapshot()
    assert response["data"]["taxonomyHash"].startswith("sha256:")
    assert all(item.get("displayName") and item.get("status") == "active"
               for item in response["data"]["entityTypes"])
    assert all(item.get("displayName") and item.get("status") == "active"
               for item in response["data"]["relations"])
    assert call(env, "get_entity_taxonomy", {"studentId": "2"})["status"] == "invalid_request"
    stale = {**env.scope, "taxonomyHash": "sha256:" + "0" * 64}
    assert call(env, "get_entity_taxonomy", {}, scope=stale)["status"] == "stale_reference"
    assert normalize_name("  ＡＢ  软件工程  ") == "ab 软件工程"


def test_graph_gateway_commit_preserves_candidates_and_exact_retry(graph_env):
    env = graph_env
    validation, handle, response = commit(env, patch_for(env))
    assert all(row["identityStatus"] == "candidate" for row in validation["data"]["outcomes"])
    memories = env.tx.scan(f"subjects/{env.subject}/memories/")
    assert len(memories) == 2
    assert {row["content"]["entityType"] for _, row in memories} == {"class_group", "academic_program"}
    for key, row in memories:
        assert row["status"] == "proposed"
        assert row["entityGraph"]["candidateRef"] == key.rsplit("/", 1)[-1]
        assert row["entityGraph"]["evidenceSpans"][0]["unit"] == "unicode_codepoint"
        assert "sourceEvidenceRef" not in row["entityGraph"]["evidenceSpans"][0]
    relations = env.tx.scan(f"subjects/{env.subject}/memoryAgent/relations/")
    assert len(relations) == 1 and relations[0][1]["entityGraph"]["relationStatus"] == "candidate"
    assert call(env, "commit_memory_patch", handle)["data"] == response["data"]
    assert len(env.tx.scan(f"subjects/{env.subject}/memories/")) == 2


def test_search_entities_returns_exact_name_candidates_without_linking_identity(graph_env):
    env = graph_env
    commit(env, patch_for(env))

    result = call(env, "search_entities", {
        "entityType": "class_group", "name": "24软件工程3班",
    })

    assert result["status"] == "ok", result
    rows = result["data"]["entities"]
    assert len(rows) == 1
    assert rows[0]["name"] == "24软件工程3班"
    assert rows[0]["identityStatus"] == "candidate"
    assert rows[0]["matchKind"] == "exact_name_candidate"
    assert rows[0]["sourceSessionRefs"] == [env.session_ref]

    conflict = call(env, "search_entities", {
        "entityType": "class_group", "name": "24软件工程3班",
        "qualifiers": {"institutionId": "different-school"},
    })
    assert conflict["status"] == "ok", conflict
    assert conflict["data"]["entities"] == []

    unregistered = call(env, "search_entities", {
        "entityType": "class_group", "identifiers": {"modelId": "guessed"},
    })
    assert unregistered["status"] == "invalid_request", unregistered


@pytest.mark.parametrize("condition,status", [
    ("unknown_type", "invalid_request"), ("wrong_kind", "invalid_request"),
    ("host_owned_student", "invalid_request"),
    ("unregistered_identifier", "invalid_request"),
    ("unregistered_qualifier", "invalid_request"),
    ("unknown_predicate", "invalid_request"), ("wrong_endpoints", "invalid_request"),
    ("unissued_span", "forbidden"), ("out_of_bounds", "insufficient_evidence"),
    ("wrong_literal", "insufficient_evidence"), ("utf16", "invalid_request"),
    ("boolean_offset", "invalid_request"), ("fact_endpoint", "invalid_request"),
    ("cross_student", "forbidden"), ("missing_taxonomy", "stale_reference"),
])
def test_graph_host_rejects_unverifiable_proposals(graph_env, condition, status):
    env = graph_env
    patch = patch_for(env)
    candidate = patch["memories"][0]
    scope = copy.deepcopy(env.scope)
    if condition == "unknown_type":
        candidate["content"]["entityType"] = "invented_type"
    elif condition == "wrong_kind":
        candidate["content"]["entityKind"] = "person"
    elif condition == "host_owned_student":
        candidate["content"].update(entityKind="person", entityType="student")
    elif condition == "unregistered_identifier":
        candidate["content"]["identifiers"]["inventedId"] = "model-proposed-id"
    elif condition == "unregistered_qualifier":
        candidate["content"]["qualifiers"]["inventedScope"] = "scope"
    elif condition == "unknown_predicate":
        patch["relations"][0]["predicate"] = "invented_predicate"
    elif condition == "wrong_endpoints":
        patch["relations"][0].update(leftMemoryRef="program", rightMemoryRef="class")
    elif condition == "unissued_span":
        candidate["evidenceSpans"][0]["sourceEvidenceRef"] = "unissued-token"
    elif condition == "out_of_bounds":
        candidate["evidenceSpans"][0]["span"] = [0, 80]
    elif condition == "wrong_literal":
        candidate["content"]["name"] = "25软件工程3班"
    elif condition == "utf16":
        candidate["evidenceSpans"][0]["unit"] = "utf16"
    elif condition == "boolean_offset":
        candidate["evidenceSpans"][0]["span"] = [False, 8]
    elif condition == "fact_endpoint":
        other = copy.deepcopy(patch["memories"][1])
        other["content"] = {"category": "fact", "subjectLocalRef": "class",
                            "predicate": "major_name", "value": "软件工程"}
        patch["memories"][1] = other
    elif condition == "cross_student":
        candidate["sourceSessionRefs"] = [env.second["sid"]]
    elif condition == "missing_taxonomy":
        scope.pop("taxonomyVersion")
        scope.pop("taxonomyHash")
    response = call(env, "validate_memory_patch", patch, scope=scope)
    assert response["status"] == status, response
    assert not env.tx.scan(f"subjects/{env.subject}/memories/")
    assert not env.tx.scan(f"subjects/{env.subject}/memoryAgent/validations/")


def test_reissued_token_does_not_duplicate_nodes_or_relation_evidence(graph_env):
    env = graph_env
    _, _, first = commit(env, patch_for(env))
    old_token = env.token
    env.scope = {**env.scope, "taskId": "second-extraction", "operationId": "second-operation"}
    page = call(env, "get_session_events", {"sessionRef": env.session_ref, "fromSeq": 1, "throughSeq": 1})
    env.token = page["data"]["sourceEvidence"][0]["sourceEvidenceRef"]
    assert env.token != old_token
    _, _, second = commit(env, patch_for(env))
    assert first["data"]["memoryRefs"] == second["data"]["memoryRefs"]
    assert first["data"]["relationRefs"] == second["data"]["relationRefs"]
    relation, = env.tx.scan(f"subjects/{env.subject}/memoryAgent/relations/")
    assert len(relation[1]["entityGraph"]["evidenceSpans"]) == 1


def test_candidate_relation_cannot_combine_entities_from_disjoint_events(graph_env):
    env = graph_env
    records = [json.loads(line) for line in env.first["path"].read_text(encoding="utf-8").splitlines()]
    related_event = records[2]
    page = call(env, "get_session_events", {"sessionRef": env.session_ref, "fromSeq": 2, "throughSeq": 2})
    source = next(item for item in page["data"]["sourceEvidence"]
                  if item["evidenceRef"] == related_event["eventId"])
    patch = patch_for(env)
    patch["relations"][0]["evidenceRefs"] = [related_event["eventId"]]
    patch["relations"][0]["evidenceSpans"] = [{
        "sourceEvidenceRef": source["sourceEvidenceRef"], "span": [0, 17], "unit": "unicode_codepoint",
    }]
    response = call(env, "validate_memory_patch", patch)
    assert response["status"] == "insufficient_evidence", response


def test_non_bmp_text_uses_code_point_offsets(graph_env):
    env = graph_env
    records = [json.loads(line) for line in env.first["path"].read_text(encoding="utf-8").splitlines()]
    records[1]["payload"]["text"] = "📘24软件工程3班"
    env.first["path"].write_text("\n".join(json.dumps(row, ensure_ascii=False) for row in records) + "\n",
                                encoding="utf-8")
    env.scope = {**env.scope, "taskId": "unicode-extraction", "operationId": "unicode-operation"}
    page = call(env, "get_session_events", {"sessionRef": env.session_ref, "fromSeq": 1, "throughSeq": 1})
    env.token = page["data"]["sourceEvidence"][0]["sourceEvidenceRef"]
    patch = patch_for(env)
    patch["memories"][0]["evidenceSpans"] = [span(env, 1, 9)]
    patch["memories"][1]["evidenceSpans"] = [span(env, 3, 7)]
    patch["relations"][0]["evidenceSpans"] = [span(env, 1, 9)]
    commit(env, patch)


def test_existing_form_source_anchor_remains_a_fact_subject_not_a_graph_node(graph_env):
    env = graph_env
    anchor_ref = "existing-form-anchor"
    env.tx.put(f"subjects/{env.subject}/memories/{anchor_ref}", {
        "memoryType": "fact",
        "content": {"category": "entity", "entityType": "moyin_form_submission",
                    "name": "Approved form submission", "identifiers": {"submission": "submission-1"}},
        "status": "proposed", "version": 1, "consentScope": "memory_extraction",
        "sourceSessionRefs": [env.session_ref], "evidenceRefs": [],
    })
    details = call(env, "get_memory_details", {"memoryRefs": [anchor_ref]})
    assert details["status"] in {"ok", "partial"}, details
    candidate = {"localRef": "class-fact", "memoryType": "fact",
                 "evidenceRefs": [env.event_ref], "sourceSessionRefs": [env.session_ref],
                 "content": {"category": "fact", "subjectMemoryRef": anchor_ref,
                             "predicate": "class_name", "value": "24软件工程3班"},
                 "evidenceSpans": [span(env, 0, 8)]}
    patch = {"baseRevisions": {}, "memories": [candidate], "relations": [], "continuations": []}
    _, _, committed = commit(env, patch)
    fact_ref = committed["data"]["memoryRefs"][0]
    fact = env.tx.get(f"subjects/{env.subject}/memories/{fact_ref}")
    assert fact["content"]["subjectMemoryRef"] == anchor_ref
    assert "candidateKey" not in fact["entityGraph"]
