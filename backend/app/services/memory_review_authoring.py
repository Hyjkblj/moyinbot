"""One-shot compilation of publisher-authored memory review rules."""

import re
from datetime import UTC, datetime

from app.repositories.workflows import get_flow
from app.services.audit_llm_client import AuditLLMClient
from app.services.audit_model_connections import owned_model_config
from app.core.database import get_connection

_VARIABLE = re.compile(r"\{\{([^{}\r\n]{1,120})\}\}")


def generate_rule(flow_id: str, node_key: str, teacher_id: int, source: str, model_card_id: str | None = None) -> dict[str, str]:
    if not 1 <= len(source.strip()) <= 3000:
        raise ValueError("请输入 1 至 3000 字的审核规则")
    flow = get_flow(flow_id, teacher_id)
    node = next((item for item in flow.get("draftConfig", {}).get("nodes", []) if item.get("id") == node_key), None)
    if not isinstance(node, dict) or node.get("kind") not in {"form", "file"}:
        raise ValueError("仅支持表单和文件节点")
    variables = [match.group(1).strip() for match in _VARIABLE.finditer(source)]
    if len(variables) > 8:
        raise ValueError("最多使用 8 个 {{变量}} 引用")
    if any(not value or "(" in value or ")" in value for value in variables):
        raise ValueError("变量引用格式无效")
    if model_card_id is None:
        with get_connection() as connection:
            row = connection.execute(
                "SELECT id FROM audit_model_cards WHERE owner_teacher_id = ? ORDER BY updated_at DESC, id LIMIT 1",
                (teacher_id,),
            ).fetchone()
        model_card_id = str(row["id"]) if row else None
    if not model_card_id:
        raise ValueError("请先配置可用的审核模型卡")
    model = owned_model_config(model_card_id, teacher_id)
    result = AuditLLMClient(model).request_json(
        messages=[
            {"role": "system", "content": (
                "你是工作流审核规则编译器。把发布者提供的自然语言、Markdown和伪代码整理成可直接用于自动审核的中文提示词。"
                "只能使用输入中出现的变量，必须保留{{变量}}原样。明确比较对象、判定冲突的条件、无法判断时的处理。"
                "只返回JSON对象，格式为 {\"ruleText\": \"...\"}，不要添加解释。"
            )},
            {"role": "user", "content": f"节点类型：{node.get('kind')}\n允许变量：{', '.join('{{'+v+'}}' for v in variables)}\n发布者规则：\n{source.strip()}"},
        ],
        temperature=0.1,
        timeout=45,
    )
    rule_text = result.get("ruleText")
    if not isinstance(rule_text, str) or not 1 <= len(rule_text.strip()) <= 3000:
        raise ValueError("模型未生成有效审核词")
    unknown = {match.group(1).strip() for match in _VARIABLE.finditer(rule_text)} - set(variables)
    if unknown:
        raise ValueError("模型生成了未授权的变量，请修改规则后重试")
    return {"ruleText": rule_text.strip(), "modelCardId": model_card_id, "model": str(model.get("model", "")), "generatedAt": datetime.now(UTC).isoformat()}
