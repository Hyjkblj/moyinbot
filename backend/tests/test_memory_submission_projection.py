from io import BytesIO

from openpyxl import Workbook

from app.services.memory_submission_projection import project_submission, workbook_observations


def test_form_keeps_legacy_duplicate_labels_as_distinct_locations():
    page = project_submission({"node": {"kind": "form", "infoFields": ["专业", "专业"]}, "files": [],
                               "fingerprint": "form-1", "payload": '{"专业":"材料"}'})
    assert page["coverage"] == "complete"
    assert [item["locator"] for item in page["observations"]] == [{"fieldId": "legacy-0"}, {"fieldId": "legacy-1"}]


def test_v1_form_context_attaches_one_exact_project_id_only_to_project_fields():
    data = {
        "node": {"kind": "form", "title": "项目申报", "infoFields": [
            {"id": "project_no", "label": "项目编号", "type": "text"},
            {"id": "project_name", "label": "课题名称", "type": "text"},
            {"id": "student_phone", "label": "手机号", "type": "text"},
        ]},
        "files": [], "fingerprint": "form-1",
        "payload": '{"project_no":"P001","project_name":"海岬科技研发项目","student_phone":"13800000000"}',
    }

    legacy = project_submission(data)
    assert all("businessEntities" not in item["context"] for item in legacy["observations"])

    page = project_submission(data, context_version=1)
    contexts = {item["label"]: item["context"].get("businessEntities", []) for item in page["observations"]}
    assert contexts["项目编号"] == []
    assert contexts["课题名称"][0]["entityType"] == "project"
    assert contexts["课题名称"][0]["identifiers"] == {"project_id": "P001"}
    assert contexts["课题名称"][0]["identifierNamespace"] == "project:project_id"
    assert len(contexts["课题名称"][0]["evidenceRefs"]) == 1
    assert contexts["手机号"] == []


def test_v1_form_context_omits_conflicting_project_ids():
    data = {
        "node": {"kind": "form", "infoFields": [
            {"id": "project_a", "label": "项目编号", "type": "text"},
            {"id": "project_b", "label": "项目编号", "type": "text"},
            {"id": "project_name", "label": "项目名称", "type": "text"},
        ]},
        "files": [], "fingerprint": "form-2",
        "payload": '{"project_a":"P001","project_b":"P002","project_name":"研发项目"}',
    }

    page = project_submission(data, context_version=1)

    name = next(item for item in page["observations"] if item["label"] == "项目名称")
    assert name["context"]["businessEntities"] == []


def test_v1_form_attaches_course_period_but_excludes_period_under_review():
    data = {
        "node": {"kind": "form", "infoFields": [
            {"id": "course", "label": "课程名称", "type": "text"},
            {"id": "term", "label": "课程学期", "type": "text"},
        ]},
        "files": [], "fingerprint": "form-term",
        "payload": '{"course":"数据结构","term":"2026秋"}',
    }

    page = project_submission(data, context_version=1)
    contexts = {item["label"]: item["context"]["businessEntities"] for item in page["observations"]}

    assert contexts["课程名称"][0]["qualifiers"] == {"term": "2026秋"}
    assert contexts["课程学期"] == []


def test_workbook_observations_are_not_capped_by_prefill_and_cover_later_sheets():
    book = Workbook()
    sheet = book.active
    for index in range(1, 53):
        sheet.append([index])
    other = book.create_sheet("后页")
    other["A1"] = 123
    other["A1"].number_format = "00000"
    stream = BytesIO()
    book.save(stream)
    book.close()
    observed = workbook_observations(stream.getvalue(), "file-1", "hash")
    assert len(observed) == 53
    assert observed[-1]["locator"]["sheet"] == "后页"
    assert observed[-1]["value"] == "00123"


def test_v1_workbook_context_is_limited_to_each_row_and_explicit_headers():
    book = Workbook()
    sheet = book.active
    sheet.title = "项目清单"
    sheet.append(["项目编号", "课题名称", "手机号"])
    sheet.append(["P001", "海岬项目", "13800000000"])
    sheet.append(["P002", "远山项目", "13900000000"])
    stream = BytesIO()
    book.save(stream)
    book.close()

    observed = workbook_observations(stream.getvalue(), "file-1", "hash", context_version=1)
    project_names = [item for item in observed if item["label"] == "课题名称"]
    phones = [item for item in observed if item["label"] == "手机号"]

    assert [item["context"]["businessEntities"][0]["identifiers"] for item in project_names] == [
        {"project_id": "P001"}, {"project_id": "P002"},
    ]
    assert all(item["context"]["businessEntities"][0]["entityType"] == "project"
               for item in project_names)
    assert all(item["context"]["businessEntities"] == [] for item in phones)


def test_v1_workbook_context_omits_a_row_with_conflicting_identifiers():
    book = Workbook()
    sheet = book.active
    sheet.append(["项目编号", "项目编号", "项目名称"])
    sheet.append(["P001", "P002", "研发项目"])
    stream = BytesIO()
    book.save(stream)
    book.close()

    observed = workbook_observations(stream.getvalue(), "file-1", "hash", context_version=1)
    name = next(item for item in observed if item["label"] == "项目名称")

    assert name["context"]["businessEntities"] == []


def test_v1_workbook_context_uses_registered_cell_labels_without_neighbor_inference():
    book = Workbook()
    sheet = book.active
    sheet["A1"] = "P001"
    sheet["B1"] = "海岬项目"
    stream = BytesIO()
    book.save(stream)
    book.close()

    observed = workbook_observations(
        stream.getvalue(), "file-1", "hash",
        [{"sheet": "Sheet", "cell": "A1", "label": "项目编号"},
         {"sheet": "Sheet", "cell": "B1", "label": "课题名称"}],
        context_version=1,
    )
    name = next(item for item in observed if item["label"] == "课题名称")

    assert name["context"]["businessEntities"][0]["identifiers"] == {"project_id": "P001"}
