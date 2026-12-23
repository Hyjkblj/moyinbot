"""Run the bounded TypeScript CoreAgent workflow-authoring job."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import subprocess
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit

from app.core.config import settings
from app.services.audit_model_connections import owned_model_config

MAX_REQUEST_BYTES = 2 * 1024 * 1024
MAX_RESPONSE_BYTES = 512 * 1024
MAX_SOURCE_BLOCKS = 2_000
PROCESS_TIMEOUT_SECONDS = 550
_NODE_ENV = {
    "PATH", "SYSTEMROOT", "WINDIR", "TMP", "TEMP", "SSL_CERT_FILE", "SSL_CERT_DIR", "NODE_EXTRA_CA_CERTS",
}
_BLOCK_REF = re.compile(r"[A-Za-z0-9_-]{1,128}\Z")
_TRACE_ID = re.compile(r"[a-f0-9]{16}\Z")
_DIAGNOSTIC_PREFIX = "COREAGENT_DIAGNOSTIC "
_DIAGNOSTIC_MAX_BYTES = 2048
_DIAGNOSTIC_CODES = {
    "invalid_request",
    "model_configuration_invalid",
    "provider_http_error",
    "provider_response_invalid",
    "provider_transport_error",
    "provider_timeout",
    "agent_timeout",
    "agent_steps_exhausted",
    "requirement_plan_not_validated",
    "requirement_plan_invalid",
    "agent_error",
}
_DIAGNOSTIC_REASON_CODES = {
    "plan_output_limit",
    "plan_invalid_json",
    "invalid_plan_shape",
    "invalid_plan_requirements",
    "invalid_plan_questions",
    "invalid_requirement_plan",
    "invalid_requirement_shape",
    "invalid_requirement_identity",
    "invalid_requirement_values",
    "invalid_requirement_references",
    "invalid_dependency_ids",
    "invalid_target_requirement_ids",
    "invalid_evidence_references",
    "invalid_submission_group_id",
    "invalid_requirement_fields",
    "invalid_requirement_materials",
    "invalid_requirement_branches",
    "invalid_requirement_action_shape",
    "invalid_requirement_form_action",
    "invalid_requirement_file_action",
    "invalid_requirement_review_action",
    "invalid_requirement_choice_action",
    "invalid_requirement_unsupported_action",
    "invalid_requirement_instruction_action",
    "duplicate_requirement_id",
    "action_without_evidence",
    "unknown_requirement_reference",
    "self_dependency",
    "review_target_not_upload",
    "branch_target_not_submission",
    "duplicate_branch_target",
    "dependency_cycle",
    "operation_group_deadline_conflict",
    "submission_group_order_conflict",
    "form_field_conflict",
    "material_format_conflict",
    "validation_budget_exhausted",
}
_DIAGNOSTIC_STATS_KEYS = {
    "modelCalls", "documentInspections", "evidenceReads", "planValidations",
}
logger = logging.getLogger(__name__)


class WorkflowAuthoringRuntimeError(ValueError):
    pass


class WorkflowAuthoringCancelled(Exception):
    pass


def _parse_coreagent_diagnostic(stderr: bytes) -> dict[str, object] | None:
    if not stderr or len(stderr) > _DIAGNOSTIC_MAX_BYTES:
        return None
    for line in stderr.decode("utf-8", errors="replace").splitlines():
        if not line.startswith(_DIAGNOSTIC_PREFIX) or len(line.encode("utf-8")) > 512:
            continue
        try:
            value = json.loads(line[len(_DIAGNOSTIC_PREFIX):])
        except ValueError:
            continue
        if not isinstance(value, dict) or set(value) - {
                "code", "status", "traceId", "reasons", "stats"}:
            continue
        code = value.get("code")
        if not isinstance(code, str) or code not in _DIAGNOSTIC_CODES:
            continue
        result: dict[str, object] = {"code": code}
        reasons = value.get("reasons")
        if reasons is not None:
            if (code not in {"requirement_plan_invalid", "agent_steps_exhausted"}
                    or not isinstance(reasons, list)
                    or not 1 <= len(reasons) <= 10
                    or any(not isinstance(item, str) or item not in _DIAGNOSTIC_REASON_CODES for item in reasons)
                    or len(set(reasons)) != len(reasons)):
                continue
            result["reasons"] = reasons
        stats = value.get("stats")
        if stats is not None:
            if (code not in {"agent_steps_exhausted", "requirement_plan_invalid"}
                    or not isinstance(stats, dict)
                    or set(stats) != _DIAGNOSTIC_STATS_KEYS
                    or any(type(count) is not int or not 0 <= count <= 100 for count in stats.values())):
                continue
            result["stats"] = stats
        status = value.get("status")
        if status is not None:
            if (code not in {"provider_http_error", "provider_response_invalid"}
                    or type(status) is not int or not 100 <= status <= 599
                    or (code == "provider_http_error" and status < 400)):
                continue
            result["status"] = status
        trace_id = value.get("traceId")
        if trace_id is not None:
            if not isinstance(trace_id, str) or not _TRACE_ID.fullmatch(trace_id):
                continue
            result["traceId"] = trace_id
        return result
    return None


def _record_coreagent_failure(
    trace_id: str, code: str, *, status: int | None = None, reasons: list[str] | None = None,
    stats: dict[str, int] | None = None, exit_code: int | None = None,
) -> WorkflowAuthoringRuntimeError:
    logger.error(
        "COREAGENT_DIAGNOSTIC trace_id=%s code=%s http_status=%s reason_codes=%s stats=%s exit_code=%s",
        trace_id,
        code,
        status if status is not None else "-",
        ",".join(reasons or []) or "-",
        json.dumps(stats, separators=(",", ":"), sort_keys=True) if stats else "-",
        exit_code if exit_code is not None else "-",
    )
    return WorkflowAuthoringRuntimeError(
        f"CoreAgent 文档分析失败，请重试当前阶段（诊断编号 {trace_id}）"
    )


def _runner_paths() -> tuple[str, Path]:
    backend = Path(__file__).resolve().parents[2]
    configured = os.environ.get("MEMORY_AGENT_NODE_EXECUTABLE", "").strip()
    node = configured or settings.audit_node_executable or "node"
    path = Path(node)
    if path.is_absolute() and not path.is_file():
        raise WorkflowAuthoringRuntimeError("CoreAgent Node.js 运行环境不可用")
    return node, backend / "runtime" / "memory-agent" / "workflow-authoring-job-runner.mts"


def _prepare_input(draft: dict) -> dict:
    extraction = draft.get("extraction")
    blocks = extraction.get("blocks") if isinstance(extraction, dict) else None
    parser_version = extraction.get("parserVersion") if isinstance(extraction, dict) else None
    documents = draft.get("documents")
    if (not isinstance(blocks, list) or not blocks or not isinstance(documents, list)
            or not isinstance(parser_version, str) or not parser_version.strip() or len(parser_version) > 128):
        raise ValueError("请先解析原文")
    if len(blocks) > MAX_SOURCE_BLOCKS:
        raise ValueError("文档结构过于细碎，请将原文整理后重新导入")
    by_id = {
        item["documentId"]: item for item in documents
        if isinstance(item, dict) and isinstance(item.get("documentId"), str)
    }
    document_refs = {
        document_id: hashlib.sha256(
            (draft["id"] + "\0" + document_id + "\0" + str(item.get("sha256", ""))).encode("utf-8")
        ).hexdigest()
        for document_id, item in by_id.items()
    }
    result_blocks = []
    refs = set()
    for block in blocks:
        if not isinstance(block, dict):
            raise ValueError("文档解析结果无效，请重新解析原文")
        block_id, document_id, text = block.get("blockId"), block.get("documentId"), block.get("text")
        if (not isinstance(block_id, str) or not _BLOCK_REF.fullmatch(block_id) or block_id in refs
                or document_id not in document_refs or not isinstance(text, str) or not text.strip()):
            raise ValueError("文档解析证据无效，请重新解析原文")
        refs.add(block_id)
        page, order = block.get("page"), block.get("order")
        if page is not None and (type(page) is not int or page < 1):
            raise ValueError("文档页码信息无效，请重新解析原文")
        if type(order) is not int or order < 0:
            raise ValueError("文档段落定位无效，请重新解析原文")
        block_value = {
            "blockId": block_id,
            "documentRef": document_refs[document_id],
            "type": str(block.get("type", "paragraph"))[:32],
            "text": text,
            "page": page,
            "locator": block.get("locator") if isinstance(block.get("locator"), str) else None,
            "order": order,
        }
        if block.get("extractionMethod") in {"text", "ocr"}:
            block_value["extractionMethod"] = block["extractionMethod"]
        confidence = block.get("confidence")
        if isinstance(confidence, (int, float)) and not isinstance(confidence, bool):
            block_value["confidence"] = float(confidence)
        result_blocks.append(block_value)

    request = {
        "input": (
            "按原文提取业务要求、证据和明确依赖，形成精简完整的 RequirementPlan。"
            "对于原文明确要求但现有流程无法执行的操作，使用 unsupported 并提供原文依据和问题说明。"
            "手动选择只列出各选项对应的提交要求。若某项操作在任意选项后都必须完成，明确其对选择动作的依赖。"
            "若原文明确同一截止时间适用于多项操作，在每项适用要求中注明。"
            "仅在日期、时刻和时区都明确时可用带时区的 ISO 8601 表示截止时间，其余保留原文。"
        ),
        "documents": [
            {"evidenceRef": document_refs[item["documentId"]], "fileName": item["fileName"],
             "format": Path(item["fileName"]).suffix.lower().lstrip("."),
             "sha256": item["sha256"], "parserVersion": parser_version}
            for item in documents
        ],
        "allowedEvidenceRefs": sorted(refs),
        "blocks": result_blocks,
        "parserVersion": parser_version,
    }
    raw = json.dumps(request, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(raw) > MAX_REQUEST_BYTES:
        raise ValueError("文档证据超过 CoreAgent 单次处理范围，请拆分文档后重试")
    return request


def run_workflow_authoring(draft: dict, cancellation_event: threading.Event | None = None) -> dict:
    trace_id = uuid.uuid4().hex[:16]
    model_config = owned_model_config(draft["modelCardId"], int(draft["ownerId"]))
    base_url = str(model_config.get("baseUrl", "")).strip().rstrip("/")
    api_key = str(model_config.get("apiKey", ""))
    model = str(model_config.get("model", "")).strip()
    parsed = urlsplit(base_url)
    if (parsed.scheme not in {"https", "http"} or not parsed.hostname or parsed.username or parsed.password
            or parsed.query or parsed.fragment or not api_key or not model or len(model) > 200):
        raise ValueError("所选模型卡不能安全运行 CoreAgent 文档任务")

    node, runner = _runner_paths()
    if not runner.is_file():
        raise WorkflowAuthoringRuntimeError("CoreAgent 文档生成运行包尚未安装")
    request = _prepare_input(draft)
    raw_request = json.dumps(request, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    request_options = model_config.get("requestOptions", {})
    if not isinstance(request_options, dict) or not isinstance(request_options.get("body", {}), dict):
        raise ValueError("所选模型卡的推理设置无效")
    request_body_options = dict(request_options.get("body", {}))
    if model.lower().startswith("deepseek-"):
        request_body_options.setdefault("max_tokens", 8192)
        if "thinking" not in request_body_options and "reasoning_effort" not in request_body_options:
            request_body_options["thinking"] = {"type": "disabled"}
    environment = {key: value for key, value in os.environ.items() if key.upper() in _NODE_ENV}
    environment.update({
        "DEEPSEEK_API_KEY": api_key,
        "DEEPSEEK_BASE_URL": base_url,
        "DSH_MODEL": model,
        "MOYIN_REQUEST_BODY_OPTIONS": json.dumps(request_body_options, separators=(",", ":")),
        "MOYIN_PROVIDER_TIMEOUT_MS": str(settings.core_agent_provider_timeout_seconds * 1000),
        "MOYIN_JOB_TIMEOUT_MS": str(min(550_000, max(10_000,
            settings.core_agent_provider_timeout_seconds * 8_000 + 30_000))),
        "MOYIN_COREAGENT_TRACE_ID": trace_id,
    })
    if cancellation_event is not None and cancellation_event.is_set():
        raise WorkflowAuthoringCancelled("CoreAgent 文档任务已取消")
    try:
        process = subprocess.Popen(
            [node, str(runner)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, env=environment,
        )
    except OSError as exc:
        logger.error("COREAGENT_DIAGNOSTIC trace_id=%s code=node_runtime_unavailable", trace_id)
        raise WorkflowAuthoringRuntimeError("CoreAgent Node.js 运行环境不可用") from exc

    outcome: dict[str, object] = {}

    def communicate() -> None:
        try:
            stdout, stderr = process.communicate(input=raw_request)
            outcome["stdout"] = stdout
            outcome["stderr"] = stderr
        except BaseException as exc:
            outcome["error"] = exc

    communication = threading.Thread(target=communicate, name="workflow-authoring-core", daemon=True)
    communication.start()
    deadline = time.monotonic() + PROCESS_TIMEOUT_SECONDS
    stop_reason = ""
    while communication.is_alive():
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            stop_reason = "timeout"
            break
        if cancellation_event is not None:
            if cancellation_event.wait(min(0.1, remaining)):
                stop_reason = "cancelled"
                break
        else:
            time.sleep(min(0.1, remaining))

    if stop_reason:
        if process.poll() is None:
            process.kill()
        process.wait()
        communication.join()
        if stop_reason == "cancelled":
            raise WorkflowAuthoringCancelled("CoreAgent 文档任务已取消")
        raise _record_coreagent_failure(trace_id, "runner_timeout", exit_code=process.returncode)

    communication.join()
    stdout = outcome.get("stdout")
    stderr = outcome.get("stderr")
    if (
        "error" in outcome or process.returncode != 0 or not isinstance(stdout, bytes)
        or not stdout or len(stdout) > MAX_RESPONSE_BYTES
    ):
        if process.poll() is None:
            process.kill()
            process.wait()
        diagnostic = _parse_coreagent_diagnostic(stderr) if isinstance(stderr, bytes) else None
        if diagnostic and diagnostic.get("traceId") not in {None, trace_id}:
            diagnostic = None
        code = str(diagnostic["code"]) if diagnostic else "runner_exit"
        status = diagnostic.get("status") if diagnostic else None
        reasons = diagnostic.get("reasons") if diagnostic else None
        stats = diagnostic.get("stats") if diagnostic else None
        raise _record_coreagent_failure(
            trace_id, code, status=status if type(status) is int else None,
            reasons=reasons if isinstance(reasons, list) else None,
            stats=stats if isinstance(stats, dict) else None,
            exit_code=process.returncode,
        )
    try:
        response = json.loads(stdout.decode("utf-8", errors="strict"))
    except (UnicodeError, ValueError) as exc:
        raise _record_coreagent_failure(trace_id, "runner_output_invalid", exit_code=process.returncode) from exc
    if (not isinstance(response, dict) or set(response) != {"status", "plan", "steps", "evidenceCoverage"}
            or response.get("status") != "completed" or type(response.get("steps")) is not int
            or not 1 <= response["steps"] <= 20):
        raise _record_coreagent_failure(trace_id, "response_schema_invalid", exit_code=process.returncode)
    evidence_coverage = response.get("evidenceCoverage")
    allowed_count = len(request["allowedEvidenceRefs"])
    if (not isinstance(evidence_coverage, dict)
            or set(evidence_coverage) != {"readEvidenceIndexes", "completeEvidenceIndexes"}):
        raise _record_coreagent_failure(trace_id, "evidence_coverage_invalid", exit_code=process.returncode)
    for name in ("readEvidenceIndexes", "completeEvidenceIndexes"):
        indexes = evidence_coverage[name]
        if (not isinstance(indexes, list) or len(indexes) > allowed_count
                or any(type(index) is not int or not 0 <= index < allowed_count for index in indexes)
                or indexes != sorted(set(indexes))):
            raise _record_coreagent_failure(trace_id, "evidence_coverage_invalid", exit_code=process.returncode)
    if not set(evidence_coverage["completeEvidenceIndexes"]).issubset(evidence_coverage["readEvidenceIndexes"]):
        raise _record_coreagent_failure(trace_id, "evidence_coverage_invalid", exit_code=process.returncode)
    return response
