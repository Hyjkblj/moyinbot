"""Published field mappings for memory fill."""

from app.domain.form_fields import normalize_form_fields


def form_fill_mappings(node: dict) -> dict:
    config = node.get("memoryFill")
    if config is None:
        return {}
    if not isinstance(config, dict) or set(config) != {"fields"}:
        raise ValueError("表单记忆填写需要字段映射")
    rows = config["fields"]
    if not isinstance(rows, list) or not 1 <= len(rows) <= 20:
        raise ValueError("请选择 1 至 20 个字段配置记忆填写")
    fields = {field["id"]: field for field in normalize_form_fields(node.get("infoFields", []))}
    mappings = {}
    for row in rows:
        if not isinstance(row, dict) or set(row) - {"fieldId", "predicate", "sourcePolicy", "sourceForm"}:
            raise ValueError("表单记忆字段配置无效")
        key, predicate = row.get("fieldId"), row.get("predicate")
        policy = row.get("sourcePolicy", "approved_flow")
        if (not isinstance(key, str) or key not in fields or key in mappings
                or not isinstance(predicate, str) or not predicate.strip() or len(predicate) > 128
                or policy not in ("approved_flow", "student_chat")):
            raise ValueError("表单记忆字段配置无效")
        mappings[key] = {"predicate": predicate, "sourcePolicy": policy}
        if "sourceForm" in row:
            source = row["sourceForm"]
            if (policy != "approved_flow" or fields[key]["type"] not in {"text", "textarea"}
                    or not isinstance(source, dict) or set(source) != {"flowVersionId", "nodeKey", "fieldId"}
                    or any(not isinstance(value, str) or not value.strip() or len(value) > 100
                           for value in source.values())):
                raise ValueError("跨流程记忆填写须指向已发布表单的一个文本字段")
            mappings[key]["sourceForm"] = source
    return mappings
