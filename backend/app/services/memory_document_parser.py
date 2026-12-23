"""Read bounded, located evidence from an authorized copy of an office file."""

import csv
import json
import math
import os
import re
import shutil
import signal
import subprocess
import tempfile
from collections.abc import Iterable, Iterator
from datetime import date, datetime, time, timedelta
from io import BytesIO
from pathlib import Path, PurePosixPath
from xml.etree.ElementTree import ParseError, iterparse
from zipfile import BadZipFile, ZipFile

import pymupdf
from docx import Document
from docx.opc.exceptions import PackageNotFoundError
from docx.table import _Cell
from docx.text.paragraph import Paragraph
from lxml.etree import XMLSyntaxError
from openpyxl import load_workbook
from openpyxl.cell.read_only import ReadOnlyCell
from openpyxl.styles.numbers import is_datetime
from openpyxl.utils.cell import get_column_letter, range_boundaries
from openpyxl.utils.exceptions import InvalidFileException
from openpyxl.worksheet._reader import WorkSheetParser

from app.services.flow_document_parser import MAX_PAGES
from app.services.memory_text_parser import FORMATS as TEXT_FORMATS
from app.services.memory_text_parser import text_entries, xls_entries

PARSER_VERSION = "memory-office-2"
MAX_FILE_BYTES = 25 * 1024 * 1024
MAX_RESPONSE_BYTES = 28 * 1024
MAX_EXPANDED_BYTES = 100 * 1024 * 1024
MAX_XML_BYTES = 16 * 1024 * 1024
MAX_ZIP_ENTRIES = 4096
MAX_TEXT_CHARS = 1024
MAX_BATCH_ENTRIES = 20
MAX_SHEET_MERGES = 8192
MAX_ISSUES = 32
_A1_RANGE = re.compile(r"[A-Za-z]{1,3}[1-9][0-9]{0,6}(?::[A-Za-z]{1,3}[1-9][0-9]{0,6})?\Z")
_FORMATS = frozenset({"doc", "docx", "xlsx", "pdf", "pptx"}) | TEXT_FORMATS
_PACKAGE_PARTS = {
    "pptx": ("ppt/presentation.xml", b"presentationml.presentation.main+xml"),
    "docx": ("word/document.xml", b"wordprocessingml.document.main+xml"),
    "xlsx": ("xl/workbook.xml", b"spreadsheetml.sheet.main+xml"),
}


class _DocumentError(ValueError):
    def __init__(self, status: str):
        super().__init__(status)
        self.status = status


def _check_package(data: bytes, format_name: str) -> set[str]:
    if data.startswith(bytes.fromhex("D0CF11E0A1B11AE1")) and all(
        part.encode("utf-16-le") in data for part in ("EncryptionInfo", "EncryptedPackage")
    ):
        raise _DocumentError("encrypted")
    with ZipFile(BytesIO(data)) as archive:
        entries = archive.infolist()
        if (
            len(entries) > MAX_ZIP_ENTRIES
            or sum(entry.file_size for entry in entries) > MAX_EXPANDED_BYTES
        ):
            raise _DocumentError("limit_exceeded")
        names = {entry.filename for entry in entries}
        if len({name.casefold() for name in names}) != len(entries):
            raise _DocumentError("malformed")
        if any("vbaproject" in name.casefold() for name in names):
            raise _DocumentError("unsupported_format")
        main_name, content_type = _PACKAGE_PARTS[format_name]
        if main_name not in names or "[Content_Types].xml" not in names:
            raise _DocumentError("malformed")
        for entry in entries:
            name = entry.filename
            parts = name.split("/")
            if name.startswith("/") or "\\" in name or ":" in name or ".." in parts:
                raise _DocumentError("malformed")
            if entry.flag_bits & 1:
                raise _DocumentError("encrypted")
            if name.lower().endswith((".xml", ".rels")):
                if entry.file_size > MAX_XML_BYTES:
                    raise _DocumentError("limit_exceeded")
                xml = archive.read(entry).replace(b"\x00", b"")
                if re.search(rb"<!\s*(?:doctype|entity)\b", xml, flags=re.IGNORECASE):
                    raise _DocumentError("malformed")
                if name == "[Content_Types].xml":
                    if b"macroenabled" in xml.lower():
                        raise _DocumentError("unsupported_format")
                    if content_type not in xml:
                        raise _DocumentError("malformed")
        return names


def _json_size(value: object) -> int:
    return len(
        json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
    )


def _convert_doc(data: bytes) -> bytes:
    """Convert legacy Word in a disposable, bounded LibreOffice profile."""
    if not data.startswith(bytes.fromhex("D0CF11E0A1B11AE1")):
        raise _DocumentError("malformed")
    if all(part.encode("utf-16-le") in data for part in ("EncryptionInfo", "EncryptedPackage")):
        raise _DocumentError("encrypted")
    executable = shutil.which("soffice") or shutil.which("libreoffice")
    if not executable:
        raise _DocumentError("unsupported_format")
    with tempfile.TemporaryDirectory(prefix="moyin-memory-doc-") as directory:
        root = os.path.abspath(directory)
        source = os.path.join(root, "source.doc")
        output = os.path.join(root, "out")
        profile = os.path.join(root, "profile")
        os.mkdir(output)
        with open(source, "xb") as handle:
            handle.write(data)
        command = [
            executable,
            "-env:UserInstallation=" + Path(profile).as_uri(),
            "--headless",
            "--nodefault",
            "--nolockcheck",
            "--nologo",
            "--nofirststartwizard",
            "--norestore",
            "--convert-to",
            "docx:Office Open XML Text",
            "--outdir",
            output,
            source,
        ]
        process = subprocess.Popen(
            command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, close_fds=True, start_new_session=os.name != "nt",
            env={"PATH": os.environ.get("PATH", ""), "HOME": root,
                 "TMPDIR": root, "LANG": "C.UTF-8"},
        )
        try:
            _stdout, _stderr = process.communicate(timeout=30)
        except subprocess.TimeoutExpired as error:
            process.kill()
            if os.name != "nt":
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            process.wait()
            raise _DocumentError("limit_exceeded") from error
        if process.returncode != 0:
            raise _DocumentError("malformed")
        converted = os.path.join(output, "source.docx")
        try:
            if not os.path.isfile(converted) or os.path.getsize(converted) > MAX_FILE_BYTES:
                raise _DocumentError("limit_exceeded")
            with open(converted, "rb") as handle:
                converted_data = handle.read(MAX_FILE_BYTES + 1)
            if len(converted_data) > MAX_FILE_BYTES:
                raise _DocumentError("limit_exceeded")
            return converted_data
        except OSError as error:
            raise _DocumentError("malformed") from error


def _positive(value: object) -> bool:
    return type(value) is int and 1 <= value <= 9_007_199_254_740_991


def _range(locator: dict, lower: str, upper: str, total: int) -> tuple[int, int]:
    if lower not in locator and upper not in locator:
        return 1, total
    start = locator.get(lower, 1)
    end = locator.get(upper, start)
    if not _positive(start) or not _positive(end) or not (start <= end <= total):
        raise _DocumentError("invalid_locator")
    return start, end


def _fragments(fragment: dict) -> Iterator[dict]:
    long_fields = {
        key: fragment[key]
        for key in ("text", "value", "formula", "cachedValue")
        if isinstance(fragment.get(key), str) and len(fragment[key]) > MAX_TEXT_CHARS
    }
    if not long_fields:
        yield fragment
        return
    base = {key: value for key, value in fragment.items() if key not in long_fields}
    for field, content in long_fields.items():
        for start in range(0, len(content), MAX_TEXT_CHARS):
            chunk = content[start : start + MAX_TEXT_CHARS]
            yield {
                **base,
                field: chunk,
                "locator": {
                    **base["locator"],
                    "textField": field,
                    "textStart": start,
                    "textEnd": start + len(chunk),
                },
            }


def _add_issue(issues: list[dict], code: str, locator: dict | None = None) -> None:
    if len(issues) < MAX_ISSUES:
        entry = {"code": code}
        if locator is not None:
            entry["locator"] = locator
        issues.append(entry)
    elif len(issues) == MAX_ISSUES:
        issues.append({"code": "additional_issues"})


def _page_result(
    format_name: str,
    key: str,
    entries: Iterable[dict],
    issues: list[dict],
    offset: int,
) -> dict:
    selected = []
    next_offset = None
    count = 0
    # Reserve space for coverage information which is collected during iteration.
    remaining = MAX_RESPONSE_BYTES - 4 * 1024
    for index, entry in enumerate(entries):
        count = index + 1
        if index < offset:
            continue
        size = _json_size(entry) + 1
        if size > remaining or len(selected) == MAX_BATCH_ENTRIES:
            if not selected:
                raise _DocumentError("limit_exceeded")
            next_offset = index
            break
        selected.append(entry)
        remaining -= size
    if offset > count or (offset and not selected):
        raise _DocumentError("invalid_locator")
    status = "ok"
    if (
        format_name == "pdf"
        and key == "fragments"
        and not selected
        and any(issue["code"] == "ocr_required" for issue in issues)
    ):
        status = "ocr_required"
    result = {
        "status": status,
        "format": format_name,
        "parserVersion": PARSER_VERSION,
        "coverage": "partial" if issues or next_offset is not None else "complete",
        key: selected,
    }
    if issues:
        result["issues"] = issues
    if next_offset is not None:
        result["nextOffset"] = next_offset
    return result


def _docx_cells(table, document) -> list[tuple[tuple[int, int, int, int], str]]:
    cells = []
    vertical = {}
    for row_number, row in enumerate(table.tr_lst, 1):
        column = row.grid_before + 1
        next_vertical = {}
        for raw in row.tc_lst:
            width = raw.grid_span
            end_column = column + width - 1
            merge_key = (column, end_column)
            if raw.vMerge == "continue" and merge_key in vertical:
                index = vertical[merge_key]
                (start_row, start_col, _, last_col), content = cells[index]
                cells[index] = ((start_row, start_col, row_number, last_col), content)
                next_vertical[merge_key] = index
            else:
                cell = _Cell(raw, document)
                content = "\n".join(paragraph.text for paragraph in cell.paragraphs)
                if raw.vMerge == "restart":
                    next_vertical[merge_key] = len(cells)
                cells.append(((row_number, column, row_number, end_column), content))
            column = end_column + 1
        vertical = next_vertical
    return cells


def _docx_entries(
    data: bytes,
    names: set[str],
    locator: dict,
    inspect: bool,
    issues: list[dict],
) -> Iterator[dict]:
    document = Document(BytesIO(data))
    blocks = [element for element in document.element.body if not element.tag.endswith("}sectPr")]
    if not locator and any(name.startswith(("word/header", "word/footer")) for name in names):
        _add_issue(issues, "header_footer_unread")
    if not locator and any(
        name.startswith(("word/embeddings/", "word/footnotes", "word/endnotes")) for name in names
    ):
        _add_issue(issues, "embedded_content_unread")
    start, end = _range(locator, "fromBlock", "toBlock", len(blocks))
    target_row, target_column = locator.get("row"), locator.get("column")
    if "column" in locator and ("row" not in locator or not _positive(target_column)):
        raise _DocumentError("invalid_locator")
    if "row" in locator and (
        "fromBlock" not in locator or start != end or not _positive(target_row)
    ):
        raise _DocumentError("invalid_locator")
    if target_row and not blocks[start - 1].tag.endswith("}tbl"):
        raise _DocumentError("invalid_locator")

    sections = []
    for index in range(start, end + 1):
        element = blocks[index - 1]
        where = {"format": "docx", "block": index}
        if any(child.tag.endswith(("}drawing", "}pict", "}object")) for child in element.iter()):
            _add_issue(issues, "image_or_object_unread", where)
        if element.tag.endswith("}p"):
            paragraph = Paragraph(element, document)
            kind = (
                "heading"
                if paragraph.style and paragraph.style.name.startswith("Heading")
                else "paragraph"
            )
            if inspect and kind == "heading" and paragraph.text:
                sections.append(
                    {
                        "title": paragraph.text[:256],
                        "locator": {"format": "docx", "fromBlock": index},
                    }
                )
            if not inspect and paragraph.text.strip():
                yield from _fragments(
                    {"kind": kind, "method": "native", "text": paragraph.text, "locator": where}
                )
        elif element.tag.endswith("}tbl"):
            if any(child is not element and child.tag.endswith("}tbl") for child in element.iter()):
                _add_issue(issues, "nested_table_unread", where)
            if inspect:
                continue
            matched = False
            for (row, column, last_row, last_column), content in _docx_cells(element, document):
                if target_row and not row <= target_row <= last_row:
                    continue
                if target_column and not column <= target_column <= last_column:
                    continue
                matched = True
                if content.strip():
                    position = {**where, "row": row, "column": column}
                    if row != last_row or column != last_column:
                        position.update(toRow=last_row, toColumn=last_column)
                    yield from _fragments(
                        {"kind": "cell", "method": "native", "text": content, "locator": position}
                    )
            if target_row and not matched:
                raise _DocumentError("invalid_locator")
        else:
            _add_issue(issues, "body_block_unread", where)
    if inspect:
        for number, section in enumerate(sections):
            next_start = (
                sections[number + 1]["locator"]["fromBlock"]
                if number + 1 < len(sections)
                else end + 1
            )
            section["locator"]["toBlock"] = next_start - 1
        if not sections or sections[0]["locator"]["fromBlock"] > 1:
            before = sections[0]["locator"]["fromBlock"] - 1 if sections else len(blocks)
            if before:
                sections.insert(
                    0, {"locator": {"format": "docx", "fromBlock": 1, "toBlock": before}}
                )
        yield from sections


def _pdf_entries(data: bytes, locator: dict, inspect: bool, issues: list[dict]) -> Iterator[dict]:
    if not data.startswith(b"%PDF-"):
        raise _DocumentError("malformed")
    with pymupdf.open(stream=data, filetype="pdf") as pdf:
        if pdf.needs_pass or (pdf.metadata or {}).get("encryption"):
            raise _DocumentError("encrypted")
        pages = len(pdf)
        if pages > MAX_PAGES:
            raise _DocumentError("limit_exceeded")
        start, end = _range(locator, "fromPage", "toPage", pages)
        for page_number in range(start, end + 1):
            page = pdf[page_number - 1]
            page_locator = {"format": "pdf", "page": page_number}
            native = [
                block
                for block in page.get_text("blocks", sort=True)
                if block[6] == 0 and block[4].strip()
            ]
            images = page.get_image_info()
            area = max(1, page.rect.width * page.rect.height)
            raster_area = sum(
                (pymupdf.Rect(image["bbox"]) & page.rect).get_area() for image in images
            )
            if (images and (not native or raster_area / area >= 0.2)) or (
                not native and page.get_drawings()
            ):
                _add_issue(issues, "ocr_required", page_locator)
                page_status = "ocr_required"
            elif images:
                _add_issue(issues, "image_unread", page_locator)
                page_status = "image_unread"
            else:
                page_status = "native_text" if native else "blank"
            if inspect:
                yield {
                    "kind": "page",
                    "content": page_status,
                    "locator": {"format": "pdf", "fromPage": page_number, "toPage": page_number},
                }
                continue
            for index, block in enumerate(native, 1):
                position = {**page_locator, "block": index, "bbox": list(block[:4])}
                yield from _fragments(
                    {"kind": "paragraph", "method": "native", "text": block[4], "locator": position}
                )


def _sheet_range(value: str) -> tuple[int, int, int, int]:
    if not isinstance(value, str) or _A1_RANGE.fullmatch(value) is None:
        raise _DocumentError("invalid_locator")
    min_col, min_row, max_col, max_row = range_boundaries(value.upper())
    if not (min_col <= max_col <= 16_384 and min_row <= max_row <= 1_048_576):
        raise _DocumentError("invalid_locator")
    return min_col, min_row, max_col, max_row


def _sheet_merges(sheet) -> list[tuple[str, tuple[int, int, int, int]]]:
    merges = []
    with sheet._get_source() as source:
        for _, element in iterparse(source, events=("end",)):
            if (
                element.tag
                == "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}mergeCell"
            ):
                if len(merges) >= MAX_SHEET_MERGES:
                    raise _DocumentError("limit_exceeded")
                address = element.attrib["ref"]
                merges.append((address, _sheet_range(address)))
            element.clear()
    return merges


def _sheet_rows(sheet, *, data_only: bool) -> Iterator[tuple[int, list[dict]]]:
    workbook = sheet.parent
    # Use openpyxl's sparse row reader to avoid materializing phantom blank cells in worksheet dimensions.
    with sheet._get_source() as source:
        yield from WorkSheetParser(
            source,
            sheet._shared_strings,
            data_only=data_only,
            epoch=workbook.epoch,
            date_formats=workbook._date_formats,
            timedelta_formats=workbook._timedelta_formats,
        ).parse()


def _cell_value(
    value, data_type: str, number_format: str
) -> tuple[str, str | float | int | bool | None]:
    if value is None:
        return "blank", None
    if data_type == "e":
        return "error", value
    if isinstance(value, bool):
        return "boolean", value
    if isinstance(value, datetime):
        return (
            ("date", value.date().isoformat())
            if is_datetime(number_format.lower()) == "date"
            else ("datetime", value.isoformat())
        )
    if isinstance(value, (date, time)):
        return type(value).__name__, value.isoformat()
    if isinstance(value, timedelta):
        return "duration_seconds", value.total_seconds()
    if isinstance(value, int) and abs(value) > 9_007_199_254_740_991:
        return "integer_decimal", str(value)
    if isinstance(value, (int, float)) and math.isfinite(value):
        return "number", value
    if isinstance(value, str):
        return "string", value
    raise _DocumentError("malformed")


def _sheet_entries(sheet, rect: tuple[int, int, int, int] | None) -> Iterator[dict]:
    min_col, min_row, max_col, max_row = rect or (1, 1, 16_384, 1_048_576)
    anchors = {}
    for address, (left, top, right, bottom) in _sheet_merges(sheet):
        if left <= max_col and right >= min_col and top <= max_row and bottom >= min_row:
            anchors[(top, left)] = address
    with_formula = _sheet_rows(sheet, data_only=False)
    with_cache = _sheet_rows(sheet, data_only=True)
    try:
        for (row, cells), (_, cached_cells) in zip(with_formula, with_cache, strict=True):
            if row > max_row:
                break
            cached = {cell["column"]: cell for cell in cached_cells}
            for cell in cells:
                column = cell["column"]
                merged = anchors.pop((row, column), None)
                if not merged and not (min_row <= row and min_col <= column <= max_col):
                    continue
                if not 1 <= row <= 1_048_576 or not 1 <= column <= 16_384:
                    raise _DocumentError("malformed")
                if cell["value"] is None and not merged:
                    continue
                address = f"{get_column_letter(column)}{row}"
                position = {"format": "xlsx", "sheet": sheet.title, "cell": address}
                if merged:
                    position["mergedRange"] = merged
                number_format = ReadOnlyCell(
                    sheet, row, column, None, style_id=cell["style_id"]
                ).number_format
                fragment = {"kind": "cell", "method": "native", "locator": position}
                if cell["data_type"] == "f":
                    cached_cell = cached[column]
                    cached_type, cached_value = _cell_value(
                        cached_cell["value"], cached_cell["data_type"], number_format
                    )
                    formula = cell["value"]
                    fragment.update(
                        valueType="formula",
                        formula=formula
                        if isinstance(formula, str)
                        else getattr(formula, "text", None),
                        cacheStatus="missing" if cached_type == "blank" else "stored",
                        cachedValueType=cached_type,
                        cachedValue=cached_value,
                    )
                    value = cached_value
                else:
                    value_type, value = _cell_value(cell["value"], cell["data_type"], number_format)
                    fragment.update(valueType=value_type, value=value)
                if (
                    type(value) in (int, float)
                    and value == int(value)
                    and re.fullmatch(r"0{1,32}", number_format)
                ):
                    sign = "-" if value < 0 else ""
                    fragment["displayValue"] = sign + str(abs(int(value))).zfill(len(number_format))
                yield from _fragments(fragment)
        for (row, column), address in anchors.items():
            position = {
                "format": "xlsx",
                "sheet": sheet.title,
                "cell": f"{get_column_letter(column)}{row}",
                "mergedRange": address,
            }
            yield {
                "kind": "cell",
                "method": "native",
                "locator": position,
                "valueType": "blank",
                "value": None,
            }
    finally:
        with_formula.close()
        with_cache.close()


def _xlsx_entries(data: bytes, locator: dict, inspect: bool, issues: list[dict]) -> Iterator[dict]:
    workbook = load_workbook(BytesIO(data), read_only=True, data_only=False, keep_links=False)
    try:
        visible = [sheet for sheet in workbook.worksheets if sheet.sheet_state == "visible"]
        if not locator and len(visible) != len(workbook.sheetnames):
            _add_issue(issues, "non_visible_or_non_worksheet_content_unread")
        if inspect:
            for sheet in visible:
                yield {
                    "kind": "worksheet",
                    "sheet": sheet.title,
                    "locator": {"format": "xlsx", "sheet": sheet.title},
                }
            return
        rect = None
        if locator:
            requested = locator.get("sheet")
            visible = [sheet for sheet in visible if sheet.title == requested]
            if not visible:
                raise _DocumentError("invalid_locator")
            if "range" in locator:
                rect = _sheet_range(locator["range"])
        for sheet in visible:
            yield from _sheet_entries(sheet, rect)
    finally:
        workbook.close()


def _document_result(
    data: bytes, filename: str, locator: dict | None, offset: int, *, inspect: bool
) -> dict:
    format_name = PurePosixPath(filename.replace("\\", "/")).suffix.lower().lstrip(".")
    source_format = format_name
    try:
        if format_name not in _FORMATS:
            raise _DocumentError("unsupported_format")
        if not data:
            raise _DocumentError("malformed")
        if len(data) > MAX_FILE_BYTES:
            raise _DocumentError("limit_exceeded")
        if format_name == "doc":
            data = _convert_doc(data)
            format_name = "docx"
        allowed = {
            "pdf": {"format", "fromPage", "toPage"},
            "pptx": {"format"},
            "docx": {"format", "fromBlock", "toBlock", "row", "column"},
            "xlsx": {"format", "sheet", "range"},
            "xls": {"format", "sheet", "range"},
            "md": {"format", "fromLine", "toLine"},
            "markdown": {"format", "fromLine", "toLine"},
            "txt": {"format", "fromLine", "toLine"},
            "csv": {"format", "fromRow", "toRow"},
            "tsv": {"format", "fromRow", "toRow"},
        }[format_name]
        if source_format == "doc" and isinstance(locator, dict) and locator.get("format") == "doc":
            locator = {**locator, "format": "docx"}
        if (
            type(offset) is not int
            or offset < 0
            or (
                locator is not None
                and (
                    not isinstance(locator, dict)
                    or locator.get("format") != format_name
                    or not locator.keys() <= allowed
                )
            )
        ):
            raise _DocumentError("invalid_locator")
        locator = locator or {}
        for start, end in (("fromLine", "toLine"), ("fromRow", "toRow")):
            if any(key in locator and not _positive(locator[key]) for key in (start, end)):
                raise _DocumentError("invalid_locator")
            if start in locator and end in locator and locator[start] > locator[end]:
                raise _DocumentError("invalid_locator")
        issues: list[dict] = []
        if format_name == "pptx":
            from app.services.memory_review_documents import _presentation_fragments
            entries = _presentation_fragments(data)
        elif format_name == "xls":
            if locator:
                if not isinstance(locator.get("sheet"), str) or not locator["sheet"].strip():
                    raise _DocumentError("invalid_locator")
                if "range" in locator:
                    _sheet_range(locator["range"])
            entries = _chunk_entries(xls_entries(data, locator, inspect, issues))
        elif format_name in TEXT_FORMATS:
            entries = _chunk_entries(text_entries(data, format_name, locator, inspect, issues))
        elif format_name == "pdf":
            entries = _pdf_entries(data, locator, inspect, issues)
        else:
            names = _check_package(data, format_name)
            if format_name == "docx":
                entries = _docx_entries(data, names, locator, inspect, issues)
            else:
                if any(
                    name.startswith(("xl/drawings/", "xl/media/", "xl/embeddings/"))
                    for name in names
                ):
                    _add_issue(issues, "image_or_object_unread")
                entries = _xlsx_entries(data, locator, inspect, issues)
        try:
            result = _page_result(
                format_name, "sections" if inspect else "fragments", entries, issues, offset
            )
            if source_format == "doc":
                result["format"] = "doc"
                for item in result.get("sections", []) + result.get("fragments", []):
                    if isinstance(item.get("locator"), dict) and item["locator"].get("format") == "docx":
                        item["locator"]["format"] = "doc"
            return result
        finally:
            entries.close()
    except _DocumentError as error:
        status = error.status
    except (
        BadZipFile,
        InvalidFileException,
        XMLSyntaxError,
        ParseError,
        PackageNotFoundError,
        pymupdf.FileDataError,
        ValueError,
        IndexError,
        KeyError,
        RuntimeError,
        OverflowError,
        OSError,
        csv.Error,
    ):
        status = "malformed"
    return {
        "status": status,
        "format": source_format if source_format in _FORMATS else None,
        "parserVersion": PARSER_VERSION,
        "coverage": "partial",
    }


def _chunk_entries(entries):
    try:
        for entry in entries:
            yield from _fragments(entry)
    finally:
        entries.close()


def inspect_attachment(data: bytes, filename: str, *, offset: int = 0) -> dict:
    """Identify a supported attachment and return available document locations."""
    return _document_result(data, filename, None, offset, inspect=True)


def read_attachment(
    data: bytes, filename: str, locator: dict | None = None, *, offset: int = 0
) -> dict:
    """Read one bounded batch of complete, located evidence fragments."""
    return _document_result(data, filename, locator, offset, inspect=False)
