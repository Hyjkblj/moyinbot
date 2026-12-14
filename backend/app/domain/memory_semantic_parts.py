"""Canonical predicates for splitting composite student values into minimal parts."""

import re
import unicodedata

MAX_PARTS = 8

_SYNTHETIC = re.compile(r"[^a-z0-9]+")
_CHINESE = re.compile(r"[\u4e00-\u9fff]+")

# canonical predicate -> Chinese display label
PREDICATES = {
    "major_name": "专业名称",
    "college_name": "学院名称",
    "class_name": "班级",
    "class_index": "班级序号",
    "enrollment_year": "入学年份",
    "grade_name": "年级",
    "campus_name": "校区",
    "student_no": "学号",
    "student_status": "学籍状态",
    "enrollment_date": "入学日期",
    "graduation_date": "预计毕业日期",
    "study_length": "学制",
    "study_form": "学习形式",
    "education_level": "学历层次",
    "birth_date": "出生年月",
    "gender": "性别",
    "ethnicity": "民族",
    "native_place": "籍贯",
    "political_status": "政治面貌",
    "phone_number": "手机号",
    "id_card_number": "身份证号",
    "mailing_address": "通讯地址",
    "dormitory": "宿舍",
    "gpa": "平均绩点",
    "total_credits": "已修学分",
    "assessment_score": "体测成绩",
    "assessment_count": "体测次数",
    "thesis_category": "研究类别",
}

# normalized Chinese label -> canonical predicate
_LABEL_INDEX = {
    "专业": "major_name",
    "专业名": "major_name",
    "所学专业": "major_name",
    "所在专业": "major_name",
    "专业名称": "major_name",
    "学院": "college_name",
    "学院名称": "college_name",
    "班级": "class_name",
    "班级名": "class_name",
    "所在班级": "class_name",
    "专业班级": "class_name",
    "专业班级名称": "class_name",
    "班级名称": "class_name",
    "专业班级名": "class_name",
    "班级序号": "class_index",
    "年级": "grade_name",
    "校区": "campus_name",
    "入学年份": "enrollment_year",
    "入学时间": "enrollment_year",
    "入校年份": "enrollment_year",
    "学号": "student_no",
    "性别": "gender",
    "民族": "ethnicity",
    "籍贯": "native_place",
    "政治面貌": "political_status",
    "手机号": "phone_number",
    "手机号码": "phone_number",
    "身份证号": "id_card_number",
    "通讯地址": "mailing_address",
    "宿舍": "dormitory",
    "研究类别": "thesis_category",
}


def _compact(text):
    """Collapse whitespace to a single space and casefold; separators are kept."""
    return " ".join(str(text).split()).casefold()


def normalize_predicate(value):
    """Return a canonical predicate for a model-supplied name, or None when unknown."""
    if not isinstance(value, str):
        return None
    stripped = " ".join(str(value).split())
    raw = stripped.casefold()
    if not raw:
        return None
    if stripped in _LABEL_INDEX:
        return _LABEL_INDEX[stripped]
    candidate = _SYNTHETIC.sub("_", raw).strip("_")
    if raw in _LABEL_INDEX:
        return _LABEL_INDEX[raw]
    if candidate in PREDICATES:
        return candidate
    if candidate in _LABEL_INDEX:
        return _LABEL_INDEX[candidate]
    return None


def label_for(predicate):
    """Return the Chinese display label for a canonical predicate."""
    return PREDICATES.get(predicate)


def verified_part(content, original):
    """Recheck a proposed part against its original source, never a normalized copy."""
    qualifiers = content.get("qualifiers")
    if not isinstance(qualifiers, dict) or not isinstance(original, str):
        return False
    value = content.get("value")
    span = qualifiers.get("span")
    if (content.get("category") != "fact" or not isinstance(content.get("predicate"), str)
            or content["predicate"] not in PREDICATES
            or not all(isinstance(qualifiers.get(k), str) and qualifiers[k].strip()
                       for k in ("derivedFrom", "sourcePredicate"))
            or not isinstance(value, str) or not value.strip() or value == original
            or not isinstance(span, list) or len(span) != 2 or any(type(n) is not int for n in span)):
        return False
    start, end = span
    return (0 <= start < end <= len(original) and original[start:end] == value
            and original.find(value) == original.rfind(value))


def _field_core(label):
    value = _compact(unicodedata.normalize("NFKC", label)).rstrip(":").strip()
    while value:
        previous = value
        value = re.sub(r"^(学生|本人|当前|所学|计划|拟|所属|所在)", "", value)
        value = re.sub(r"(名称|名字|信息|内容|情况|类别|类型|字段|填写|名)$", "", value)
        if value == previous:
            break
    return value


def requires_component_extraction(target_label, source_label):
    """A class can contain a major even when the source label omits the word 专业."""
    target, source = _field_core(target_label), _field_core(source_label)
    if normalize_predicate(target) == "major_name" and normalize_predicate(source) == "class_name":
        return True
    return len(target) >= 2 and len(source) > len(target) and target in source


def compose_from_units(value, units):
    """Return spans when `value` is exactly covered by the given units, else None.

    Strict composition: units must appear in order, abut without gaps, and cover
    every character. Unrelated units are ignored.
    """
    if not isinstance(value, str) or not value or not units:
        return None
    spans = []
    cursor = 0
    for unit in units:
        if not isinstance(unit, str) or not unit:
            continue
        if not value.startswith(unit, cursor):
            continue
        spans.append((cursor, cursor + len(unit)))
        cursor += len(unit)
    if not spans or cursor != len(value):
        return None
    return spans


def allowed_predicates():
    """Return the canonical predicate list sent to the model."""
    return sorted(PREDICATES)
