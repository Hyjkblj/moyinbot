import asyncio
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from app.services import memory_agent_fill_worker as fill_worker
from app.services import memory_agent_worker as worker


def test_runner_request_contains_scope_but_no_session_content():
    job = {"operationId": "operation-1", "scope": {
        "taskId": "job-1", "operationId": "operation-1", "taskKind": "extract", "purpose": "memory_extraction",
        "subject": {"userId": "1", "accountGeneration": "generation-1"},
        "authorizedSessionRefs": ["session-1"], "sourceWatermarks": {"session-1": 12},
        "callBudget": {"maxCalls": 16, "maxReferences": 64, "maxResultBytes": 196608},
    }}
    raw = json.dumps(worker._request(job))
    assert "session-1" in raw
    assert "Session content" not in raw
    assert "student transcript" not in raw


def test_unified_task_runner_request_preserves_source_reference():
    job = {"operationId": "operation-1", "sourceSessionRef": "unified-task-event-1", "scope": {
        "taskId": "job-1", "operationId": "operation-1", "taskKind": "extract", "purpose": "memory_extraction",
        "subject": {"userId": "u_1", "accountGeneration": "g_1"},
        "authorizedSessionRefs": ["unified-task-event-1"], "sourceWatermarks": {"unified-task-event-1": 1},
        "taxonomyVersion": "entity-taxonomy-v1", "taxonomyHash": "sha256:" + "a" * 64,
        "callBudget": {"maxCalls": 16, "maxReferences": 64, "maxResultBytes": 196608},
    }}
    request = worker._request(job)
    assert request["sourceSessionRef"] == "unified-task-event-1"


def test_metrics_only_accept_known_modes_and_bounded_counters():
    metrics = {"mode": "structured_form", "totalMs": 100, "modelCalls": 1, "modelMs": 50,
               "readMs": 10, "readCalls": 1, "validateMs": 20, "validateCalls": 1, "commitMs": 20, "commitCalls": 1}
    job = {"operationId": "op"}

    def parse(**changes):
        response = {**job, "status": "committed", "validationHash": "a" * 64, "metrics": {**metrics, **changes}}
        return worker._parse_response(json.dumps(response).encode(), job)

    assert parse()["metrics"] == metrics
    for invalid in ({"mode": "text"}, {"answer": "text"}, {"modelCalls": False}, {"totalMs": -1},
                    {"readMs": 2**32}, {"modelMs": 1.5}):
        with pytest.raises(ValueError):
            parse(**invalid)


def test_runtime_path_is_the_fixed_packaged_core_entry():
    _, runner = worker._runtime_paths()
    assert runner.is_file()
    assert runner.parent.as_posix().endswith("backend/runtime/memory-agent")
    assert runner.name == ("job-runner.js" if runner.with_suffix(".js").is_file() else "job-runner.mts")
    assert (runner.parent / "core/plugins/memory/run-memory-job.js").is_file()


def test_fill_worker_uses_bundled_core_without_sibling_checkout(tmp_path, monkeypatch):
    backend = tmp_path / "backend"
    runtime = backend / "runtime/memory-agent"
    source_backend = Path(worker.__file__).resolve().parents[2]
    shutil.copytree(source_backend / "runtime/memory-agent/core", runtime / "core")
    # Match the real old deployment, where a stale top-level JS runner exists.
    (runtime / "fill-job-runner.js").write_text("throw new Error('stale runner selected');")
    monkeypatch.setattr(fill_worker, "__file__", str(backend / "app/services/memory_agent_fill_worker.py"))
    monkeypatch.delenv("MEMORY_AGENT_FILL_RUNNER", raising=False)
    _, runner = fill_worker._runtime_paths()
    assert runner == runtime / "core/plugins/fill/job-runner.js"
    node = source_backend.parent / ".local/node/bin/node"
    result = subprocess.run([str(node), str(runner)], input="{}", text=True, capture_output=True,
                            env={}, check=False, timeout=10)
    assert result.returncode == 1
    assert result.stderr.strip() == "Fill job failed."
    assert result.stdout == ""


def test_response_validation_binds_recovery_handle_to_job():
    scope = {"taskId": "job-1", "operationId": "operation-1"}
    job = {"operationId": "operation-1", "scope": scope}
    pending = {"input": {"validatedPatchRef": "validated-1", "validationHash": "b" * 64,
                         "operationId": "operation-1"}, "scope": scope}
    response = {"status": "retry", "operationId": "operation-1", "validationHash": "b" * 64,
                "pendingCommit": pending}
    assert worker._parse_response(json.dumps(response).encode(), job) == response
    response["pendingCommit"] = {**pending, "scope": {**scope, "taskId": "other-job"}}
    try:
        worker._parse_response(json.dumps(response).encode(), job)
    except ValueError as error:
        assert "recovery handle" in str(error)
    else:
        raise AssertionError("foreign recovery scope was accepted")


def test_node_runner_receives_only_explicit_environment(tmp_path, monkeypatch):
    runner = tmp_path / "probe.py"
    runner.write_text(
        "import json, os\n"
        "operation = 'leaked-secret' if os.environ.get('UNRELATED_PRIVATE_ENV') else 'operation-1'\n"
        "print(json.dumps({'status':'no_change','operationId':operation}))\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("UNRELATED_PRIVATE_ENV", "do-not-pass")
    monkeypatch.setattr(worker.settings, "assistant_chat_api_key", "test-key")
    monkeypatch.setattr(worker.settings, "assistant_chat_base_url", "https://api.deepseek.com")
    monkeypatch.setattr(worker.settings, "assistant_chat_model", "deepseek-flash")
    job = {"operationId": "operation-1", "scope": {"taskId": "job-1"}}
    result = asyncio.run(worker._run_process(job, node_executable=sys.executable, runner_path=runner))
    assert result == {"status": "no_change", "operationId": "operation-1"}


def test_node_runner_output_is_stream_bounded(tmp_path, monkeypatch):
    runner = tmp_path / "large-output.py"
    runner.write_text("import sys\nsys.stdout.write('x' * 20000)\n", encoding="utf-8")
    monkeypatch.setattr(worker.settings, "assistant_chat_api_key", "test-key")
    monkeypatch.setattr(worker.settings, "assistant_chat_base_url", "https://api.deepseek.com")
    monkeypatch.setattr(worker.settings, "assistant_chat_model", "deepseek-flash")
    job = {"operationId": "operation-1", "scope": {"taskId": "job-1"}}
    try:
        asyncio.run(worker._run_process(job, node_executable=sys.executable, runner_path=runner))
    except ValueError as error:
        assert "size limit" in str(error)
    else:
        raise AssertionError("oversized runner response was accepted")


def test_serial_worker_finishes_only_on_matching_commit_receipt(monkeypatch):
    calls = []
    job = {"jobId": "job-1", "operationId": "operation-1", "leaseToken": "lease-1", "scope": {}}
    async def runner(_job, **_kwargs):
        return {"status": "committed", "operationId": "operation-1", "validationHash": "a" * 64}
    monkeypatch.setattr(worker.settings, "assistant_chat_enabled", True)
    monkeypatch.setattr(worker.settings, "assistant_chat_api_key", "test-key")
    monkeypatch.setattr(worker.settings, "assistant_chat_model", "deepseek-flash")
    monkeypatch.setattr(worker.memory_agent_jobs, "claim_next_memory_agent_job", lambda _worker: job)
    monkeypatch.setattr(worker.memory_agent_jobs, "finish_memory_agent_job",
                        lambda *args: calls.append(("finish", args)))
    monkeypatch.setattr(worker.memory_agent_jobs, "fail_memory_agent_job", lambda *args: calls.append(("fail", args)))
    assert asyncio.run(worker.run_one_memory_agent_job(runner=runner)) is True
    assert calls == [("finish", ("job-1", "lease-1", "committed", "a" * 64))]


def test_unknown_commit_handle_is_persisted_before_retry(monkeypatch):
    calls = []
    scope = {"taskId": "job-1", "operationId": "operation-1"}
    job = {"jobId": "job-1", "operationId": "operation-1", "leaseToken": "lease-1", "scope": scope}
    pending = {"input": {"operationId": "operation-1", "validatedPatchRef": "validated", "validationHash": "b" * 64},
               "scope": scope}
    async def runner(_job, **_kwargs):
        return {"status": "retry", "operationId": "operation-1", "validationHash": "b" * 64,
                "pendingCommit": pending}
    monkeypatch.setattr(worker.settings, "assistant_chat_enabled", True)
    monkeypatch.setattr(worker.settings, "assistant_chat_api_key", "test-key")
    monkeypatch.setattr(worker.settings, "assistant_chat_model", "deepseek-flash")
    monkeypatch.setattr(worker.memory_agent_jobs, "claim_next_memory_agent_job", lambda _worker: job)
    monkeypatch.setattr(worker.memory_agent_jobs, "persist_pending_commit", lambda *args: calls.append(("persist", args)))
    monkeypatch.setattr(worker.memory_agent_jobs, "fail_memory_agent_job", lambda *args: calls.append(("fail", args)))
    asyncio.run(worker.run_one_memory_agent_job(runner=runner))
    assert [call[0] for call in calls] == ["persist", "fail"]


def test_unconfigured_model_never_claims_job(monkeypatch):
    claimed = []
    monkeypatch.setattr(worker.settings, "assistant_chat_enabled", False)
    monkeypatch.setattr(worker.memory_agent_jobs, "claim_next_memory_agent_job", lambda worker_id: claimed.append(worker_id))
    assert asyncio.run(worker.run_one_memory_agent_job()) is False
    assert claimed == []


def test_missing_core_runner_defers_a_claimed_job(monkeypatch, tmp_path):
    job = {"jobId": "job-1", "operationId": "operation-1", "leaseToken": "lease-1", "scope": {}}
    calls = []
    monkeypatch.setattr(worker.settings, "assistant_chat_enabled", True)
    monkeypatch.setattr(worker.settings, "assistant_chat_api_key", "test-key")
    monkeypatch.setattr(worker.settings, "assistant_chat_model", "deepseek-flash")
    monkeypatch.setattr(worker.memory_agent_jobs, "claim_next_memory_agent_job", lambda _worker: job)
    monkeypatch.setattr(worker.memory_agent_jobs, "fail_memory_agent_job", lambda *args: calls.append(args))
    assert asyncio.run(worker.run_one_memory_agent_job(runner_path=tmp_path / "missing-runner.js")) is True
    assert calls == [("job-1", "lease-1", "runner_unavailable")]


def test_shutdown_cancels_runner_and_releases_lease(monkeypatch):
    calls = []
    job = {"jobId": "job-1", "operationId": "operation-1", "leaseToken": "lease-1", "scope": {}}

    async def runner(_job, **_kwargs):
        raise asyncio.CancelledError()

    monkeypatch.setattr(worker.settings, "assistant_chat_enabled", True)
    monkeypatch.setattr(worker.settings, "assistant_chat_api_key", "test-key")
    monkeypatch.setattr(worker.settings, "assistant_chat_model", "deepseek-flash")
    monkeypatch.setattr(worker.memory_agent_jobs, "claim_next_memory_agent_job", lambda _worker: job)
    monkeypatch.setattr(worker.memory_agent_jobs, "release_memory_agent_job", lambda *args: calls.append(args))
    try:
        asyncio.run(worker.run_one_memory_agent_job(runner=runner))
    except asyncio.CancelledError:
        pass
    else:
        raise AssertionError("shutdown cancellation was swallowed")
    assert calls == [("job-1", "lease-1")]
