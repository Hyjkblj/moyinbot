"""Bounded XLSX layout inspection shared by memory prefill and submission audit."""
from collections import Counter, defaultdict
from functools import lru_cache
from io import BytesIO
import logging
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
from app.services.content_template_engine import run_engine
from app.services.memory_consistency_runner import model_config
from app.services.object_storage import get_object_storage

_MAX_CELLS = 20_000
_MAX_FIELDS = 20
logger = logging.getLogger(__name__)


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


def locate_registered_header(layout, field):
    sheet = layout.get(field["sheetName"], {})
    row, column = coordinate_to_tuple(field["cellAddress"])
    label = label_key(field["fieldLabel"])
    adjacent = [(row, column - 1), (row - 1, column)]
    matches = [position for position in adjacent
               if position in sheet and _is_label(*sheet[position][:2]) and label_key(sheet[position][0]) == label]
    if len(matches) == 1:
        anchor = matches[0]
        return {**field, "anchor": list(anchor), "anchorLabel": sheet[anchor][0]}
    return {**field, "fixedCoordinate": True}


def _potential_fields(layout, node):
    registered = workbook_fill_fields(node)
    if registered:
        for field in registered:
            sheet = layout.get(field["sheetName"], {})
            row, col = coordinate_to_tuple(field["cellAddress"])
            field = locate_registered_header(layout, field)
            cell = sheet.get((row, col))
            yield {**field, "styleId": cell[3] if cell else 0}
        return
    yield from workbook_fields(layout, node)




_DATA_TYPES = {"text", "number", "boolean", "date"}
_MAX_LABEL = 60


def _sheet_payload(layout):
    return [{"name": name, "cells": [
        {"ref": _address(position), "value": value if isinstance(value, str) else str(value),
         "kind": kind}
        for position, (value, kind, _, _) in sorted(sheet.items()) if value is not None]}
        for name, sheet in layout.items()]


def _validated_llm_fields(layout, payload):
    headers = payload.get("headers")
    if not isinstance(headers, list) or len(headers) > 8:
        raise ValueError("header result unusable")
    fields = []
    seen = set()
    for sheet in headers:
        if not isinstance(sheet, dict) or not isinstance(sheet.get("columns"), list):
            raise ValueError("header result unusable")
        cells = layout.get(sheet.get("sheetName"))
        if cells is None:
            raise ValueError("header result references unknown sheet")
        for column in sheet["columns"]:
            if not isinstance(column, dict):
                raise ValueError("header result unusable")
            header_cell, target_cell = column.get("headerCell"), column.get("targetCell")
            label, data_type = column.get("label"), column.get("dataType")
            if not isinstance(header_cell, str) or not isinstance(target_cell, str):
                raise ValueError("header result address invalid")
            if not isinstance(label, str) or not label.strip() or len(label) > _MAX_LABEL:
                raise ValueError("header result label invalid")
            if data_type not in _DATA_TYPES:
                raise ValueError("header result type invalid")
            try:
                header_position = coordinate_to_tuple(header_cell.upper())
                target_position = coordinate_to_tuple(target_cell.upper())
            except ValueError as error:
                raise ValueError("header result address invalid") from error
            source = cells.get(header_position)
            if source is None or label_key(source[0]) != label_key(label):
                raise ValueError("header result label mismatch")
            target = cells.get(target_position)
            if target is not None and target[0] is not None:
                raise ValueError("header result target occupied")
            address = _address(target_position)
            if (sheet["sheetName"], address) in seen:
                raise ValueError("header result duplicate target")
            seen.add((sheet["sheetName"], address))
            fields.append({"fieldId": sheet["sheetName"] + "!" + address,
                           "sheetName": sheet["sheetName"], "cellAddress": address,
                           "fieldLabel": label.strip().rstrip(chr(65306) + chr(58)).strip(),
                           "predicate": label.strip(), "dataType": data_type,
                           "anchor": [header_position[0], header_position[1]],
                           "anchorLabel": source[0], "styleId": target[3] if target else 0})
    if len(fields) > _MAX_FIELDS:
        raise ValueError("header result too many fields")
    return fields


def _llm_workbook_fields(layout, node):
    model = model_config()
    result = run_engine({"action": "identify_workbook_fields",
                         "context": node.get("title") or "",
                         "sheets": _sheet_payload(layout)}, model=model)
    return _validated_llm_fields(layout, result)


def workbook_fields(layout, node):
    if node.get("memoryFill") is not None:
        yield from _potential_fields(layout, node)
        return
    try:
        fields = _llm_workbook_fields(layout, node)
    except (ValueError, KeyError, OSError) as exc:
        logger.warning("Workbook header model unavailable (%s)", type(exc).__name__)
    else:
        if fields:
            yield from fields
            return
    yield from rule_workbook_fields(layout)


def rule_workbook_fields(layout):
    """Derive writable fields from a repeated header row without any registration.

    A row holding at least two text cells is treated as a header row. Each header
    column is written one row below; a column is skipped when that cell is already
    occupied, so existing example data is never overwritten.
    """
    emitted = 0
    for sheet_name, sheet in layout.items():
        rows = Counter(position[0] for position, (value, kind, _, _) in sheet.items() if _is_label(value, kind))
        headers = sorted(row for row, count in rows.items() if count >= 2)
        if not headers:
            continue
        header_row = headers[0]
        columns = sorted(position[1] for position, (value, kind, _, _) in sheet.items()
                         if position[0] == header_row and _is_label(value, kind))
        for column in columns:
            if emitted >= _MAX_FIELDS:
                return
            label, kind, _, _ = sheet[(header_row, column)]
            target = header_row + 1, column
            cell = sheet.get(target)
            if cell is not None and cell[0] is not None:
                continue
            style = cell[2] if cell else "General"
            style_id = cell[3] if cell else 0
            data_type = "date" if is_date_format(style) else "number" if style in {"0.00", "0.0"} else "text"
            address = _address(target)
            emitted += 1
            yield {"fieldId": f"{sheet_name}!{address}", "sheetName": sheet_name, "cellAddress": address,
                   "fieldLabel": label.strip().rstrip("：:").strip(), "predicate": label.strip(),
                   "dataType": data_type, "anchor": [header_row, column], "anchorLabel": label,
                   "styleId": style_id}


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
