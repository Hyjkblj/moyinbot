"""Bounded bridge to the TypeScript template compiler and interpreter."""
import json
import os
import subprocess
from functools import lru_cache
from pathlib import Path

from app.core.config import settings


class TemplateValidationError(ValueError):
    def __init__(self, message, *, line=1, column=1):
        self.line, self.column = line, column
        super().__init__(message)


def run_engine(request, *, model=None):
    node = os.environ.get("MEMORY_AGENT_NODE_EXECUTABLE") or settings.audit_node_executable or "node"
    runner = Path(__file__).resolve().parents[2] / "runtime/memory-agent/content-template-runner.mts"
    environment = {k: v for k, v in os.environ.items() if k.upper() in {
        "PATH", "SYSTEMROOT", "WINDIR", "TMP", "TEMP", "SSL_CERT_FILE", "SSL_CERT_DIR", "NODE_EXTRA_CA_CERTS"}}
    timeout = 10
    if model:
        timeout = min(65, max(2, float(model["timeoutSeconds"]) + 5))
        environment.update(DEEPSEEK_BASE_URL=model["baseUrl"], DEEPSEEK_API_KEY=model["apiKey"],
                           DSH_MODEL=model["model"], MOYIN_TEMPLATE_TIMEOUT_MS=str(round((timeout - 2) * 1000)))
    raw = json.dumps(request, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
    if len(raw) > 192 * 1024:
        raise ValueError("模板请求超出范围")
    try:
        process = subprocess.run([node, str(runner)], input=raw, capture_output=True, timeout=timeout,
                                 env=environment, creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        if process.returncode or len(process.stdout) > 512 * 1024:
            raise ValueError("模板运行结果不可用")
        result = json.loads(process.stdout)
    except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError) as error:
        raise ValueError("TypeScript 模板运行环境暂不可用") from error
    if not isinstance(result, dict) or result.get("ok") is not True:
        issue = result.get("error", {}) if isinstance(result, dict) else {}
        if issue.get("code") == "template_invalid":
            raise TemplateValidationError(issue.get("message", "模板无效"), line=issue.get("line", 1), column=issue.get("column", 1))
        raise ValueError("模板处理暂不可用")
    return result


@lru_cache(maxsize=128)
def compile_source(source):
    result = run_engine({"action": "compile", "source": source})
    return {"template": result["template"], "fallback": result["fallback"]}


def preview(source, values):
    compiled = compile_source(source)
    rendered = run_engine({"action": "preview", "source": source, "values": values})["rendered"]
    return {"valid": True, "sourceHash": compiled["template"]["sourceHash"],
            "engineVersion": "1", "variables": compiled["template"]["variables"], "rendered": rendered}
