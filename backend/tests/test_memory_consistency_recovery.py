"""Local projection and real subprocess checks; no model, database or OSS calls."""

import asyncio
import json
import logging
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.repositories import memory_consistency
from app.services import audit_job_worker, memory_consistency_runner
from app.services.audit_script_executor import AuditScriptExecutionCancelled


NODE = Path(__file__).resolve().parents[2] / ".local" / "node" / "bin" / ("node.exe" if os.name == "nt" else "node")
CONFIG = {"baseUrl": "https://audit.invalid", "apiKey": "synthetic-secret-key", "model": "test", "timeoutSeconds": 1}


def _data(count=1, coverage="complete", value="张三"):
    return {
        "node": {"kind": "form", "title": "学生信息", "infoFields": [
            {"id": f"name{i}", "type": "text", "label": f"姓名{i}"} for i in range(count)
        ]},
        "payload": json.dumps({f"name{i}": value for i in range(count)}),
        "policy": {"ruleText": "核对 {{姓名}}", "variables": [{"ref": "v1", "expression": "姓名"}], "cells": []},
        "memory": {"coverage": coverage, "items": [{"ref": "m1", "label": "姓名", "value": "张三"}]},
    }


@pytest.mark.parametrize("count,coverage,value,complete", [
    (1, "complete", "张三", True),
    (1, "partial", "张三", False),
    (101, "complete", "张三", False),
    (40, "complete", "字" * 1000, False),
])
def test_projection_returns_task_fields_and_budgeted_completeness(count, coverage, value, complete):
    task, fields, actual = memory_consistency.project(_data(count, coverage, value))
    assert actual is complete
    assert len(fields) == min(count, memory_consistency.MAX_FIELDS)
    assert task["fields"][0]["ref"] == "f1"
    assert task["variables"] == [{"ref": "v1", "expression": "姓名"}]


@pytest.fixture
def child(monkeypatch, tmp_path):
    assert NODE.is_file(), "Use the project-local Node runtime"
    monkeypatch.setenv("MEMORY_AGENT_NODE_EXECUTABLE", str(NODE))
    def configure(source):
        path = tmp_path / "audit-child.mts"
        path.write_text(source, encoding="utf-8")
        monkeypatch.setenv("MEMORY_AGENT_AUDIT_RUNNER", str(path))
    return configure


def test_subprocess_failure_preserves_diagnostic_without_credentials(child):
    child("process.stderr.write('Error: target count mismatch ' + process.env.DEEPSEEK_API_KEY + ' ' + process.env.DEEPSEEK_BASE_URL); process.exitCode = 7;")
    with pytest.raises(ValueError) as error:
        asyncio.run(memory_consistency_runner._run_matching({}, CONFIG))
    detail = str(error.value)
    assert "exit=7" in detail and "target count mismatch" in detail
    assert CONFIG["apiKey"] not in detail and CONFIG["baseUrl"] not in detail
    assert "[redacted]" in detail


def test_noisy_stderr_is_drained_but_retained_within_budget(child):
    child("process.stderr.write('diagnostic-' + 'x'.repeat(200000)); process.exitCode = 9;")
    with pytest.raises(ValueError) as error:
        asyncio.run(memory_consistency_runner._run_matching({}, CONFIG))
    assert "diagnostic-" in str(error.value)
    assert "[stderr truncated]" in str(error.value)
    assert len(str(error.value)) < 8400


def test_noisy_stdout_is_rejected_without_hanging(child):
    child("process.stdout.write('x'.repeat(200000)); process.stderr.write('output-too-large');")
    with pytest.raises(ValueError, match="output exceeds budget.*exit=0"):
        asyncio.run(memory_consistency_runner._run_matching({}, CONFIG))


def test_truncated_diagnostics_do_not_expose_credential_prefix(child):
    child("process.stderr.write('x'.repeat(8186) + process.env.DEEPSEEK_API_KEY + '-tail'); process.exitCode = 2;")
    with pytest.raises(ValueError) as error:
        asyncio.run(memory_consistency_runner._run_matching({}, CONFIG))
    assert CONFIG["apiKey"][:6] not in str(error.value)
    assert "[redacted]" in str(error.value)


@pytest.mark.parametrize("mode", ["timeout", "cancel_task", "cancel_callback"])
def test_saturated_pipes_remain_drained_during_shutdown(child, monkeypatch, mode):
    child("setInterval(() => { process.stdout.write('x'.repeat(200000)); process.stderr.write('y'.repeat(200000)); }, 1);")
    processes = []
    original = asyncio.create_subprocess_exec
    async def tracked(*args, **kwargs):
        process = await original(*args, **kwargs)
        processes.append(process)
        return process
    monkeypatch.setattr(asyncio, "create_subprocess_exec", tracked)
    async def check():
        saturated = asyncio.Event()
        original_read = asyncio.StreamReader.read
        read_bytes = 0
        async def observed_read(stream, *args, **kwargs):
            nonlocal read_bytes
            data = await original_read(stream, *args, **kwargs)
            read_bytes += len(data)
            if read_bytes > 131072:
                saturated.set()
            return data
        monkeypatch.setattr(asyncio.StreamReader, "read", observed_read)
        operation = asyncio.create_task(memory_consistency_runner._run_matching(
            {}, {**CONFIG, "timeoutSeconds": 0.01},
            cancelled=saturated.is_set if mode == "cancel_callback" else None,
        ))
        await asyncio.wait_for(saturated.wait(), timeout=2)
        if mode == "cancel_task":
            operation.cancel()
        expected = {"timeout": TimeoutError, "cancel_task": asyncio.CancelledError,
                    "cancel_callback": AuditScriptExecutionCancelled}[mode]
        with pytest.raises(expected):
            await asyncio.wait_for(asyncio.shield(operation), timeout=5)
        assert processes[0].returncode is not None
        assert not [task for task in asyncio.all_tasks() if task is not asyncio.current_task() and not task.done()]
    asyncio.run(check())


def test_subprocess_valid_json_still_returns_normally(child):
    child("process.stderr.write('non-fatal warning'); process.stdout.write(JSON.stringify({decisions: []}));")
    assert asyncio.run(memory_consistency_runner._run_matching({}, CONFIG)) == {"decisions": []}


def test_bad_stdout_does_not_copy_student_values_into_error(child):
    child("process.stdout.write('private-student-marker');")
    with pytest.raises(ValueError) as error:
        asyncio.run(memory_consistency_runner._run_matching({}, CONFIG))
    assert str(error.value) == "Audit runner returned invalid JSON"
    assert error.value.__suppress_context__


@pytest.mark.parametrize("cancel", [True, False])
def test_cancellation_and_timeout_reap_child_and_reader_tasks(child, monkeypatch, cancel):
    child("setInterval(() => process.stderr.write('waiting'), 5);")
    processes = []
    original = asyncio.create_subprocess_exec
    async def tracked(*args, **kwargs):
        process = await original(*args, **kwargs)
        processes.append(process)
        return process
    monkeypatch.setattr(asyncio, "create_subprocess_exec", tracked)
    async def check():
        with pytest.raises(AuditScriptExecutionCancelled if cancel else TimeoutError):
            await memory_consistency_runner._run_matching(
                {}, {**CONFIG, "timeoutSeconds": 0.01}, cancelled=(lambda: True) if cancel else None,
            )
        assert processes[0].returncode is not None
        assert not [task for task in asyncio.all_tasks() if task is not asyncio.current_task() and not task.done()]
    asyncio.run(check())


def test_real_node_catch_retains_configuration_error_without_payload(child, monkeypatch):
    monkeypatch.delenv("MEMORY_AGENT_AUDIT_RUNNER", raising=False)
    with pytest.raises(ValueError) as error:
        asyncio.run(memory_consistency_runner._run_matching(
            {"ruleText": "核对本人信息", "context": "", "variables": [{"ref": "v1", "expression": "姓名"}],
             "fields": [{"ref": "f1", "label": "姓名", "value": "private-student-marker"}],
             "memories": [{"ref": "m1", "label": "姓名", "value": "stored-value"}]},
            {**CONFIG, "baseUrl": "http://audit.invalid"},
        ))
    assert "Invalid audit model configuration" in str(error.value)
    assert "requestJson" in str(error.value)
    assert "private-student-marker" not in str(error.value)


def test_worker_logs_traceback_but_persists_generic_message(monkeypatch, caplog):
    failures = []
    async def check():
        stop = asyncio.Event()
        monkeypatch.setattr(audit_job_worker, "claim_next_audit_job", lambda: SimpleNamespace(id="job-test", script_id="memory-consistency"))
        monkeypatch.setattr(audit_job_worker, "audit_job_execution_allowed", lambda _: True)
        async def fail(*_):
            raise ValueError("safe-diagnostic-marker")
        def persist(*args):
            failures.append(args)
            stop.set()
        monkeypatch.setattr(memory_consistency_runner, "run", fail)
        monkeypatch.setattr(audit_job_worker, "fail_audit_job", persist)
        await audit_job_worker._worker_loop(stop)
    with caplog.at_level(logging.ERROR):
        asyncio.run(check())
    assert failures == [("job-test", "自动审核服务异常")]
    record = next(record for record in caplog.records if "job-test" in record.message)
    assert record.exc_info and record.exc_info[0] is ValueError
    assert "safe-diagnostic-marker" in caplog.text
