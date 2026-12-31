"""Durable asynchronous worker for memory-fill previews."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import secrets
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

from app.core.config import settings
from app.core.database import get_connection
from app.repositories import memory_agent_fill

logger = logging.getLogger(__name__)

MAX_REQUEST_BYTES = 65_536
MAX_RESPONSE_BYTES = 16_384
LEASE_SECONDS = 900
RETRY_LIMIT = 3
POLL_SECONDS = 5
RENEW_SECONDS = 30
PRUNE_SECONDS = 60
_STATUS_VALUES = {"ready", "no_change", "incomplete", "retry"}
_PASSTHROUGH_ENV = {
    "HOME", "PATH", "USER", "LOGNAME", "LANG", "LC_ALL", "LC_CTYPE", "TMPDIR", "TMP", "TEMP",
    "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "DATABASE_PATH", "MOYIN_MEMORY_CHAT_ROOT",
    "MOYIN_MEMORY_CHAT_PLATFORM_ID", "PYTHONNOUSERSITE", "PYTHONPATH",
    "SSL_CERT_FILE", "SSL_CERT_DIR", "NODE_EXTRA_CA_CERTS",
}


def _runtime_paths() -> tuple[str, Path]:
    backend_root = Path(__file__).resolve().parents[2]
    configured_node = os.environ.get("MEMORY_AGENT_NODE_EXECUTABLE", "").strip()
    node = configured_node or settings.audit_node_executable or "node"
    configured_runner = os.environ.get("MEMORY_AGENT_FILL_RUNNER", "").strip()
    if configured_runner:
        runner = Path(configured_runner).expanduser()
        if not runner.is_absolute():
            runner = backend_root / runner
        return node, runner
    packaged = backend_root / "runtime" / "memory-agent" / "core" / "plugins" / "fill" / "job-runner.js"
    if packaged.is_file():
        return node, packaged
    fallback = backend_root.parent.parent / "agent-harness-core" / "dist" / "plugins" / "fill" / "job-runner.js"
    return node, fallback


def _request(job: dict) -> dict:
    request = {
        "input": "Prepare one preview for the authorized empty target items using evidence-backed memory values.",
        "scope": job["scope"],
    }
    if len(json.dumps(request, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) > MAX_REQUEST_BYTES:
        raise ValueError("Fill job request exceeds size limit")
    return request


def _parse_response(raw: bytes, operation_id: str) -> dict:
    if not raw or len(raw) > MAX_RESPONSE_BYTES:
        raise ValueError("Fill runner output exceeds size limit")
    result = json.loads(raw.decode("utf-8", errors="strict"))
    if (not isinstance(result, dict) or result.get("status") not in _STATUS_VALUES
            or result.get("operationId") != operation_id
            or set(result) - {"status", "operationId", "fillPlanRef"}):
        raise ValueError("Fill runner output is invalid")
    if result["status"] == "ready":
        if not isinstance(result.get("fillPlanRef"), str) or not result["fillPlanRef"]:
            raise ValueError("Fill runner preview reference is missing")
    elif "fillPlanRef" in result:
        raise ValueError("Fill runner output contains an unexpected preview reference")
    return result


async def _run_process(job: dict, *, node_executable: str | None = None,
                       runner_path: Path | None = None,
                       stop: asyncio.Event | None = None) -> dict:
    node, runner = _runtime_paths()
    node = node_executable or node
    runner = runner_path or runner
    if not runner.is_file():
        raise FileNotFoundError("MemoryAgent Fill Core runtime is not installed")
    base_url = settings.assistant_chat_base_url.strip()
    parsed = urlsplit(base_url)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
            or parsed.query or parsed.fragment):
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
        "MEMORY_AGENT_JOB_TIMEOUT_MS": str(850_000),
    })
    process = await asyncio.create_subprocess_exec(
        node, str(runner), stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL, env=env,
    )

    async def communicate() -> bytes:
        if process.stdin is None or process.stdout is None:
            raise RuntimeError("Fill runner pipes are unavailable")
        process.stdin.write(request)
        await process.stdin.drain()
        process.stdin.close()
        output = bytearray()
        while True:
            chunk = await process.stdout.read(4096)
            if not chunk:
                break
            if len(output) + len(chunk) > MAX_RESPONSE_BYTES:
                raise ValueError("Fill runner output exceeds size limit")
            output.extend(chunk)
        await process.wait()
        if process.returncode != 0:
            raise RuntimeError("Fill runner returned nonzero exit status")
        return bytes(output)

    task = asyncio.create_task(communicate())
    try:
        deadline = asyncio.get_running_loop().time() + LEASE_SECONDS - 10
        while not task.done():
            if stop is not None and stop.is_set():
                process.kill()
                await asyncio.gather(task, return_exceptions=True)
                raise asyncio.CancelledError()
            if asyncio.get_running_loop().time() >= deadline:
                process.kill()
                await asyncio.gather(task, return_exceptions=True)
                raise TimeoutError("Fill runner exceeded time limit")
            await asyncio.sleep(0.2)
        raw = await task
    except BaseException:
        if process.returncode is None:
            process.kill()
        await asyncio.gather(task, return_exceptions=True)
        raise
    return _parse_response(raw, job["operationId"])


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _expire_operations() -> None:
    now = _now()
    with get_connection() as connection:
        connection.execute(
            """UPDATE memory_fill_operations
               SET status='expired', preview_json=NULL, lease_token=NULL, lease_until=NULL, updated_at=?
               WHERE status IN ('queued','running','ready') AND expires_at <= ?""",
            (now, now),
        )


def _claim() -> dict | None:
    now = datetime.now(UTC)
    now_text = now.isoformat()
    lease_until = (now + timedelta(seconds=LEASE_SECONDS)).isoformat()
    token = secrets.token_urlsafe(24)
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            """SELECT * FROM memory_fill_operations
               WHERE expires_at > ? AND (status='queued' OR (status='running' AND lease_until <= ?))
               ORDER BY created_at LIMIT 1""",
            (now_text, now_text),
        ).fetchone()
        if row is None:
            return None
        connection.execute(
            """UPDATE memory_fill_operations
               SET status='running', lease_token=?, lease_until=?, attempts=attempts+1, updated_at=?
               WHERE id=?""",
            (token, lease_until, now_text, row["id"]),
        )
        claimed = dict(row)
        claimed["scope"] = json.loads(claimed.pop("scope_json"))
        claimed["operationId"] = claimed["operation_id"]
        claimed.update({"leaseToken": token, "attempts": int(row["attempts"]) + 1})
        return claimed


def _renew(job: dict) -> bool:
    now = datetime.now(UTC)
    lease_until = (now + timedelta(seconds=LEASE_SECONDS)).isoformat()
    with get_connection() as connection:
        result = connection.execute(
            """UPDATE memory_fill_operations SET lease_until=?,updated_at=?
               WHERE id=? AND lease_token=? AND status='running' AND expires_at > ? AND lease_until > ?""",
            (lease_until, now.isoformat(), job["id"], job["leaseToken"], now.isoformat(), now.isoformat()),
        )
        return result.rowcount == 1


def _finish_sql(job: dict, status: str, *, preview: dict | None = None, error_code: str | None = None) -> bool:
    now = _now()
    with get_connection() as connection:
        result = connection.execute(
            """UPDATE memory_fill_operations
               SET status=?, preview_json=?, error_code=?, lease_token=NULL, lease_until=NULL, updated_at=?
               WHERE id=? AND lease_token=? AND status='running' AND expires_at > ? AND lease_until > ?""",
            (status, json.dumps(preview, ensure_ascii=False, separators=(",", ":")) if preview is not None else None,
             error_code, now, job["id"], job["leaseToken"], now, now),
        )
        return result.rowcount == 1


async def run_one_memory_fill_job(*, stop: asyncio.Event | None = None,
                                  node_executable: str | None = None,
                                  runner_path: Path | None = None,
                                  runner=_run_process) -> bool:
    await asyncio.to_thread(_expire_operations)
    if not settings.assistant_chat_enabled or not settings.assistant_chat_api_key.strip() or not settings.assistant_chat_model.strip():
        return False
    job = await asyncio.to_thread(_claim)
    if job is None:
        return False

    async def renew_loop() -> None:
        while True:
            await asyncio.sleep(RENEW_SECONDS)
            if not await asyncio.to_thread(_renew, job):
                return

    renewal = asyncio.create_task(renew_loop())
    run = asyncio.create_task(runner(job, node_executable=node_executable, runner_path=runner_path, stop=stop))
    try:
        completed, _ = await asyncio.wait({run, renewal}, return_when=asyncio.FIRST_COMPLETED)
        if renewal in completed:
            await renewal
            return True
        response = await run
        status = response["status"]
        if not await asyncio.to_thread(_renew, job):
            return True
        if status == "ready":
            await asyncio.to_thread(memory_agent_fill.finish_memory_fill_preview,
                                    job["scope"]["taskId"], job["operationId"], "ready",
                                    response["fillPlanRef"])
            await asyncio.to_thread(_finish_sql, job, "ready", preview={
                "status": "ready", "fillPlanRef": response["fillPlanRef"],
                "draftRevision": job["scope"]["draftRevision"],
            })
        elif status == "no_change":
            await asyncio.to_thread(memory_agent_fill.finish_memory_fill_preview,
                                    job["scope"]["taskId"], job["operationId"], "empty")
            await asyncio.to_thread(_finish_sql, job, "ready", preview={"status": "empty"})
        elif status == "incomplete":
            await asyncio.to_thread(_fail, job, "incomplete")
        else:
            await asyncio.to_thread(_requeue_or_fail, job, "retryable")
    except asyncio.CancelledError:
        await asyncio.to_thread(_finish_sql, job, "queued")
        raise
    except FileNotFoundError:
        await asyncio.to_thread(_requeue_or_fail, job, "runner_unavailable")
        logger.warning("MemoryAgent Fill job deferred: Core runtime unavailable")
    except Exception as error:
        await asyncio.to_thread(_requeue_or_fail, job, "provider_unavailable")
        logger.warning("MemoryAgent Fill job deferred (%s)", type(error).__name__)
    finally:
        renewal.cancel()
        run.cancel()
        await asyncio.gather(renewal, run, return_exceptions=True)
    return True


def _fail(job: dict, error_code: str) -> None:
    if _finish_sql(job, "failed", error_code=error_code):
        try:
            memory_agent_fill.finish_memory_fill_preview(job["scope"]["taskId"], job["operationId"], "failed")
        except Exception as error:
            logger.warning("Unable to mark failed Fill context (%s)", type(error).__name__)


def _requeue_or_fail(job: dict, error_code: str) -> None:
    if job["attempts"] >= RETRY_LIMIT:
        _fail(job, error_code)
    else:
        _finish_sql(job, "queued", error_code=error_code)


async def run_memory_fill_worker(stop: asyncio.Event) -> None:
    loop = asyncio.get_running_loop()
    prune_at = 0.0
    while not stop.is_set():
        if loop.time() >= prune_at:
            prune_at = loop.time() + PRUNE_SECONDS
            try:
                await asyncio.to_thread(memory_agent_fill.prune_memory_fill_contexts)
            except Exception as error:
                logger.warning("Expired Fill context cleanup deferred (%s)", type(error).__name__)
        try:
            did_work = await run_one_memory_fill_job(stop=stop)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            logger.warning("MemoryAgent Fill worker pass deferred (%s)", type(error).__name__)
            did_work = False
        if not did_work:
            try:
                await asyncio.wait_for(stop.wait(), timeout=POLL_SECONDS)
            except TimeoutError:
                pass
