"""Bounded DOCX/PDF extraction with stable evidence blocks and no external fetches."""
import hashlib
from io import BytesIO
from pathlib import PurePosixPath
from zipfile import BadZipFile, ZipFile

MAX_BYTES = 50 * 1024 * 1024
MAX_CHARS = 100_000
MAX_PAGES = 500
DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def inspect_document(data, filename):
    if not data or len(data) > MAX_BYTES:
        raise ValueError("文档不能为空且不能超过 50 MB")
    suffix = PurePosixPath(filename.replace("\\", "/")).suffix.lower()
    if suffix == ".pdf" and data.startswith(b"%PDF-"):
        return "application/pdf"
    if suffix != ".docx" or not data.startswith(b"PK"):
        raise ValueError("仅支持真实的 DOCX 或 PDF 文档")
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


def parse_document(data, document):
    mime = inspect_document(data, document["fileName"])
    blocks, total = [], 0

    def append(text, kind, page=None, locator=None, bbox=None):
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

    if mime == "application/pdf":
        import fitz
        try:
            with fitz.open(stream=data, filetype="pdf") as pdf:
                if pdf.needs_pass:
                    raise ValueError("PDF 已加密，请解除密码后上传")
                if len(pdf) > MAX_PAGES:
                    raise ValueError("PDF 超过 500 页，请拆分后上传")
                for page_no, page in enumerate(pdf, 1):
                    if len(page.get_text().strip()) < 30 and page.get_images(full=True):
                        raise ValueError(f"PDF 第 {page_no} 页包含扫描图片且文本不足，请先 OCR 后再导入")
                    for block in page.get_text("blocks", sort=True):
                        if block[6] == 0:
                            append(block[4], "paragraph", page_no, bbox=list(block[:4]))
                    if page.get_images(full=True):
                        append("本页包含图片，图片内容未识别，需要人工核对。", "image", page_no)
        except ValueError:
            raise
        except Exception as exc:
            raise ValueError("PDF 解析失败，请检查文件是否损坏") from exc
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
        raise ValueError("未提取到正文；扫描 PDF 需要先进行 OCR 后再导入")
    # DOCX page numbers are layout-dependent; never invent a page number.
    return blocks
