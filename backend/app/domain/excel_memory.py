"""Version opt-in for automatic memory copies on fixed Excel file nodes."""
from app.domain.memory_fill_workbook import MAX_WORKBOOK_BYTES

POLICY = "excelMemoryCopies"


def fixed_excel_node(node):
    template = node.get("templateAsset")
    return (node.get("kind") == "file" and isinstance(template, dict)
            and str(template.get("originalName", "")).lower().endswith(".xlsx")
            and isinstance(template.get("sha256"), str)
            and type(template.get("sizeBytes")) is int
            and 0 < template["sizeBytes"] <= MAX_WORKBOOK_BYTES)


def automatic_excel(config, node):
    return config.get(POLICY) == 1 and fixed_excel_node(node)
