import io
import json
from datetime import date
from zipfile import ZipFile

import pymupdf
from docx import Document
from openpyxl import Workbook

from app.services import memory_document_parser as parser


def office_bytes(document):
    output = io.BytesIO()
    document.save(output)
    return output.getvalue()


def replace_zip_part(data, name, transform):
    output = io.BytesIO()
    with ZipFile(io.BytesIO(data)) as source, ZipFile(output, "w") as target:
        for item in source.infolist():
            content = source.read(item)
            target.writestr(item, transform(content) if item.filename == name else content)
    return output.getvalue()


def test_docx_keeps_body_order_and_reads_merged_cell_by_coordinates():
    word = Document()
    word.add_heading("Title", level=1)
    word.add_paragraph("Paragraph")
    table = word.add_table(rows=2, cols=3)
    table.cell(0, 0).merge(table.cell(1, 1)).text = "Merged"
    table.cell(0, 2).text = "Row one"
    table.cell(1, 2).text = "Row two"
    word.sections[0].header.paragraphs[0].text = "Header outside body"
    data = office_bytes(word)

    inspected = parser.inspect_attachment(data, "evidence.docx")
    assert inspected["status"] == "ok"
    assert inspected["format"] == "docx"
    assert inspected["coverage"] == "partial"
    assert inspected["sections"][0]["title"] == "Title"

    fragments = parser.read_attachment(data, "evidence.docx")["fragments"]
    assert [fragment["text"] for fragment in fragments] == [
        "Title",
        "Paragraph",
        "Merged",
        "Row one",
        "Row two",
    ]
    selected = parser.read_attachment(
        data,
        "evidence.docx",
        {
            "format": "docx",
            "fromBlock": 3,
            "row": 2,
            "column": 2,
        },
    )
    assert [fragment["text"] for fragment in selected["fragments"]] == ["Merged"]
    assert selected["fragments"][0]["locator"] == {
        "format": "docx",
        "block": 3,
        "row": 1,
        "column": 1,
        "toRow": 2,
        "toColumn": 2,
    }


def test_xlsx_retains_types_formula_caches_and_merge_anchors():
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Evidence"
    sheet.append(["00123", 123, date(2026, 11, 28), True, "=1+1", "=2+2"])
    sheet["B1"].number_format = "00000"
    sheet.merge_cells("A2:B3")
    sheet["A2"] = "Merged"
    workbook.create_sheet("Private").sheet_state = "veryHidden"
    data = replace_zip_part(
        office_bytes(workbook),
        "xl/worksheets/sheet1.xml",
        lambda xml: (xml.replace(b"<f>1+1</f><v></v>", b"<f>1+1</f><v>2</v>")),
    )

    inspected = parser.inspect_attachment(data, "evidence.xlsx")
    assert [part["sheet"] for part in inspected["sections"]] == ["Evidence"]
    assert inspected["coverage"] == "partial"
    response = parser.read_attachment(
        data,
        "evidence.xlsx",
        {
            "format": "xlsx",
            "sheet": "Evidence",
            "range": "A1:F3",
        },
    )
    cells = {part["locator"]["cell"]: part for part in response["fragments"]}
    assert cells["A1"]["value"] == "00123"
    assert cells["B1"]["value"] == 123 and cells["B1"]["displayValue"] == "00123"
    assert cells["C1"]["valueType"] == "date" and cells["C1"]["value"] == "2026-11-28"
    assert cells["D1"]["value"] is True
    assert cells["E1"]["formula"] == "=1+1" and cells["E1"]["cachedValue"] == 2
    assert cells["E1"]["cacheStatus"] == "stored" and cells["F1"]["cacheStatus"] == "missing"
    assert cells["A2"]["locator"]["mergedRange"] == "A2:B3"
    selected = parser.read_attachment(
        data,
        "evidence.xlsx",
        {
            "format": "xlsx",
            "sheet": "Evidence",
            "range": "B3",
        },
    )
    assert selected["coverage"] == "complete"
    assert [part["locator"]["cell"] for part in selected["fragments"]] == ["A2"]
    assert (
        parser.read_attachment(
            data,
            "evidence.xlsx",
            {
                "format": "xlsx",
                "sheet": "Private",
            },
        )["status"]
        == "invalid_locator"
    )


def test_pdf_marks_scanned_pages_and_preserves_native_evidence():
    with pymupdf.open() as pdf:
        page = pdf.new_page()
        page.insert_text((20, 30), "Native text")
        raster = page.get_pixmap(matrix=pymupdf.Matrix(0.4, 0.4))
        scan = pdf.new_page()
        scan.insert_image(scan.rect, pixmap=raster)
        pdf.new_page()
        data = pdf.tobytes()

    response = parser.read_attachment(data, "evidence.pdf")
    assert response["status"] == "ok" and response["coverage"] == "partial"
    assert response["issues"] == [{"code": "ocr_required", "locator": {"format": "pdf", "page": 2}}]
    (part,) = response["fragments"]
    assert part["text"].strip() == "Native text"
    assert part["locator"]["page"] == 1 and len(part["locator"]["bbox"]) == 4
    assert (
        parser.read_attachment(data, "evidence.pdf", {"format": "pdf", "fromPage": 2})["status"]
        == "ocr_required"
    )
    assert (
        parser.read_attachment(data, "evidence.pdf", {"format": "pdf", "fromPage": 3})["coverage"]
        == "complete"
    )


def test_pagination_reassembles_long_docx_text_and_returns_bounded_json():
    text = '编号\\"\n' * 14_800
    word = Document()
    word.add_paragraph(text)
    data = office_bytes(word)
    pieces = []
    offset = 0
    while True:
        response = parser.read_attachment(data, "long.docx", offset=offset)
        assert (
            len(json.dumps(response, ensure_ascii=False, separators=(",", ":")).encode())
            <= 28 * 1024
        )
        assert response["status"] == "ok"
        for part in response["fragments"]:
            assert part["locator"]["textStart"] == sum(map(len, pieces))
            pieces.append(part["text"])
        if "nextOffset" not in response:
            assert response["coverage"] == "complete"
            break
        assert response["coverage"] == "partial"
        assert response["nextOffset"] > offset
        offset = response["nextOffset"]
    assert offset > 0 and "".join(pieces) == text


def test_invalid_and_encrypted_files_are_classified_without_parsing():
    assert parser.inspect_attachment(b"unknown", "unknown.bin")["status"] == "unsupported_format"
    assert parser.inspect_attachment(b"unknown", "legacy.xls")["status"] == "malformed"
    assert parser.inspect_attachment(b"unknown", "legacy.doc")["status"] == "malformed"
    assert parser.inspect_attachment(b"not pdf", "renamed.pdf")["status"] == "malformed"
    with pymupdf.open() as pdf:
        pdf.new_page()
        encrypted = pdf.tobytes(
            encryption=pymupdf.PDF_ENCRYPT_AES_128,
            user_pw="secret",
            owner_pw="owner",
        )
    assert parser.inspect_attachment(encrypted, "locked.pdf")["status"] == "encrypted"
    docx = office_bytes(Document())
    unsafe = replace_zip_part(docx, "word/document.xml", lambda xml: b"<!DOCTYPE x>" + xml)
    assert parser.inspect_attachment(unsafe, "unsafe.docx")["status"] == "malformed"


def test_legacy_doc_requires_real_ole_file_and_converter(monkeypatch):
    monkeypatch.setattr(parser.shutil, "which", lambda _name: None)
    assert parser.inspect_attachment(b"not a Word binary", "legacy.doc")["status"] == "malformed"
    legacy = bytes.fromhex("D0CF11E0A1B11AE1") + b"legacy-word-content"
    result = parser.inspect_attachment(legacy, "legacy.doc")
    assert result["status"] == "unsupported_format"
    assert result["format"] == "doc"
    encrypted = legacy + b"EncryptionInfo".decode().encode("utf-16-le")
    encrypted += b"EncryptedPackage".decode().encode("utf-16-le")
    assert parser.inspect_attachment(encrypted, "locked.doc")["status"] == "encrypted"


def test_legacy_doc_conversion_keeps_public_format_and_locators(monkeypatch):
    word = Document()
    word.add_heading("Legacy title", level=1)
    word.add_paragraph("Legacy body")
    converted = office_bytes(word)
    monkeypatch.setattr(parser, "_convert_doc", lambda _data: converted)
    inspected = parser.inspect_attachment(bytes.fromhex("D0CF11E0A1B11AE1") + b"doc", "legacy.doc")
    assert inspected["status"] == "ok" and inspected["format"] == "doc"
    assert inspected["sections"][0]["locator"]["format"] == "doc"
    response = parser.read_attachment(
        bytes.fromhex("D0CF11E0A1B11AE1") + b"doc",
        "legacy.doc",
        {"format": "doc", "fromBlock": 1, "toBlock": 1},
    )
    assert response["status"] == "ok" and response["format"] == "doc"
    assert response["fragments"][0]["locator"]["format"] == "doc"
