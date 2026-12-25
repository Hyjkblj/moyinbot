"""Exercise the worker, SQL receipts and owner IPC together (provider is synthetic)."""
import asyncio
import json
from types import SimpleNamespace

import pytest
from test_memory_consistency_v3_transitions import v3_audit

from app.core.config import settings
from app.core.database import get_connection
from app.domain.memory_consistency_protocol import evaluate_pairs, pair_ref
from app.domain.sequence_contract import digest
from app.repositories import audit_jobs
from app.repositories import memory_consistency_confirmations as confirmations
from app.services import memory_consistency_runner
from app.services import memory_consistency_v3 as runner


def job_for(state):
    return SimpleNamespace(id=state["id"], context={"claimAttempt": state["attempt"], "policyVersion": 3})


def provider(batch, config, **kwargs):
    async def response():
        aligning = batch["phase"] == "align"
        rows = [{"pairRef": p["pairRef"], "observationRef": p["observationRef"],
                 **({"targetRefs": [p["targetRef"]], "identity": "same_fact"} if aligning else
                    {"targetRef": p["targetRef"], "candidateRef": p["candidateRef"], "status": "incompatible"})}
                for p in batch["pairs"]]
        return {**{k: batch[k] for k in ("protocolVersion", "snapshotRef", "batchRef", "phase")},
                "alignments": rows if aligning else [], "decisions": [] if aligning else rows,
                "coveredPairs": [p["pairRef"] for p in batch["pairs"]], "remainingPairs": []}
    return response()


def test_real_worker_empty_history_finishes_without_model(v3_audit):
    state = v3_audit()
    async def forbidden(*args, **kwargs):
        pytest.fail("empty history must not call provider")
    asyncio.run(runner.run_comparison(job_for(state), lambda: False, forbidden, lambda: {}))
    assert v3_audit(state["id"])["nodeStatus"] == "approved"
    with get_connection() as db:
        result = json.loads(db.execute("SELECT result_json FROM audit_jobs WHERE id=?", (state["id"],)).fetchone()[0])
    assert result["reasonCodes"] == ["no_comparable_memory"]


def test_context_owner_revalidates_candidates_before_terminal_write(v3_audit):
    from app.repositories.memory_consistency import snapshot
    from app.repositories.memory_consistency_progress import save_progress

    state = v3_audit()
    with get_connection() as db:
        db.execute("UPDATE audit_jobs SET snapshot_json=json_set(snapshot_json, "
                   "'$.policy.alignmentContextVersion', 1) WHERE id=?", (state["id"],))
        data = snapshot(db, state["id"])
    assert save_progress(state["id"], state["attempt"], data["fingerprint"], state["epoch"],
                         {"snapshot": "candidate-before-change", "pages": []})
    audit_jobs.finish_v3_audit(
        state["id"], state["attempt"], data["fingerprint"], state["epoch"], "old-candidates",
        {"outcome": "passed", "reasonCodes": [], "conflicts": [], "matchedRefs": [],
         "coverage": {"status": "complete"}}, context_version=1,
    )
    assert v3_audit(state["id"]) == {
        "jobStatus": "pending", "phase": "retry_wait",
        "submissionStatus": "reviewing", "nodeStatus": "reviewing",
    }


def test_context_pass_allows_the_following_review_step(v3_audit):
    from app.repositories.memory_consistency import allow_finalization

    state = v3_audit()
    with get_connection() as db:
        db.execute("UPDATE audit_jobs SET snapshot_json=json_set(snapshot_json, "
                   "'$.policy.alignmentContextVersion', 1) WHERE id=?", (state["id"],))
    asyncio.run(runner.run_comparison(job_for(state), lambda: False, provider, dict))
    with get_connection() as db:
        assert allow_finalization(db, "submission")
        db.execute("UPDATE node_submissions SET payload_snapshot='{}' WHERE id='submission'")
        assert not allow_finalization(db, "submission")


def test_stale_context_confirmation_rechecks_before_accepting_any_items(v3_audit):
    from app.repositories.memory_consistency import audit_view, snapshot
    from app.repositories.memory_consistency_progress import save_progress

    state = v3_audit()
    with get_connection() as db:
        db.execute("UPDATE audit_jobs SET snapshot_json=json_set(snapshot_json, "
                   "'$.policy.alignmentContextVersion', 1) WHERE id=?", (state["id"],))
        data = snapshot(db, state["id"])
    fingerprint = data["fingerprint"]
    conflicts = [{"itemRef": "old-conflict", "locator": {"fieldId": "dormitory"}, "candidateRefs": []}]
    assert save_progress(state["id"], state["attempt"], fingerprint, state["epoch"], {"pages": []})
    result = {"outcome": "conflict", "reasonCodes": ["new_incompatible_value"], "conflicts": conflicts,
              "matchedRefs": [], "coverage": {"status": "complete"}}
    audit_jobs.finish_v3_audit(state["id"], state["attempt"], fingerprint, state["epoch"], digest([]),
                               result, context_version=1)
    v3_audit(bump_epoch=True)

    args = ("submission", "node", 1, "stale-context", fingerprint, digest(conflicts), [{"itemRef": "old-conflict"}])
    first = confirmations.confirm(*args)
    assert first["status"] == "rechecking" and first["confirmedItems"] == 0
    assert confirmations.confirm(*args) == first
    assert confirmations.confirmed_items("submission", "node") == []

    claimed = audit_jobs.claim_next_audit_job()
    result["conflicts"] = [{**conflicts[0], "itemRef": "new-conflict"}]
    current = v3_audit()
    audit_jobs.finish_v3_audit(claimed.id, current["attempt"], fingerprint, current["epoch"], digest([]),
                               result, context_version=1)
    with get_connection() as db:
        view = audit_view(db, "submission", "rejected")
    assert view["confirmation"]["items"][0]["itemRef"] == "new-conflict"


def test_v3_context_policy_sends_verified_entity_context_to_alignment(v3_audit, monkeypatch):
    state = v3_audit()
    def finish_without_external_fixture_reprojection(job_id, attempt, target_fingerprint,
                                                      expected_epoch, candidate_fingerprint, evaluation):
        return audit_jobs._persist_v3_audit(
            job_id, attempt, target_fingerprint, expected_epoch, candidate_fingerprint,
            evaluation, "2026-01-02T00:00:00Z",
        )

    monkeypatch.setattr(
        "app.repositories.memory_variable_projection.finish_context_audit",
        finish_without_external_fixture_reprojection,
    )
    with get_connection() as db:
        snapshot = json.loads(db.execute(
            "SELECT snapshot_json FROM audit_jobs WHERE id=?", (state["id"],),
        ).fetchone()[0])
        snapshot["policy"]["alignmentContextVersion"] = 1
        db.execute("UPDATE audit_jobs SET snapshot_json=? WHERE id=?",
                   (json.dumps(snapshot, sort_keys=True), state["id"]))

    observation_identity = {
        "entityType": "project", "identifiers": {"project_id": "P001"},
    }
    historical_identity = {
        "entityType": "project", "identifiers": {"project_id": "P001"},
    }
    monkeypatch.setattr(runner, "project_submission", lambda *args, **kwargs: {
        "applicable": True, "coverage": "complete", "nextCursor": None, "issues": [],
        "observations": [{"observationRef": "observation-1", "label": "课题名称",
                          "value": "海岬科技研发项目",
                          "context": {"businessEntities": [observation_identity]}}],
    })
    monkeypatch.setattr(runner, "read_candidate_page", lambda *args: {
        "coverage": "complete", "nextCursor": None,
        "items": [{"candidateRef": "candidate-1", "value": "海岬科技研发项目",
                   "comparisonKey": "project-name-P001",
                   "descriptor": {"predicate": "project_name", "entityRole": "project",
                                  "subjectIdentity": historical_identity}}],
    })
    batches = []

    async def model(batch, config, **kwargs):
        batches.append(batch)
        result = {
            "protocolVersion": 3, "snapshotRef": batch["snapshotRef"], "batchRef": batch["batchRef"],
            "phase": batch["phase"], "coveredPairs": [pair["pairRef"] for pair in batch["pairs"]],
            "remainingPairs": [], "alignments": [], "decisions": [],
        }
        if batch["phase"] == "align":
            result["alignments"] = [{
                "pairRef": batch["pairs"][0]["pairRef"],
                "observationRef": batch["pairs"][0]["observationRef"],
                "targetRefs": [batch["pairs"][0]["targetRef"]], "identity": "same_fact",
            }]
        else:
            result["decisions"] = [{
                "pairRef": batch["pairs"][0]["pairRef"],
                "targetRef": batch["pairs"][0]["targetRef"],
                "observationRef": batch["pairs"][0]["observationRef"],
                "candidateRef": batch["pairs"][0]["candidateRef"], "status": "match",
            }]
        return result

    asyncio.run(runner.run_comparison(job_for(state), lambda: False, model, lambda: {}))

    assert batches[0]["phase"] == "align"
    pair = batches[0]["pairs"][0]
    assert pair["descriptor"]["subjectIdentity"] == historical_identity
    assert pair["observationContext"]["businessEntities"] == [observation_identity]
    assert [batch["phase"] for batch in batches] == ["align", "compare"]
    assert all(batch["alignmentContextVersion"] == 1 for batch in batches)
    assert v3_audit(state["id"])["nodeStatus"] == "approved"


def test_frozen_v3_policy_requests_legacy_observation_projection(v3_audit, monkeypatch):
    state = v3_audit()
    versions = []
    original = runner.project_submission

    def project(data, cursor=None, *, context_version=0, **kwargs):
        versions.append(context_version)
        return original(data, cursor, context_version=context_version, **kwargs)

    monkeypatch.setattr(runner, "project_submission", project)
    asyncio.run(runner.run_comparison(
        job_for(state), lambda: False, lambda *args, **kwargs: pytest.fail("empty history skips model"), lambda: {},
    ))

    assert versions == [0]
    assert v3_audit(state["id"])["nodeStatus"] == "approved"


def test_single_candidate_same_value_is_matched(v3_audit, monkeypatch):
    state = v3_audit()

    def page(*args):
        return {"coverage": "complete", "nextCursor": None, "items": [{
            "candidateRef": "candidate-a", "value": "6栋302", "comparisonKey": "dorm",
            "descriptor": {"attribute": "宿舍"}}]}

    def matching(batch, config, **kwargs):
        async def response():
            aligning = batch["phase"] == "align"
            rows = [{"pairRef": p["pairRef"], "observationRef": p["observationRef"],
                     **({"targetRefs": [p["targetRef"]], "identity": "same_fact"} if aligning else
                        {"targetRef": p["targetRef"], "candidateRef": p["candidateRef"], "status": "match"})}
                    for p in batch["pairs"]]
            return {**{key: batch[key] for key in ("protocolVersion", "snapshotRef", "batchRef", "phase")},
                    "alignments": rows if aligning else [], "decisions": [] if aligning else rows,
                    "coveredPairs": [p["pairRef"] for p in batch["pairs"]], "remainingPairs": []}
        return response()

    monkeypatch.setattr(runner, "read_candidate_page", page)
    asyncio.run(runner.run_comparison(job_for(state), lambda: False, matching, lambda: {}))
    assert v3_audit(state["id"])["nodeStatus"] == "approved"
    with get_connection() as db:
        result = json.loads(db.execute("SELECT result_json FROM audit_jobs WHERE id=?", (state["id"],)).fetchone()[0])
    assert result["outcome"] == "passed"
    assert result["fieldResults"] == [{"label": "宿舍", "locator": {"fieldId": "dormitory"},
                                       "status": "matched"}]


def test_conflict_confirm_recheck_reaches_approval(v3_audit, monkeypatch):
    state = v3_audit()
    def page(*args):
        return {"coverage": "complete", "nextCursor": None, "items": [{
            "candidateRef": "candidate-a", "value": "5栋201", "comparisonKey": "dorm",
            "descriptor": {"attribute": "宿舍"}}]}
    monkeypatch.setattr(runner, "read_candidate_page", page)
    asyncio.run(runner.run_comparison(job_for(state), lambda: False, provider, lambda: {}))
    assert v3_audit(state["id"])["nodeStatus"] == "rejected"
    with get_connection() as db:
        result = json.loads(db.execute("SELECT result_json FROM audit_jobs WHERE id=?", (state["id"],)).fetchone()[0])
    items = [{"itemRef": row["itemRef"]} for row in result["conflicts"]]
    receipt = confirmations.confirm("submission", "node", 1, "runtime-op", result["scopeFingerprint"], digest(result["conflicts"]), items)
    assert receipt["status"] == "confirmed"
    assert v3_audit(state["id"])["jobStatus"] == "pending"
    claimed = audit_jobs.claim_next_audit_job()
    assert claimed is not None
    asyncio.run(runner.run_comparison(claimed, lambda: False, provider, lambda: {}))
    assert v3_audit(state["id"])["nodeStatus"] == "approved"
    assert confirmations.confirm("submission", "node", 1, "runtime-op", result["scopeFingerprint"], digest(result["conflicts"]), items) == receipt


def test_frozen_v3_runs_as_v3_when_new_job_flag_is_disabled(v3_audit, monkeypatch):
    state = v3_audit()
    monkeypatch.setattr(settings, "memory_consistency_v3_enabled", False)
    monkeypatch.setattr(memory_consistency_runner, "_run_matching", provider)
    asyncio.run(memory_consistency_runner.run(job_for(state), lambda: False))
    assert v3_audit(state["id"])["nodeStatus"] == "approved"


def test_provider_failure_keeps_reviewing_and_requeues(v3_audit):
    state = v3_audit()
    for count in range(1, 6):
        with get_connection() as db:
            db.execute("UPDATE audit_jobs SET status='running', attempt_count=? WHERE id=?", (count, state["id"]))
        audit_jobs.fail_audit_job(state["id"], "synthetic timeout")
    snapshot = v3_audit(state["id"])
    assert snapshot["nodeStatus"] == snapshot["submissionStatus"] == "reviewing"
    assert snapshot["jobStatus"] == "pending"


def test_page_validator_rejects_unknown_pair_with_value_error():
    from app.domain.memory_consistency_protocol import validate_comparison_page
    batch = {"protocolVersion": 3, "snapshotRef": "s", "batchRef": "b", "phase": "align",
             "pairs": [{"pairRef": "real", "targetRef": "t", "observationRef": "o"}]}
    output = {**{k: batch[k] for k in ("protocolVersion", "snapshotRef", "batchRef", "phase")},
              "coveredPairs": ["real"], "remainingPairs": [], "decisions": [],
              "alignments": [{"pairRef": "forged", "observationRef": "o", "targetRefs": ["t"], "identity": "same_fact"}]}
    with pytest.raises(ValueError):
        validate_comparison_page(batch, output)


def test_v1_host_rejects_conflicting_business_identifiers_and_periods():
    project_group = {
        "targetRef": "project-name-p001", "comparisonKey": "project-name-p001",
        "descriptor": {"subjectIdentity": {
            "entityType": "project", "identifierNamespace": "project:project_id",
            "identifiers": {"project_id": "P001"}, "qualifiers": {"period": "2026"},
        }},
    }
    project_observation = {"observationRef": "new-project-name", "context": {"businessEntities": [{
        "entityType": "project", "identifierNamespace": "project:project_id",
        "identifiers": {"project_id": "P002"}, "qualifiers": {"period": "2026"},
    }]}}
    different_period = {"observationRef": "next-term-name", "context": {"businessEntities": [{
        "entityType": "project", "identifierNamespace": "project:project_id",
        "identifiers": {"project_id": "P001"}, "qualifiers": {"period": "2027"},
    }]}}

    assert runner._identity_conflict(project_group["descriptor"], "课题名称", project_observation["context"])
    assert runner._identity_conflict(project_group["descriptor"], "课题名称", different_period["context"])


def test_v1_host_issues_unrelated_when_explicit_ids_disagree():
    group = {
        "targetRef": "project-name-p001", "comparisonKey": "project-name-p001",
        "descriptor": {"subjectIdentity": {
            "entityType": "project", "identifierNamespace": "project:project_id",
            "identifiers": {"project_id": "P001"},
        }},
    }
    observation = {
        "observationRef": "current-name-p002",
        "context": {"businessEntities": [{
            "entityType": "project", "identifierNamespace": "project:project_id",
            "identifiers": {"project_id": "P002"},
        }]},
    }
    pair = {"pairRef": "pair", "targetRef": group["targetRef"],
            "observationRef": observation["observationRef"], "descriptor": group["descriptor"],
            "observationLabel": "课题名称", "observationContext": observation["context"]}
    batch = runner._batch("align", iter([pair]), "snapshot", 1)

    output = runner._host_alignment(batch)

    assert output["alignments"][0]["identity"] == "unrelated"
    assert output["coveredPairs"] == ["pair"]


def test_host_excludes_workbook_headers_and_distinct_known_attributes():
    descriptor = {"label": "项目名称"}
    assert runner._identity_conflict(descriptor, "", {"tableHeader": True})
    assert runner._identity_conflict(descriptor, "项目编号", {})
    assert not runner._identity_conflict(descriptor, "课题名称", {})


def test_conflict_receipt_changes_when_verified_candidate_context_changes():
    group = {"targetRef": "fact-group", "comparisonKey": "fact-group", "membersComplete": True,
             "candidates": [{"candidateRef": "fact-1", "value": "甲"}]}
    observation = {"observationRef": "current-1", "locator": {"fieldId": "project-name"}}
    alignment_ref = pair_ref("fact-group", "current-1")
    compare_ref = pair_ref("fact-group", "current-1", "fact-1")
    page = {"snapshotRef": "snapshot-1",
            "alignments": [{"pairRef": alignment_ref, "identity": "same_fact"}],
            "decisions": [{"pairRef": compare_ref, "candidateRef": "fact-1", "status": "incompatible"}]}

    first = evaluate_pairs([group], [observation], [page], [], {"status": "complete"},
                           confirmation_scope="candidate-context-a")
    second = evaluate_pairs([group], [observation], [page], [], {"status": "complete"},
                            confirmation_scope="candidate-context-b")

    assert first["outcome"] == second["outcome"] == "conflict"
    assert first["conflicts"][0]["itemRef"] != second["conflicts"][0]["itemRef"]


def test_candidate_snapshot_fingerprint_matches_worker_group_fingerprint():
    from app.repositories.memory_variable_projection import candidate_fingerprint

    candidates = [
        {"candidateRef": "fact-a", "comparisonKey": "group", "value": "甲", "descriptor": {"x": 1}},
        {"candidateRef": "fact-b", "comparisonKey": "group", "value": "乙", "descriptor": {"x": 1}},
        {"candidateRef": "fact-c", "comparisonKey": "other", "value": "丙", "descriptor": {"x": 2}},
    ]
    groups = [{"targetRef": "group", "candidates": candidates[:2]},
              {"targetRef": "other", "candidates": candidates[2:]}]

    assert candidate_fingerprint(candidates) == runner._candidate_snapshot(groups)
