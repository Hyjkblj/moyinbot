from io import BytesIO

from openpyxl import Workbook

from app.services.memory_submission_projection import project_submission, workbook_observations


def test_form_keeps_legacy_duplicate_labels_as_distinct_locations():
    page = project_submission({"node": {"kind": "form", "infoFields": ["专业", "专业"]}, "files": [],
                               "fingerprint": "form-1", "payload": '{"专业":"材料"}'})
    assert page["coverage"] == "complete"
    assert [item["locator"] for item in page["observations"]] == [{"fieldId": "legacy-0"}, {"fieldId": "legacy-1"}]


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
