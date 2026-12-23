"""Write typed values into empty cells of a fixed XLSX template."""

import math
import posixpath
import re
from datetime import date, datetime
from io import BytesIO
from urllib.parse import unquote, urlsplit
from zipfile import BadZipFile, ZipFile

from lxml import etree


_MAIN_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_DOC_REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_PACKAGE_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
_CONTENT_TYPES_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
_SHEET_RELATIONSHIP = f"{_DOC_REL_NS}/worksheet"
_OFFICE_DOCUMENT_RELATIONSHIP = f"{_DOC_REL_NS}/officeDocument"
_XLSX_MAIN_CONTENT_TYPE = (
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"
)
_CELL_ADDRESS = re.compile(r"([A-Za-z]{1,3})([1-9][0-9]{0,6})\Z")
_PACKAGE_LIMIT = 100 * 1024 * 1024
_XML_LIMIT = 16 * 1024 * 1024
_ZIP_ENTRY_LIMIT = 4096
_MERGE_LIMIT = 8192
_ALLOWED_EXTENSION_NAMESPACES = frozenset(
    {
        _MAIN_NS,
        "http://schemas.openxmlformats.org/markup-compatibility/2006",
        "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
        "http://schemas.microsoft.com/office/spreadsheetml/2010/11/main",
        "http://schemas.microsoft.com/office/spreadsheetml/2010/11/ac",
        "http://schemas.microsoft.com/office/spreadsheetml/2009/9/main",
        "http://schemas.microsoft.com/office/spreadsheetml/2009/9/ac",
        "http://schemas.microsoft.com/office/spreadsheetml/2014/revision",
        "http://schemas.microsoft.com/office/spreadsheetml/2015/revision2",
        "http://schemas.microsoft.com/office/spreadsheetml/2016/revision6",
        "http://schemas.microsoft.com/office/spreadsheetml/2016/revision10",
        "http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing",
        "http://schemas.openxmlformats.org/drawingml/2006/main",
        "http://www.w3.org/XML/1998/namespace",
    }
)


def apply_xlsx_cell_values(template_bytes: bytes, writes: list[dict]) -> bytes:
    """Return a copy of an XLSX template with values in specified empty cells."""
    if not isinstance(template_bytes, bytes) or not template_bytes:
        raise ValueError("template must be non-empty XLSX bytes")
    if template_bytes.startswith(bytes.fromhex("D0CF11E0A1B11AE1")):
        raise ValueError("encrypted or legacy Office files are not supported")

    try:
        with ZipFile(BytesIO(template_bytes)) as archive:
            entries = archive.infolist()
            names = [entry.filename for entry in entries]
            _validate_archive(entries, names)
            contents = _read_package_parts(archive, names)
            sheet_parts = _validate_workbook(contents, set(names))

            normalized_writes = _normalize_writes(writes)
            selected_parts = {}
            for sheet_name, cell_address, value, data_type in normalized_writes:
                sheet_part = sheet_parts.get(sheet_name)
                if sheet_part is None:
                    raise ValueError("worksheet is not registered in the workbook")
                if sheet_part[1] != "visible":
                    raise ValueError("worksheet is hidden")
                selected_parts.setdefault(sheet_part[0], []).append(
                    (cell_address, value, data_type)
                )

            if not normalized_writes:
                return template_bytes

            replacements = {}
            expanded_size = sum(entry.file_size for entry in entries)
            for part_name, part_writes in selected_parts.items():
                sheet_root = contents[part_name]
                _apply_sheet_writes(sheet_root, part_writes)
                serialized = etree.tostring(
                    sheet_root,
                    encoding="UTF-8",
                    xml_declaration=True,
                    standalone=True,
                )
                if len(serialized) > _XML_LIMIT:
                    raise ValueError("worksheet XML exceeds the supported size")
                expanded_size += len(serialized) - archive.getinfo(part_name).file_size
                if expanded_size > _PACKAGE_LIMIT:
                    raise ValueError("expanded XLSX package exceeds the supported size")
                replacements[part_name] = serialized

            output = BytesIO()
            with ZipFile(output, "w") as result:
                for entry in entries:
                    result.writestr(
                        entry,
                        replacements.get(entry.filename, archive.read(entry)),
                    )
            return output.getvalue()
    except ValueError:
        raise
    except (BadZipFile, OSError, etree.XMLSyntaxError, KeyError, RuntimeError) as exc:
        raise ValueError("template is not a supported XLSX workbook") from exc


def _validate_archive(entries, names: list[str]) -> None:
    if (
        len(entries) > _ZIP_ENTRY_LIMIT
        or sum(entry.file_size for entry in entries) > _PACKAGE_LIMIT
    ):
        raise ValueError("XLSX package exceeds the supported size")
    if len({name.casefold() for name in names}) != len(names):
        raise ValueError("XLSX package contains duplicate paths")
    for entry in entries:
        name = entry.filename
        parts = name.rstrip("/").split("/")
        if (
            not name
            or name.startswith("/")
            or "\\" in name
            or ":" in name
            or any(part in {"", ".", ".."} for part in parts)
            or entry.flag_bits & 0x41
        ):
            raise ValueError("XLSX package contains an unsafe or encrypted member")
        lowered = name.casefold()
        if "vbaproject" in lowered or "macrosheet" in lowered or "/activex/" in f"/{lowered}":
            raise ValueError("macro-enabled workbooks are not supported")
        if lowered.endswith((".xml", ".rels")) and entry.file_size > _XML_LIMIT:
            raise ValueError("XLSX XML member exceeds the supported size")
    required = {"[Content_Types].xml", "_rels/.rels", "xl/workbook.xml"}
    if not required.issubset(names):
        raise ValueError("XLSX package is missing required parts")
    if any(name.casefold().startswith("xl/externallinks/") for name in names):
        raise ValueError("external workbook links are not supported")


def _read_package_parts(archive: ZipFile, names: list[str]) -> dict[str, etree._Element]:
    parts = {
        "[Content_Types].xml",
        "_rels/.rels",
        "xl/workbook.xml",
        "xl/styles.xml",
        "xl/_rels/workbook.xml.rels",
    }
    parts.update(name for name in names if name.endswith(".rels"))
    parts.update(
        name for name in names if name.startswith("xl/worksheets/") and name.endswith(".xml")
    )
    roots = {}
    for name in parts:
        if name not in names:
            continue
        data = archive.read(name)
        if len(data) > _XML_LIMIT or re.search(rb"<!\s*(?:DOCTYPE|ENTITY)\b", data, re.IGNORECASE):
            raise ValueError("XLSX XML part is not supported")
        parser = etree.XMLParser(
            resolve_entities=False,
            no_network=True,
            remove_blank_text=False,
            huge_tree=False,
        )
        roots[name] = etree.fromstring(data, parser)
    return roots


def _relationships(root: etree._Element | None, source_part: str) -> dict[str, tuple[str, str]]:
    if root is None or root.tag != f"{{{_PACKAGE_REL_NS}}}Relationships":
        raise ValueError("XLSX relationships are missing or malformed")
    results = {}
    for relationship in root.findall(f"{{{_PACKAGE_REL_NS}}}Relationship"):
        relationship_id = relationship.get("Id")
        relationship_type = relationship.get("Type")
        target = relationship.get("Target")
        if not relationship_id or not relationship_type or not target:
            raise ValueError("XLSX relationship is malformed")
        if relationship_id in results:
            raise ValueError("XLSX relationship IDs must be unique")
        target_mode = relationship.get("TargetMode")
        if target_mode is not None and target_mode.casefold() != "internal":
            if target_mode.casefold() == "external":
                raise ValueError("external relationships are not supported")
            raise ValueError("XLSX relationship target mode is invalid")
        resolved_target = _resolve_target(source_part, target)
        results[relationship_id] = (relationship_type, resolved_target)
    return results


def _resolve_target(source_part: str, target: str) -> str:
    parsed = urlsplit(target)
    if parsed.scheme or parsed.netloc or parsed.query or parsed.fragment or "\\" in target:
        raise ValueError("XLSX relationship target is not a package path")
    decoded = unquote(parsed.path)
    if not decoded or ":" in decoded:
        raise ValueError("XLSX relationship target is not a package path")
    if decoded.startswith("/"):
        resolved = posixpath.normpath(decoded.lstrip("/"))
    else:
        resolved = posixpath.normpath(posixpath.join(posixpath.dirname(source_part), decoded))
    if resolved in {"", ".", ".."} or resolved.startswith("../") or resolved.startswith("/"):
        raise ValueError("XLSX relationship escapes the package")
    return resolved


def _validate_workbook(
    parts: dict[str, etree._Element], names: set[str]
) -> dict[str, tuple[str, str]]:
    for relationship_part, relationships_root in parts.items():
        if relationship_part.endswith(".rels"):
            relationships = _relationships(
                relationships_root, _relationship_source(relationship_part)
            )
            if any(target not in names for _, target in relationships.values()):
                raise ValueError("XLSX relationship target is missing")

    content_types = parts.get("[Content_Types].xml")
    if content_types is None or content_types.tag != f"{{{_CONTENT_TYPES_NS}}}Types":
        raise ValueError("XLSX content types are malformed")
    if any(
        "macroenabled" in (item.get("ContentType", "").casefold())
        or "vbaproject" in item.get("ContentType", "").casefold()
        for item in content_types
    ):
        raise ValueError("macro-enabled workbooks are not supported")
    if not any(
        item.get("PartName") == "/xl/workbook.xml"
        and item.get("ContentType") == _XLSX_MAIN_CONTENT_TYPE
        for item in content_types.findall(f"{{{_CONTENT_TYPES_NS}}}Override")
    ):
        raise ValueError("file is not a standard XLSX workbook")

    root_relationships = _relationships(parts.get("_rels/.rels"), "")
    root_workbooks = [
        target
        for relationship_type, target in root_relationships.values()
        if relationship_type == _OFFICE_DOCUMENT_RELATIONSHIP
    ]
    if root_workbooks != ["xl/workbook.xml"]:
        raise ValueError("XLSX workbook relationship is missing or ambiguous")

    workbook = parts.get("xl/workbook.xml")
    if workbook is None or workbook.tag != f"{{{_MAIN_NS}}}workbook":
        raise ValueError("XLSX workbook XML is malformed")
    _reject_worksheet_extensions(workbook)
    workbook_relationships = _relationships(
        parts.get("xl/_rels/workbook.xml.rels"), "xl/workbook.xml"
    )
    sheets_element = workbook.find(f"{{{_MAIN_NS}}}sheets")
    if sheets_element is None:
        raise ValueError("XLSX workbook has no worksheets")

    sheets = {}
    folded_names = set()
    registered_parts = set()
    registered_targets = set()
    referenced_relationships = set()
    for sheet in sheets_element.findall(f"{{{_MAIN_NS}}}sheet"):
        name = sheet.get("name")
        relationship_id = sheet.get(f"{{{_DOC_REL_NS}}}id")
        if not name or name.casefold() in folded_names or not relationship_id:
            raise ValueError("XLSX worksheet registration is malformed")
        folded_names.add(name.casefold())
        relationship = workbook_relationships.get(relationship_id)
        if relationship is None or relationship[0] != _SHEET_RELATIONSHIP:
            raise ValueError("XLSX worksheet relationship is invalid")
        sheet_part = relationship[1]
        if sheet_part not in names or not sheet_part.startswith("xl/worksheets/"):
            raise ValueError("XLSX worksheet path is invalid")
        if sheet_part in registered_targets:
            raise ValueError("XLSX worksheet parts must be unique")
        registered_targets.add(sheet_part)
        sheet_root = parts.get(sheet_part)
        if sheet_root is None or sheet_root.tag != f"{{{_MAIN_NS}}}worksheet":
            raise ValueError("XLSX worksheet XML is malformed")
        _reject_worksheet_extensions(sheet_root)
        state = sheet.get("state", "visible")
        if state not in {"visible", "hidden", "veryHidden"}:
            raise ValueError("XLSX worksheet visibility is malformed")
        sheets[name] = (sheet_part, state)
        registered_parts.add(sheet_part)
        referenced_relationships.add(relationship_id)

    for relationship_id, (relationship_type, target) in workbook_relationships.items():
        if relationship_type == _SHEET_RELATIONSHIP:
            if relationship_id not in referenced_relationships:
                raise ValueError("XLSX contains an unregistered worksheet")
        elif relationship_type.rsplit("/", 1)[-1].casefold().endswith("sheet"):
            raise ValueError("unsupported workbook sheet type")
    package_worksheet_parts = {
        name for name in names if name.startswith("xl/worksheets/") and name.endswith(".xml")
    }
    if package_worksheet_parts != registered_parts:
        raise ValueError("XLSX contains an unregistered worksheet part")
    return sheets


def _relationship_source(relationship_part: str) -> str:
    if relationship_part == "_rels/.rels":
        return ""
    directory, filename = relationship_part.rsplit("/_rels/", 1)
    if not filename.endswith(".rels") or filename == ".rels":
        raise ValueError("XLSX relationship part path is malformed")
    return f"{directory}/{filename[:-5]}"


_WORKSHEET_NS = _MAIN_NS


def _reject_worksheet_extensions(root: etree._Element) -> None:
    """Reject unknown foreign-namespace content while keeping standard Excel extensions.

    Excel and WPS write markup-compatibility wrappers (mc:AlternateContent, x15, xr*)
    into workbook parts by default, so a blanket namespace ban rejects ordinary files.
    Only the worksheet extLst container and foreign namespaces outside the known
    extension set are refused; everything else is preserved verbatim on save.
    """
    for element in root.iter():
        if not isinstance(element.tag, str):
            continue
        if element.tag == f"{{{_MAIN_NS}}}extLst":
            is_worksheet_part = root.tag == f"{{{_WORKSHEET_NS}}}worksheet"
            if is_worksheet_part or not _is_known_extension_list(element):
                raise ValueError("worksheet extensions are not supported")
            continue
        if not element.tag.startswith("{"):
            continue
        namespace = element.tag[1:].split("}", 1)[0]
        if namespace not in _ALLOWED_EXTENSION_NAMESPACES:
            raise ValueError("unknown worksheet extensions are not supported")



def _is_known_extension_list(element: etree._Element) -> bool:
    """Accept an extLst only when every extension declares a known Excel namespace."""
    descendants = [child for child in element.iter() if child is not element]
    if not descendants:
        return False
    for child in descendants:
        if not isinstance(child.tag, str) or not child.tag.startswith("{"):
            return False
        if child.tag[1:].split("}", 1)[0] not in _ALLOWED_EXTENSION_NAMESPACES:
            return False
    return True


def _normalize_writes(writes: list[dict]) -> list[tuple[str, str, object, str]]:
    if not isinstance(writes, list):
        raise ValueError("writes must be a list")
    normalized = []
    seen = set()
    required_keys = {"sheetName", "cellAddress", "value", "dataType"}
    for write in writes:
        if not isinstance(write, dict) or set(write) != required_keys:
            raise ValueError("each write must contain exactly the required fields")
        sheet_name = write["sheetName"]
        if not isinstance(sheet_name, str) or not sheet_name:
            raise ValueError("worksheet name is invalid")
        cell_address = write["cellAddress"]
        coordinate = _coordinate(cell_address)
        value = write["value"]
        data_type = write["dataType"]
        key = (sheet_name, coordinate[2])
        if key in seen:
            raise ValueError("a cell may only be written once")
        seen.add(key)
        _validate_value(value, data_type)
        normalized.append((sheet_name, coordinate[2], value, data_type))
    return normalized


def _coordinate(address: object) -> tuple[int, int, str]:
    if not isinstance(address, str):
        raise ValueError("cell address is invalid")
    match = _CELL_ADDRESS.fullmatch(address)
    if match is None:
        raise ValueError("cell address is invalid")
    column = 0
    for character in match.group(1).upper():
        column = column * 26 + ord(character) - ord("A") + 1
    row = int(match.group(2))
    if column > 16_384 or row > 1_048_576:
        raise ValueError("cell address is outside XLSX limits")
    canonical = f"{match.group(1).upper()}{row}"
    return row, column, canonical


def _validate_value(value: object, data_type: object) -> None:
    if data_type == "text":
        if not isinstance(value, str) or not _is_xml_text(value):
            raise ValueError("text value is invalid")
    elif data_type == "number":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError("number value is invalid")
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError("number value must be finite")
    elif data_type == "boolean":
        if not isinstance(value, bool):
            raise ValueError("boolean value is invalid")
    elif data_type == "date":
        if isinstance(value, datetime) or not isinstance(value, (date, str)):
            raise ValueError("date value is invalid")
        if isinstance(value, str):
            try:
                date.fromisoformat(value)
            except ValueError as exc:
                raise ValueError("date value is invalid") from exc
    else:
        raise ValueError("data type is unsupported")


def _is_xml_text(value: str) -> bool:
    return all(
        character in "\t\n\r"
        or " " <= character <= "\ud7ff"
        or "\ue000" <= character <= "\ufffd"
        or "\U00010000" <= character <= "\U0010ffff"
        for character in value
    )


def _apply_sheet_writes(root: etree._Element, writes: list[tuple[str, object, str]]) -> None:
    if root.find(f"{{{_MAIN_NS}}}sheetProtection") is not None:
        raise ValueError("protected worksheets are not supported")
    sheet_data = root.find(f"{{{_MAIN_NS}}}sheetData")
    if sheet_data is None:
        raise ValueError("worksheet has no sheet data")
    rows = {}
    cells = {}
    for row_element in sheet_data.findall(f"{{{_MAIN_NS}}}row"):
        try:
            row_number = int(row_element.get("r", ""))
        except ValueError as exc:
            raise ValueError("worksheet row is malformed") from exc
        if not 1 <= row_number <= 1_048_576 or row_number in rows:
            raise ValueError("worksheet row is malformed")
        rows[row_number] = row_element
        for cell in row_element.findall(f"{{{_MAIN_NS}}}c"):
            address = cell.get("r")
            cell_row, cell_column, canonical = _coordinate(address)
            if cell_row != row_number or (cell_row, cell_column) in cells:
                raise ValueError("worksheet cell coordinates are malformed")
            cells[(cell_row, cell_column)] = cell

    merges = _merged_ranges(root)
    for address, value, data_type in writes:
        row_number, column_number, _ = _coordinate(address)
        for left, top, right, bottom in merges:
            if left <= column_number <= right and top <= row_number <= bottom:
                if (row_number, column_number) != (top, left):
                    raise ValueError("only the top-left cell of a merged range may be written")

        cell = cells.get((row_number, column_number))
        if cell is not None and not _cell_is_blank(cell):
            raise ValueError("target cell is not blank")
        if cell is None:
            row = rows.get(row_number)
            if row is None:
                row = etree.Element(f"{{{_MAIN_NS}}}row", r=str(row_number))
                row_insert_at = next(
                    (
                        index
                        for index, child in enumerate(sheet_data)
                        if child.tag == f"{{{_MAIN_NS}}}row"
                        and int(child.get("r", "0")) > row_number
                    ),
                    len(sheet_data),
                )
                sheet_data.insert(row_insert_at, row)
                rows[row_number] = row
            cell = etree.Element(f"{{{_MAIN_NS}}}c", r=address)
            cell_insert_at = next(
                (
                    index
                    for index, child in enumerate(row)
                    if child.tag == f"{{{_MAIN_NS}}}c"
                    and _coordinate(child.get("r"))[1] > column_number
                ),
                len(row),
            )
            row.insert(cell_insert_at, cell)
            cells[(row_number, column_number)] = cell
        _set_cell_value(cell, value, data_type)
    _expand_dimension(root, writes)


def _cell_is_blank(cell: etree._Element) -> bool:
    if cell.get("t") not in (None, "n"):
        return False
    value_elements = 0
    for child in cell:
        if child.tag != f"{{{_MAIN_NS}}}v" or (child.text or "") != "":
            return False
        value_elements += 1
    return value_elements <= 1


def _merged_ranges(root: etree._Element) -> list[tuple[int, int, int, int]]:
    merge_cells = root.find(f"{{{_MAIN_NS}}}mergeCells")
    if merge_cells is None:
        return []
    ranges = []
    for merge_cell in merge_cells.findall(f"{{{_MAIN_NS}}}mergeCell"):
        bounds = _range_bounds(merge_cell.get("ref", ""))
        ranges.append(bounds)
        if len(ranges) > _MERGE_LIMIT:
            raise ValueError("worksheet has too many merged ranges")
    return ranges


def _range_bounds(address: str) -> tuple[int, int, int, int]:
    parts = address.split(":")
    if len(parts) == 1:
        row, column, _ = _coordinate(parts[0])
        return column, row, column, row
    if len(parts) != 2:
        raise ValueError("worksheet range is malformed")
    first_row, first_column, _ = _coordinate(parts[0])
    last_row, last_column, _ = _coordinate(parts[1])
    if first_row > last_row or first_column > last_column:
        raise ValueError("worksheet range is malformed")
    return first_column, first_row, last_column, last_row


def _set_cell_value(cell: etree._Element, value: object, data_type: str) -> None:
    for child in list(cell):
        cell.remove(child)
    if data_type == "text":
        cell.set("t", "inlineStr")
        inline_string = etree.SubElement(cell, f"{{{_MAIN_NS}}}is")
        text = etree.SubElement(inline_string, f"{{{_MAIN_NS}}}t")
        if value != value.strip():
            text.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
        text.text = value
    else:
        cell.set("t", {"number": "n", "boolean": "b", "date": "d"}[data_type])
        value_element = etree.SubElement(cell, f"{{{_MAIN_NS}}}v")
        if data_type == "boolean":
            value_element.text = "1" if value else "0"
        elif data_type == "date":
            date_value = value if isinstance(value, date) else date.fromisoformat(value)
            value_element.text = date_value.isoformat()
        else:
            value_element.text = str(value)


def _expand_dimension(root: etree._Element, writes: list[tuple[str, object, str]]) -> None:
    dimension = root.find(f"{{{_MAIN_NS}}}dimension")
    if dimension is None:
        return
    current = dimension.get("ref")
    if not current:
        raise ValueError("worksheet dimension is malformed")
    left, top, right, bottom = _range_bounds(current)
    for address, _, _ in writes:
        row, column, _ = _coordinate(address)
        left = min(left, column)
        top = min(top, row)
        right = max(right, column)
        bottom = max(bottom, row)
    first = _coordinate_from_indices(top, left)
    last = _coordinate_from_indices(bottom, right)
    dimension.set("ref", first if first == last else f"{first}:{last}")


def _coordinate_from_indices(row: int, column: int) -> str:
    letters = ""
    while column:
        column, remainder = divmod(column - 1, 26)
        letters = chr(ord("A") + remainder) + letters
    return f"{letters}{row}"
