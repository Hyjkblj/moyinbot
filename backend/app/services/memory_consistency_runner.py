"""Run the TypeScript semantic audit against an authorized Memory snapshot."""

import asyncio
import copy
import json
import logging
import os
import time
from collections import OrderedDict
from pathlib import Path
from urllib.parse import urlsplit

from app.core.config import settings
from app.core.database import get_connection
from app.domain.memory_fact_semantics import student_attribute_key
from app.domain.memory_semantic_parts import requires_component_extraction
from app.repositories import memory_agent_fill, memory_consistency
from app.repositories.memory_agent_queries import digest
from app.services.audit_script_executor import AuditScriptExecutionCancelled

logger = logging.getLogger(__name__)
_PREFILL_CACHE = OrderedDict()
_PREFILL_CACHE_TTL = 300
_PREFILL_CACHE_MAX = 256


def model_config():
    base_url = settings.assistant_chat_base_url.strip().rstrip("/")
    model = settings.assistant_chat_model.strip()
    key = settings.assistant_chat_api_key.strip()
    url = urlsplit(base_url)
    if (url.scheme != "https" or not url.hostname or url.username is not None or url.password is not None
            or url.query or url.fragment or not key or not model or len(model) > 200):
        raise ValueError("请由站点管理员配置可用的 HTTPS 记忆审核模型")
    return {"baseUrl": base_url, "apiKey": key, "model": model,
            "timeoutSeconds": settings.assistant_chat_timeout_seconds}


async def _run_matching(task, config, *, prefill=False, cancelled=None):
    root = Path(__file__).resolve().parents[2]
    default = root / "runtime" / "memory-agent" / "audit-job-runner.mts"
    runner = default if prefill else Path(os.environ.get("MEMORY_AGENT_AUDIT_RUNNER") or default)
    if not runner.is_file():
        raise FileNotFoundError("TypeScript audit runtime is unavailable")
    node = os.environ.get("MEMORY_AGENT_NODE_EXECUTABLE") or settings.audit_node_executable or "node"
    raw = json.dumps(task, ensure_ascii=False, separators=(",", ":")).encode()
    if len(raw) > memory_consistency.MAX_REQUEST_BYTES:
        raise ValueError("Audit request exceeds budget")
    env = {key: value for key, value in os.environ.items() if key.upper() in {
        "PATH", "SYSTEMROOT", "WINDIR", "TMP", "TEMP", "SSL_CERT_FILE", "SSL_CERT_DIR", "NODE_EXTRA_CA_CERTS",
    }}
    env.update(DEEPSEEK_API_KEY=config["apiKey"], DEEPSEEK_BASE_URL=config["baseUrl"], DSH_MODEL=config["model"],
               MOYIN_AUDIT_TIMEOUT_MS=str(round(config["timeoutSeconds"] * 1000)))
    arguments = ("--form-prefill",) if prefill else ()
    process = await asyncio.create_subprocess_exec(node, str(runner), *arguments, stdin=asyncio.subprocess.PIPE,
                                                   stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                                                   env=env, limit=32_768)

    async def read_bounded(stream, budget):
        chunks = bytearray()
        truncated = False
        while chunk := await stream.read(4096):
            remaining = budget - len(chunks)
            chunks.extend(chunk[:remaining])
            truncated = truncated or len(chunk) > remaining
        return bytes(chunks), truncated

    def failure_detail(stderr, truncated):
        detail = stderr.decode("utf-8", errors="replace")
        for secret in (config["apiKey"], config["baseUrl"]):
            if secret:
                if truncated:
                    # Retention may cut through a credential. Remove a trailing
                    # prefix as well as complete occurrences before logging.
                    for length in range(min(len(secret), len(detail)), 0, -1):
                        if detail.endswith(secret[:length]):
                            detail = detail[:-length] + "[redacted]"
                            break
                detail = detail.replace(secret, "[redacted]")
        detail = "".join(char if char.isprintable() or char in "\n\t" else "?" for char in detail).strip()
        return (detail or "no stderr") + (" [stderr truncated]" if truncated else "")

    async def exchange():
        # Drain both pipes while sending input: a failing child may fill stderr
        # before it reads stdin. Retention is bounded even for a noisy runtime.
        stdout_task = asyncio.create_task(read_bounded(process.stdout, 32_768))
        stderr_task = asyncio.create_task(read_bounded(process.stderr, 8192))
        try:
            try:
                process.stdin.write(raw)
                await process.stdin.drain()
            except (BrokenPipeError, ConnectionResetError):
                pass  # The exit code and stderr explain early child termination.
            finally:
                process.stdin.close()
            (stdout, oversized), (stderr, stderr_truncated) = await asyncio.gather(stdout_task, stderr_task)
            returncode = await process.wait()
            if oversized or returncode:
                reason = "output exceeds budget" if oversized else "non-zero exit"
                raise ValueError(
                    f"Audit runner result unavailable ({reason}, exit={returncode}): "
                    f"{failure_detail(stderr, stderr_truncated)}"
                )
            try:
                return json.loads(stdout)
            except (ValueError, UnicodeDecodeError):
                raise ValueError("Audit runner returned invalid JSON") from None
        finally:
            for reader in (stdout_task, stderr_task):
                if not reader.done():
                    reader.cancel()
            await asyncio.gather(stdout_task, stderr_task, return_exceptions=True)

    response = asyncio.create_task(exchange())
    try:
        if cancelled is None:
            # Keep pipe readers alive until the child is killed and reaped.
            result = await asyncio.wait_for(asyncio.shield(response), timeout=config["timeoutSeconds"] + 3)
        else:
            deadline = time.monotonic() + config["timeoutSeconds"] + 5
            while not response.done():
                if await asyncio.to_thread(cancelled):
                    raise AuditScriptExecutionCancelled("一致性审核任务已取消")
                if time.monotonic() >= deadline:
                    raise TimeoutError("Audit runner exceeded time limit")
                await asyncio.wait({response}, timeout=0.25)
            result = await response
    finally:
        if process.returncode is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
            await process.wait()
        if not response.done():
            response.cancel()
        await asyncio.gather(response, return_exceptions=True)
    return result


async def _compare(task, config, cancelled):
    result = await _run_matching(task, config, cancelled=cancelled)
    if not isinstance(result, dict) or set(result) != {"decisions"} or not isinstance(result["decisions"], list):
        raise ValueError("Invalid audit runner result")
    return result["decisions"]


def _prefill_cache_get(key):
    entry = _PREFILL_CACHE.get(key)
    if entry is None:
        return None
    created, value = entry
    if time.monotonic() - created > _PREFILL_CACHE_TTL:
        _PREFILL_CACHE.pop(key, None)
        return None
    _PREFILL_CACHE.move_to_end(key)
    return copy.deepcopy(value)


def _prefill_cache_put(key, value):
    _PREFILL_CACHE[key] = (time.monotonic(), copy.deepcopy(value))
    _PREFILL_CACHE.move_to_end(key)
    while len(_PREFILL_CACHE) > _PREFILL_CACHE_MAX:
        _PREFILL_CACHE.popitem(last=False)


async def _run_prefill_matching(task, config):
    key = digest({"task": task, "model": config.get("model"), "baseUrl": config.get("baseUrl")})
    cached = _prefill_cache_get(key)
    if cached is not None:
        return cached
    result = await _run_matching(task, config, prefill=True)
    if isinstance(result, dict) and isinstance(result.get("matches"), dict):
        _prefill_cache_put(key, result)
    return result


def _deterministic_prefill_matches(task):
    """Resolve exact and canonical field/value matches without a model call."""
    fields = task.get("fields") if isinstance(task, dict) else None
    memories = task.get("memories") if isinstance(task, dict) else None
    if not isinstance(fields, list) or not isinstance(memories, list):
        return {}
    by_ref = {memory.get("ref"): memory for memory in memories
              if isinstance(memory, dict) and isinstance(memory.get("ref"), str)}
    matches = {}
    for field in fields:
        if not isinstance(field, dict) or not isinstance(field.get("ref"), str):
            continue
        label = field.get("label")
        target_key = student_attribute_key(label)
        if target_key is None:
            continue
        source_ref = field.get("sourceRef")
        if isinstance(source_ref, str):
            memory = by_ref.get(source_ref)
            if memory is None:
                continue
            source_label = memory.get("label")
            value = memory.get("value")
            if (student_attribute_key(source_label) != target_key
                    or requires_component_extraction(label, source_label)
                    or not isinstance(value, str) or not value.strip()):
                continue
            matches[field["ref"]] = {"sources": [{"ref": source_ref, "value": value}]}
            continue
        group = [memory for memory in memories
                 if isinstance(memory, dict)
                 and student_attribute_key(memory.get("label")) == target_key]
        values = {memory.get("value") for memory in group
                  if isinstance(memory.get("value"), str) and memory["value"].strip()}
        if len(values) != 1 or any(not isinstance(memory.get("value"), str)
                                   or not memory["value"].strip() for memory in group):
            continue
        value = next(iter(values))
        if any(requires_component_extraction(label, memory.get("label")) for memory in group):
            continue
        matches[field["ref"]] = {
            "sources": [{"ref": memory["ref"], "value": value} for memory in group],
        }
    return matches


async def _prefill_matches(task, config):
    deterministic = _deterministic_prefill_matches(task)
    remaining = [field for field in task.get("fields", [])
                 if isinstance(field, dict) and field.get("ref") not in deterministic]
    if not remaining:
        return deterministic
    result = await _run_prefill_matching({**task, "fields": remaining}, config)
    raw = result.get("matches") if isinstance(result, dict) else None
    if isinstance(raw, dict):
        deterministic.update({ref: value for ref, value in raw.items()
                              if isinstance(ref, str) and isinstance(value, dict)})
    return deterministic





async def prefill_form(node_instance_id: str, account_id: int) -> str:
    mapped = await asyncio.to_thread(memory_agent_fill.read_mapped_form_prefill, node_instance_id, account_id)
    instance_id = mapped["instanceId"]
    config = {"baseUrl": "", "apiKey": "", "model": "", "timeoutSeconds": 1}
    if settings.assistant_chat_enabled:
        try:
            config = model_config()
            config["timeoutSeconds"] = min(8, config["timeoutSeconds"])
        except ValueError:
            pass
    mapped_snapshot = mapped.get("snapshot")
    if isinstance(mapped_snapshot, dict):
        try:
            raw_matches = await _prefill_matches(mapped_snapshot["task"], config)
        except (OSError, ValueError, TimeoutError):
            logger.warning("Student mapped form matcher unavailable")
        else:
            if raw_matches:
                field_ids = {item["fieldRef"]: item["fieldId"] for item in mapped_snapshot["items"]}
                matches = {field_ids[ref]: match for ref, match in raw_matches.items() if ref in field_ids}
                if matches:
                    await asyncio.to_thread(
                        memory_agent_fill.apply_mapped_form_prefill,
                        node_instance_id,
                        account_id,
                        mapped_snapshot["fingerprint"],
                        matches,
                    )
    snapshot = await asyncio.to_thread(memory_agent_fill.read_default_form_prefill, node_instance_id, account_id)
    if snapshot is None:
        return instance_id
    try:
        matches = await _prefill_matches(snapshot["task"], config)
    except (OSError, ValueError, TimeoutError):
        logger.warning("Student form prefill matcher unavailable")
        return instance_id
    if matches:
        await asyncio.to_thread(memory_agent_fill.apply_default_form_prefill, node_instance_id, account_id,
                                snapshot["fingerprint"], matches)
    return instance_id


async def prefill_form_user(node_instance_id: str, user_id: str, user_generation: str,
                            assignment_revision: int | None = None) -> str:
    """Prepare a form for a canonical receiver without inventing a legacy account."""
    mapped_snapshot = None
    config = {"baseUrl": "", "apiKey": "", "model": "", "timeoutSeconds": 1}
    if settings.assistant_chat_enabled:
        try:
            config = model_config()
            config["timeoutSeconds"] = min(8, config["timeoutSeconds"])
        except ValueError:
            pass
    snapshot = await asyncio.to_thread(
        memory_agent_fill.read_default_form_prefill_user, node_instance_id, user_id, user_generation,
        assignment_revision,
    )
    if snapshot is None:
        with get_connection() as connection:
            row = connection.execute(
                "SELECT flow_instance_id FROM node_instances WHERE id=?", (node_instance_id,)
            ).fetchone()
        return str(row["flow_instance_id"]) if row else ""
    try:
        matches = await _prefill_matches(snapshot["task"], config)
    except (OSError, ValueError, TimeoutError):
        logger.warning("Canonical user form prefill matcher unavailable")
        return ""
    if matches:
        await asyncio.to_thread(
            memory_agent_fill.apply_default_form_prefill_user,
            node_instance_id, user_id, user_generation, snapshot["fingerprint"], matches,
            assignment_revision,
        )
    with get_connection() as connection:
        row = connection.execute(
            "SELECT flow_instance_id FROM node_instances WHERE id=?", (node_instance_id,)
        ).fetchone()
    return str(row["flow_instance_id"]) if row else ""


async def prefill_available_forms(
    instance_id: str, account_id: int, initial_instance: dict[str, object] | None = None,
) -> dict[str, object]:
    """Queue memory preparation for writable forms before the student opens a node."""
    from app.domain.form_fields import normalize_form_fields
    from app.repositories.flow_instances import get_instance
    from app.repositories import memory_prefill_jobs

    instance = initial_instance or await asyncio.to_thread(get_instance, instance_id, account_id)
    nodes = {node["id"]: node for node in instance["config"]["nodes"]}
    targets = []
    for runtime in instance["nodeInstances"]:
        node = nodes.get(runtime["nodeKey"])
        if (not node or node.get("kind") != "form"
                or runtime["status"] not in {"available", "draft", "rejected"}):
            continue
        fields = normalize_form_fields(node.get("infoFields", []))
        if any(field["type"] in {"text", "textarea"}
               and field["answerKey"] not in runtime["draft"] for field in fields):
            targets.append(runtime["id"])
    if not targets:
        return instance
    try:
        await asyncio.to_thread(memory_prefill_jobs.enqueue, targets, account_id)
        return await asyncio.to_thread(get_instance, instance_id, account_id)
    except Exception:
        logger.warning("Could not queue student form memory preparation")
        return instance


def _finish(job_id, attempt, fingerprint, memory_fingerprint, result):
    capture = memory_consistency.finish_audit(job_id, attempt, fingerprint, memory_fingerprint, result)
    if capture:
        from app.repositories.memory_flow_sessions import capture_review_transition
        try:
            if isinstance(capture, dict):
                capture_review_transition(
                    capture.get("accountId"), capture["nodeInstanceId"], capture["submissionId"],
                    capture["reviewId"], capture["actor"], capture["status"], capture.get("occurredAt"),
                    user_id=capture.get("userId"), user_generation=capture.get("userGeneration"),
                )
            else:
                capture_review_transition(*capture)
        except Exception:  # noqa: BLE001 - the OA result is already committed.
            logger.warning("Memory consistency committed; Session capture deferred for %s", job_id)


async def run(job, cancelled):
    from app.core.config import settings
    # The frozen job policy selects its protocol; this flag only admits new jobs.
    if job.context.get("policyVersion") == 3:
        from app.services.memory_consistency_v3 import run_comparison
        await run_comparison(job, cancelled, _run_matching, model_config)
        return
    attempt = job.context["claimAttempt"]
    data = await asyncio.to_thread(memory_consistency.read_audit_input, job.id, attempt)
    if data is None:
        await asyncio.to_thread(_finish, job.id, attempt, "", "", {})
        return
    task, fields, complete = await asyncio.to_thread(memory_consistency.project, data)
    if await asyncio.to_thread(cancelled):
        raise AuditScriptExecutionCancelled("一致性审核任务已取消")
    decisions = await _compare(task, model_config(), cancelled) if complete and fields and task["memories"] else []
    if await asyncio.to_thread(cancelled):
        raise AuditScriptExecutionCancelled("一致性审核任务已取消")
    result = memory_consistency.evaluate(task, fields, decisions, complete=complete)
    await asyncio.to_thread(_finish, job.id, attempt, data["fingerprint"], data["memory"]["fingerprint"], result)
