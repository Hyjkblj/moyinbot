"""Exercise the worker, SQL receipts and owner IPC together (provider is synthetic)."""
import asyncio
import json
from types import SimpleNamespace

import pytest

from app.core.config import settings
from app.core.database import get_connection
from app.domain.sequence_contract import digest
from app.repositories import audit_jobs, memory_consistency_confirmations as confirmations
from app.services import memory_consistency_runner, memory_consistency_v3 as runner
from test_memory_consistency_v3_transitions import v3_audit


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
