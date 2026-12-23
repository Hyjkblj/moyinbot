"""Validate CoreAgent's source-grounded requirements and compile native OA candidates."""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections import defaultdict
from typing import Any

from app.domain.file_review_steps import step_kind
from app.domain.flow_import import schema_errors
from app.domain.workflow_revision import reachable_successors
from app.domain.workflow_runtime import parse_datetime

IDENTIFIER = {"type": "string", "pattern": "^[A-Za-z][A-Za-z0-9_-]{0,63}$"}
TEXT = {"type": "string", "maxLength": 1000}
EVIDENCE = {"type": "array", "maxItems": 30, "uniqueItems": True,
            "items": {"type": "string", "minLength": 1, "maxLength": 128}}


def _object(properties: dict[str, Any], required: list[str] | None = None) -> dict[str, Any]:
    return {"type": "object", "additionalProperties": False,
            "required": list(properties) if required is None else required,
            "properties": properties}


OPTION_SCHEMA = _object({
    "id": IDENTIFIER,
    "label": {"type": "string", "minLength": 1, "maxLength": 120},
})
FIELD_SCHEMA = _object({
    "id": IDENTIFIER,
    "label": {"type": "string", "minLength": 1, "maxLength": 120},
    "type": {"enum": ["text", "textarea", "radio", "checkbox"]},
    "required": {"type": "boolean"},
    "options": {"type": "array", "maxItems": 30, "items": OPTION_SCHEMA},
    "evidenceRefs": EVIDENCE,
})
MATERIAL_SCHEMA = _object({
    "label": {"type": "string", "minLength": 1, "maxLength": 200},
    "formats": {"type": "array", "maxItems": 10, "uniqueItems": True,
                 "items": {"type": "string", "pattern": "^[a-z0-9]{1,12}$"}},
    "evidenceRefs": EVIDENCE,
})
BRANCH_SCHEMA = _object({
    "id": IDENTIFIER,
    "label": {"type": "string", "minLength": 1, "maxLength": 120},
    "targetRequirementIds": {"type": "array", "minItems": 1, "maxItems": 60,
                              "uniqueItems": True, "items": IDENTIFIER},
    "evidenceRefs": EVIDENCE,
})
REQUIREMENT_SCHEMA = _object({
    "id": IDENTIFIER,
    "actor": {"enum": ["student", "teacher"]},
    "action": {"enum": ["instruction", "submit_form", "upload_file", "teacher_review", "manual_choice", "unsupported"]},
    "title": {"type": "string", "minLength": 1, "maxLength": 120},
    "deliverable": {"type": "string", "maxLength": 1000},
    "submissionGroupId": {"anyOf": [IDENTIFIER, {"type": "null"}]},
    "fields": {"type": "array", "maxItems": 50, "items": FIELD_SCHEMA},
    "materials": {"type": "array", "maxItems": 20, "items": MATERIAL_SCHEMA},
    "deadlineText": {"type": ["string", "null"], "maxLength": 240},
    "dependsOn": {"type": "array", "maxItems": 60, "uniqueItems": True, "items": IDENTIFIER},
    "targetRequirementIds": {"type": "array", "maxItems": 60, "uniqueItems": True, "items": IDENTIFIER},
    "branchOptions": {"type": "array", "maxItems": 12, "items": BRANCH_SCHEMA},
    "evidenceRefs": EVIDENCE,
    "confidence": {"type": "number", "minimum": 0, "maximum": 1},
    "question": {"type": ["string", "null"], "maxLength": 1000},
})
REQUIREMENT_PLAN_SCHEMA = _object({
    "schemaVersion": {"const": "2.0"},
    "title": {"type": "string", "minLength": 1, "maxLength": 120},
    "summary": {"type": "string", "maxLength": 2000},
    "requirements": {"type": "array", "minItems": 1, "maxItems": 60, "items": REQUIREMENT_SCHEMA},
    "questions": {"type": "array", "maxItems": 100, "items": {"type": "string", "maxLength": 1000}},
})


def _issue(code: str, requirement_ids: list[str], message: str) -> dict[str, Any]:
    return {"code": code, "path": "/requirements", "requirementIds": requirement_ids, "message": message}


def _norm(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value).split()).casefold()


def validate_requirement_plan(plan: object, blocks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    errors = schema_errors(plan, REQUIREMENT_PLAN_SCHEMA)
    if errors:
        return [{"code": "invalid_requirement_plan", "requirementIds": [], **error} for error in errors]
    if not isinstance(plan, dict):
        return [_issue("invalid_requirement_plan", [], "方案必须为 JSON 对象。")]

    known_evidence = {str(block.get("blockId")) for block in blocks}
    requirements = plan["requirements"]
    identifiers = [item["id"] for item in requirements]
    ids = set(identifiers)
    if len(ids) != len(identifiers):
        return [_issue("duplicate_requirement_id", [], "业务要求编号不能重复。")]

    issues: list[dict[str, Any]] = []
    by_id = {item["id"]: item for item in requirements}
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for requirement in requirements:
        key = requirement["id"]
        action = requirement["action"]
        evidence = set(requirement["evidenceRefs"])
        if evidence - known_evidence:
            issues.append(_issue("unknown_evidence", [key], "业务要求引用了不存在的原文块。"))
        if not evidence:
            issues.append(_issue("action_without_evidence", [key], "业务要求必须引用原文。"))
        if action == "unsupported" and not (requirement["question"] or "").strip():
            issues.append(_issue("unsupported_without_question", [key], "不支持的要求必须说明教师需要处理的问题。"))
        if action in {"submit_form", "upload_file", "manual_choice"}:
            groups[requirement["submissionGroupId"]].append(requirement)
        if action == "submit_form" and (requirement["actor"] != "student"
                                         or not requirement["submissionGroupId"] or not requirement["fields"]
                                         or requirement["materials"]):
            issues.append(_issue("invalid_form_requirement", [key], "在线填写要求需属于学生提交分组并包含字段。"))
        if action == "upload_file" and (requirement["actor"] != "student"
                                         or not requirement["submissionGroupId"] or not requirement["materials"]
                                         or requirement["fields"]):
            issues.append(_issue("invalid_file_requirement", [key], "文件提交要求需属于学生提交分组并包含材料。"))
        if action == "teacher_review" and (requirement["actor"] != "teacher"
                                            or not requirement["targetRequirementIds"]
                                            or requirement["submissionGroupId"] is not None):
            issues.append(_issue("invalid_review_requirement", [key], "教师审核要求需绑定文件提交，且不创建学生提交分组。"))
        if action == "manual_choice" and (requirement["actor"] != "student"
                                           or not requirement["submissionGroupId"]
                                           or len(requirement["branchOptions"]) < 2):
            issues.append(_issue("invalid_choice_requirement", [key], "学生选择要求需属于提交分组并含多个选项。"))
        if action in {"instruction", "unsupported"} and (
            requirement["submissionGroupId"] is not None or requirement["fields"]
            or requirement["materials"] or requirement["branchOptions"]
        ):
            issues.append(_issue("invalid_non_action_requirement", [key], "说明或未支持事项不能包含可编译的提交节点配置。"))
        if action == "submit_form":
            for field in requirement["fields"]:
                if not field["evidenceRefs"] or set(field["evidenceRefs"]) - known_evidence:
                    issues.append(_issue("field_without_evidence", [key], f"字段“{field['label']}”缺少有效原文。"))
                if field["type"] in {"radio", "checkbox"} and len(field["options"]) < 2:
                    issues.append(_issue("invalid_field_options", [key], f"字段“{field['label']}”至少需要两个选项。"))
        if action == "upload_file":
            if any(not material["evidenceRefs"] or set(material["evidenceRefs"]) - known_evidence
                   for material in requirement["materials"]):
                issues.append(_issue("material_without_evidence", [key], "材料要求缺少有效原文。"))
        references = [*requirement["dependsOn"], *requirement["targetRequirementIds"]]
        references.extend(target for branch in requirement["branchOptions"]
                          for target in branch["targetRequirementIds"])
        if any(reference not in ids for reference in references):
            issues.append(_issue("unknown_requirement_reference", [key], "业务关系引用了不存在的要求。"))
        if action == "teacher_review" and any(
            target not in by_id or by_id[target]["action"] != "upload_file"
            for target in requirement["targetRequirementIds"]
        ):
            issues.append(_issue("review_target_not_upload", [key], "教师审核必须绑定文件提交要求。"))
        if action == "manual_choice" and any(
            target not in by_id or by_id[target]["action"] not in {"submit_form", "upload_file"}
            for branch in requirement["branchOptions"] for target in branch["targetRequirementIds"]
        ):
            issues.append(_issue("branch_target_not_submission", [key], "学生分支必须连接表单或文件提交要求。"))
        if action == "manual_choice" and any(not branch["evidenceRefs"]
                                               or set(branch["evidenceRefs"]) - known_evidence
                                               for branch in requirement["branchOptions"]):
            issues.append(_issue("branch_option_without_evidence", [key], "每个学生分支选项都必须有有效原文依据。"))

    for group_id, members in groups.items():
        explicit_deadlines = {member["deadlineText"] for member in members if member["deadlineText"]}
        if len(explicit_deadlines) > 1:
            issues.append(_issue("submission_deadline_conflict", [member["id"] for member in members],
                                 f"提交分组“{group_id}”包含不同截止要求。"))
        member_ids = {member["id"] for member in members}
        if any(set(member["dependsOn"]) & member_ids for member in members):
            issues.append(_issue("submission_group_order_conflict", [member["id"] for member in members],
                                 f"提交分组“{group_id}”包含必须先后完成的动作，请拆分提交机会。"))
        field_specs: dict[tuple[str, str], tuple[object, str]] = {}
        material_specs: dict[tuple[str, str], tuple[tuple[str, ...], str]] = {}
        for member in members:
            deliverable = _norm(member["deliverable"] or member["title"])
            if member["action"] == "submit_form":
                for field in member["fields"]:
                    label = (deliverable, _norm(field["label"]))
                    signature = (field["type"], field["required"], tuple(
                        _norm(option["label"]) for option in field["options"]
                    ))
                    previous = field_specs.get(label)
                    if previous and previous[0] != signature:
                        issues.append(_issue("form_field_conflict", [previous[1], member["id"]],
                                             f"提交分组中的字段“{field['label']}”定义冲突。"))
                    field_specs[label] = (signature, member["id"])
            if member["action"] == "upload_file":
                for material in member["materials"]:
                    label = (deliverable, _norm(material["label"]))
                    signature = tuple(material["formats"])
                    previous = material_specs.get(label)
                    if previous and previous[0] != signature:
                        issues.append(_issue("material_format_conflict", [previous[1], member["id"]],
                                             f"提交分组中的材料“{material['label']}”格式要求冲突。"))
                    material_specs[label] = (signature, member["id"])

    visited: set[str] = set()
    visiting: set[str] = set()

    def has_cycle(key: str) -> bool:
        if key in visiting:
            return True
        if key in visited:
            return False
        visiting.add(key)
        cycle = any(has_cycle(parent) for parent in by_id[key]["dependsOn"] if parent in by_id)
        visiting.remove(key)
        visited.add(key)
        return cycle

    if any(has_cycle(key) for key in by_id):
        issues.append(_issue("dependency_cycle", [], "业务要求之间存在循环依赖。"))
    return issues[:100]


def _stable_id(prefix: str, *parts: str) -> str:
    digest = hashlib.sha256("\0".join(parts).encode("utf-8")).hexdigest()[:16]
    return f"{prefix}-{digest}"


def _append_annotation(annotations, node_id, field_id, confidence, evidence_refs, note):
    references = sorted(set(evidence_refs))
    batches = [references[index:index + 30] for index in range(0, len(references), 30)] or [[]]
    for batch in batches:
        annotations.append({
            "nodeId": node_id,
            "fieldId": field_id,
            "confidence": confidence,
            "evidenceRefs": batch,
            "note": note,
        })


def _replace_annotation(annotations, node_id, field_id, confidence, evidence_refs, note):
    annotations[:] = [item for item in annotations
                      if not (item["nodeId"] == node_id and item["fieldId"] == field_id)]
    _append_annotation(annotations, node_id, field_id, confidence, evidence_refs, note)


def _branch_targets(requirement, requirements, mapping):
    targets_by_port = {
        f"branch:{_stable_id('choice', requirement['id'], option['id'])}": {
            node_id for target_id in option["targetRequirementIds"] for node_id in mapping.get(target_id, [])
        }
        for option in requirement["branchOptions"]
    }
    option_targets = set().union(*targets_by_port.values())
    shared_targets = {
        node_id for item in requirements if requirement["id"] in item["dependsOn"]
        for node_id in mapping.get(item["id"], [])
    } - option_targets
    return {port: targets | shared_targets for port, targets in targets_by_port.items()}


def compile_requirement_plan(plan: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Compile a validated plan into native authoring nodes and source mappings."""
    requirements = plan["requirements"]
    requirement_to_nodes: dict[str, list[str]] = defaultdict(list)
    candidate_nodes: list[dict[str, Any]] = []
    edges: list[dict[str, str]] = []
    annotations: list[dict[str, Any]] = []
    questions = list(plan["questions"])
    compile_issues: list[dict[str, Any]] = []

    notice = {
        "id": _stable_id("source-notice", plan["title"]),
        "kind": "announcement",
        "title": "阅读通知与下载原文",
        "requirement": "\n\n".join(filter(None, [
            plan["summary"],
            *(requirement["title"] for requirement in requirements if requirement["action"] == "instruction"),
            "请阅读通知和原文附件，按后续节点要求完成。",
        ]))[:4000],
        "infoFields": [],
        "manualReview": False,
    }
    candidate_nodes.append(notice)

    form_groups: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for requirement in requirements:
        if requirement["action"] == "submit_form":
            operation_key = (requirement["submissionGroupId"],
                             _norm(requirement["deliverable"] or requirement["title"]))
            form_groups[operation_key].append(requirement)

    for (group_id, deliverable), members in form_groups.items():
        node_id = _stable_id("form", group_id, deliverable)
        deadline_text = next((member["deadlineText"] for member in members if member["deadlineText"]), None)
        form_deadline = _normalized_deadline(deadline_text, require_timezone=True)
        fields_by_label: dict[str, dict[str, Any]] = {}
        for member in members:
            requirement_to_nodes[member["id"]].append(node_id)
            for field in member["fields"]:
                normalized = _norm(field["label"])
                merged = fields_by_label.get(normalized)
                if merged is None:
                    field_id = _stable_id("field", group_id, deliverable, normalized)
                    merged = {
                        "id": field_id,
                        "label": field["label"],
                        "type": field["type"],
                        "required": field["required"],
                        "options": field["options"],
                        "evidenceRefs": [],
                    }
                    fields_by_label[normalized] = merged
                merged["evidenceRefs"] = sorted(set(merged["evidenceRefs"]) | set(field["evidenceRefs"]))
        titles = list(dict.fromkeys(member["title"] for member in members))
        requirement_text = "；".join(titles)[:4000]
        node = {
            "id": node_id, "kind": "form", "title": titles[0][:50],
            "requirement": requirement_text,
            "infoFields": [
                {key: value for key, value in field.items()
                 if key != "evidenceRefs" and (key != "options" or value)}
                for field in fields_by_label.values()
            ],
            "manualReview": False,
        }
        if form_deadline:
            node["deadlineAt"] = form_deadline
        candidate_nodes.append(node)
        requirement_refs = sorted({ref for member in members for ref in member["evidenceRefs"]})
        _append_annotation(
            annotations, node_id, None, min(m["confidence"] for m in members), requirement_refs,
            "按同一学生提交分组整合在线填写要求。",
        )
        for field in fields_by_label.values():
            _append_annotation(
                annotations, node_id, field["id"],
                min(member["confidence"] for member in members if any(
                    _norm(source["label"]) == _norm(field["label"]) for source in member["fields"])),
                field["evidenceRefs"], "",
            )

    file_node_for_material: dict[tuple[str, str, str], str] = {}
    file_annotations: dict[tuple[str, str, str], dict[str, Any]] = {}
    file_nodes: dict[str, dict[str, Any]] = {}
    for requirement in requirements:
        if requirement["action"] != "upload_file":
            continue
        group_id = requirement["submissionGroupId"]
        deliverable = _norm(requirement["deliverable"] or requirement["title"])
        deadline = _normalized_deadline(requirement["deadlineText"], require_timezone=True)
        for material in requirement["materials"]:
            key = (group_id, deliverable, _norm(material["label"]))
            node_id = file_node_for_material.get(key)
            if node_id is None:
                node_id = _stable_id("file", group_id, key[1], key[2])
                formats = sorted(set(material["formats"]))
                title = material["label"][:50]
                node: dict[str, Any] = {
                    "id": node_id, "kind": "file", "title": title,
                    "requirement": f"请上传{material['label']}。",
                    "infoFields": [], "manualReview": False,
                }
                if formats:
                    node["fileExtensions"] = ", ".join(formats)
                candidate_nodes.append(node)
                file_nodes[node_id] = node
                file_node_for_material[key] = node_id
                annotation = {
                    "nodeId": node_id,
                    "fieldId": None,
                    "confidence": requirement["confidence"],
                    "evidenceRefs": sorted(set(requirement["evidenceRefs"]) | set(material["evidenceRefs"])),
                    "note": "",
                }
                file_annotations[key] = annotation
                _append_annotation(annotations, node_id, None, requirement["confidence"],
                                   annotation["evidenceRefs"], "")
                if not formats:
                    questions.append(f"请确认“{material['label']}”允许的文件格式。")
            else:
                annotation = file_annotations[key]
                old_references = set(annotation["evidenceRefs"])
                old_confidence = annotation["confidence"]
                new_references = old_references | set(requirement["evidenceRefs"]) | set(material["evidenceRefs"])
                annotation["evidenceRefs"] = sorted(new_references)
                annotation["confidence"] = min(annotation["confidence"], requirement["confidence"])
                if new_references != old_references:
                    _replace_annotation(annotations, node_id, None, annotation["confidence"],
                                        annotation["evidenceRefs"], "")
                elif annotation["confidence"] != old_confidence:
                    for item in annotations:
                        if item["nodeId"] == node_id and item["fieldId"] is None:
                            item["confidence"] = annotation["confidence"]
            if deadline:
                file_nodes[node_id]["deadlineAt"] = deadline
            requirement_to_nodes[requirement["id"]].append(node_id)

    branches_by_node = {}
    for requirement in requirements:
        if requirement["question"]:
            questions.append(requirement["question"])
        if requirement["action"] == "teacher_review":
            targets = dict.fromkeys(node_id for target in requirement["targetRequirementIds"]
                                    for node_id in requirement_to_nodes.get(target, []))
            for node_id in targets:
                candidate_node = file_nodes[node_id]
                if not candidate_node["manualReview"]:
                    candidate_node["manualReview"] = True
                    candidate_node["requirement"] = candidate_node["requirement"].removesuffix("。") + "，供发布教师审核。"
                annotation = next((item for item in file_annotations.values()
                                   if item["nodeId"] == node_id), None)
                if annotation is not None:
                    annotation["evidenceRefs"] = sorted(set(annotation["evidenceRefs"])
                                                         | set(requirement["evidenceRefs"]))
                    annotation["confidence"] = min(annotation["confidence"], requirement["confidence"])
                    _replace_annotation(annotations, node_id, None, annotation["confidence"],
                                        annotation["evidenceRefs"], "")
                requirement_to_nodes[requirement["id"]].append(node_id)
        elif requirement["action"] == "manual_choice":
            node_id = _stable_id("branch", requirement["id"])
            branches = [
                {"id": _stable_id("choice", requirement["id"], option["id"]), "label": option["label"]}
                for option in requirement["branchOptions"]
            ]
            node = {
                "id": node_id, "kind": "branch", "title": requirement["title"][:50],
                "requirement": requirement["deliverable"], "infoFields": [], "branches": branches,
                "manualReview": False,
            }
            candidate_nodes.append(node)
            branches_by_node[node_id] = requirement
            requirement_to_nodes[requirement["id"]].append(node_id)
            refs = set(requirement["evidenceRefs"])
            refs.update(ref for option in requirement["branchOptions"] for ref in option["evidenceRefs"])
            _append_annotation(annotations, node_id, None, requirement["confidence"], sorted(refs), "")
        elif requirement["action"] == "instruction":
            requirement_to_nodes[requirement["id"]].append(notice["id"])

    for node_id, requirement in branches_by_node.items():
        for port, targets in _branch_targets(requirement, requirements, requirement_to_nodes).items():
            for target in sorted(targets):
                edges.append({"id": _stable_id("edge", node_id, port.removeprefix("branch:"), target), "source": node_id,
                              "target": target, "sourcePort": port, "targetPort": "top"})

    # Branch dependencies were connected through option ports above.
    existing_dependencies = set()
    for requirement in requirements:
        if requirement["action"] == "instruction":
            continue
        targets = requirement_to_nodes.get(requirement["id"], [])
        for predecessor_id in requirement["dependsOn"]:
            sources = requirement_to_nodes.get(predecessor_id, [])
            for source in sources:
                if source in branches_by_node:
                    continue
                for target in targets:
                    if source == target or (source, target) in existing_dependencies:
                        continue
                    edge = {"id": _stable_id("edge", source, target), "source": source,
                            "target": target, "sourcePort": "bottom", "targetPort": "top"}
                    edges.append(edge)
                    existing_dependencies.add((source, target))

    incoming = {edge["target"] for edge in edges}
    for node in candidate_nodes:
        if node["id"] != notice["id"] and node["id"] not in incoming:
            edges.append({"id": _stable_id("edge", notice["id"], node["id"]),
                          "source": notice["id"], "target": node["id"],
                          "sourcePort": "bottom", "targetPort": "top"})

    if len(candidate_nodes) > 60 or len(edges) > 150:
        compile_issues.append(_issue("compiled_flow_limit", [], "合并后仍超过现有流程节点或连线数量上限。"))

    root_evidence = sorted({ref for requirement in requirements for ref in requirement["evidenceRefs"]})
    root_annotations = []
    _append_annotation(root_annotations, notice["id"], None, 1.0, root_evidence,
                       "Moyin 将上传的原始文档挂到统一的首通知节点。")
    annotations[0:0] = root_annotations
    if len(annotations) > 1_000:
        compile_issues.append(_issue("compiled_annotation_limit", [], "原文证据标注数量超过现有流程支持上限。"))
        annotations = annotations[:1_000]
    candidate = {
        "schemaVersion": "1.0", "title": plan["title"], "description": plan["summary"][:500],
        "config": {"nodes": candidate_nodes, "edges": edges},
        "annotations": annotations, "questions": list(dict.fromkeys(questions))[:100],
    }
    coverage = {
        "compilerVersion": "requirement-plan-v2",
        "requirementNodeMap": {key: list(dict.fromkeys(value)) for key, value in requirement_to_nodes.items()},
        "unmappedRequirementIds": sorted(
            requirement["id"] for requirement in requirements
            if requirement["action"] not in {"instruction", "unsupported"}
            and not requirement_to_nodes.get(requirement["id"])
        ),
        "unsupportedRequirementIds": sorted(
            requirement["id"] for requirement in requirements if requirement["action"] == "unsupported"
        ),
        "issues": compile_issues,
    }
    return candidate, coverage


def _normalized_deadline(value: object, *, require_timezone: bool = False) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    value = value.strip()
    if require_timezone and not re.fullmatch(r"\d{4}-\d\d-\d\d[Tt].+(Z|[+-]\d\d:\d\d)", value):
        return None
    try:
        result = parse_datetime(value)
        return result.isoformat().replace("+00:00", "Z") if result else None
    except (ValueError, OverflowError):
        return None


def validate_requirement_coverage(
    plan: dict[str, Any], coverage: dict[str, Any], config: dict[str, Any],
) -> list[dict[str, Any]]:
    """Ensure the saved native graph still covers its validated source requirements."""
    nodes, edges = config["nodes"], config["edges"]
    node_by_id = {node["id"]: node for node in nodes}
    edge_pairs = {(edge["source"], edge["target"]) for edge in edges}
    roots = set(node_by_id) - {target for _, target in edge_pairs}
    requirements = plan["requirements"]
    mapping = coverage["requirementNodeMap"]
    issues = list(coverage["issues"])

    mapped_node_ids: set[str] = set()
    for requirement in requirements:
        requirement_id = requirement["id"]
        action = requirement["action"]
        if action == "unsupported":
            issues.append(_issue("unsupported_requirement", [requirement_id], "当前流程能力无法执行此项业务要求。"))
            continue

        mapped = mapping.get(requirement_id, [])
        if not mapped:
            issues.append(_issue("unmapped_requirement", [requirement_id], "业务要求未映射到流程节点。"))
            continue
        mapped_node_ids.update(mapped)
        expected_kind = {
            "instruction": "announcement",
            "submit_form": "form",
            "upload_file": "file",
            "teacher_review": "file",
            "manual_choice": "branch",
        }.get(action)
        for node_id in mapped:
            node = node_by_id.get(node_id)
            if node is None:
                issues.append(_issue("mapped_node_missing", [requirement_id], "业务要求映射的流程节点已不存在。"))
                continue
            if expected_kind and node.get("kind") != expected_kind:
                issues.append(_issue("mapped_node_kind_changed", [requirement_id], "业务要求映射到的节点类型已变化。"))
            if action == "teacher_review":
                steps = node.get("fileReviewSteps") or []
                if not any(step_kind(step) == "manual" for step in steps):
                    issues.append(_issue("teacher_review_missing", [requirement_id], "文件节点未启用发布教师人工审核。"))

        if action == "submit_form":
            group_id = requirement["submissionGroupId"]
            deliverable = _norm(requirement["deliverable"] or requirement["title"])
            expected_node_id = _stable_id("form", group_id, deliverable)
            target_node = node_by_id.get(expected_node_id)
            target_fields = target_node.get("infoFields", []) if isinstance(target_node, dict) else []
            for field in requirement["fields"]:
                expected_field_id = _stable_id("field", group_id, deliverable, _norm(field["label"]))
                actual = next((item for item in target_fields
                               if isinstance(item, dict) and item.get("id") == expected_field_id), None)
                expected_options = [_norm(option["label"]) for option in field["options"]]
                actual_options = [_norm(option.get("label", "")) for option in actual.get("options", [])
                                  if isinstance(option, dict)] if isinstance(actual, dict) else []
                if (not isinstance(actual, dict) or _norm(actual.get("label", "")) != _norm(field["label"])
                        or actual.get("type") != field["type"] or actual.get("required") is not field["required"]
                        or actual_options != expected_options):
                    issues.append(_issue("form_field_mismatch", [requirement_id],
                                         f"表单字段“{field['label']}”与原文要求不一致。"))

        if action == "upload_file":
            group_id = requirement["submissionGroupId"]
            deliverable = _norm(requirement["deliverable"] or requirement["title"])
            for material in requirement["materials"]:
                expected_node_id = _stable_id("file", group_id, deliverable, _norm(material["label"]))
                file_node = node_by_id.get(expected_node_id)
                actual_formats = {
                    value.strip().lower().lstrip(".")
                    for value in str(file_node.get("fileExtensions", "")).split(",") if value.strip()
                } if isinstance(file_node, dict) else set()
                expected_formats = set(material["formats"])
                if expected_formats and actual_formats != expected_formats:
                    issues.append(_issue("file_format_mismatch", [requirement_id],
                                         f"文件“{material['label']}”的允许格式与原文要求不一致。"))

        deadline_text = requirement["deadlineText"]
        if deadline_text and action in {"manual_choice", "teacher_review"}:
            action_label = "学生选择" if action == "manual_choice" else "教师审核"
            issues.append(_issue("deadline_not_supported", [requirement_id],
                                 f"当前流程无法为{action_label}单独执行原文截止要求“{deadline_text}”。"))
        elif deadline_text:
            expected_deadline = _normalized_deadline(deadline_text, require_timezone=True)
            for node_id in mapped:
                node = node_by_id.get(node_id)
                if node is None:
                    continue
                actual_deadline = _normalized_deadline(node.get("deadlineAt"))
                if expected_deadline and actual_deadline != expected_deadline:
                    issues.append(_issue("deadline_mismatch", [requirement_id],
                                         f"节点截止时间与原文要求“{deadline_text}”不一致。"))
                elif not actual_deadline:
                    issues.append(_issue("deadline_unresolved", [requirement_id],
                                         f"请在节点中设置原文截止要求“{deadline_text}”对应的具体时间。"))

        for predecessor_id in ([] if action == "instruction" else requirement["dependsOn"]):
            for source in mapping.get(predecessor_id, []):
                for target in mapped:
                    if source == target:
                        continue
                    if (source, target) not in edge_pairs:
                        issues.append(_issue("dependency_edge_missing", [predecessor_id, requirement_id],
                                             "流程连线未保留原文明确要求的先后关系。"))

        if action == "manual_choice":
            for branch_node_id in mapped:
                branch_node = node_by_id.get(branch_node_id)
                if branch_node and branch_node.get("kind") == "branch":
                    issues.extend(_branch_coverage_issues(
                        requirement, requirements, mapping, config, roots, branch_node,
                    ))

    for node in nodes:
        if node["kind"] in {"form", "file", "confirmation"} and node["id"] not in mapped_node_ids:
            issues.append(_issue("unmapped_student_action", [], f"节点“{node.get('title', node['id'])}”未关联原文中的学生操作。"))

    unique: dict[tuple[str, tuple[str, ...], str], dict[str, Any]] = {}
    for issue in issues:
        key = (issue["code"], tuple(issue["requirementIds"]), issue["message"])
        unique.setdefault(key, issue)
    return list(unique.values())[:100]


def _branch_coverage_issues(requirement, requirements, mapping, config, roots, node):
    requirement_ids = [requirement["id"]]
    expected_labels = {
        f"branch:{_stable_id('choice', requirement['id'], option['id'])}": option["label"]
        for option in requirement["branchOptions"]
    }
    actual_labels = {f"branch:{option['id']}": option["label"] for option in node["branches"]}
    if {port: _norm(label) for port, label in actual_labels.items()} != {
        port: _norm(label) for port, label in expected_labels.items()
    }:
        yield _issue("branch_options_changed", requirement_ids, "流程分支的选项与原文要求不一致。")

    targets_by_port = _branch_targets(requirement, requirements, mapping)
    all_targets = set().union(*targets_by_port.values())
    branch_edges = [edge for edge in config["edges"] if edge["source"] == node["id"]]
    for port, expected_targets in targets_by_port.items():
        label = expected_labels[port]
        actual_targets = {edge["target"] for edge in branch_edges if edge.get("sourcePort") == port}
        if expected_targets != actual_targets:
            yield _issue("branch_route_changed", requirement_ids, f"分支选项“{label}”连接的后续操作与原文不一致。")
        excluded_targets = all_targets - expected_targets
        if excluded_targets:
            # The runtime drops unselected option edges but keeps alternate incoming paths.
            selected_config = {"nodes": config["nodes"], "edges": [
                edge for edge in config["edges"] if edge["source"] != node["id"] or edge.get("sourcePort") == port
            ]}
            if excluded_targets & reachable_successors(selected_config, roots):
                yield _issue("branch_route_bypass", requirement_ids,
                             f"选择“{label}”后，其他选项专属的操作仍可通过旁路进入，请检查连线。")
