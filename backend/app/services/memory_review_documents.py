"""Complete, bounded document observations for the versioned review adapter."""
import re
from io import BytesIO
from openpyxl.utils.cell import coordinate_to_tuple

from app.services.memory_document_parser import (
    MAX_FILE_BYTES, _check_package, _fragments, read_attachment,
)

MAX_OBSERVATIONS = 2000
MAX_DOCUMENT_TEXT = 1_000_000


def check_document_identity(
    observations: list[dict], student_name: str, student_no: str,
    fields: list[str] | None = None,
) -> dict[str, object]:
    """Check only explicit name/student-number labels in extracted evidence.

    Free text is deliberately ignored.  Identity values are account metadata,
    not memory candidates, so this result is consumed by the audit gate only.
    """
    requested = fields or ["studentNo", "name"]
    labels = {
        "name": "姓名", "studentNo": "学号",
        "userName": "用户姓名", "userNumber": "用户编号",
    }
    aliases = {
        "name": {"姓名", "name"}, "studentNo": {"学号", "studentno"},
        "userName": {"用户姓名", "username", "姓名"},
        "userNumber": {"用户编号", "usernumber", "工号", "编号"},
    }
    expected = {
        "name": str(student_name).strip(), "studentNo": str(student_no).strip(),
        "userName": str(student_name).strip(), "userNumber": str(student_no).strip(),
    }
    checks: list[dict[str, object]] = []
    found: set[str] = set()
    for item in observations:
        label = str(item.get("label") or "").strip().casefold()
        field = next((key for key in requested if label in {item.casefold() for item in aliases[key]}), None)
        if field is None or field in found:
            continue
        found.add(field)
        observed = str(item.get("value") or "").strip()
        status = "matched" if observed.casefold() == expected[field].casefold() else "mismatch"
        checks.append({
            "field": labels[field], "status": status, "expected": expected[field],
            "observed": observed, "locator": item.get("locator", {}),
        })
    missing = [labels[field] for field in requested if field not in found]
    if any(item["status"] == "mismatch" for item in checks):
        status = "mismatch"
    elif missing:
        status = "missing"
    else:
        status = "matched"
    return {"status": status, "checks": checks, "missingFields": missing}


def _presentation_fragments(data):
    from pptx import Presentation
    from pptx.enum.shapes import MSO_SHAPE_TYPE

    names = _check_package(data, "pptx")
    if any(name.startswith(("ppt/embeddings/", "ppt/charts/", "ppt/diagrams/", "ppt/media/")) for name in names):
        raise ValueError("Presentation contains unread objects")
    deck = Presentation(BytesIO(data))
    if len(deck.slides) > 300:
        raise ValueError("Too many presentation slides")

    def shapes(items, page, prefix=()):
        for shape in items:
            path = (*prefix, shape.shape_id)
            locator = {"format": "pptx", "page": page, "shape": list(path)}
            if shape.shape_type == MSO_SHAPE_TYPE.GROUP:
                yield from shapes(shape.shapes, page, path)
            elif shape.has_table:
                for row, cells in enumerate(shape.table.rows, 1):
                    for column, cell in enumerate(cells.cells, 1):
                        if cell.is_spanned or not cell.text.strip():
                            continue
                        yield from _fragments({"text": cell.text, "kind": "cell",
                            "locator": {**locator, "row": row, "column": column}})
            elif shape.has_text_frame:
                for block, paragraph in enumerate(shape.text_frame.paragraphs, 1):
                    if paragraph.text.strip():
                        yield from _fragments({"text": paragraph.text, "kind": "paragraph",
                            "locator": {**locator, "block": block}})
            else:
                raise ValueError("Presentation contains images or unread objects")

    for page, slide in enumerate(deck.slides, 1):
        if slide.has_notes_slide and slide.notes_slide.notes_text_frame.text.strip():
            raise ValueError("Presentation contains unread notes")
        yield from shapes(slide.shapes, page)


def document_fragments(data, filename):
    """Pagination is consumed fully; unread content never becomes 'no history'."""
    if not data or len(data) > MAX_FILE_BYTES:
        raise ValueError("Document exceeds review size budget")
    entries = _read_pages(data, filename)
    result, text_size = [], 0
    for entry in entries:
        if entry.get("valueType") in {"formula", "error"}:
            raise ValueError("Document contains unverified formula or error")
        value = entry.get("displayValue", entry.get("value", entry.get("text")))
        if value is None or (isinstance(value, str) and not value.strip()):
            continue
        text_size += len(str(value))
        if len(result) >= MAX_OBSERVATIONS or text_size > MAX_DOCUMENT_TEXT:
            raise ValueError("Document exceeds observation budget")
        result.append({**entry, "reviewValue": value})
    if not result:
        raise ValueError("Document has no readable evidence")
    return result


def _read_pages(data, filename):
    offset = 0
    while True:
        page = read_attachment(data, filename, offset=offset)
        if page["status"] != "ok" or page.get("issues"):
            raise ValueError("Document evidence is incomplete")
        yield from page.get("fragments", [])
        following = page.get("nextOffset")
        if following is None:
            if page["coverage"] != "complete":
                raise ValueError("Document evidence is incomplete")
            return
        if type(following) is not int or following <= offset:
            raise ValueError("Document pagination did not advance")
        offset = following


def document_observations(data, filename, file_ref, checksum):
    from app.services.memory_submission_projection import _observation, _attach_business_entities

    fragments = document_fragments(data, filename)
    positions = {}
    for entry in fragments:
        loc = entry["locator"]
        if loc.get("format") == "xls" and loc.get("cell"):
            loc["row"], loc["column"] = coordinate_to_tuple(loc["cell"])
        scope = (loc.get("format"), loc.get("sheet"), loc.get("page"), loc.get("block"), str(loc.get("shape")))
        if "row" in loc and "column" in loc:
            positions[(scope, loc["row"], loc["column"])] = entry["reviewValue"]
    observations = []
    for entry in fragments:
        loc, value = entry["locator"], entry["reviewValue"]
        scope = (loc.get("format"), loc.get("sheet"), loc.get("page"), loc.get("block"), str(loc.get("shape")))
        label = ""
        context = {"fileName": filename, "excerpt": str(value)[:1024]}
        if "row" in loc and "column" in loc:
            above = positions.get((scope, 1, loc["column"]))
            left = positions.get((scope, loc["row"], loc["column"] - 1))
            context.update(above=above, left=left)
            label = str(above or left or "")[:160] if loc["row"] > 1 else ""
        elif isinstance(value, str) and "textStart" not in loc:
            pair = re.fullmatch(r"\s*([^：:\n]{1,80})\s*[：:]\s*(\S[^\n]*)", value)
            if pair:
                label, value = pair[1].strip(), pair[2].strip()
        observations.append(_observation({**loc, "fileId": file_ref}, label, value, checksum, context))
    _attach_business_entities(observations, lambda item: (
        str({key: value for key, value in item["locator"].items()
             if key not in {"column", "cell", "textStart", "textEnd", "textField"}})
        if "row" in item["locator"] else None
    ))
    return observations
