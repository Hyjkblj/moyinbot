"""Bounded DOCX/PDF/Excel extraction with stable evidence blocks and no external fetches."""
import hashlib
from datetime import date, datetime, time
from io import BytesIO
from pathlib import PurePosixPath
from typing import Any
from zipfile import BadZipFile, ZipFile

MAX_BYTES = 50 * 1024 * 1024
MAX_CHARS = 100_000
MAX_PAGES = 500
DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
XLS_MIME = "application/vnd.ms-excel"
_OLE_MAGIC = bytes.fromhex("D0CF11E0A1B11AE1")


def _excel_value(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    return str(value)


def _excel_row_text(sheet_name: str, row_number: int, cells: list[tuple[str, str]]) -> str:
    return " | ".join(
        [f"工作表：{sheet_name}", f"第 {row_number} 行"]
        + [f"{coordinate}={value}" for coordinate, value in cells]
    )


def _excel_cell_text(entry: dict) -> str:
    if entry.get("valueType") == "formula":
        formula = entry.get("formula")
        cached = entry.get("cachedValue")
        if formula:
            rendered = str(formula)
            if cached is not None:
                rendered += f"（缓存值：{_excel_value(cached)}）"
            return rendered
        return "公式单元格（未执行公式）"
    value = entry.get("displayValue", entry.get("value"))
    return _excel_value(value)


def _append_excel_rows(entries, issues: list[dict], append) -> None:
    from openpyxl.utils.cell import coordinate_to_tuple

    active_row = None
    cells: list[tuple[str, str]] = []
    has_content = False

    def flush_row() -> None:
        nonlocal has_content
        if active_row is None or not cells:
            return
        sheet_name, row_number = active_row
        append(
            _excel_row_text(sheet_name, row_number, cells),
            "table",
            locator=f"工作表 {sheet_name} 第 {row_number} 行",
        )
        has_content = True

    try:
        for entry in entries:
            locator = entry.get("locator", {})
            sheet_name = locator.get("sheet")
            address = locator.get("cell")
            if not isinstance(sheet_name, str) or not isinstance(address, str):
                continue
            row_number, _ = coordinate_to_tuple(address)
            row_key = (sheet_name, row_number)
            if active_row is not None and active_row != row_key:
                flush_row()
                cells = []
            active_row = row_key
            value = _excel_cell_text(entry)
            if value:
                cells.append((address, value))
        flush_row()
    finally:
        entries.close()
    if issues and has_content:
        append(
            "工作簿包含未读取的隐藏工作表、图片或对象，部分内容可能缺失，请人工核对。",
            "image",
            locator="Excel 工作簿",
        )


def _append_xlsx_blocks(data: bytes, append) -> None:
    from app.services.memory_document_parser import _check_package, _xlsx_entries

    issues: list[dict] = []
    _check_package(data, "xlsx")
    entries = _xlsx_entries(data, {}, False, issues)
    _append_excel_rows(entries, issues, append)


def _append_xls_blocks(data: bytes, append) -> None:
    from app.services.memory_text_parser import xls_entries

    issues: list[dict] = []
    _append_excel_rows(xls_entries(data, {}, False, issues), issues, append)


def inspect_document(data, filename):
    if not data or len(data) > MAX_BYTES:
        raise ValueError("文档不能为空且不能超过 50 MB")
    suffix = PurePosixPath(filename.replace("\\", "/")).suffix.lower()
    if suffix == ".pdf" and data.startswith(b"%PDF-"):
        return "application/pdf"
    if suffix == ".xlsx" and data.startswith(b"PK"):
        from app.services.memory_document_parser import _check_package

        _check_package(data, "xlsx")
        return XLSX_MIME
    if suffix in {".xlsx", ".xls"} and data.startswith(_OLE_MAGIC):
        if "EncryptedPackage".encode("utf-16-le") in data:
            raise ValueError("Excel 文档已加密，请解除密码后上传")
        if suffix == ".xls":
            return XLS_MIME
        raise ValueError("文件格式与 Excel 扩展名不匹配")
    if suffix != ".docx" or not data.startswith(b"PK"):
        raise ValueError("仅支持真实的 DOCX、PDF 或 Excel 文档")
    try:
        with ZipFile(BytesIO(data)) as archive:
            infos = archive.infolist()
            if len(infos) > 10000 or sum(i.file_size for i in infos) > 500 * 1024 * 1024:
                raise ValueError("DOCX 解包大小或文件数量超限")
            names = {i.filename for i in infos}
            if "word/document.xml" not in names or "[Content_Types].xml" not in names:
                raise ValueError("文件不是有效的 Word DOCX")
            for item in infos:
                parts = PurePosixPath(item.filename).parts
                if item.filename.startswith(("/", "\\")) or ".." in parts or item.flag_bits & 1:
                    raise ValueError("DOCX 包含不安全的路径或加密内容")
                if "vbaproject" in item.filename.lower():
                    raise ValueError("不支持含宏的 Word 文档")
                if item.filename.endswith((".xml", ".rels")):
                    xml = archive.read(item).upper()
                    if b"<!DOCTYPE" in xml or b"<!ENTITY" in xml:
                        raise ValueError("DOCX 包含不受支持的外部实体")
    except BadZipFile:
        raise ValueError("DOCX 压缩包已损坏") from None
    return DOCX_MIME


def parse_document(data, document, *, ocr_budget=None):
    mime = inspect_document(data, document["fileName"])
    blocks, total = [], 0

    def append(text, kind, page=None, locator=None, bbox=None, method="text", confidence=None):
        nonlocal total
        text = text.strip()
        if not text:
            return
        total += len(text)
        if total > MAX_CHARS:
            raise ValueError("文档文本超过 100000 字符，请拆分后导入；不会静默截断")
        blocks.append({"blockId": document["documentId"] + "-b" + str(len(blocks) + 1),
                       "documentId": document["documentId"], "type": kind, "text": text,
                       "page": page, "locator": locator, "bbox": bbox,
                       "order": len(blocks), "textHash": hashlib.sha256(text.encode()).hexdigest()})
        blocks[-1]["extractionMethod"] = method
        if confidence is not None:
            blocks[-1]["confidence"] = confidence

    if mime == "application/pdf":
        import fitz
        try:
            with fitz.open(stream=data, filetype="pdf") as pdf:
                if pdf.needs_pass:
                    raise ValueError("PDF 已加密，请解除密码后上传")
                if len(pdf) > MAX_PAGES:
                    raise ValueError("PDF 超过 500 页，请拆分后上传")
                for page_no, page in enumerate(pdf, 1):
                    text = page.get_text().strip()
                    native = [block for block in page.get_text("blocks", sort=True) if block[6] == 0]
                    images = page.get_image_info()
                    area = max(1, page.rect.width * page.rect.height)
                    image_area = sum(max(0, (fitz.Rect(image["bbox"]) & page.rect).get_area()) for image in images)
                    # A short cover/title is valid text. Large raster regions and outlined
                    # text need OCR even when another part of the page has selectable text.
                    needs_ocr = bool(images and (not text or image_area / area >= .2))
                    if not text and page.get_drawings():
                        needs_ocr = True
                    if needs_ocr:
                        if ocr_budget is None:
                            from app.services.document_ocr import OcrBudget
                            ocr_budget = OcrBudget()
                        rows = ocr_budget.recognize(page, page_no)
                        evidence = [(list(block[:4]), block[4], "text", None) for block in native]
                        for row in rows:
                            box = fitz.Rect(row["bbox"])
                            # Keep the exact digital text; OCR only supplies missing regions.
                            if any((box & fitz.Rect(block[:4])).get_area() > box.get_area() * .5
                                   for block in native):
                                continue
                            evidence.append((row["bbox"], row["text"], "ocr", row["confidence"]))
                        for box, content, method, confidence in sorted(evidence, key=lambda item: (item[0][1], item[0][0])):
                            append(content, "paragraph", page_no, bbox=box, method=method, confidence=confidence)
                        continue
                    for block in native:
                        append(block[4], "paragraph", page_no, bbox=list(block[:4]))
                    if images:
                        append("本页包含图片，图片内容未识别，需要人工核对。", "image", page_no)
        except ValueError:
            raise
        except Exception as exc:
            raise ValueError("PDF 解析失败，请检查文件是否损坏") from exc
    elif mime == XLSX_MIME:
        _append_xlsx_blocks(data, append)
    elif mime == XLS_MIME:
        _append_xls_blocks(data, append)
    else:
        from docx import Document
        from docx.table import Table
        from docx.text.paragraph import Paragraph
        try:
            word = Document(BytesIO(data))
            for position, element in enumerate(word.element.body, 1):
                if element.tag.endswith("}p"):
                    paragraph = Paragraph(element, word)
                    kind = "title" if paragraph.style and paragraph.style.name.startswith("Heading") else "paragraph"
                    append(paragraph.text, kind, locator=f"正文块 {position}")
                    if any(child.tag.endswith("}drawing") or child.tag.endswith("}pict") for child in element.iter()):
                        append("本块包含图片，图片内容未识别，需要人工核对。", "image", locator=f"正文块 {position}")
                elif element.tag.endswith("}tbl"):
                    table = Table(element, word)
                    for row_no, row in enumerate(table.rows, 1):
                        append(" | ".join(cell.text for cell in row.cells), "table",
                               locator=f"表格块 {position} 第 {row_no} 行")
                        if any(child.tag.endswith("}drawing") or child.tag.endswith("}pict") for child in row._tr.iter()):
                            append("本行包含图片，图片内容未识别，需要人工核对。", "image",
                                   locator=f"表格块 {position} 第 {row_no} 行")
        except ValueError:
            raise
        except Exception as exc:
            raise ValueError("DOCX 解析失败，请重新保存文件后上传") from exc
    if not blocks:
        raise ValueError("未提取到正文，请检查是否为空白文档或上传更清晰的扫描件")
    # DOCX page numbers are layout-dependent; never invent a page number.
    return blocks
