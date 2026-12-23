"""Annotate a student copy by editing only the affected OOXML parts."""
from collections import defaultdict
from copy import deepcopy
from io import BytesIO
from pathlib import PurePosixPath
from zipfile import ZIP_DEFLATED, ZipFile

from lxml import etree
from openpyxl.comments.comment_sheet import CommentRecord, CommentSheet
from openpyxl.utils.cell import get_column_letter

from app.services.memory_fill_workbook import (
    _CONTENT_TYPES_NS, _DOC_REL_NS, _MAIN_NS, _PACKAGE_LIMIT, _PACKAGE_REL_NS,
    _XML_LIMIT, _ZIP_ENTRY_LIMIT, _read_package_parts, _relationships,
    _validate_archive, _validate_workbook,
)

AUDIT_LABELS = {
    "matched": "一致", "no_comparable": "无可比记忆", "unaligned": "未能对齐",
    "conflict": "待确认", "confirmed": "已确认",
}


def _tag(name):
    return f"{{{_MAIN_NS}}}{name}"


def _format_styles(styles):
    formats = styles.find(_tag("numFmts"))
    if formats is None:
        formats = etree.Element(_tag("numFmts"))
        styles.insert(0, formats)
    cell_formats = styles.find(_tag("cellXfs"))
    if cell_formats is None or not len(cell_formats):
        raise ValueError("Workbook styles missing")
    next_format = max((int(element.get("numFmtId")) for element in formats), default=163) + 1
    cache = {}

    def format_cell(cell, label):
        nonlocal next_format
        style_id = int(cell.get("s", "0"))
        key = (style_id, label)
        if key not in cache:
            etree.SubElement(formats, _tag("numFmt"), numFmtId=str(next_format),
                             formatCode=f'0;-0;0;@" 〔{label}〕"')
            style = deepcopy(cell_formats[style_id])
            style.set("numFmtId", str(next_format))
            style.set("applyNumberFormat", "1")
            cache[key] = len(cell_formats)
            cell_formats.append(style)
            next_format += 1
        cell.set("s", str(cache[key]))
        formats.set("count", str(len(formats)))
        cell_formats.set("count", str(len(cell_formats)))

    return format_cell


def _notes(archive, parts, sheet_part, root, notes, replacements):
    sheet = PurePosixPath(sheet_part)
    rel_part = str(sheet.parent / "_rels" / (sheet.name + ".rels"))
    rel_tag = f"{{{_PACKAGE_REL_NS}}}Relationship"
    rels = parts.get(rel_part)
    if rels is None:
        rels = etree.Element(f"{{{_PACKAGE_REL_NS}}}Relationships")
    existing = _relationships(rels, sheet_part)
    current = next((target for kind, target in existing.values() if kind == f"{_DOC_REL_NS}/comments"), None)
    legacy = root.find(_tag("legacyDrawing"))
    vml_id = legacy.get(f"{{{_DOC_REL_NS}}}id") if legacy is not None else None
    vml_path = existing[vml_id][1] if vml_id in existing else None
    if legacy is not None and vml_path is None:
        raise ValueError("Workbook notes drawing is invalid")

    def add_relationship(kind, target):
        index = 1
        while f"rId{index}" in existing or rels.find(f"{rel_tag}[@Id='rId{index}']") is not None:
            index += 1
        ref = f"rId{index}"
        etree.SubElement(rels, rel_tag, Id=ref, Type=f"{_DOC_REL_NS}/{kind}", Target="/" + target)
        return ref

    def new_part(folder, suffix):
        index = 1
        while (path := f"{folder}/moyin-labels-{index}.{suffix}") in archive.namelist() or path in replacements:
            index += 1
        return path

    def read_xml(path):
        data = archive.read(path)
        if len(data) > _XML_LIMIT or b"<!DOCTYPE" in data.upper() or b"<!ENTITY" in data.upper():
            raise ValueError("Unsupported workbook notes")
        return etree.fromstring(data, etree.XMLParser(resolve_entities=False, no_network=True))

    records = {}
    if current:
        old = CommentSheet.from_tree(read_xml(current))
        records = {row.ref: row for row in old.commentList}
        for row in records.values():
            row.author = old.authors.author[row.authorId]
    else:
        current = new_part("xl/comments", "xml")
        add_relationship("comments", current)
        etree.SubElement(parts["[Content_Types].xml"], f"{{{_CONTENT_TYPES_NS}}}Override",
                         PartName="/" + current, ContentType=CommentSheet.mime_type)
    for address, message in notes.items():
        old_record = records.get(address)
        row = CommentRecord(ref=address, author="Moyin", width=270, height=110)
        row.text.t = f"{old_record.content}\n\n{message}" if old_record else message
        records[address] = row
    comments = CommentSheet.from_comments(list(records.values()))
    if vml_path is None:
        vml_path = new_part("xl/drawings", "vml")
        ref = add_relationship("vmlDrawing", vml_path)
        drawing = etree.Element(_tag("legacyDrawing"), {f"{{{_DOC_REL_NS}}}id": ref})
        successors = {"legacyDrawingHF", "picture", "oleObjects", "controls", "webPublishItems", "tableParts", "extLst"}
        position = next((i for i, element in enumerate(root) if isinstance(element.tag, str) and etree.QName(element).localname in successors), len(root))
        root.insert(position, drawing)
        types = parts["[Content_Types].xml"]
        if types.find(f"{{{_CONTENT_TYPES_NS}}}Default[@Extension='vml']") is None:
            etree.SubElement(types, f"{{{_CONTENT_TYPES_NS}}}Default", Extension="vml",
                             ContentType="application/vnd.openxmlformats-officedocument.vmlDrawing")
    replacements[current] = etree.tostring(comments.to_tree())
    replacements[vml_path] = comments.write_shapes(read_xml(vml_path) if vml_path in archive.namelist() else None)
    replacements[rel_part] = etree.tostring(rels)


def annotate_workbook(data, annotations):
    """Add visible labels and notes to verified text header coordinates."""
    if not annotations:
        return data
    with ZipFile(BytesIO(data)) as archive:
        entries = archive.infolist()
        names = archive.namelist()
        _validate_archive(entries, names)
        parts = _read_package_parts(archive, names)
        sheets = _validate_workbook(parts, set(names))
        styles = parts.get("xl/styles.xml")
        if styles is None:
            raise ValueError("Workbook styles missing")
        format_cell = _format_styles(styles)
        replacements = {}
        for sheet_name, labels in annotations.items():
            part, visibility = sheets[sheet_name]
            if visibility != "visible":
                continue
            root = parts[part]
            cells = {cell.get("r"): cell for cell in root.iter(_tag("c"))}
            notes = {}
            for address, (label, message) in labels.items():
                cell = cells.get(address)
                if cell is None or cell.get("t") not in {"s", "inlineStr", "str"} or cell.find(_tag("f")) is not None:
                    raise ValueError("Workbook label requires a text header")
                format_cell(cell, label)
                notes[address] = message
            _notes(archive, parts, part, root, notes, replacements)
            replacements[part] = etree.tostring(root)
        for part in ("xl/styles.xml", "[Content_Types].xml"):
            replacements[part] = etree.tostring(parts[part])
        expanded = sum(item.file_size for item in entries if item.filename not in replacements)
        if (len(set(names) | replacements.keys()) > _ZIP_ENTRY_LIMIT
                or expanded + sum(map(len, replacements.values())) > _PACKAGE_LIMIT
                or any(len(value) > _XML_LIMIT for value in replacements.values())):
            raise ValueError("Annotated XLSX exceeds package limits")
        output = BytesIO()
        with ZipFile(output, "w", compression=ZIP_DEFLATED) as result:
            for item in entries:
                data = replacements.pop(item.filename) if item.filename in replacements else archive.read(item)
                result.writestr(item, data)
            for name, value in replacements.items():
                result.writestr(name, value)
        return output.getvalue()


def fill_annotations(fields, written_ids):
    groups = defaultdict(list)
    for field in fields:
        if "anchor" in field:
            row, column = field["anchor"]
            groups[field["sheetName"], f"{get_column_letter(column)}{row}"].append(field)
    annotations = defaultdict(dict)
    for (sheet, header), members in groups.items():
        cells = [field["cellAddress"] for field in members if field["fieldId"] in written_ids]
        if cells:
            label = "记忆填写" if len(cells) == len(members) else "部分记忆填写"
            annotations[sheet][header] = label, "记忆填写单元格：" + "、".join(cells)
    return annotations


def audit_annotations(results):
    groups = defaultdict(dict)
    for item in results:
        locator = item["locator"]
        if "headerCell" in locator:
            groups[locator["sheet"], locator["headerCell"]].setdefault(locator["cell"], set()).add(item["status"])
    annotations = defaultdict(dict)
    for (sheet, header), cells in groups.items():
        counts = sum("conflict" in statuses for statuses in cells.values())
        distinct = set().union(*cells.values())
        label = f"待确认 {counts} 项" if counts else (
            AUDIT_LABELS[next(iter(distinct))] if len(distinct) == 1 else "审核结果见批注"
        )
        lines = [address + "：" + "、".join(AUDIT_LABELS[status] for status in sorted(statuses))
                 for address, statuses in cells.items()]
        annotations[sheet][header] = label, "\n".join(lines)
    return annotations
