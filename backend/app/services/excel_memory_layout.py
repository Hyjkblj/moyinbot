"""Bounded XLSX layout inspection shared by memory prefill and submission audit."""
from collections import Counter, defaultdict
from functools import lru_cache
from io import BytesIO
import re
import unicodedata

from openpyxl import load_workbook
from openpyxl.cell.read_only import ReadOnlyCell
from openpyxl.styles.numbers import is_date_format
from openpyxl.utils.cell import coordinate_to_tuple, get_column_letter

from app.domain.memory_fill_workbook import workbook_fill_fields
from app.services.memory_document_parser import _cell_value, _sheet_rows
from app.services.memory_fill_artifacts import _verified_template, _write_for, _PROBE_VALUES
from app.services.memory_fill_workbook import apply_xlsx_cell_values
from app.services.object_storage import get_object_storage

_MAX_CELLS = 20_000
_MAX_FIELDS = 20


def label_key(value):
    return unicodedata.normalize("NFKC", value).strip().rstrip(":").strip().casefold()


def _layout(data):
    apply_xlsx_cell_values(data, [])
    workbook = load_workbook(BytesIO(data), read_only=True, data_only=False, keep_links=False)
    cells = {}
    count = 0
    try:
        for sheet in workbook.worksheets:
            if sheet.sheet_state != "visible":
                continue
            projected = {}
            for row, entries in _sheet_rows(sheet, data_only=False):
                for entry in entries:
                    count += 1
                    if count > _MAX_CELLS:
                        raise ValueError("Excel 布局超过自动识别范围")
                    column = entry["column"]
                    style = ReadOnlyCell(sheet, row, column, None, style_id=entry["style_id"]).number_format
                    projected[row, column] = entry["value"], entry["data_type"], style, entry["style_id"]
            cells[sheet.title] = projected
    finally:
        workbook.close()
    return cells


def _is_label(value, kind):
    return kind in {"s", "inlineStr", "str"} and isinstance(value, str) and bool(
        re.fullmatch(r"[^\W\d_][\w ·（）()／/、.-]{0,59}[：:]?", value.strip())
    )


def _address(position):
    row, column = position
    return f"{get_column_letter(column)}{row}"


def _potential_fields(layout, node):
    registered = workbook_fill_fields(node)
    if registered:
        for field in registered:
            sheet = layout.get(field["sheetName"], {})
            row, col = coordinate_to_tuple(field["cellAddress"])
            anchors = [(r, c, sheet[r, c][0]) for r, c in ((row, col - 1), (row - 1, col))
                       if (r, c) in sheet and _is_label(*sheet[r, c][:2])]
            matching = [anchor for anchor in anchors if label_key(anchor[2]) == label_key(field["fieldLabel"])]
            if len(matching) == 1:
                r, c, label = matching[0]
                field = {**field, "anchor": [r, c], "anchorLabel": label}
            else:
                field = {**field, "fixedCoordinate": True}
            cell = sheet.get((row, col))
            yield {**field, "styleId": cell[3] if cell else 0}
        return
    for sheet_name, sheet in layout.items():
        counts = Counter(label_key(value) for value, kind, _, _ in sheet.values() if _is_label(value, kind))
        for (row, column), (label, kind, _, _) in sheet.items():
            position = row, column + 1
            right = sheet.get(position)
            if (not _is_label(label, kind) or counts[label_key(label)] != 1
                    or right is None or right[0] is not None or right[1] != "n" or not right[3]):
                continue
            data_type = "date" if is_date_format(right[2]) else "number" if right[2] in {"0.00", "0.0"} else "text"
            addr = _address(position)
            yield {"fieldId": f"{sheet_name}!{addr}", "sheetName": sheet_name, "cellAddress": addr,
                   "fieldLabel": label.strip().rstrip("：:").strip(), "dataType": data_type,
                   "anchor": [row, column], "anchorLabel": label, "styleId": right[3] if right else 0}


@lru_cache(maxsize=64)
def template_fields(storage_key, size, checksum, fill_config):
    import json

    node = json.loads(fill_config)
    data = _verified_template(get_object_storage(), storage_key, {"sizeBytes": size, "sha256": checksum})
    layout = _layout(data)
    candidates = []
    potential = list(_potential_fields(layout, node))
    if len(potential) > _MAX_FIELDS:
        return []
    for field in potential:
        try:
            apply_xlsx_cell_values(data, [_write_for(field, _PROBE_VALUES[field["dataType"]])])
        except ValueError:
            continue
        candidates.append(field)
    return candidates


def fields_for_template(storage_key, node):
    import json

    template = node["templateAsset"]
    fill = {"kind": "file", "templateAsset": template, "memoryFill": node.get("memoryFill")}
    return template_fields(storage_key, template["sizeBytes"], template["sha256"], json.dumps(fill, sort_keys=True))


def relocate_fields(data, fields):
    """Rebind a target only through a unique original label in the same visible sheet."""
    layout = _layout(data)
    anchors = defaultdict(list)
    for sheet, cells in layout.items():
        for position, (value, kind, _, _) in cells.items():
            if _is_label(value, kind):
                anchors[sheet, label_key(value)].append(position)
    located = []
    for field in fields:
        sheet = field["sheetName"]
        if sheet not in layout:
            continue
        row, col = coordinate_to_tuple(field["cellAddress"])
        if field.get("fixedCoordinate"):
            current = (row, col)
        else:
            positions = anchors[sheet, label_key(field["anchorLabel"])]
            if len(positions) != 1:
                continue
            anchor_row, anchor_col = field["anchor"]
            current = (positions[0][0] + row - anchor_row, positions[0][1] + col - anchor_col)
        cell = layout[sheet].get(current)
        if cell is None:
            continue
        raw, kind, number_format, _ = cell
        if kind in {"f", "e"}:
            value = None
        else:
            _, value = _cell_value(raw, kind, number_format)
            if type(value) in (int, float) and value == int(value) and re.fullmatch(r"0{1,32}", number_format):
                value = ("-" if value < 0 else "") + str(abs(int(value))).zfill(len(number_format))
        located.append((field["fieldId"], field["fieldLabel"], value))
    counts = Counter(field_id for field_id, _, _ in located)
    return [item for item in located if counts[item[0]] == 1]
