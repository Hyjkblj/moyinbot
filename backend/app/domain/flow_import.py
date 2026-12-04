"""Constrained LLM contracts; model output is data, never executable workflow code."""
import hashlib
import json
from copy import deepcopy

from jsonschema import Draft202012Validator, FormatChecker

from app.domain.workflow import validate_flow_config

PROMPT_VERSION = "document-flow-v1"
STAGES = ("PARSING", "ANALYZING", "GENERATING", "VALIDATING")
FAILURES = {stage + "_FAILED": stage for stage in (*STAGES, "PUBLISHING")}
ID = {"type": "string", "pattern": "^[A-Za-z][A-Za-z0-9_-]{0,63}$"}
TEXT = {"type": "string", "maxLength": 4000}


def obj(properties, required=None):
    return {"type": "object", "properties": properties,
            "required": list(properties) if required is None else required,
            "additionalProperties": False}


def arr(items, maximum=100, minimum=0):
    return {"type": "array", "items": items, "maxItems": maximum, "minItems": minimum}


EVIDENCE = arr({"type": "string", "minLength": 1, "maxLength": 128}, 30)
ANNOTATION = obj({
    "nodeId": ID, "fieldId": {"type": ["string", "null"], "maxLength": 64},
    "confidence": {"type": "number", "minimum": 0, "maximum": 1},
    "evidenceRefs": EVIDENCE, "note": TEXT,
})
ANALYSIS_SCHEMA = obj({
    "title": {"type": "string", "minLength": 1, "maxLength": 120},
    "summary": TEXT,
    "requirements": arr(obj({
        "id": ID, "action": TEXT, "role": {"type": ["string", "null"], "maxLength": 120},
        "fields": arr({"type": "string", "maxLength": 120}),
        "materials": arr({"type": "string", "maxLength": 200}),
        "dependsOn": arr(ID), "evidenceRefs": EVIDENCE,
    })),
    "questions": arr(TEXT),
})
OPTION = obj({"id": ID, "label": {"type": "string", "minLength": 1, "maxLength": 120}})
FIELD = obj({
    "id": ID, "label": {"type": "string", "minLength": 1, "maxLength": 120},
    "type": {"enum": ["text", "textarea", "radio", "checkbox"]},
    "required": {"type": "boolean"}, "options": arr(OPTION, 30, 2),
}, ["id", "label", "type", "required"])
NODE = obj({
    "id": ID,
    "kind": {"enum": ["form", "file", "confirmation", "announcement", "branch", "or_gate"]},
    "title": {"type": "string", "minLength": 1, "maxLength": 50},
    "requirement": TEXT, "infoFields": arr(FIELD, 50),
    "fileExtensions": {"type": "string", "pattern": "^[a-z0-9, .]{0,200}$"},
    "fileLimitMb": {"type": "string", "pattern": "^([1-9][0-9]{0,2})?$"},
    "manualReview": {"type": "boolean"},
    "branches": arr(OPTION, 12, 2),
    "startAt": {"anyOf": [{"type": "string", "format": "date-time"}, {"type": "null"}]},
    "deadlineAt": {"anyOf": [{"type": "string", "format": "date-time"}, {"type": "null"}]},
}, ["id", "kind", "title", "requirement", "infoFields", "manualReview"])
EDGE = obj({"id": ID, "source": ID, "target": ID,
            "sourcePort": {"type": "string", "pattern": "^(bottom|left|right|branch:[A-Za-z][A-Za-z0-9_-]{0,63})$"},
            "targetPort": {"enum": ["top", "left", "right"]}}, ["id", "source", "target"])
GENERATION_SCHEMA = obj({
    "schemaVersion": {"const": "1.0"},
    "title": {"type": "string", "minLength": 1, "maxLength": 120},
    "description": {"type": "string", "maxLength": 500},
    "config": obj({"nodes": arr(NODE, 60, 1), "edges": arr(EDGE, 150)}),
    "annotations": arr(ANNOTATION, 1000), "questions": arr(TEXT),
})


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def schema_errors(value, schema):
    return [{"path": "/" + "/".join(map(str, err.absolute_path)), "message": err.message[:500]}
            for err in list(Draft202012Validator(schema, format_checker=FormatChecker()).iter_errors(value))[:30]]


def runtime_config(candidate):
    """Compile a restricted authoring contract to the native Moyin configuration."""
    config = deepcopy(candidate["config"])
    for index, node in enumerate(config["nodes"]):
        manual = node.pop("manualReview", False)
        node.update({"x": 220 + (index % 3) * 340, "y": 100 + (index // 3) * 260,
                     "status": "disabled", "auditScriptName": "", "auditScriptType": "none",
                     "scanAuditEnabled": False})
        node.setdefault("fileExtensions", "pdf, docx" if node["kind"] == "file" else "")
        node.setdefault("fileLimitMb", "5" if node["kind"] == "file" else "")
        node.setdefault("startAt", None)
        node.setdefault("deadlineAt", None)
        if node["kind"] in {"file", "confirmation"}:
            node["fileReviewSteps"] = [{"id": "manual-" + node["id"], "kind": "manual"}] if manual else []
    for edge in config["edges"]:
        edge.setdefault("sourcePort", "bottom")
        edge.setdefault("targetPort", "top")
    return config


def validate_candidate(candidate, blocks):
    errors = schema_errors(candidate, GENERATION_SCHEMA)
    warnings = []
    if errors:
        return {"valid": False, "errors": errors, "warnings": warnings}
    ids = {block["blockId"] for block in blocks}
    nodes = candidate["config"]["nodes"]
    node_ids = {node["id"] for node in nodes}
    covered, covered_fields = set(), set()
    for annotation in candidate["annotations"]:
        node = next((n for n in nodes if n["id"] == annotation["nodeId"]), None)
        if node is None or (annotation["fieldId"] is not None and
                            annotation["fieldId"] not in {f["id"] for f in node["infoFields"]}):
            errors.append({"path": "/annotations", "message": "标注引用不存在的节点或字段"})
        if any(ref not in ids for ref in annotation["evidenceRefs"]):
            errors.append({"path": "/annotations", "message": "证据引用不存在，不能伪造出处"})
        if not annotation["evidenceRefs"] and not annotation["note"].strip():
            errors.append({"path": "/annotations", "message": "无直接证据的推断必须填写原因"})
        if annotation["fieldId"] is None:
            covered.add(annotation["nodeId"])
        else:
            covered_fields.add((annotation["nodeId"], annotation["fieldId"]))
        if not annotation["evidenceRefs"] or annotation["confidence"] < .75:
            warnings.append(f"节点 {annotation['nodeId']} 的证据不足或置信度较低，请人工确认")
    if covered != node_ids:
        errors.append({"path": "/annotations", "message": "每个节点必须有来源标注；推断节点需空证据并说明原因"})
    if any((node["id"], field["id"]) not in covered_fields for node in nodes for field in node["infoFields"]):
        errors.append({"path": "/annotations", "message": "每个表单字段必须有独立的来源标注或推断说明"})
    for node in nodes:
        if node["manualReview"] and node["kind"] not in {"file", "confirmation"}:
            errors.append({"path": "/config/nodes", "message": "人工审核只能绑定文件或视觉审核节点"})
        if node["kind"] != "form" and node["infoFields"]:
            errors.append({"path": "/config/nodes", "message": "结构化字段只能放在表单节点"})
        if node["kind"] == "file" and ("fileExtensions" not in node or "fileLimitMb" not in node):
            warnings.append(f"节点 {node['id']} 使用系统文件默认值（PDF/DOCX、5 MB），请人工确认")
        if node["kind"] == "file" and (node.get("fileExtensions") == "" or node.get("fileLimitMb") == ""):
            errors.append({"path": "/config/nodes", "message": "文件限制不能为空；缺省时可省略以采用系统默认值"})
    if len({e["id"] for e in candidate["config"]["edges"]}) != len(candidate["config"]["edges"]):
        errors.append({"path": "/config/edges", "message": "连线 ID 重复"})
    try:
        validate_flow_config(runtime_config(candidate), require_publishable=True)
    except ValueError as exc:
        errors.append({"path": "/config", "message": str(exc)})
    # A single graph can branch and merge, but unrelated disconnected islands are ambiguous.
    neighbours = {key: set() for key in node_ids}
    for edge in candidate["config"]["edges"]:
        if edge["source"] in neighbours and edge["target"] in neighbours:
            neighbours[edge["source"]].add(edge["target"])
            neighbours[edge["target"]].add(edge["source"])
    reached, todo = set(), [nodes[0]["id"]]
    while todo:
        key = todo.pop()
        if key not in reached:
            reached.add(key)
            todo.extend(neighbours.get(key, ()))
    if reached != node_ids:
        errors.append({"path": "/config", "message": "存在不连通的流程节点"})
    warnings.extend(candidate["questions"])
    return {"valid": not errors, "errors": errors, "warnings": warnings[:100]}


def form_schemas(config):
    """Derive form schemas from fields so two independently generated definitions cannot diverge."""
    result = {}
    for node in config["nodes"]:
        if node["kind"] != "form":
            continue
        properties, required = {}, []
        for field in node["infoFields"]:
            prop = {"title": field["label"], "type": "string", "pattern": r"\S"}
            if field["type"] in {"radio", "checkbox"}:
                choices = {"type": "string", "enum": [option["id"] for option in field.get("options", [])]}
                selection_key = "selectedOptionId" if field["type"] == "radio" else "selectedOptionIds"
                selection = choices if field["type"] == "radio" else {
                    "type": "array", "items": choices, "uniqueItems": True, "minItems": 1}
                prop = {"title": field["label"], **obj({
                    selection_key: selection, "otherText": {"type": "null"},
                }, [selection_key])}
            properties[field["id"]] = prop
            if field["required"]:
                required.append(field["id"])
        result[node["id"]] = {"$schema": "https://json-schema.org/draft/2020-12/schema",
                              "type": "object", "properties": properties,
                              "required": required, "additionalProperties": False}
    return result
