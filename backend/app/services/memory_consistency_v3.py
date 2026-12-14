"""Worker orchestration for the versioned, resumable consistency protocol."""
import asyncio
import logging
from collections import defaultdict
from itertools import islice
from time import monotonic

from app.domain.memory_consistency_protocol import (
    evaluate_pairs,
    pair_ref,
    validate_comparison_page,
)
from app.domain.memory_fact_semantics import business_attribute_key, explicit_period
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

logger = logging.getLogger(__name__)


def _observation_pages(data, context_version=0):
    cursor = None
    rows = []
    while True:
        page = project_submission(data, cursor, context_version=context_version)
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
            groups = []
            for key, candidates in sorted(by_key.items()):
                descriptor = dict(candidates[0]["descriptor"])
                contexts = {}
                for candidate in candidates:
                    for context in candidate["descriptor"].get("sourceContexts", []):
                        contexts[digest(context)] = context
                if contexts:
                    ordered = [contexts[ref] for ref in sorted(contexts)]
                    descriptor["sourceContextCount"] = len(ordered)
                    descriptor["sourceContextDigest"] = digest(ordered)
                    descriptor["sourceContexts"] = ordered[:8]
                groups.append({"targetRef": key, "descriptor": descriptor, "comparisonKey": key,
                               "membersComplete": True, "candidates": candidates})
            return groups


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


def _batch(phase, pairs, snapshot, context_version=0):
    batch = {"protocolVersion": 3, "phase": phase, "snapshotRef": snapshot, "batchRef": "", "pairs": []}
    if context_version == 1:
        batch["alignmentContextVersion"] = 1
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


def _identity_conflict(descriptor, observation_label, observation_context):
    if observation_context.get("tableHeader"):
        return True
    historical_attribute = business_attribute_key(descriptor.get("label"))
    current_attribute = business_attribute_key(observation_label)
    if historical_attribute and current_attribute and historical_attribute != current_attribute:
        return True
    historical = descriptor.get("subjectIdentity")
    contexts = observation_context.get("businessEntities", [])
    if not isinstance(historical, dict) or not isinstance(contexts, list):
        return False
    old_ids = historical.get("identifiers", {})
    old_scope = historical.get("identifierNamespace")
    old_qualifiers = historical.get("qualifiers", {})
    for current in contexts:
        if not isinstance(current, dict):
            continue
        if current.get("entityType") != historical.get("entityType"):
            if historical.get("identifiers") and current.get("identifiers"):
                return True
            continue
        new_ids = current.get("identifiers", {})
        new_scope = current.get("identifierNamespace")
        old_explicit = "namespace" in historical.get("evidenceByField", {})
        new_explicit = "namespace" in current.get("evidenceByField", {})
        if old_explicit and new_explicit and old_scope != new_scope:
            return True
        if old_scope == new_scope and any(old_ids[key] != new_ids[key] for key in old_ids.keys() & new_ids.keys()):
            return True
        new_qualifiers = current.get("qualifiers", {})
        for key in old_qualifiers.keys() & new_qualifiers.keys():
            old_period = explicit_period(old_qualifiers[key])
            new_period = explicit_period(new_qualifiers[key])
            if old_period and new_period and old_period[0] == new_period[0] and old_period != new_period:
                return True
    return False


def _host_alignment(batch):
    if batch.get("alignmentContextVersion") != 1 or batch["phase"] != "align":
        return None
    pair, = batch["pairs"]
    if not _identity_conflict(pair["descriptor"], pair["observationLabel"], pair["observationContext"]):
        return None
    return {
        **{key: batch[key] for key in ("protocolVersion", "snapshotRef", "batchRef", "phase")},
        "alignments": [{"pairRef": pair["pairRef"], "observationRef": pair["observationRef"],
                        "targetRefs": [pair["targetRef"]], "identity": "unrelated"}],
        "decisions": [], "coveredPairs": [pair["pairRef"]], "remainingPairs": [],
    }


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
    context_version = int(data["policy"].get("alignmentContextVersion", 0))
    observations = await asyncio.to_thread(_observation_pages, data, context_version)
    groups = await _candidate_groups(job.id, attempt, epoch, cancelled)
    candidates_fingerprint = _candidate_snapshot(groups)
    snapshot_inputs = [data["fingerprint"], epoch, candidates_fingerprint]
    if context_version == 1:
        snapshot_inputs.extend([context_version, observations])
    snapshot = digest(snapshot_inputs)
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
        batch = _batch("align", (p for p in _pairs(groups, observations) if p["pairRef"] not in alignments),
                       snapshot, context_version)
        if batch is None:
            batch = _batch("compare", (p for p in _pairs(groups, observations, alignments)
                                       if p["pairRef"] not in decisions), snapshot, context_version)
        if batch is None:
            evaluation = evaluate_pairs(
                groups, observations, pages, data.get("confirmations", []), {"status": "complete"},
                confirmation_scope=snapshot if context_version == 1 else None,
            )
            if evaluation["outcome"] == "incomplete":
                raise ValueError("Comparison unfinished")
            if context_version == 1:
                logger.info(
                    "Consistency v3 context result job=%s context_version=1 outcome=%s "
                    "candidate_groups=%s observations=%s matched=%s conflicts=%s skipped=%s",
                    job.id, evaluation["outcome"], len(groups), len(observations),
                    len(evaluation["matchedRefs"]), len(evaluation["conflicts"]),
                    len(evaluation["skippedPairs"]),
                )
            capture = await asyncio.to_thread(
                audits.finish_v3_audit, job.id, attempt, data["fingerprint"], epoch,
                candidates_fingerprint, evaluation, context_version=context_version,
            )
            if capture:
                await asyncio.to_thread(audits.capture_v3_result, capture)
            return
        if _ == CLAIM_BATCHES or monotonic() >= deadline:
            await asyncio.to_thread(audits.resume_v3_claim, job.id, attempt)
            return
        host_alignment = _host_alignment(batch)
        raw_output = host_alignment or await run_matching(batch, model_config(), cancelled=cancelled)
        output = validate_comparison_page(batch, raw_output)
        if output["remainingPairs"] or any(row["status"] == "value_unresolved" for row in output["decisions"]):
            raise ValueError(_unfinished_detail(batch, output))
        # Retain reference and decision metadata only, independently of provider payloads.
        pages.append(output)
        if context_version == 1:
            logger.info(
                "Consistency v3 context batch complete job=%s context_version=1 phase=%s "
                "pairs=%s forced_unrelated=%s historical_context=%s observation_context=%s",
                job.id, batch["phase"], len(batch["pairs"]), int(host_alignment is not None),
                sum(bool(p["descriptor"].get("subjectIdentity")) for p in batch["pairs"]),
                sum(bool(p["observationContext"].get("businessEntities")) for p in batch["pairs"]),
            )
        if not await asyncio.to_thread(progress.save_progress, job.id, attempt, data["fingerprint"], epoch,
                                       {"snapshot": snapshot, "pages": pages}):
            await asyncio.to_thread(audits.resume_v3_claim, job.id, attempt)
            return
