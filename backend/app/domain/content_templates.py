"""Explicit template opt-in; legacy text is never implicitly evaluated."""
import copy
import hashlib

FORMAT = "memory-markdown-v1"
PLACEHOLDER = "个性化内容已启用，请使用内容查看入口。"


def enabled(container, field):
    metadata = container.get("contentTemplates", {})
    return isinstance(metadata, dict) and isinstance(metadata.get(field), dict) and metadata[field].get("format") == FORMAT


def template_sources(config, description=""):
    sources = {}
    for container, field, target in [(config, "description", "_flow"), *[
        (node, "requirement", node["id"]) for node in config.get("nodes", [])]]:
        metadata = container.get("contentTemplates")
        if metadata is None:
            continue
        if (not isinstance(metadata, dict) or set(metadata) - {field}
                or any(not isinstance(item, dict) or set(item) - {"format", "sourceHash", "engineVersion", "source"}
                       or item.get("format") != FORMAT for item in metadata.values())):
            raise ValueError("动态内容格式配置无效")
        if field not in metadata:
            continue
        source = container.get(field, "") if field != "description" else metadata[field].get("source", description)
        if not isinstance(source, str) or len(source.encode()) > 32768:
            raise ValueError("动态内容正文最多 32 KiB")
        sources[target] = {"source": source, "sourceHash": hashlib.sha256(source.encode()).hexdigest()}
    return sources


def validate_publish_templates(connection, flow_id, config, description):
    metadata = config.get("contentTemplates")
    if isinstance(metadata, dict) and enabled(config, "description"):
        # Flow descriptions are otherwise mutable columns, so pin the exact
        # published source into this immutable version's config snapshot.
        metadata["description"] = {**metadata["description"], "source": description}
    from app.services.content_template_engine import compile_source
    for target, row in template_sources(config, description).items():
        compiled = compile_source(row["source"])["template"]
        container = config if target == "_flow" else next(
            node for node in config.get("nodes", []) if node.get("id") == target
        )
        item = container["contentTemplates"]["description" if target == "_flow" else "requirement"]
        item["sourceHash"] = compiled["sourceHash"]
        item["engineVersion"] = "1"
        if target != "_flow":
            item.pop("source", None)
        if target == "_flow" and compiled["assets"]:
            raise ValueError("流程说明暂不支持节点附件引用，请在节点正文中插入")
        if target != "_flow":
            for asset in compiled["assets"]:
                content = connection.execute("SELECT id FROM flow_assets WHERE id=? AND flow_id=? AND node_key=?", (asset, flow_id, target)).fetchone()
                if content is None:
                    raise ValueError("动态内容引用了不属于本节点的资源")
    return config


def redact_config(config):
    result = copy.deepcopy(config)
    result["personalizedDescription"] = enabled(config, "description")
    result.pop("contentTemplates", None)
    for node in result.get("nodes", []):
        node.pop("personalizedRequirement", None)
        if enabled(node, "requirement"):
            node["requirement"] = PLACEHOLDER
            node["personalizedRequirement"] = True
        node.pop("contentTemplates", None)
    return result
