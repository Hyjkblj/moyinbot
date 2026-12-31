"""Run the durable MemoryAgent queue through the compiled Core runner."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import sys
import uuid
from pathlib import Path
from urllib.parse import urlsplit

from app.core.config import settings
from app.repositories import memory_agent_jobs

logger = logging.getLogger(__name__)
MAX_REQUEST_BYTES = 65_536
MAX_RESPONSE_BYTES = 16_384
PROCESS_TIMEOUT_SECONDS = 860
POLL_SECONDS = 10
_PASSTHROUGH_ENV = {
    "HOME", "PATH", "USER", "LOGNAME", "LANG", "LC_ALL", "LC_CTYPE", "TMPDIR", "TMP", "TEMP",
    "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "DATABASE_PATH", "MOYIN_MEMORY_CHAT_ROOT",
    "MOYIN_MEMORY_CHAT_PLATFORM_ID", "PYTHONNOUSERSITE", "PYTHONPATH", "SSL_CERT_FILE",
    "SSL_CERT_DIR", "NODE_EXTRA_CA_CERTS",
}


def _runtime_paths() -> tuple[str, Path]:
    backend_root = Path(__file__).resolve().parents[2]
    configured_node = os.environ.get("MEMORY_AGENT_NODE_EXECUTABLE", "").strip()
    node = configured_node or settings.audit_node_executable or "node"
    runner = backend_root / "runtime" / "memory-agent" / "job-runner.js"
    if not runner.is_file():
        runner = runner.with_suffix(".mts")
    return node, runner


def _request(job: dict) -> dict:
    if job.get("pendingCommit") is not None:
        value = {"input": "Recover the previously validated commit.", "scope": job["scope"],
                 "pendingCommit": job["pendingCommit"]}
    else:
        source = job.get("sourceSessionRef")
        value = {"input": "Extract evidence-backed reusable candidate memories from the authorized source Sessions.",
                 "scope": job["scope"]}
        if job["scope"].get("taxonomyVersion"):
            value["input"] += (
                " Read the frozen taxonomy and authorized source events before proposing typed graph memories."
                " For an approved form submission, create a local source-anchor entity with localRef 'submission',"
                " category 'entity', entityType 'moyin_form_submission', name 'Approved form submission', and"
                " identifiers.submission copied exactly from that event's sourceRef.submissionId."
                " Preserve each non-memory-derived answer verbatim as a fact whose predicate is the original field"
                " ID and whose subjectLocalRef is 'submission'; never invent a subjectMemoryRef."
                " Every graph memory and relation needs evidenceSpans using the sourceEvidenceRef issued by"
                " get_session_events and an exact [start,end) Unicode-codepoint span of that field's source text."
                " Keep the original event ID in evidenceRefs and the authorized Session ID in sourceSessionRefs."
                " A partial or ambiguous search cannot establish absence or justify skipping an approved answer."
                " Validate the evidence-backed patch, then commit the exact returned handle."
            )
        if isinstance(source, str) and source.startswith("unified-task-"):
            value["sourceSessionRef"] = source
            value["input"] += (
                " This is a completed unified form task. For the approved response field, create one local"
                " entity memory with localRef 'submission', category 'entity', entityType"
                " 'moyin_form_submission', name 'Approved form submission', and identifiers.submission"
                " equal to the event sourceRef.submissionId. Use 'submission' as subjectLocalRef for the"
                " response fact and predicate 'response'."
            )
        if (job.get("tryStructuredForm") is True and source in job["scope"].get("authorizedSessionRefs", [])
                and not job.get("chatSessionRefs") and not job["scope"].get("bindingRef")):
            value["sourceSessionRef"] = source
    if len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) > MAX_REQUEST_BYTES:
        raise ValueError("MemoryAgent job request exceeds size limit")
    return value


def _parse_response(raw: bytes, job: dict) -> dict:
    if not raw or len(raw) > MAX_RESPONSE_BYTES:
        raise ValueError("MemoryAgent runner output exceeds size limit")
    value = json.loads(raw.decode("utf-8", errors="strict"))
    if (not isinstance(value, dict) or value.get("status") not in {"committed", "no_change", "incomplete", "retry"}
            or value.get("operationId") != job["operationId"]
            or set(value) - {"status", "operationId", "validationHash", "pendingCommit", "metrics"}):
        raise ValueError("MemoryAgent runner output is invalid")
    if "metrics" in value:
        metrics = value["metrics"]
        counters = {"totalMs", "modelMs", "modelCalls", "readMs", "readCalls", "validateMs", "validateCalls",
                    "commitMs", "commitCalls"}
        if (not isinstance(metrics, dict) or set(metrics) != counters | {"mode"}
                or metrics["mode"] not in ("agent", "structured_form", "fallback", "recovery")
                or any(type(metrics[k]) is not int or not 0 <= metrics[k] <= 2**31 - 1 for k in counters)):
            raise ValueError("Invalid MemoryAgent metrics")
    pending = value.get("pendingCommit")
    if pending is not None:
        if (not isinstance(pending, dict) or not isinstance(pending.get("input"), dict)
                or set(pending) != {"input", "scope"}
                or set(pending["input"]) != {"validatedPatchRef", "validationHash", "operationId"}
                or pending["input"].get("operationId") != job["operationId"]
                or not isinstance(pending["input"].get("validatedPatchRef"), str)
                or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,255}", pending["input"]["validatedPatchRef"])
                or not isinstance(pending["input"].get("validationHash"), str)
                or not re.fullmatch(r"[a-f0-9]{64}", pending["input"]["validationHash"])
                or value.get("validationHash") != pending["input"]["validationHash"]
                or pending.get("scope") != job["scope"]):
            raise ValueError("MemoryAgent recovery handle does not match job scope")
    if value["status"] == "committed" and (pending is not None
            or not isinstance(value.get("validationHash"), str)
            or not re.fullmatch(r"[a-f0-9]{64}", value["validationHash"])):
        raise ValueError("MemoryAgent receipt hash is missing")
    if value["status"] == "no_change" and pending is not None:
        raise ValueError("MemoryAgent no-change result cannot retain a commit handle")
    return value


async def _run_process(job: dict, *, node_executable: str | None = None,
                       runner_path: Path | None = None, stop: asyncio.Event | None = None) -> dict:
    node, runner = _runtime_paths()
    node = node_executable or node
    runner = runner_path or runner
    if not runner.is_file():
        raise FileNotFoundError("MemoryAgent Core runtime is not installed")
    base_url = settings.assistant_chat_base_url.strip()
    parsed_base_url = urlsplit(base_url)
    if (parsed_base_url.scheme != "https" or not parsed_base_url.hostname
            or parsed_base_url.username or parsed_base_url.password
            or parsed_base_url.query or parsed_base_url.fragment):
        raise ValueError("MemoryAgent model URL is not secure")
    request = json.dumps(_request(job), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    env = {key: value for key, value in os.environ.items() if key in _PASSTHROUGH_ENV}
    env.update({
        "DEEPSEEK_API_KEY": settings.assistant_chat_api_key,
        "DEEPSEEK_BASE_URL": base_url,
        "DSH_MODEL": settings.assistant_chat_model,
        "MOYIN_BACKEND_DIRECTORY": str(Path(__file__).resolve().parents[2]),
        "MOYIN_BACKEND_PYTHON": os.environ.get("MOYIN_BACKEND_PYTHON", sys.executable),
        "MEMORY_AGENT_PROVIDER_TIMEOUT_MS": str(int(settings.assistant_chat_timeout_seconds * 1000)),
        "MEMORY_AGENT_JOB_TIMEOUT_MS": str((PROCESS_TIMEOUT_SECONDS - 10) * 1000),
    })
    process = await asyncio.create_subprocess_exec(
        node, str(runner), stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL, env=env,
    )
    async def communicate_bounded() -> bytes:
        if process.stdin is None or process.stdout is None:
            raise RuntimeError("MemoryAgent runner pipes are unavailable")
        process.stdin.write(request)
        await process.stdin.drain()
        process.stdin.close()
        output = bytearray()
        while True:
            chunk = await process.stdout.read(4096)
            if not chunk:
                break
            if len(output) + len(chunk) > MAX_RESPONSE_BYTES:
                raise ValueError("MemoryAgent runner output exceeds size limit")
            output.extend(chunk)
        await process.wait()
        return bytes(output)

    communicate = asyncio.create_task(communicate_bounded())
    try:
        deadline = asyncio.get_running_loop().time() + PROCESS_TIMEOUT_SECONDS
        while not communicate.done():
            if stop is not None and stop.is_set():
                process.kill()
                await asyncio.gather(communicate, return_exceptions=True)
                raise asyncio.CancelledError()
            if asyncio.get_running_loop().time() >= deadline:
                process.kill()
                await asyncio.gather(communicate, return_exceptions=True)
                raise TimeoutError("MemoryAgent Core job exceeded time limit")
            await asyncio.sleep(0.2)
        stdout = await communicate
    except BaseException:
        if process.returncode is None:
            process.kill()
        await asyncio.gather(communicate, return_exceptions=True)
        raise
    finally:
        if not communicate.done():
            process.kill()
            await asyncio.gather(communicate, return_exceptions=True)
    if process.returncode != 0:
        raise RuntimeError("MemoryAgent Core runner returned nonzero exit status")
    result = _parse_response(stdout, job)
    if "metrics" in result:
        logger.info("MemoryAgent %s metrics %s", result["status"], result["metrics"])
    return result


async def run_one_memory_agent_job(*, stop: asyncio.Event | None = None,
                                   node_executable: str | None = None,
                                   runner_path: Path | None = None,
                                   runner=_run_process) -> bool:
    if not settings.assistant_chat_enabled or not settings.assistant_chat_api_key.strip() or not settings.assistant_chat_model.strip():
        return False
    worker_id = "moyin-" + uuid.uuid4().hex
    job = await asyncio.to_thread(memory_agent_jobs.claim_next_memory_agent_job, worker_id)
    if job is None:
        return False
    try:
        response = await runner(job, node_executable=node_executable, runner_path=runner_path, stop=stop)
        if response["status"] == "committed":
            await asyncio.to_thread(memory_agent_jobs.finish_memory_agent_job, job["jobId"],
                                    job["leaseToken"], "committed", response["validationHash"])
        elif response["status"] == "no_change":
            await asyncio.to_thread(memory_agent_jobs.finish_memory_agent_job, job["jobId"],
                                    job["leaseToken"], "no_change")
        else:
            pending = response.get("pendingCommit")
            if pending is not None:
                job["pendingCommit"] = pending
                await asyncio.to_thread(memory_agent_jobs.persist_pending_commit,
                                        pending["scope"], pending["input"])
            await asyncio.to_thread(memory_agent_jobs.fail_memory_agent_job, job["jobId"],
                                    job["leaseToken"], "recovery_unresolved" if pending else "job_incomplete")
    except asyncio.CancelledError:
        await asyncio.to_thread(memory_agent_jobs.release_memory_agent_job, job["jobId"], job["leaseToken"])
        raise
    except FileNotFoundError:
        await asyncio.to_thread(memory_agent_jobs.fail_memory_agent_job, job["jobId"],
                                job["leaseToken"], "runner_unavailable")
        logger.warning("MemoryAgent job deferred: Core runtime unavailable")
    except Exception as error:
        await asyncio.to_thread(memory_agent_jobs.fail_memory_agent_job, job["jobId"],
                                job["leaseToken"], "provider_unavailable")
        logger.warning("MemoryAgent job deferred (%s)", type(error).__name__)
    return True


async def run_memory_agent_worker(stop: asyncio.Event) -> None:
    """Discover quiet Sessions and process the durable queue serially."""
    while not stop.is_set():
        try:
            await asyncio.to_thread(memory_agent_jobs.discover_memory_agent_jobs)
            did_work = await run_one_memory_agent_job(stop=stop)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            logger.warning("MemoryAgent worker pass deferred (%s)", type(error).__name__)
            did_work = False
        if not did_work:
            try:
                await asyncio.wait_for(stop.wait(), timeout=POLL_SECONDS)
            except TimeoutError:
                pass
