"""Published workbook fill configuration."""

import re
from pathlib import PurePosixPath

from openpyxl.utils.cell import column_index_from_string


MAX_WORKBOOK_FIELDS = 20
MAX_WORKBOOK_BYTES = 25 * 1024 * 1024
_SHA256 = re.compile(r"[0-9a-f]{64}")
_FIELD_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,255}")
_ADDRESS = re.compile(r"([A-Za-z]{1,3})([1-9][0-9]{0,6})")


def workbook_fill_fields(node: dict) -> list[dict]:
    config = node.get("memoryFill")
    if config is None:
        return []
    template = node.get("templateAsset")
    if node.get("kind") != "file" or not isinstance(template, dict):
        raise ValueError("Excel 记忆填写需要文件节点及固定的 XLSX 模板")
    filename = template.get("originalName")
    if not isinstance(filename, str) or PurePosixPath(filename).suffix.lower() != ".xlsx":
        raise ValueError("Excel 记忆填写模板必须为 XLSX")
    size = template.get("sizeBytes")
    if type(size) is not int or not 1 <= size <= MAX_WORKBOOK_BYTES:
        raise ValueError("Excel 记忆填写模板超过大小限制")
    if not isinstance(config, dict):
        raise ValueError("Excel 记忆填写配置格式不正确")
    digest = config.get("templateSha256")
    if not isinstance(digest, str) or not _SHA256.fullmatch(digest) or template.get("sha256") != digest:
        raise ValueError("Excel 记忆填写配置与模板版本不匹配")
    cells = config.get("cells")
    if not isinstance(cells, list) or not 1 <= len(cells) <= MAX_WORKBOOK_FIELDS:
        raise ValueError("Excel 记忆填写必须登记 1 至 20 个单元格")

    fields = []
    identifiers = set()
    coordinates = set()
    for cell in cells:
        if not isinstance(cell, dict):
            raise ValueError("Excel 记忆填写单元格配置不正确")
        field_id = cell.get("fieldId")
        sheet = cell.get("sheetName")
        address = cell.get("cellAddress")
        label = cell.get("fieldLabel")
        data_type = cell.get("dataType")
        predicate = cell.get("predicate")
        source_policy = cell.get("sourcePolicy")
        if not isinstance(field_id, str) or not _FIELD_ID.fullmatch(field_id):
            raise ValueError("Excel 记忆填写字段编号不正确")
        if not isinstance(sheet, str) or not sheet.strip() or len(sheet) > 31:
            raise ValueError("Excel 记忆填写工作表名称不正确")
        match = _ADDRESS.fullmatch(address) if isinstance(address, str) else None
        if match is None or (
            int(match[2]) > 1_048_576 or column_index_from_string(match[1]) > 16_384
        ):
            raise ValueError("Excel 记忆填写单元格地址不正确")
        if not isinstance(label, str) or not label.strip() or len(label) > 255:
            raise ValueError("Excel 记忆填写字段标签不正确")
        if data_type not in ("text", "number", "boolean", "date"):
            raise ValueError("Excel 记忆填写字段类型不受支持")
        if (
            not isinstance(predicate, str) or not predicate.strip() or len(predicate) > 255
        ):
            raise ValueError("Excel 记忆填写字段语义不正确")
        if source_policy not in (None, "approved_flow", "student_chat"):
            raise ValueError("Excel 记忆填写来源规则不正确")
        address = address.upper()
        coordinate = (sheet.casefold(), address)
        if field_id in identifiers or coordinate in coordinates:
            raise ValueError("Excel 记忆填写字段或单元格重复")
        identifiers.add(field_id)
        coordinates.add(coordinate)
        fields.append({
            "fieldId": field_id,
            "sheetName": sheet,
            "cellAddress": address,
            "fieldLabel": label,
            "dataType": data_type,
            "predicate": predicate,
            "sourcePolicy": source_policy or "approved_flow",
        })
    return fields
