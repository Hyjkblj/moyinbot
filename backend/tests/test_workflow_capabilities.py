import pytest

from app.domain.workflow_capabilities import (
    UnsupportedWorkflowCapability,
    capability_diagnostics,
    node_capability,
    register_node_capability,
    require_capabilities,
    unsupported_capabilities,
)
from app.domain.task_access import TaskError
from app.repositories.bound_flow_runtime import (
    require_supported as require_unified_runtime_support,
    unsupported_capability_diagnostics,
)


def test_registry_reports_node_type_and_missing_processor() -> None:
    config = {"nodes": [{"id": "collect", "kind": "answer_sheet"}, {"id": "ok", "kind": "confirmation"}]}

    assert node_capability("answer_sheet").processor == "answer_sheet"
    assert capability_diagnostics(config) == [{
        "nodeId": "collect",
        "nodeType": "answer_sheet",
        "processor": "answer_sheet",
        "reason": "missing_processor",
    }]
    assert unsupported_capabilities(config) == ["node:collect:answer_sheet"]


def test_unknown_node_type_is_actionable() -> None:
    diagnostics = capability_diagnostics({"nodes": [{"id": "n9", "kind": "future_node"}]})

    assert diagnostics == [{
        "nodeId": "n9",
        "nodeType": "future_node",
        "processor": "",
        "reason": "unregistered_node_type",
    }]
    with pytest.raises(UnsupportedWorkflowCapability) as raised:
        require_capabilities({"nodes": [{"id": "n9", "kind": "future_node"}]})
    assert raised.value.code == "UNSUPPORTED_CAPABILITY"
    assert raised.value.status_code == 422
    assert raised.value.diagnostics[0]["nodeType"] == "future_node"


def test_runtime_can_register_a_processor_without_identity_fields() -> None:
    register_node_capability("file", "file-unified", implemented=True)
    try:
        require_capabilities({"nodes": [{"id": "collect", "kind": "file"}]})
        assert node_capability("file").processor == "file-unified"
    finally:
        register_node_capability("file", "file", implemented=True)


def test_unified_runtime_uses_registry_and_reports_missing_features() -> None:
    config = {
        "description": "{{name}}",
        "contentTemplates": {"description": {"format": "memory-markdown-v1"}},
        "nodes": [{
            "id": "collect",
            "kind": "form",
            "infoFields": [{"id": "name", "type": "text"}],
            "contentTemplates": {"requirement": {"format": "memory-markdown-v1"}},
            "requirement": "{{name}}",
        }],
    }

    diagnostics = unsupported_capability_diagnostics(config)
    assert diagnostics == [
        {
            "nodeId": "workflow",
            "nodeType": "workflow",
            "feature": "description",
            "processor": "flow_description",
            "reason": "missing_processor",
        },
        {
            "nodeId": "collect",
            "nodeType": "form",
            "feature": "requirement",
            "processor": "node_requirement",
            "reason": "missing_processor",
        },
    ]

    with pytest.raises(TaskError) as raised:
        require_unified_runtime_support(config)
    assert raised.value.code == "UNSUPPORTED_CAPABILITY"
    assert raised.value.diagnostics == diagnostics


def test_unified_runtime_accepts_registered_form_and_branch_handlers() -> None:
    require_unified_runtime_support({
        "nodes": [
            {"id": "collect", "kind": "form", "infoFields": ["姓名"]},
            {"id": "route", "kind": "branch", "branches": [{"id": "yes"}]},
        ],
    })


def test_unified_runtime_accepts_plain_file_handler() -> None:
    require_unified_runtime_support({"nodes": [{"id": "upload", "kind": "file"}]})


def test_unified_runtime_accepts_file_template_download() -> None:
    require_unified_runtime_support({
        "nodes": [{"id": "upload", "kind": "file", "templateAsset": {"assetId": "template-1"}}],
    })


def test_unified_runtime_accepts_file_manual_review_steps() -> None:
    require_unified_runtime_support({
        "nodes": [{
            "id": "upload", "kind": "file", "autoApprove": False,
            "fileReviewSteps": [{"id": "manual-1", "kind": "manual"}],
        }],
    })


def test_unified_runtime_accepts_confirmation_scan_audit_steps() -> None:
    require_unified_runtime_support({
        "nodes": [{
            "id": "sign", "kind": "confirmation",
            "templateAsset": {"assetId": "template-1"},
            "fileReviewSteps": [{
                "id": "scan-1", "kind": "ai", "auditScriptId": "image-visual-audit",
            }],
        }],
    })


def test_unified_runtime_accepts_legacy_file_manual_review() -> None:
    require_unified_runtime_support({
        "nodes": [{"id": "upload", "kind": "file", "autoApprove": False}],
    })
    diagnostics = unsupported_capability_diagnostics({
        "nodes": [{"id": "upload", "kind": "file", "autoApprove": False}],
    })
    assert diagnostics == []


def test_unified_runtime_accepts_legacy_file_audit_script() -> None:
    config = {
        "nodes": [{
            "id": "upload", "kind": "file", "auditScriptId": "material-basic-check",
        }],
    }
    require_unified_runtime_support(config)
    assert unsupported_capability_diagnostics(config) == []


def test_unified_runtime_keeps_form_manual_review_without_steps_blocked() -> None:
    diagnostics = unsupported_capability_diagnostics({
        "nodes": [{"id": "collect", "kind": "form", "autoApprove": False}],
    })
    assert diagnostics[0]["feature"] == "manual_review"


@pytest.mark.parametrize(("mode", "threshold"), [("pass_fail", None), ("score", 80)])
def test_unified_runtime_accepts_legacy_confirmation_scan_audit(mode, threshold) -> None:
    node = {
        "id": "sign", "kind": "confirmation",
        "scanAuditEnabled": True, "scanAuditMode": mode,
        "scanAuditPrompt": "检查签名和日期", "auditModelCardId": "card-1",
    }
    if threshold is not None:
        node["scanAuditThreshold"] = threshold
    config = {"nodes": [node]}
    require_unified_runtime_support(config)
    assert unsupported_capability_diagnostics(config) == []


def test_unified_runtime_accepts_reference_assets() -> None:
    require_unified_runtime_support({
        "nodes": [{"id": "upload", "kind": "file", "templateAsset": {"assetId": "template-1"},
                   "referenceAsset": {"assetId": "reference-1"}}],
    })


def test_unified_runtime_accepts_form_memory_fill() -> None:
    config = {
        "nodes": [{
            "id": "prefill", "kind": "form",
            "memoryFill": {"fields": [{"fieldId": "name", "predicate": "name"}]},
        }],
    }
    require_unified_runtime_support(config)
    assert unsupported_capability_diagnostics(config) == []


@pytest.mark.parametrize(("node", "feature", "processor"), [
    ({"id": "review", "kind": "form", "autoApprove": False}, "manual_review", "review_assignment"),
])
def test_unified_runtime_diagnoses_form_features_without_handlers(node, feature, processor) -> None:
    diagnostics = unsupported_capability_diagnostics({"nodes": [node]})

    assert diagnostics == [{
        "nodeId": node["id"],
        "nodeType": "form",
        "feature": feature,
        "processor": processor,
        "reason": "missing_processor",
    }]
    with pytest.raises(TaskError) as raised:
        require_unified_runtime_support({"nodes": [node]})
    assert raised.value.code == "UNSUPPORTED_CAPABILITY"
    assert raised.value.diagnostics == diagnostics
