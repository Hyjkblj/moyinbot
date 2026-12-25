"""Conservative semantic identities derived from host-verified source context."""
import re
import unicodedata

from app.domain.memory_semantic_parts import label_for, normalize_predicate
from app.domain.sequence_contract import digest

DICTIONARY_VERSION = "oa-v1"
ALIGNMENT_CONTEXT_DICTIONARY_VERSION = "oa-v2"
_IDENTIFIERS = {"student_no", "id_card_number", "phone_number"}
# These attributes need an explicit qualified context before cross-source grouping.
_SCOPE_REQUIRED = {"assessment_score", "assessment_count", "gpa", "total_credits", "thesis_category"}
_SCOPE_KEYS = {"courseId", "examId", "assessmentId", "term", "period", "campus", "programId"}

_ENTITY_TYPES = {
    "project": "project", "research_project": "project", "project_instance": "project",
    "course": "course", "course_offering": "course",
    "exam": "exam", "examination": "exam", "assessment": "assessment",
    "program": "program", "major": "program", "researchproject": "project",
    "projectinstance": "project", "courseoffering": "course",
}
_IDENTIFIER_LABELS = {
    "项目编号": ("project", "project_id"), "项目号": ("project", "project_id"),
    "项目代码": ("project", "project_id"), "项目id": ("project", "project_id"),
    "项目标识": ("project", "project_id"), "课题编号": ("project", "project_id"),
    "课题代码": ("project", "project_id"), "课题id": ("project", "project_id"),
    "课程编号": ("course", "course_id"), "课程号": ("course", "course_id"),
    "课程代码": ("course", "course_id"), "课程id": ("course", "course_id"),
    "考试编号": ("exam", "exam_id"), "考试代码": ("exam", "exam_id"),
    "考试id": ("exam", "exam_id"), "测验编号": ("exam", "exam_id"),
    "考核编号": ("assessment", "assessment_id"), "考核代码": ("assessment", "assessment_id"),
    "考核id": ("assessment", "assessment_id"), "评估编号": ("assessment", "assessment_id"),
    "专业编号": ("program", "program_id"), "专业代码": ("program", "program_id"),
    "专业id": ("program", "program_id"),
}
_IDENTIFIER_KEYS = {
    "projectid": ("project", "project_id"), "projectno": ("project", "project_id"),
    "projectnumber": ("project", "project_id"), "projectcode": ("project", "project_id"),
    "项目编号": ("project", "project_id"), "项目号": ("project", "project_id"),
    "项目代码": ("project", "project_id"), "项目id": ("project", "project_id"),
    "课题编号": ("project", "project_id"), "课题代码": ("project", "project_id"),
    "courseid": ("course", "course_id"), "courseno": ("course", "course_id"),
    "coursenumber": ("course", "course_id"), "coursecode": ("course", "course_id"),
    "课程编号": ("course", "course_id"), "课程号": ("course", "course_id"),
    "课程代码": ("course", "course_id"), "课程id": ("course", "course_id"),
    "examid": ("exam", "exam_id"), "examno": ("exam", "exam_id"), "examcode": ("exam", "exam_id"),
    "考试编号": ("exam", "exam_id"), "考试代码": ("exam", "exam_id"), "考试id": ("exam", "exam_id"),
    "assessmentid": ("assessment", "assessment_id"), "assessmentno": ("assessment", "assessment_id"),
    "assessmentcode": ("assessment", "assessment_id"), "考核编号": ("assessment", "assessment_id"),
    "考核代码": ("assessment", "assessment_id"), "考核id": ("assessment", "assessment_id"),
    "programid": ("program", "program_id"), "majorid": ("program", "program_id"),
    "专业编号": ("program", "program_id"), "专业代码": ("program", "program_id"),
    "专业id": ("program", "program_id"),
}
_SUBJECT_LABELS = {
    "项目名称": "project", "项目名": "project", "项目标题": "project",
    "课题名称": "project", "课题名": "project", "课题标题": "project",
    "projectname": "project", "projecttitle": "project",
    "课程名称": "course", "课程名": "course", "课程标题": "course",
    "coursename": "course", "coursetitle": "course",
    "考试名称": "exam", "考试名": "exam", "测验名称": "exam",
    "examname": "exam", "examtitle": "exam",
    "考核名称": "assessment", "评估名称": "assessment", "assessmentname": "assessment",
    "专业名称": "program", "专业": "program", "programname": "program", "majorname": "program",
    "课程成绩": "course", "课程学分": "course", "考试成绩": "exam", "考核成绩": "assessment",
}
_SUBJECT_PREDICATES = {
    "项目名称": "project_name", "项目名": "project_name", "项目标题": "project_name",
    "课题名称": "project_name", "课题名": "project_name", "课题标题": "project_name",
    "projectname": "project_name", "projecttitle": "project_name",
    "课程名称": "course_name", "课程名": "course_name", "课程标题": "course_name",
    "coursename": "course_name", "coursetitle": "course_name",
    "考试名称": "exam_name", "考试名": "exam_name", "考试标题": "exam_name",
    "测验名称": "exam_name", "examname": "exam_name", "examtitle": "exam_name",
    "考核名称": "assessment_name", "评估名称": "assessment_name",
    "assessmentname": "assessment_name",
    "专业名称": "program_name", "专业": "program_name",
    "programname": "program_name", "majorname": "program_name",
    "课程成绩": "course_score", "课程学分": "course_credits", "考试成绩": "exam_score",
    "考核成绩": "assessment_score",
}
_QUALIFIER_LABELS = {
    "课程学期": ("course", "term"), "开课学期": ("course", "term"),
    "课程学年": ("course", "period"), "开课学年": ("course", "period"),
    "考试学期": ("exam", "term"), "考试期次": ("exam", "term"),
    "考试日期": ("exam", "period"), "考试学年": ("exam", "period"),
    "考核学期": ("assessment", "term"), "考核期次": ("assessment", "term"),
    "考核日期": ("assessment", "period"), "考核学年": ("assessment", "period"),
    "项目年度": ("project", "period"), "立项年度": ("project", "period"),
    "项目周期": ("project", "period"), "项目学期": ("project", "term"),
    "项目编号体系": ("project", "namespace"), "课题编号体系": ("project", "namespace"),
    "课程编号体系": ("course", "namespace"),
}


def _compact_label(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", value).casefold()
    return re.sub(r"[\s_./:：-]+", "", normalized)


def canonical_entity_type(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    raw = value.strip().casefold()
    return _ENTITY_TYPES.get(_compact_label(value)) or _ENTITY_TYPES.get(raw) or (
        raw if re.fullmatch(r"[a-z][a-z0-9_]{0,63}", raw) else None
    )


def business_identifier(label: object) -> dict[str, str] | None:
    if not isinstance(label, str):
        return None
    key = _compact_label(label)
    item = _IDENTIFIER_LABELS.get(key) or _IDENTIFIER_KEYS.get(key)
    return {"entityType": item[0], "identifierKey": item[1]} if item else None


def business_subject_type(label: object) -> str | None:
    if not isinstance(label, str):
        return None
    key = _compact_label(label)
    return _SUBJECT_LABELS.get(key)


def business_qualifier(label: object) -> dict[str, str] | None:
    if not isinstance(label, str):
        return None
    item = _QUALIFIER_LABELS.get(_compact_label(label))
    return {"entityType": item[0], "qualifierKey": item[1]} if item else None


def workbook_context_labels(cells):
    """Recognize explicit tables with a business identifier and a subject column."""
    rows = {}
    for (row, column), value in sorted(cells.items()):
        rows.setdefault(row, {})[column] = value
    labels, headers, header_row, previous = {}, {}, None, None
    for row, columns in rows.items():
        if previous != row - 1:
            headers = {}
        identifiers = {item["entityType"] for value in columns.values()
                       if (item := business_identifier(value))}
        subjects = {business_subject_type(value) for value in columns.values()}
        if identifiers & subjects:
            headers, header_row = columns, row
        elif headers and not identifiers and columns.keys() <= headers.keys():
            labels.update({(row, column): (headers[column], (header_row, column))
                           for column in columns if isinstance(headers[column], str)})
        else:
            headers = {}
        previous = row
    return labels


def business_context(entries, entity_type, *, exclude=None):
    """Build identity from unambiguous literals, with an evidence reference per field."""
    fields = {}
    for entry in entries:
        if entry["entityType"] != entity_type:
            continue
        key = entry.get("identifierKey") or entry["qualifierKey"]
        if key == exclude:
            continue
        fields.setdefault(key, {}).setdefault(entry["value"], set()).update(entry["evidenceRefs"])
    if not fields or any(len(values) != 1 for values in fields.values()):
        return None
    values = {key: next(iter(options)) for key, options in fields.items()}
    evidence = {key: sorted(options[values[key]]) for key, options in sorted(fields.items())}
    identifiers = {key: value for key, value in values.items() if key.endswith("_id")}
    qualifiers = {key: value for key, value in values.items() if key not in identifiers and key != "namespace"}
    identifier_namespace = values.get("namespace") or (
        f"{entity_type}:{','.join(sorted(identifiers))}" if identifiers else None
    )
    return {"entityType": entity_type, "identifiers": identifiers,
            **({"qualifiers": qualifiers} if qualifiers else {}),
            **({"identifierNamespace": identifier_namespace} if identifiers else {}),
            "evidenceByField": evidence,
            "evidenceRefs": sorted({ref for refs in evidence.values() for ref in refs})}


def observed_attribute(label):
    field = business_identifier(label) or business_qualifier(label) or {}
    entity_type = business_subject_type(label) or field.get("entityType")
    return (entity_type, field.get("identifierKey") or field.get("qualifierKey"))


def business_attribute_key(label):
    if not isinstance(label, str):
        return None
    entity_type, key = observed_attribute(label)
    return (entity_type, key or _SUBJECT_PREDICATES.get(_compact_label(label))) if entity_type else None


def student_attribute_key(label):
    """Canonical student attribute shared by aliases such as 专业/专业名称."""
    attribute = business_attribute_key(label)
    if attribute:
        return f"{attribute[0]}:{attribute[1]}"
    from app.domain.memory_semantic_parts import normalize_predicate
    predicate = normalize_predicate(label)
    return f"student:{predicate}" if predicate else None


def explicit_period(value):
    """Use only recognizable year, term, and date formats for hard exclusions."""
    if not isinstance(value, str):
        return None
    value = unicodedata.normalize("NFKC", value).strip()
    match = re.fullmatch(r"(\d{4})(?:年)?(?:(春|秋)(?:季|学期|季学期)?)?", value)
    if match:
        year, term = match.groups()
        return ("term" if term else "year", year, term)
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        return ("date", value)
    return None


def canonical_subject_identity(entity_type: object, identifiers: object, qualifiers: object = None) -> dict | None:
    family = canonical_entity_type(entity_type)
    if family is None:
        return None
    canonical: dict[str, str] = {}
    conflicts: set[str] = set()
    if isinstance(identifiers, dict):
        for raw_key, value in identifiers.items():
            if not isinstance(raw_key, str) or not isinstance(value, str) or not value.strip():
                continue
            item = _IDENTIFIER_KEYS.get(_compact_label(raw_key))
            if item is None or item[0] != family:
                continue
            key = item[1]
            previous = canonical.get(key)
            if previous is not None and previous != value:
                conflicts.add(key)
            else:
                canonical[key] = value
    for key in conflicts:
        canonical.pop(key, None)
    result = {"entityType": family, "identifiers": dict(sorted(canonical.items()))}
    if isinstance(qualifiers, dict):
        valid_qualifiers = {
            key: value for key, value in qualifiers.items()
            if key in {*_SCOPE_KEYS, "namespace"}
            and isinstance(value, (str, int, float)) and not isinstance(value, bool)
            and (not isinstance(value, str) or value.strip())
        }
        if valid_qualifiers:
            result["qualifiers"] = dict(sorted(valid_qualifiers.items()))
    return result


def semantic_descriptor(content: dict, source_context: dict, subject_context: dict | None = None,
                        *, dictionary_version: str = DICTIONARY_VERSION) -> dict:
    label = source_context.get("label") or content.get("predicate") or ""
    raw_predicate = content.get("predicate") or ""
    role = (canonical_entity_type(subject_context.get("entityType"))
            if isinstance(subject_context, dict) else None) or source_context.get("entityRole", "unknown")
    predicate = normalize_predicate(label) or normalize_predicate(raw_predicate)
    if dictionary_version == ALIGNMENT_CONTEXT_DICTIONARY_VERSION and isinstance(subject_context, dict):
        attribute = business_attribute_key(label)
        predicate = attribute[1] if attribute else predicate
    scope = source_context.get("qualifiers") or {}
    qualifiers = {key: value for key, value in scope.items() if key in _SCOPE_KEYS and value is not None}
    value = content.get("value")
    required_scope = _SCOPE_REQUIRED
    if dictionary_version == ALIGNMENT_CONTEXT_DICTIONARY_VERSION:
        required_scope = required_scope | {"course_score", "course_credits", "exam_score"}
    verified = bool(predicate and role != "unknown" and (predicate not in required_scope or qualifiers))
    if predicate in _IDENTIFIERS:
        value_type = "identifier"
    else:
        value_type = ("boolean" if isinstance(value, bool) else "number" if isinstance(value, (int, float))
                      else "text[]" if isinstance(value, list) else "text")
    descriptor = {
        "predicate": predicate if verified else raw_predicate,
        "label": label or label_for(predicate) or raw_predicate,
        "entityRole": role, "qualifiers": qualifiers,
        "validTime": source_context.get("validTime") or {},
        "valueType": value_type, "unitPolicy": source_context.get("unitPolicy", "exact"),
        "identityStatus": "verified" if verified else "unresolved",
        "dictionaryVersion": dictionary_version,
    }
    if isinstance(subject_context, dict):
        identity = canonical_subject_identity(subject_context.get("entityType"), subject_context.get("identifiers"),
                                              subject_context.get("qualifiers"))
        if identity is not None:
            descriptor["subjectIdentity"] = {**subject_context, **identity}
    return descriptor


def comparison_key(descriptor: dict, source_identity: str, subject_identity_key: str | None = None) -> str:
    if descriptor["identityStatus"] != "verified":
        if subject_identity_key is None:
            return digest([source_identity, descriptor["predicate"]])
        return digest([source_identity, descriptor["predicate"], subject_identity_key])
    comparison = {key: descriptor[key] for key in (
        "predicate", "entityRole", "qualifiers", "validTime", "valueType", "unitPolicy", "dictionaryVersion",
    )}
    if subject_identity_key is not None:
        comparison["subjectIdentityKey"] = subject_identity_key
    return digest(comparison)
