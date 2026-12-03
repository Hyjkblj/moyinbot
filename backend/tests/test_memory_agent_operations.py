import copy
from types import SimpleNamespace

import pytest
import test_memory_agent_gateway as fixtures

from app.repositories import memory_agent_operations as operations
from app.services.memory_agent_gateway import execute_request

query_state = fixtures.query_state


@pytest.fixture
def environment(query_state):
    tx, (first, second) = query_state
    env = SimpleNamespace(scope=first["scope"], subject=first["subject"], session_ref=first["sid"],
                          event_ref=first["events"][0]["eventId"], tx=tx, path=first["path"],
                          events=first["events"], first=first, second=second)
    call(env, "get_session_events", {"sessionRef": env.session_ref})
    return env


def patch_for(env, content="喜欢先看步骤"):
    return {"baseRevisions": {}, "memories": [{
        "localRef": "preference-1", "memoryType": "preference", "content": content,
        "evidenceRefs": [env.event_ref], "sourceSessionRefs": [env.session_ref],
    }], "relations": [], "continuations": []}


def call(env, action, input_value, scope=None):
    return execute_request({"action": action, "scope": scope or env.scope, "input": input_value})


def commit_input(env, validated):
    return {"validatedPatchRef": validated["data"]["validatedPatchRef"],
            "validationHash": validated["data"]["validationHash"], "operationId": env.scope["operationId"]}


def test_validate_and_commit_are_idempotent(environment):
    env = environment
    validation = call(env, "validate_memory_patch", patch_for(env))
    assert validation["status"] == "ok", validation
    assert validation["data"]["outcomes"] == [{"localRef": "preference-1", "outcome": "accepted"}]
    request = commit_input(env, validation)
    committed = call(env, "commit_memory_patch", request)
    assert committed["status"] == "ok", committed
    assert committed["data"]["operationStatus"] == "committed"
    memory_ref, = committed["data"]["memoryRefs"]
    key = f"subjects/{env.subject}/memories/{memory_ref}"
    record = env.tx.get(key)
    assert record["content"] == "喜欢先看步骤"
    assert record["status"] == "proposed"
    assert record["version"] == 1
    assert record["evidenceRefs"] == [env.event_ref]
    assert call(env, "commit_memory_patch", request)["data"] == committed["data"]
    assert len(env.tx.scan(f"subjects/{env.subject}/memories/")) == 1


@pytest.mark.parametrize("condition,status", [
    ("missing_evidence", "insufficient_evidence"), ("cross_session", "forbidden"),
    ("elevate_status", "invalid_request"), ("same_key", "conflict"),
    ("invalid_type", "invalid_request"), ("bad_dates", "invalid_request"),
])
def test_validate_memory_patch_cases(environment, condition, status):
    env = environment
    patch = patch_for(env)
    candidate = patch["memories"][0]
    if condition == "missing_evidence":
        candidate["evidenceRefs"] = ["missing-event"]
    elif condition == "cross_session":
        candidate["sourceSessionRefs"] = [env.second["sid"]]
    elif condition == "elevate_status":
        candidate["content"] = {"status": "confirmed", "value": "teacher identity"}
    elif condition == "invalid_type":
        candidate["memoryType"] = "unknown"
    elif condition == "bad_dates":
        candidate.update(validFrom="2026-11-30T10:00:00Z", validUntil="2026-11-29T10:00:00Z")
    elif condition == "same_key":
        entity = {**candidate, "localRef": "course", "memoryType": "fact",
                  "content": {"category": "entity", "entityType": "course", "name": "Math"}}
        left = {**candidate, "localRef": "grade1", "memoryType": "fact", "content": {
            "category": "fact", "subjectLocalRef": "course", "predicate": "grade", "value": 90}}
        right = {**left, "localRef": "grade2", "content": {**left["content"], "value": 80}}
        patch["memories"] = [entity, left, right]
    assert call(env, "validate_memory_patch", patch)["status"] == status
    assert not env.tx.scan(f"subjects/{env.subject}/memoryAgent/validations/")


@pytest.mark.parametrize("condition,status", [
    ("expiry", "stale_reference"), ("hash", "conflict"), ("operation", "forbidden"),
    ("scope", "forbidden"), ("concurrent", "stale_reference"),
    ("deleted", "forbidden"),
])
def test_commit_memory_patch_cases(environment, condition, status):
    env = environment
    validation = call(env, "validate_memory_patch", patch_for(env))
    assert validation["status"] == "ok", validation
    request = commit_input(env, validation)
    scope = copy.deepcopy(env.scope)
    key = f"subjects/{env.subject}/memoryAgent/validations/" + request["validatedPatchRef"]
    if condition == "expiry":
        stored = env.tx.get(key)
        stored["expiresAt"] = "2000-01-01T00:00:00+00:00"
        env.tx.put(key, stored)
    elif condition == "hash":
        request["validationHash"] = "0" * 64
    elif condition == "operation":
        request["operationId"] = "another-operation"
    elif condition == "scope":
        scope["taskId"] = "another-task"
    elif condition == "concurrent":
        env.tx.put(f"subjects/{env.subject}/memories/concurrent", {"version": 1, "status": "proposed"})
    elif condition == "deleted":
        env.tx.put("deletions/" + env.subject, {"status": "deleting"})
    assert call(env, "commit_memory_patch", request, scope)["status"] == status
    assert not env.tx.scan(f"subjects/{env.subject}/memoryAgent/operations/")


def test_validation_ref_has_scope_and_payload_boundaries(environment):
    env = environment
    validated = call(env, "validate_memory_patch", patch_for(env))
    request = commit_input(env, validated)
    assert call(env, "commit_memory_patch", request)["status"] == "ok"
    changed = {**request, "validationHash": "f" * 64}
    assert call(env, "commit_memory_patch", changed)["status"] == "conflict"
    assert call(env, "get_memory_details", {"memoryRefs": ["unknown-memory"]})["status"] == "stale_reference"


def test_replay_rechecks_original_evidence_hash(environment):
    import json
    env = environment
    validation = call(env, "validate_memory_patch", patch_for(env))
    request = commit_input(env, validation)
    assert call(env, "commit_memory_patch", request)["status"] == "ok"
    records = [json.loads(line) for line in env.path.read_text(encoding="utf-8").splitlines()]
    records[1]["payload"]["text"] = "changed evidence"
    env.path.write_text("\n".join(json.dumps(row) for row in records) + "\n", encoding="utf-8")
    assert call(env, "commit_memory_patch", request)["status"] == "stale_reference"


def test_typed_fact_comparison_is_stable_across_jobs(environment):
    env = environment
    patch = patch_for(env)
    template = patch["memories"][0]
    patch["memories"] = [
        {**template, "localRef": "course", "memoryType": "fact", "content": {
            "category": "object", "entityType": "course", "name": "Math"}},
        {**template, "localRef": "grade", "memoryType": "fact", "content": {
            "category": "fact", "subjectLocalRef": "course", "predicate": "grade", "value": 90}},
    ]
    validation = call(env, "validate_memory_patch", patch)
    assert validation["status"] == "ok", validation
    result = call(env, "commit_memory_patch", commit_input(env, validation))
    assert result["status"] == "ok", result
    entity_ref = next(ref for ref in result["data"]["memoryRefs"]
                      if env.tx.get(f"subjects/{env.subject}/memories/{ref}")["content"]["category"] == "entity")
    different = patch_for(env, {"category": "fact", "subjectMemoryRef": entity_ref,
                                "predicate": "grade", "value": 80})
    different["memories"][0]["memoryType"] = "fact"
    assert call(env, "validate_memory_patch", different)["status"] == "conflict"
    same = copy.deepcopy(different)
    same["memories"][0]["content"]["value"] = 90
    assert call(env, "validate_memory_patch", same)["data"]["outcomes"][0]["outcome"] == "duplicate"


def test_commit_rolls_back_every_staged_change(environment, monkeypatch):
    env = environment
    patch = patch_for(env)
    patch["memories"].append({**patch["memories"][0], "localRef": "another", "content": "other"})
    validation = call(env, "validate_memory_patch", patch)
    before = copy.deepcopy(env.tx.changes)
    original = operations._check_capacity
    calls = 0
    def fail_second(*args):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("injected failure")
        return original(*args)
    monkeypatch.setattr(operations, "_check_capacity", fail_second)
    assert call(env, "commit_memory_patch", commit_input(env, validation))["status"] == "unavailable"
    assert env.tx.changes == before


@pytest.mark.parametrize("content", [
    {"category": "unknown", "value": 1},
    {"category": "entity", "entityType": "course", "name": "Math", "extra": "x"},
    {"category": "fact", "predicate": "grade", "value": 80, "subjectLocalRef": "missing"},
])
def test_typed_content_rejects_unknown_shapes(environment, content):
    assert call(environment, "validate_memory_patch", patch_for(environment, content))["status"] in {
        "invalid_request", "insufficient_evidence"}


def test_flow_evidence_is_not_erased_by_private_chat_cutoff(environment):
    env = environment
    env.tx.put(f"subjects/{env.subject}/sequence/privateErasureAt", "2099-01-01T00:00:00+00:00")
    env.scope = {**env.scope, "taskId": "after-private-erasure"}
    call(env, "get_session_events", {"sessionRef": env.session_ref})
    validation = call(env, "validate_memory_patch", patch_for(env))
    committed = call(env, "commit_memory_patch", commit_input(env, validation))
    assert call(env, "get_memory_details", {"memoryRefs": committed["data"]["memoryRefs"]})["status"] == "ok"


def test_chat_bound_extraction_cannot_label_its_output_as_oa_memory(environment):
    env = environment
    env.tx.put("bindings/chat-binding", {"status": "active", "subjectKey": env.subject, "generation": "chat-gen"})
    env.scope = {**env.scope, "bindingRef": {"bindingId": "chat-binding", "bindingGeneration": "chat-gen"}}
    call(env, "get_session_events", {"sessionRef": env.session_ref})
    validation = call(env, "validate_memory_patch", patch_for(env))
    assert validation["status"] == "ok"
    committed = call(env, "commit_memory_patch", commit_input(env, validation))
    ref, = committed["data"]["memoryRefs"]
    assert env.tx.get(f"subjects/{env.subject}/memories/{ref}")["sourceType"] == "chat_extraction"


def test_duplicate_chain_relations_and_revision_fences(environment):
    env = environment
    patch = patch_for(env)
    template = patch["memories"][0]
    patch["memories"] += [{**template, "localRef": "same2"}, {**template, "localRef": "same3"},
                          {**template, "localRef": "other", "content": "other"}]
    patch["relations"] = [{"localRef": "relation", "leftMemoryRef": "same3", "rightMemoryRef": "other",
                            "predicate": "related_to", "evidenceRefs": [env.event_ref]}]
    validation = call(env, "validate_memory_patch", patch)
    assert validation["status"] == "ok", validation
    committed = call(env, "commit_memory_patch", commit_input(env, validation))
    assert committed["status"] == "ok", committed
    data = committed["data"]
    assert len(data["memoryRefs"]) == 2
    assert len(data["relationRefs"]) == 1
    assert set(data["memoryRefs"]) == set(data["revisions"])
    relation = env.tx.get(f"subjects/{env.subject}/memoryAgent/relations/" + data["relationRefs"][0])
    assert relation["leftMemoryRef"] in data["memoryRefs"]
    assert call(env, "commit_memory_patch", commit_input(env, validation))["data"] == data
    update = patch_for(env, "updated")
    ref = data["memoryRefs"][0]
    update["baseRevisions"] = {ref: 1}
    update["memories"][0].update(expectedMemoryRef=ref, expectedRevision=1)
    accepted = call(env, "validate_memory_patch", update)
    assert accepted["status"] == "ok", accepted
    next_scope = {**env.scope, "operationId": "update-operation"}
    call(env, "get_session_events", {"sessionRef": env.session_ref}, next_scope)
    accepted = call(env, "validate_memory_patch", update, next_scope)
    request = {**commit_input(env, accepted), "operationId": next_scope["operationId"]}
    assert call(env, "commit_memory_patch", request, next_scope)["data"]["revisions"][ref] == 2
    assert call(env, "validate_memory_patch", update)["status"] == "stale_reference"


def test_evidence_changed_between_read_and_validate_is_stale(environment):
    import json
    env = environment
    patch = patch_for(env)
    records = [json.loads(line) for line in env.path.read_text(encoding="utf-8").splitlines()]
    records[1]["payload"]["text"] = "replaced after read"
    env.path.write_text("\n".join(json.dumps(row) for row in records) + "\n", encoding="utf-8")
    assert call(env, "validate_memory_patch", patch)["status"] == "stale_reference"


def test_same_patch_rejects_repeated_update_target(environment):
    env = environment
    initial = call(env, "validate_memory_patch", patch_for(env))
    ref = call(env, "commit_memory_patch", commit_input(env, initial))["data"]["memoryRefs"][0]
    patch = patch_for(env, "first update")
    patch["baseRevisions"] = {ref: 1}
    patch["memories"][0].update(expectedMemoryRef=ref, expectedRevision=1)
    patch["memories"].append({**patch["memories"][0], "localRef": "again", "content": "second update"})
    assert call(env, "validate_memory_patch", patch)["status"] == "conflict"


def test_same_content_with_different_intervals_stays_ambiguous(environment):
    env = environment
    patch = patch_for(env)
    patch["memories"][0]["validUntil"] = "2030-01-01T00:00:00Z"
    patch["memories"].append({**patch["memories"][0], "localRef": "different", "validUntil": "2031-01-01T00:00:00Z"})
    assert call(env, "validate_memory_patch", patch)["status"] == "ambiguous"


def test_active_memory_cannot_be_overwritten_by_background_job(environment):
    env = environment
    initial = call(env, "validate_memory_patch", patch_for(env))
    ref = call(env, "commit_memory_patch", commit_input(env, initial))["data"]["memoryRefs"][0]
    key = f"subjects/{env.subject}/memories/{ref}"
    env.tx.put(key, {**env.tx.get(key), "status": "active"})
    patch = patch_for(env, "model replacement")
    patch["baseRevisions"] = {ref: 1}
    patch["memories"][0].update(expectedMemoryRef=ref, expectedRevision=1)
    assert call(env, "validate_memory_patch", patch)["status"] == "conflict"
    assert env.tx.get(key)["status"] == "active"


def test_receipt_binds_original_validation_handle(environment):
    env = environment
    validated = call(env, "validate_memory_patch", patch_for(env))
    request = commit_input(env, validated)
    assert call(env, "commit_memory_patch", request)["status"] == "ok"
    assert call(env, "commit_memory_patch", {**request, "validatedPatchRef": "different"})["status"] == "conflict"


def test_expired_and_erased_validation_plaintext_is_removed(environment):
    from app.repositories.cognitive_sequence import _remove_old_private_copies
    env = environment
    validated = call(env, "validate_memory_patch", patch_for(env))
    key = f"subjects/{env.subject}/memoryAgent/validations/" + validated["data"]["validatedPatchRef"]
    stored = env.tx.get(key)
    env.tx.put(key, {**stored, "expiresAt": "2000-01-01T00:00:00Z"})
    call(env, "get_session_events", {"sessionRef": env.session_ref})
    assert env.tx.get(key) is None
    validated = call(env, "validate_memory_patch", patch_for(env))
    _remove_old_private_copies(env.subject, "2099-01-01T00:00:00Z", [])
    assert env.tx.scan(f"subjects/{env.subject}/memoryAgent/validations/") == []
