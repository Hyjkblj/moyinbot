"""Synthetic files only: no database, real uploads, models or memory writes."""
from io import BytesIO
from zipfile import BadZipFile

import pytest
from docx import Document
from openpyxl import Workbook

from app.core.config import settings
from app.domain.memory_consistency import compile_consistency, should_run_consistency, REVIEW_FILE_FORMATS
from app.services import memory_submission_projection as projection
from app.services.memory_review_documents import document_fragments, document_observations


def blob(document):
    output = BytesIO()
    document.save(output)
    return output.getvalue()


def test_versioned_admission(monkeypatch):
    monkeypatch.setattr(settings, "memory_consistency_v3_enabled", True)
    policy = compile_consistency({"kind": "file"})
    assert policy["documentAdapterVersion"] == 1
    files = [{"id": ext, "original_name": "test." + ext} for ext in REVIEW_FILE_FORMATS]
    assert len(should_run_consistency({"kind": "file"}, files)["admittedFileIds"]) == 1
    assert len(should_run_consistency({"kind": "file"}, files, adapter_version=1)["admittedFileIds"]) == len(files)
    monkeypatch.setattr(settings, "memory_consistency_v3_enabled", False)
    assert "documentAdapterVersion" not in compile_consistency({"kind": "file"})


@pytest.mark.parametrize("ext", ["txt", "md", "markdown", "csv", "tsv"])
def test_text_formats(ext):
    data = ("姓名,专业\n张三,软件工程" if ext == "csv" else
            "姓名\t专业\n张三\t软件工程" if ext == "tsv" else "姓名：张三\n专业：软件工程").encode()
    items = document_observations(data, "a." + ext, "file1", "hash")
    assert items
    assert all(item["locator"]["fileId"] == "file1" and item["sourceHash"] == "hash" for item in items)
    assert all(item["context"]["excerpt"] for item in items)


def test_docx_long_pagination_and_spans():
    document = Document()
    for index in range(53):
        document.add_paragraph("专业：软件工程" if index == 0 else "长文内容" * 320)
    items = document_observations(blob(document), "a.docx", "f", "h")
    assert max(item["locator"]["block"] for item in items) == 53
    assert any("textStart" in item["locator"] for item in items)
    assert len({item["observationRef"] for item in items}) == len(items)
    assert items[0]["label"] == "专业"
    assert items[0]["value"] == "软件工程"


def test_docx_table():
    doc = Document()
    table = doc.add_table(rows=2, cols=2)
    for cell, text in zip([*table.rows[0].cells, *table.rows[1].cells], ["姓名", "专业", "张三", "软件工程"]):
        cell.text = text
    items = document_observations(blob(doc), "a.docx", "f", "h")
    assert items[-1]["label"] == "专业"
    assert items[-1]["locator"]["row"] == 2


def test_unread_header_blocks():
    doc = Document()
    doc.add_paragraph("姓名：张三")
    doc.sections[0].header.paragraphs[0].text = "未读取的重要信息"
    with pytest.raises(ValueError):
        document_fragments(blob(doc), "a.docx")


def test_formula_and_bad_files_block():
    book = Workbook()
    book.active["A1"] = "=1+1"
    with pytest.raises(ValueError):
        document_fragments(blob(book), "a.xlsx")
    for name in ["a.docx", "a.pdf", "a.doc", "a.png", "a.pptx"]:
        with pytest.raises((ValueError, KeyError, BadZipFile)):
            document_fragments(b"not a document", name)


def test_pdf_native_and_image_block():
    import pymupdf
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), "Name: Student")
    items = document_observations(doc.tobytes(), "a.pdf", "f", "h")
    assert items[0]["locator"]["page"] == 1
    doc.close()
    from PIL import Image
    png = BytesIO()
    Image.new("RGB", (100, 100), "white").save(png, format="PNG")
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_image(page.rect, stream=png.getvalue())
    with pytest.raises(ValueError):
        document_fragments(doc.tobytes(), "a.pdf")
    doc.close()


def test_pptx_text_and_image_block():
    from pptx import Presentation
    from pptx.util import Inches
    deck = Presentation()
    slide = deck.slides.add_slide(deck.slide_layouts[6])
    box = slide.shapes.add_textbox(Inches(1), Inches(1), Inches(5), Inches(1))
    box.text = "Name: Student"
    items = document_observations(blob(deck), "a.pptx", "f", "h")
    assert items[0]["locator"]["page"] == 1
    from PIL import Image
    png = BytesIO()
    Image.new("RGB", (10, 10), "white").save(png, format="PNG")
    png.seek(0)
    slide.shapes.add_picture(png, Inches(1), Inches(3))
    with pytest.raises(ValueError):
        document_fragments(blob(deck), "a.pptx")


def test_project_cache_and_excluded_block(monkeypatch):
    calls = []
    monkeypatch.setattr(projection, "get_object_storage", lambda: object())
    monkeypatch.setattr(projection, "_verified_template", lambda *args: calls.append(1) or b"Name: Student")
    data = {"node": {"kind": "file"}, "policy": {"documentAdapterVersion": 1},
            "fingerprint": "h", "files": [{"id": "f", "original_name": "a.txt",
            "storage_key": "key", "size_bytes": 13, "sha256": "h"}]}
    cache = {}
    page = projection.project_submission(data, projection_cache=cache)
    assert page["coverage"] == "complete"
    projection.project_submission(data, projection_cache=cache)
    assert len(calls) == 1
    data["files"].append({"id": "unsupported", "original_name": "a.doc"})
    assert projection.project_submission(data)["coverage"] == "partial"

def test_legacy_xls_values_and_coordinates():
    import xlwt
    book = xlwt.Workbook()
    sheet = book.add_sheet("登记")
    for row, values in enumerate([["姓名", "专业"], ["张三", "软件工程"]]):
        for column, value in enumerate(values):
            sheet.write(row, column, value)
    items = document_observations(blob(book), "a.xls", "f", "h")
    assert items[-1]["label"] == "专业"
    assert items[-1]["locator"]["cell"] == "B2"
    assert items[-1]["locator"]["row"] == 2


def test_current_excerpt_reaches_conflict_receipt():
    from app.domain.memory_consistency_protocol import evaluate_pairs, pair_ref
    obs = {"observationRef": "o", "locator": {"format": "docx", "block": 2, "fileId": "f"},
           "label": "专业", "value": "软件工程", "context": {"excerpt": "专业：软件工程"}}
    group = {"targetRef": "g", "membersComplete": True, "candidates": [{"candidateRef": "c"}]}
    pages = [{"snapshotRef": "s", "alignments": [{"pairRef": pair_ref("g", "o"), "identity": "same_fact"}],
              "decisions": [{"pairRef": pair_ref("g", "o", "c"), "candidateRef": "c", "status": "incompatible"}]}]
    result = evaluate_pairs([group], [obs], pages, [], {"status": "complete"})
    assert result["outcome"] == "conflict"
    assert result["fieldResults"][0]["excerpt"] == "专业：软件工程"
    assert result["fieldResults"][0]["locator"]["block"] == 2
