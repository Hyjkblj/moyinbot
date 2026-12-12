from io import BytesIO

import pytest
from openpyxl import Workbook

from app.services.excel_memory_layout import rule_workbook_fields, _layout


def _bytes(workbook):
    output = BytesIO()
    workbook.save(output)
    return output.getvalue()


def _header_sheet():
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Sheet1"
    for column, label in enumerate(["姓名", "民族", "出生年月", "入学年份", "专业名称"], start=1):
        sheet.cell(row=1, column=column, value=label)
    return workbook


def test_rule_fields_reads_single_header_row_into_next_row():
    fields = list(rule_workbook_fields(_layout(_bytes(_header_sheet()))))
    assert [field["fieldLabel"] for field in fields] == [
        "姓名", "民族", "出生年月", "入学年份", "专业名称"]
    assert [field["cellAddress"] for field in fields] == ["A2", "B2", "C2", "D2", "E2"]
    assert {field["sheetName"] for field in fields} == {"Sheet1"}
    assert {field["dataType"] for field in fields} == {"text"}


def test_rule_fields_skips_column_whose_target_is_occupied():
    workbook = _header_sheet()
    workbook["Sheet1"]["B2"] = "示例数据"
    fields = list(rule_workbook_fields(_layout(_bytes(workbook))))
    labels = [field["fieldLabel"] for field in fields]
    assert "民族" not in labels
    assert "姓名" in labels


def test_rule_fields_infers_date_and_number_styles():
    workbook = _header_sheet()
    sheet = workbook["Sheet1"]
    sheet["C2"].number_format = "yyyy-mm-dd"
    sheet["D2"].number_format = "0.00"
    fields = {field["fieldLabel"]: field["dataType"] for field in rule_workbook_fields(_layout(_bytes(workbook)))}
    assert fields["出生年月"] == "date"
    assert fields["入学年份"] == "number"


def test_rule_fields_ignores_sheet_without_repeated_header_row():
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Data"
    sheet["A1"] = "只有一个"
    assert list(rule_workbook_fields(_layout(_bytes(workbook)))) == []


def test_rule_fields_caps_columns_at_twenty():
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Wide"
    for column in range(1, 26):
        sheet.cell(row=1, column=column, value=f"字段{column}")
    fields = list(rule_workbook_fields(_layout(_bytes(workbook))))
    assert len(fields) == 20

def _llm_stub(monkeypatch, response):
    import app.services.excel_memory_layout as module

    monkeypatch.setattr(module, "model_config", lambda: {"baseUrl": "https://x", "apiKey": "k",
                                                         "model": "m", "timeoutSeconds": 5}, raising=False)
    monkeypatch.setattr(module, "run_engine", lambda request, model=None: response, raising=False)


def test_llm_fields_accepts_valid_headers(monkeypatch):
    import app.services.excel_memory_layout as module

    _llm_stub(monkeypatch, {"headers": [{"sheetName": "Sheet1", "row": 1, "columns": [
        {"headerCell": "A1", "label": "姓名", "targetCell": "A2", "dataType": "text"},
        {"headerCell": "B1", "label": "民族", "targetCell": "B2", "dataType": "text"}]}]})
    layout = _layout(_bytes(_header_sheet()))
    fields = list(module._llm_workbook_fields(layout, {"title": "文件上传"}))
    assert [field["cellAddress"] for field in fields] == ["A2", "B2"]
    assert [field["fieldLabel"] for field in fields] == ["姓名", "民族"]


def test_llm_fields_reject_mismatched_label(monkeypatch):
    import app.services.excel_memory_layout as module

    _llm_stub(monkeypatch, {"headers": [{"sheetName": "Sheet1", "row": 1, "columns": [
        {"headerCell": "A1", "label": "民族", "targetCell": "A2", "dataType": "text"}]}]})
    with pytest.raises(ValueError):
        list(module._llm_workbook_fields(_layout(_bytes(_header_sheet())), {"title": "t"}))


def test_llm_fields_reject_occupied_target(monkeypatch):
    import app.services.excel_memory_layout as module

    workbook = _header_sheet()
    workbook["Sheet1"]["A2"] = "已有内容"
    _llm_stub(monkeypatch, {"headers": [{"sheetName": "Sheet1", "row": 1, "columns": [
        {"headerCell": "A1", "label": "姓名", "targetCell": "A2", "dataType": "text"}]}]})
    with pytest.raises(ValueError):
        list(module._llm_workbook_fields(_layout(_bytes(workbook)), {"title": "t"}))


def test_fields_for_layout_falls_back_when_model_fails(monkeypatch):
    import app.services.excel_memory_layout as module

    def boom():
        raise ValueError("模型未配置")

    monkeypatch.setattr(module, "model_config", boom, raising=False)
    fields = list(module.workbook_fields(_layout(_bytes(_header_sheet())), {"title": "t"}))
    assert [field["fieldLabel"] for field in fields] == [
        "姓名", "民族", "出生年月", "入学年份", "专业名称"]


def test_fields_for_layout_prefers_model_output(monkeypatch):
    import app.services.excel_memory_layout as module

    _llm_stub(monkeypatch, {"headers": [{"sheetName": "Sheet1", "row": 1, "columns": [
        {"headerCell": "A1", "label": "姓名", "targetCell": "A2", "dataType": "text"}]}]})
    fields = list(module.workbook_fields(_layout(_bytes(_header_sheet())), {"title": "t"}))
    assert [field["cellAddress"] for field in fields] == ["A2"]
