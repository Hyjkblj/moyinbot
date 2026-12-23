from app.services.flow_import_core_agent import _parse_coreagent_diagnostic
from app.domain.flow_import_requirements import compile_requirement_plan, validate_requirement_coverage
from app.domain.flow_import import runtime_config


def test_coreagent_diagnostic_accepts_only_bounded_error_codes_and_http_status():
    diagnostic = _parse_coreagent_diagnostic(
        b'COREAGENT_DIAGNOSTIC {"code":"provider_http_error","status":429}\n'
    )

    assert diagnostic == {"code": "provider_http_error", "status": 429}
    assert _parse_coreagent_diagnostic(
        b'COREAGENT_DIAGNOSTIC {"code":"provider_response_invalid","status":200,'
        b'"traceId":"0123456789abcdef"}\n'
    ) == {
        "code": "provider_response_invalid",
        "status": 200,
        "traceId": "0123456789abcdef",
    }
    assert _parse_coreagent_diagnostic(
        b'COREAGENT_DIAGNOSTIC {"code":"provider_http_error","status":200}\n'
    ) is None
    assert _parse_coreagent_diagnostic(
        b'COREAGENT_DIAGNOSTIC {"code":"arbitrary","message":"private text"}\n'
    ) is None
    assert _parse_coreagent_diagnostic(b'Workflow authoring failed.\n') is None
    assert _parse_coreagent_diagnostic(
        b'COREAGENT_DIAGNOSTIC {"code":"provider_http_error","status":429,'
        b'"message":"document contents"}\n'
    ) is None
    assert _parse_coreagent_diagnostic(
        b'COREAGENT_DIAGNOSTIC {"code":"requirement_plan_invalid",'
        b'"reasons":["action_without_evidence","dependency_cycle"]}\n'
    ) == {
        "code": "requirement_plan_invalid",
        "reasons": ["action_without_evidence", "dependency_cycle"],
    }
    assert _parse_coreagent_diagnostic(
        b'COREAGENT_DIAGNOSTIC {"code":"requirement_plan_invalid",'
        b'"reasons":["unknown_private_detail"]}\n'
    ) is None
    assert _parse_coreagent_diagnostic(
        b'COREAGENT_DIAGNOSTIC {"code":"agent_steps_exhausted","stats":'
        b'{"modelCalls":8,"documentInspections":2,"evidenceReads":3,"planValidations":1}}\n'
    ) == {
        "code": "agent_steps_exhausted",
        "stats": {"modelCalls": 8, "documentInspections": 2, "evidenceReads": 3, "planValidations": 1},
    }
    assert _parse_coreagent_diagnostic(
        b'COREAGENT_DIAGNOSTIC {"code":"agent_steps_exhausted",'
        b'"reasons":["action_without_evidence","validation_budget_exhausted"]}\n'
    ) == {
        "code": "agent_steps_exhausted",
        "reasons": ["action_without_evidence", "validation_budget_exhausted"],
    }
    assert _parse_coreagent_diagnostic(
        b'COREAGENT_DIAGNOSTIC {"code":"requirement_plan_invalid",'
        b'"reasons":["plan_invalid_json","invalid_requirement_plan"],"stats":'
        b'{"modelCalls":8,"documentInspections":2,"evidenceReads":3,"planValidations":3}}\n'
    ) == {
        "code": "requirement_plan_invalid",
        "reasons": ["plan_invalid_json", "invalid_requirement_plan"],
        "stats": {"modelCalls": 8, "documentInspections": 2, "evidenceReads": 3, "planValidations": 3},
    }


def test_instruction_dependency_does_not_create_cycle_through_root_notice():
    plan = {
        "schemaVersion": "2.0", "title": "项目流程", "summary": "", "questions": [],
        "requirements": [
            {
                "id": "submit-application", "actor": "student", "action": "upload_file",
                "title": "提交申报材料", "deliverable": "提交项目申报书", "submissionGroupId": "application",
                "fields": [], "materials": [{"label": "项目申报书", "formats": [], "evidenceRefs": ["block-1"]}],
                "deadlineText": None, "dependsOn": [], "targetRequirementIds": [], "branchOptions": [],
                "evidenceRefs": ["block-1"], "confidence": 0.9, "question": None,
            },
            {
                "id": "school-review", "actor": "teacher", "action": "instruction",
                "title": "学校评审申报材料", "deliverable": "学校组织评审并推荐", "submissionGroupId": None,
                "fields": [], "materials": [], "deadlineText": None, "dependsOn": ["submit-application"],
                "targetRequirementIds": [], "branchOptions": [], "evidenceRefs": ["block-1"],
                "confidence": 0.9, "question": None,
            },
        ],
    }
    candidate, coverage = compile_requirement_plan(plan)
    config = runtime_config(candidate)
    issues = validate_requirement_coverage(plan, coverage, config)
    nodes = {node["id"] for node in config["nodes"]}
    incoming = {edge["target"] for edge in config["edges"]}
    roots = nodes - incoming
    pending = list(roots)
    visited = set()
    outgoing = {node: [] for node in nodes}
    for edge in config["edges"]:
        outgoing[edge["source"]].append(edge["target"])
    while pending:
        node = pending.pop()
        if node in visited:
            continue
        visited.add(node)
        pending.extend(outgoing[node])

    assert visited == nodes
    assert not any(issue["code"] == "dependency_edge_missing" for issue in issues)
