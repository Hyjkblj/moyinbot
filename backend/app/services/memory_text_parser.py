"""Bounded plain-text and legacy spreadsheet readers; no code or formulas run."""
import csv
import re
import struct
from io import StringIO

from openpyxl.utils.cell import get_column_letter, range_boundaries

FORMATS = frozenset({"md", "markdown", "txt", "csv", "tsv", "xls"})
MAX_ROWS = 100_000
MAX_CELLS = 200_000


def _decode(data):
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        text = data.decode("utf-16", errors="strict")
    else:
        try:
            text = data.decode("utf-8-sig", errors="strict")
        except UnicodeDecodeError:
            text = data.decode("gb18030", errors="strict")
    if "\0" in text or any(ord(char) < 32 and char not in "\r\n\t" for char in text):
        raise ValueError("Invalid text encoding")
    return text


def text_entries(data, format_name, locator, inspect, issues):
    text = _decode(data)
    if format_name in {"csv", "tsv"}:
        reader = csv.reader(StringIO(text, newline=""), delimiter="," if format_name == "csv" else "\t")
        start, end = locator.get("fromRow", 1), locator.get("toRow", MAX_ROWS)
        cells = 0
        for row_no, row in enumerate(reader, 1):
            if row_no > MAX_ROWS:
                issues.append({"code": "row_limit"})
                break
            cells += len(row)
            if cells > MAX_CELLS:
                issues.append({"code": "cell_limit"})
                break
            if not start <= row_no <= end:
                continue
            if inspect:
                yield {"kind": "record", "row": row_no, "columns": len(row),
                       "locator": {"format": format_name, "fromRow": row_no, "toRow": row_no}}
            else:
                for column, value in enumerate(row, 1):
                    if value:
                        yield {"kind": "cell", "value": value, "valueType": "text",
                               "locator": {"format": format_name, "row": row_no, "column": column}}
        return
    lines = text.splitlines()
    start, end = locator.get("fromLine", 1), locator.get("toLine", len(lines))
    code_fence = None
    for line_no, line in enumerate(lines, 1):
        fence = re.match(r"^\s*(`{3,}|~{3,})", line) if format_name != "txt" else None
        kind = "code" if code_fence or fence else "text"
        if fence:
            marker = fence.group(1)
            if code_fence is None:
                code_fence = (marker[0], len(marker))
            elif marker[0] == code_fence[0] and len(marker) >= code_fence[1] and not line[fence.end():].strip():
                code_fence = None
        elif format_name != "txt" and code_fence is None:
            if re.match(r"^\s{0,3}#{1,6}\s", line):
                kind = "heading"
            elif line.lstrip().startswith(">"):
                kind = "quote"
            elif line.startswith(("    ", "\t")):
                kind = "code"
        if start <= line_no <= end and line.strip():
            entry = {"kind": kind, "locator": {"format": format_name, "line": line_no}}
            if not inspect:
                entry["text"] = line
            yield entry


def xls_entries(data, locator, inspect, issues):
    import xlrd

    try:
        book = xlrd.open_workbook(file_contents=data, on_demand=True, formatting_info=True, logfile=StringIO())
        from xlrd.compdoc import CompDoc
        compound = CompDoc(data, logfile=StringIO())
        stream = compound.get_named_stream("Workbook") or compound.get_named_stream("Book")
        formulas = _xls_formulas(stream)
    except Exception as error:
        raise ValueError("Malformed XLS") from error
    try:
        if book.nsheets > 100:
            raise ValueError("Too many sheets")
        found = False
        for sheet_index, sheet in enumerate(book.sheets()):
            if sheet.visibility:
                issues.append({"code": "hidden_sheet_unread"})
                continue
            if locator.get("sheet") and locator["sheet"] != sheet.name:
                continue
            found = True
            if inspect:
                yield {"kind": "worksheet", "sheet": sheet.name,
                       "locator": {"format": "xls", "sheet": sheet.name}}
                continue
            if sheet.nrows > MAX_ROWS or sheet.nrows * sheet.ncols > MAX_CELLS:
                issues.append({"code": "cell_limit"})
                continue
            bounds = range_boundaries(locator["range"].upper()) if locator.get("range") else None
            for row in range(sheet.nrows):
                for column in range(sheet.ncols):
                    if bounds and not (bounds[0] <= column + 1 <= bounds[2] and bounds[1] <= row + 1 <= bounds[3]):
                        continue
                    cell = sheet.cell(row, column)
                    if cell.ctype in {xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK}:
                        continue
                    value = cell.value
                    kind = "text"
                    if (sheet_index, row, column) in formulas:
                        yield {"kind": "cell", "valueType": "formula", "cacheStatus": "stored",
                               "locator": {"format": "xls", "sheet": sheet.name,
                                           "cell": f"{get_column_letter(column + 1)}{row + 1}"}}
                        continue
                    if cell.ctype == xlrd.XL_CELL_ERROR:
                        issues.append({"code": "error_cell"})
                        continue
                    if cell.ctype == xlrd.XL_CELL_DATE:
                        value = xlrd.xldate.xldate_as_datetime(value, book.datemode).isoformat()
                        kind = "date"
                    elif cell.ctype == xlrd.XL_CELL_BOOLEAN:
                        value, kind = bool(value), "boolean"
                    elif cell.ctype == xlrd.XL_CELL_NUMBER:
                        kind = "number"
                        xf = book.xf_list[cell.xf_index]
                        fmt = book.format_map.get(xf.format_key)
                        if fmt and re.fullmatch(r"0+", fmt.format_str) and float(value).is_integer():
                            value = ("-" if value < 0 else "") + str(abs(int(value))).zfill(len(fmt.format_str))
                            kind = "identifier"
                    yield {"kind": "cell", "value": value, "valueType": kind,
                           "locator": {"format": "xls", "sheet": sheet.name,
                                       "cell": f"{get_column_letter(column + 1)}{row + 1}"}}
        if locator.get("sheet") and not found:
            raise ValueError("Unknown visible sheet")
    finally:
        book.release_resources()


def _xls_formulas(stream):
    """Locate BIFF formula records instead of trusting xlrd's cached cell values."""
    if not isinstance(stream, bytes):
        raise ValueError("Missing workbook stream")
    positions = []
    offset = 0
    while offset + 4 <= len(stream):
        code, length = struct.unpack_from("<HH", stream, offset)
        if offset + 4 + length > len(stream):
            raise ValueError("Truncated BIFF record")
        if code == 0x0085 and length >= 8 and stream[offset + 9] == 0:
            positions.append(struct.unpack_from("<I", stream, offset + 4)[0])
        offset += 4 + length
    found = set()
    for sheet, offset in enumerate(positions):
        while offset + 4 <= len(stream):
            code, length = struct.unpack_from("<HH", stream, offset)
            if offset + 4 + length > len(stream):
                raise ValueError("Truncated BIFF sheet")
            if code in {0x0006, 0x0206, 0x0406} and length >= 4:
                row, column = struct.unpack_from("<HH", stream, offset + 4)
                found.add((sheet, row, column))
            offset += 4 + length
            if code == 0x000A:
                break
    return found
