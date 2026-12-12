"""Worker orchestration for the versioned, resumable consistency protocol."""
import asyncio
from collections import defaultdict
from itertools import islice
from time import monotonic

from app.domain.memory_consistency_protocol import evaluate_pairs, pair_ref, validate_comparison_page
from app.domain.sequence_contract import digest, encode
from app.repositories import audit_jobs as audits
from app.repositories import memory_consistency_progress as progress
from app.repositories.memory_variable_projection import read_candidate_page
from app.services.audit_script_executor import AuditScriptExecutionCancelled
from app.services.memory_submission_projection import project_submission

BATCH_PAIRS = 1
BATCH_BYTES = 60 * 1024
CLAIM_BATCHES = 8
CLAIM_SECONDS = 120


def _observation_pages(data):
    cursor = None
    rows = []
    while True:
        page = project_submission(data, cursor)
        if page["coverage"] != "complete" or not page["applicable"]:
            raise ValueError("Submission projection incomplete")
        rows.extend(page["observations"])
        cursor = page["nextCursor"]
        if cursor is None:
            return rows


async def _candidate_groups(job_id, attempt, epoch, cancelled):
    cursor = None
    by_key = defaultdict(list)
    while True:
        if await asyncio.to_thread(cancelled):
            raise AuditScriptExecutionCancelled("Consistency claim ended")
        page = await asyncio.to_thread(read_candidate_page, job_id, attempt, cursor, epoch)
        if page is None:
            raise AuditScriptExecutionCancelled("Consistency claim ended")
        if page["coverage"] != "complete":
            raise ValueError("Candidate projection incomplete")
        for candidate in page["items"]:
            by_key[candidate["comparisonKey"]].append(candidate)
        cursor = page["nextCursor"]
        if cursor is None:
            return [{"targetRef": key, "descriptor": candidates[0]["descriptor"],
                     "comparisonKey": key, "membersComplete": True, "candidates": candidates}
                    for key, candidates in sorted(by_key.items())]


def _candidate_snapshot(groups):
    return digest([[group["targetRef"], group["candidates"]] for group in groups])


def _pairs(groups, observations, alignments=None):
    for group in groups:
        target = group["targetRef"]
        for observation in observations:
            obs = observation["observationRef"]
            ref = pair_ref(target, obs)
            pair = {"targetRef": target, "observationRef": obs, "descriptor": group["descriptor"],
                    "observationValue": observation["value"], "observationLabel": observation["label"],
                    "observationContext": observation["context"]}
            if alignments is None:
                yield {**pair, "pairRef": ref}
            elif alignments[ref]["identity"] == "same_fact":
                for candidate in group["candidates"]:
                    candidate_ref = candidate["candidateRef"]
                    yield {**pair, "pairRef": pair_ref(target, obs, candidate_ref),
                           "candidateRef": candidate_ref, "candidateValue": candidate["value"]}


def _batch(phase, pairs, snapshot):
    batch = {"protocolVersion": 3, "phase": phase, "snapshotRef": snapshot, "batchRef": "", "pairs": []}
    size = 0
    for pair in islice(pairs, BATCH_PAIRS):
        length = len(encode(pair))
        if size + length > BATCH_BYTES:
            if not batch["pairs"]:
                raise ValueError("Comparison pair exceeds budget")
            break
        size += length
        batch["pairs"].append(pair)
    if not batch["pairs"]:
        return None
    batch["batchRef"] = digest([phase, [p["pairRef"] for p in batch["pairs"]]])
    return batch


def _unfinished_detail(batch, output):
    rows = output["alignments"] if batch["phase"] == "align" else output["decisions"]
    unresolved = sum(row["status"] == "value_unresolved" for row in output["decisions"])
    return (
        f"Model comparison unfinished (phase={batch['phase']}, issued={len(batch['pairs'])}, "
        f"covered={len(rows)}, remaining={len(output['remainingPairs'])}, "
        f"value_unresolved={unresolved})"
    )


async def run_comparison(job, cancelled, run_matching, model_config):
    attempt = job.context["claimAttempt"]
    entry = await asyncio.to_thread(progress.read_progress, job.id, attempt)
    if entry is None:
        await asyncio.to_thread(audits.cancel_v3_claim, job.id, attempt)
        return
    data, epoch = entry["data"], entry["epoch"]
    observations = await asyncio.to_thread(_observation_pages, data)
    groups = await _candidate_groups(job.id, attempt, epoch, cancelled)
    candidates_fingerprint = _candidate_snapshot(groups)
    snapshot = digest([data["fingerprint"], epoch, candidates_fingerprint])
    state = entry["state"]
    pages = state.get("pages", []) if state.get("snapshot") == snapshot else []
    # Empty histories also need an owner-validated epoch before SQL finalization.
    if not await asyncio.to_thread(progress.save_progress, job.id, attempt, data["fingerprint"], epoch,
                                   {"snapshot": snapshot, "pages": pages}):
        await asyncio.to_thread(audits.resume_v3_claim, job.id, attempt)
        return
    deadline = monotonic() + CLAIM_SECONDS
    for _ in range(CLAIM_BATCHES + 1):
        if await asyncio.to_thread(cancelled):
            raise AuditScriptExecutionCancelled("Consistency claim ended")
        alignments = {row["pairRef"]: row for page in pages for row in page["alignments"]}
        decisions = {row["pairRef"]: row for page in pages for row in page["decisions"]}
        batch = _batch("align", (p for p in _pairs(groups, observations) if p["pairRef"] not in alignments), snapshot)
        if batch is None:
            batch = _batch("compare", (p for p in _pairs(groups, observations, alignments)
                                       if p["pairRef"] not in decisions), snapshot)
        if batch is None:
            evaluation = evaluate_pairs(groups, observations, pages, data.get("confirmations", []), {"status": "complete"})
            if evaluation["outcome"] == "incomplete":
                raise ValueError("Comparison unfinished")
            capture = await asyncio.to_thread(audits.finish_v3_audit, job.id, attempt, data["fingerprint"], epoch,
                                              candidates_fingerprint, evaluation)
            if capture:
                await asyncio.to_thread(audits.capture_v3_result, capture)
            return
        if _ == CLAIM_BATCHES or monotonic() >= deadline:
            await asyncio.to_thread(audits.resume_v3_claim, job.id, attempt)
            return
        output = validate_comparison_page(batch, await run_matching(batch, model_config(), cancelled=cancelled))
        if output["remainingPairs"] or any(row["status"] == "value_unresolved" for row in output["decisions"]):
            raise ValueError(_unfinished_detail(batch, output))
        # Retain reference and decision metadata only, independently of provider payloads.
        pages.append(output)
        if not await asyncio.to_thread(progress.save_progress, job.id, attempt, data["fingerprint"], epoch,
                                       {"snapshot": snapshot, "pages": pages}):
            await asyncio.to_thread(audits.resume_v3_claim, job.id, attempt)
            return
