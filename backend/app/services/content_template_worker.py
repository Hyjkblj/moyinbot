"""Prepare student display content silently; never enters a workflow."""
import asyncio
import logging

from app.core.config import settings
from app.domain.memory_semantic_parts import requires_component_extraction
from app.repositories import content_template_jobs as jobs
from app.services.content_template_engine import compile_source, run_engine
from app.services.memory_consistency_runner import model_config

logger = logging.getLogger(__name__)


def _verified_values(job, result):
    """Validate returned values against the host-issued candidates, then re-render."""
    from app.repositories.content_template_sources import allowed_candidates
    definitions = {row["name"]: row for row in job["variables"]}
    candidates = {row["ref"]: row for row in job["capture"]["candidates"]}
    identities = job["capture"]["identityValues"]
    supplied, dependencies = result.get("values", {}), result.get("dependencies", {})
    values = dict(identities)
    accepted = {}
    for name, definition in definitions.items():
        if name in identities:
            continue
        row = supplied.get(name, {})
        status = row.get("status")
        if not job["capture"]["complete"]:
            values[name] = {"status": "unavailable"}
            continue
        if status != "resolved":
            values[name] = {"status": status if status in {"missing", "ambiguous", "conflicted", "unavailable"} else "unavailable"}
            continue
        refs = dependencies.get(name)
        allowed = allowed_candidates(definition, list(candidates.values()))
        if not isinstance(refs, list) or not refs or len(set(refs)) != len(refs) or any(ref not in allowed for ref in refs):
            values[name] = {"status": "unavailable"}
            continue
        value = row.get("value")
        valid = True
        for ref in refs:
            original = candidates[ref]["value"]
            if isinstance(value, str):
                valid &= isinstance(original, str) and value in original and original.find(value) == original.rfind(value)
                if value == original and requires_component_extraction(definition["query"], candidates[ref]["label"]):
                    valid = False
            elif type(value) in {int, float} and type(value) is not bool:
                import re
                if isinstance(original, str) and re.fullmatch(r"-?\d+(?:\.\d+)?\s*(?:分)?", original.strip()):
                    original = float(original.strip().removesuffix("分").strip())
                valid &= type(original) in {int, float} and original == value
            else:
                valid &= type(original) is type(value) and original == value
        # Require complete same-label coverage; do not accept one convenient value.
        labels = {candidates[ref]["label"] for ref in refs}
        valid &= all(ref in refs for ref in allowed if candidates[ref]["label"] in labels)
        values[name] = row if valid else {"status": "unavailable"}
        if valid:
            accepted[name] = refs
    return values, accepted


def process_job(job):
    request = {"action": "resolve", "source": job["source"], "identityValues": job["capture"]["identityValues"],
               "candidates": [{k: row[k] for k in ("ref", "label", "value", "context")} for row in job["capture"]["candidates"]],
               "allowed": job["allowed"]}
    config = None
    if settings.assistant_chat_enabled:
        try:
            config = model_config()
        except ValueError:
            pass
    result = run_engine(request, model=config)
    values, dependencies = _verified_values(job, result)
    rendered = run_engine({"action": "preview", "source": job["source"], "values": values})["rendered"]
    return jobs.finish_job(job["key"], job["leaseToken"], rendered, values, dependencies)


async def run_one_content_job():
    for row in await asyncio.to_thread(jobs.discover_catalogs):
        try:
            compiled = await asyncio.to_thread(compile_source, row["source"])
            await asyncio.to_thread(jobs.register_catalog, row["versionId"], row["target"], compiled["template"], compiled["fallback"])
        except ValueError:
            logger.warning("Content template catalog unavailable version=%s", row["versionId"])
    await asyncio.to_thread(jobs.discover_jobs)
    job = await asyncio.to_thread(jobs.claim_job)
    if job is None:
        return False
    try:
        await asyncio.to_thread(process_job, job)
    except Exception as error:
        await asyncio.to_thread(jobs.fail_job, job["key"], job["leaseToken"])
        logger.warning("Content template job deferred (%s)", type(error).__name__)
    return True


async def run_content_template_worker(stop):
    while not stop.is_set():
        try:
            did_work = await run_one_content_job()
        except asyncio.CancelledError:
            raise
        except Exception as error:
            logger.warning("Content template pass deferred (%s)", type(error).__name__)
            did_work = False
        if not did_work:
            try:
                await asyncio.wait_for(stop.wait(), timeout=5)
            except TimeoutError:
                pass
