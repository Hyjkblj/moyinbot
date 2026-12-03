"""Run the TypeScript semantic audit against an authorized Memory snapshot."""

import asyncio
import json
import logging
import os
import time
from pathlib import Path
from urllib.parse import urlsplit

from app.core.config import settings
from app.repositories import memory_consistency
from app.services.audit_script_executor import AuditScriptExecutionCancelled

logger = logging.getLogger(__name__)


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


async def _compare(task, config, cancelled):
    root = Path(__file__).resolve().parents[2]
    default = root / "runtime" / "memory-agent" / "audit-job-runner.mts"
    runner = Path(os.environ.get("MEMORY_AGENT_AUDIT_RUNNER") or default)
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
    process = await asyncio.create_subprocess_exec(node, str(runner), stdin=asyncio.subprocess.PIPE,
                                                   stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
                                                   env=env, limit=32_768)

    async def exchange():
        process.stdin.write(raw)
        await process.stdin.drain()
        process.stdin.close()
        data = await process.stdout.read(32_769)
        chunks = bytearray(data)
        while data and len(chunks) <= 32_768:
            data = await process.stdout.read(32_769 - len(chunks))
            chunks.extend(data)
        if len(chunks) > 32_768 or await process.wait():
            raise ValueError("Audit runner result unavailable")
        return json.loads(chunks)

    response = asyncio.create_task(exchange())
    try:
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
    if not isinstance(result, dict) or set(result) != {"decisions"} or not isinstance(result["decisions"], list):
        raise ValueError("Invalid audit runner result")
    return result["decisions"]


def _finish(job_id, attempt, fingerprint, memory_fingerprint, result):
    capture = memory_consistency.finish_audit(job_id, attempt, fingerprint, memory_fingerprint, result)
    if capture:
        from app.repositories.memory_flow_sessions import capture_review_transition
        try:
            capture_review_transition(*capture)
        except Exception:  # noqa: BLE001 - the OA result is already committed.
            logger.warning("Memory consistency committed; Session capture deferred for %s", job_id)


async def run(job, cancelled):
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
