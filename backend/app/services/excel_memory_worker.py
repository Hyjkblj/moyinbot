"""Prepare private student workbooks outside the JSON owner."""
import asyncio
import logging
from datetime import date

from app.domain.memory_semantic_parts import requires_component_extraction
from app.domain.sequence_contract import digest
from app.repositories import excel_memory_jobs as jobs
from app.services.content_template_engine import run_engine
from app.services.excel_memory_layout import fields_for_template, label_key
from app.services.memory_consistency_runner import model_config
from app.services.memory_fill_artifacts import stage_workbook
from app.services.object_storage import get_object_storage

logger = logging.getLogger(__name__)
_PROJECT = ("ref", "label", "value", "entityType", "subjectRef", "aliases",
            "context", "qualifiers", "validFrom", "validUntil")


def _same_value(original, value, data_type):
    if data_type == "text":
        return (type(value) is type(original) is str and bool(value.strip())
                and value in original and original.find(value) == original.rfind(value))
    if data_type == "boolean":
        return type(value) is type(original) is bool and value == original
    if data_type == "number":
        return type(value) in (int, float) and type(original) in (int, float) and value == original
    if data_type == "date" and type(value) is type(original) is str and original == value:
        try:
            return date.fromisoformat(value).isoformat() == value
        except ValueError:
            return False
    return False


def _select(fields, items, resolution):
    candidates = {item["ref"]: item for item in items}
    selections = []
    for field in fields:
        field_id = field["fieldId"]
        resolved = resolution["values"].get(field_id, {})
        refs = resolution["dependencies"].get(field_id, [])
        if resolved.get("status") != "resolved" or not isinstance(refs, list) or not refs:
            continue
        if any(ref not in candidates for ref in refs) or len(refs) != len(set(refs)):
            continue
        labels = {label_key(field["fieldLabel"]), label_key(field.get("predicate") or field["fieldLabel"])}
        labels.update(label_key(candidates[ref]["label"]) for ref in refs)
        comparable = {item["ref"] for item in items if label_key(item["label"]) in labels}
        if not comparable.issubset(refs):
            continue
        value = resolved.get("value")
        if any(value == candidates[ref]["value"] and requires_component_extraction(
                field["fieldLabel"], candidates[ref]["label"]) for ref in refs):
            continue
        if all(_same_value(candidates[ref]["value"], value, field["dataType"]) for ref in refs):
            selections.append({"fieldId": field_id, "value": value})
    return selections


def process_job(job):
    target, memory = job["target"], job["memory"]
    token, template = job["token"], target["template"]
    fingerprint = memory["fingerprint"]
    if not memory["complete"] or not memory["items"]:
        return jobs.finish_job(target["key"], token, fingerprint)
    fields = fields_for_template(template["storageKey"], target["node"])
    if not fields:
        return jobs.finish_job(target["key"], token, fingerprint)
    items = [{**item, "label": item.get("fieldLabel", item["label"])} for item in memory["items"]]
    model = None
    try:
        model = model_config()
    except ValueError:
        pass
    result = run_engine({
        "action": "resolve_workbook", "context": target["node"]["title"],
        "fields": [{key: field[key] for key in ("fieldId", "fieldLabel", "sheetName", "dataType", "predicate")
                    if key in field} for field in fields],
        "candidates": [{key: item[key] for key in _PROJECT if key in item and item[key] is not None}
                       for item in items],
        "allowed": {field["fieldId"]: [item["ref"] for item in items] for field in fields},
    }, model=model)
    selected = _select(fields, items, result)
    if not selected:
        return jobs.finish_job(target["key"], token, fingerprint)
    node = target["node"]
    artifact_target = {
        "template": template, "templateStorageKey": template["storageKey"], "fields": fields,
        "accountId": target.get("accountId"), "nodeInstanceId": target["artifactNodeId"],
        "flowInstanceId": target["flowInstanceId"], "flowId": target["flowId"],
        "assignmentRevision": target.get("assignmentRevision"),
        "fileRules": {key: node.get(key) for key in ("fileExtensions", "fileLimitMb")},
        "privateMemoryCopy": True,
    }
    if target.get("userId") and target.get("userGeneration"):
        artifact_target.update(userId=target["userId"], userGeneration=target["userGeneration"])
    artifact = stage_workbook(
        artifact_target, selected, "automatic-excel",
        request_hash=digest([target["templateFingerprint"], fingerprint]), lease_token=token,
    )
    return jobs.finish_job(target["key"], token, fingerprint, artifact)


async def run_excel_memory_worker(stop):
    while not stop.is_set():
        job = None
        try:
            await asyncio.to_thread(jobs.discover_jobs)
            cleanup = await asyncio.to_thread(jobs.due_cleanup)
            if cleanup:
                try:
                    await asyncio.to_thread(get_object_storage().delete_object, cleanup["storageKey"])
                    await asyncio.to_thread(jobs.finish_cleanup, cleanup["key"])
                except Exception as exc:
                    logger.warning("Excel copy cleanup deferred (%s)", type(exc).__name__)
            job = await asyncio.to_thread(jobs.claim_job)
            if job:
                try:
                    await asyncio.to_thread(process_job, job)
                except Exception as exc:
                    await asyncio.to_thread(jobs.fail_job, job["target"]["key"], job["token"])
                    logger.warning("Excel memory preparation deferred (%s)", type(exc).__name__)
        except Exception as exc:
            logger.warning("Excel memory worker deferred (%s)", type(exc).__name__)
        if not job:
            try:
                await asyncio.wait_for(stop.wait(), timeout=5)
            except TimeoutError:
                pass
