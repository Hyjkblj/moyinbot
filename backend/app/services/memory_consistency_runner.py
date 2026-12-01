"""Run the TypeScript alignment against an authorized OA audit snapshot."""

import asyncio
import json
import logging
import os
import time
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit

from app.core.config import settings
from app.core.database import get_connection
from app.repositories import memory_consistency
from app.services.audit_model_connections import owned_model_config

logger = logging.getLogger(__name__)


async def _align(task, card, cancelled):
    root = Path(__file__).resolve().parents[2]
    packaged = root / "runtime" / "memory-agent" / "audit-job-runner.js"
    default = packaged if packaged.is_file() else root.parent.parent / "agent-harness-core/dist/plugins/audit/job-runner.js"
    runner = Path(os.environ.get("MEMORY_AGENT_AUDIT_RUNNER") or default)
    node = os.environ.get("MEMORY_AGENT_NODE_EXECUTABLE") or settings.audit_node_executable or "node"
    url = urlsplit(card["baseUrl"])
    if (url.scheme != "https" or not url.hostname or url.username is not None or url.password is not None
            or url.query or url.fragment):
        raise ValueError("Invalid HTTPS audit model endpoint")
    raw = json.dumps(task, ensure_ascii=False, separators=(",", ":")).encode()
    if len(raw) > 65_536:
        raise ValueError("Audit request exceeds budget")
    env = {key: value for key, value in os.environ.items() if key.upper() in {
        "PATH", "SYSTEMROOT", "WINDIR", "TMP", "TEMP", "HOME", "SSL_CERT_FILE", "NODE_EXTRA_CA_CERTS",
    }}
    env.update(DEEPSEEK_API_KEY=card["apiKey"], DEEPSEEK_BASE_URL=card["baseUrl"], DSH_MODEL=card["model"])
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
        deadline = time.monotonic() + 80
        while not response.done():
            if await asyncio.to_thread(cancelled):
                from app.services.audit_script_executor import AuditScriptExecutionCancelled
                raise AuditScriptExecutionCancelled("一致性审核任务已取消")
            if time.monotonic() >= deadline:
                raise TimeoutError("Audit runner exceeded time limit")
            await asyncio.wait({response}, timeout=0.25)
        result = await response
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
        if not response.done():
            response.cancel()
            await asyncio.gather(response, return_exceptions=True)
    if not isinstance(result, dict) or set(result) != {"mappings"} or not isinstance(result["mappings"], list):
        raise ValueError("Invalid audit runner result")
    return result["mappings"]


def _read_snapshot(job_id):
    with closing(get_connection()) as connection, connection:
        connection.execute("BEGIN")
        return memory_consistency.snapshot(connection, job_id)


def _finish(job_id, attempt, fingerprint, result):
    with closing(get_connection()) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        capture = memory_consistency.complete(connection, job_id, attempt, fingerprint, result)
    if capture:
        from app.repositories.memory_flow_sessions import capture_review_transition
        try:
            capture_review_transition(*capture)
        except Exception:
            logger.warning("Memory consistency committed; Session capture deferred for %s", job_id)


async def run(job, cancelled):
    data = await asyncio.to_thread(_read_snapshot, job.id)
    attempt = job.context["claimAttempt"]
    if data is None:
        await asyncio.to_thread(_finish, job.id, attempt, "", {})
        return
    task, fields, sources, complete = await asyncio.to_thread(memory_consistency.project, data)
    if fields and sources:
        card = await asyncio.to_thread(owned_model_config, data["policy"]["modelCardId"], int(data["row"]["owner_id"]))
        mappings = await _align(task, card, cancelled)
    else:
        mappings = []
    if cancelled():
        from app.services.audit_script_executor import AuditScriptExecutionCancelled
        raise AuditScriptExecutionCancelled("一致性审核任务已取消")
    result = memory_consistency.evaluate(task, fields, sources, mappings, complete=complete)
    await asyncio.to_thread(_finish, job.id, attempt, data["fingerprint"], result)
