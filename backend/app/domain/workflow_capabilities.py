"""Capability registry shared by workflow executors.

Node type is the unit of workflow business capability.  The authenticated
user is deliberately absent from this module so an executor cannot accidentally
choose a handler from ``accountType`` or another legacy credential field.
"""

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class NodeCapability:
    """Description of the processor that handles one workflow node type."""

    node_type: str
    processor: str
    implemented: bool = False


# Keep known node types in the registry even while their unified executor
# adapters are being completed.  This makes an unsupported response actionable
# by naming the missing processor instead of returning a generic legacy error.
_CAPABILITIES: dict[str, NodeCapability] = {
    "announcement": NodeCapability("announcement", "announcement", True),
    "confirmation": NodeCapability("confirmation", "confirmation", True),
    "form": NodeCapability("form", "form", True),
    "file": NodeCapability("file", "file", True),
    # The unified runtime validates, snapshots and grades answer sheets through the same node path.
    "answer_sheet": NodeCapability("answer_sheet", "answer_sheet"),
    "branch": NodeCapability("branch", "condition_branch", True),
    "or_gate": NodeCapability("or_gate", "dependency_gate", True),
}


def register_node_capability(
    node_type: str,
    processor: str,
    *,
    implemented: bool = True,
    replace: bool = True,
) -> NodeCapability:
    """Register a node processor and return its immutable descriptor.

    Registration is intentionally explicit.  A caller that is wiring a new
    processor can set ``implemented=True`` only after its adapter is ready.
    ``replace=False`` protects an existing registration from accidental
    replacement during application startup.
    """

    normalized_type = str(node_type).strip()
    normalized_processor = str(processor).strip()
    if not normalized_type or not normalized_processor:
        raise ValueError("节点类型和处理器名称不能为空")
    if not replace and normalized_type in _CAPABILITIES:
        return _CAPABILITIES[normalized_type]
    capability = NodeCapability(normalized_type, normalized_processor, bool(implemented))
    _CAPABILITIES[normalized_type] = capability
    return capability


def node_capability(node_type: object) -> NodeCapability | None:
    """Return the registered descriptor for ``node_type`` if one exists."""

    return _CAPABILITIES.get(str(node_type))


def registered_capabilities() -> tuple[NodeCapability, ...]:
    """Return a stable snapshot for diagnostics and health endpoints."""

    return tuple(_CAPABILITIES[key] for key in sorted(_CAPABILITIES))


def capability_diagnostics(config: dict[str, Any] | None, *, enabled_processors: set[str] | None = None) -> list[dict[str, str]]:
    """List every node whose processor is absent from the unified executor.

    Each item includes both the node id and node type so an API can surface a
    precise ``UNSUPPORTED_CAPABILITY`` response.  Duplicate node types remain
    separate because callers need to know which node in a version is blocked.
    """

    if not isinstance(config, dict):
        return [{
            "nodeId": "workflow",
            "nodeType": "unknown",
            "processor": "",
            "reason": "invalid_config",
        }]

    diagnostics: list[dict[str, str]] = []
    nodes = config.get("nodes")
    if not isinstance(nodes, list):
        return [{
            "nodeId": "workflow",
            "nodeType": "unknown",
            "processor": "",
            "reason": "invalid_nodes",
        }]

    for index, node in enumerate(nodes):
        if not isinstance(node, dict):
            diagnostics.append({
                "nodeId": str(index),
                "nodeType": "unknown",
                "processor": "",
                "reason": "invalid_node",
            })
            continue
        node_id = str(node.get("id") or index)
        node_type = str(node.get("kind") or "unknown")
        capability = node_capability(node_type)
        if capability is None:
            diagnostics.append({
                "nodeId": node_id,
                "nodeType": node_type,
                "processor": "",
                "reason": "unregistered_node_type",
            })
        elif not capability.implemented and (
            enabled_processors is None or capability.processor not in enabled_processors
        ):
            diagnostics.append({
                "nodeId": node_id,
                "nodeType": node_type,
                "processor": capability.processor,
                "reason": "missing_processor",
            })
    return diagnostics


def unsupported_capabilities(config: dict[str, Any] | None) -> list[str]:
    """Return a compact, backwards-compatible list of unsupported entries."""

    return [
        f"node:{item['nodeId']}:{item['nodeType']}"
        + (f":{item['reason']}" if item["reason"] != "missing_processor" else "")
        for item in capability_diagnostics(config)
    ]


class UnsupportedWorkflowCapability(ValueError):
    """Structured validation failure for a workflow without handlers."""

    status_code = 422
    code = "UNSUPPORTED_CAPABILITY"

    def __init__(self, diagnostics: list[dict[str, str]]) -> None:
        self.diagnostics = diagnostics
        summary = ",".join(
            f"{item['nodeId']}({item['nodeType']})"
            for item in diagnostics[:20]
        )
        super().__init__(f"统一办理能力缺少节点处理器：{summary}")


def require_capabilities(config: dict[str, Any] | None) -> None:
    """Raise a structured error when any configured node lacks a processor."""

    diagnostics = capability_diagnostics(config)
    if diagnostics:
        raise UnsupportedWorkflowCapability(diagnostics)
