from io import BytesIO
from zipfile import ZipFile

import pytest
from openpyxl import Workbook, load_workbook
from openpyxl.styles import PatternFill

from app.core.config import settings
from app.core.database import SCHEMA, get_connection
from app.repositories import memory_agent_fill
from app.services import memory_fill_artifacts
from app.services.memory_fill_workbook import apply_xlsx_cell_values


def _workbook_bytes(workbook):
    output = BytesIO()
    workbook.save(output)
    return output.getvalue()


def _replace_member(data, name, replacement):
    output = BytesIO()
    with ZipFile(BytesIO(data)) as source, ZipFile(output, "w") as target:
        for item in source.infolist():
            contents = replacement if item.filename == name else source.read(item)
            target.writestr(item, contents)
    return output.getvalue()


def _read_member(data, name):
    with ZipFile(BytesIO(data)) as archive:
        return archive.read(name)


def _base_workbook():
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Form"
    sheet["A1"].fill = PatternFill("solid", fgColor="FFFF00")
    sheet.merge_cells("B2:C3")
    sheet["B2"].fill = PatternFill("solid", fgColor="00FF00")
    workbook.create_sheet("Other")["A1"] = "untouched"
    return workbook


def test_writes_inline_text_and_typed_values_without_changing_other_members():
    template = _workbook_bytes(_base_workbook())
    with ZipFile(BytesIO(template)) as archive:
        original_members = {item.filename: archive.read(item) for item in archive.infolist()}

    result = apply_xlsx_cell_values(
        template,
        [
            {"sheetName": "Form", "cellAddress": "A1", "value": "00123", "dataType": "text"},
            {"sheetName": "Form", "cellAddress": "B2", "value": "=1+1", "dataType": "text"},
            {"sheetName": "Form", "cellAddress": "D1", "value": 42.5, "dataType": "number"},
            {"sheetName": "Form", "cellAddress": "E1", "value": True, "dataType": "boolean"},
            {"sheetName": "Form", "cellAddress": "F1", "value": "2026-12-01", "dataType": "date"},
        ],
    )

    with ZipFile(BytesIO(result)) as archive:
        result_members = {item.filename: archive.read(item) for item in archive.infolist()}
    changed = {
        name for name, contents in original_members.items() if result_members[name] != contents
    }
    assert changed == {"xl/worksheets/sheet1.xml"}

    workbook = load_workbook(BytesIO(result), data_only=False)
    sheet = workbook["Form"]
    assert sheet["A1"].value == "00123"
    assert sheet["B2"].value == "=1+1"
    assert sheet["B2"].data_type == "s"
    assert sheet["D1"].value == 42.5
    assert sheet["E1"].value is True
    assert sheet["F1"].value.isoformat() == "2026-12-01"
    assert sheet["A1"]._style == _base_workbook()["Form"]["A1"]._style
    assert sheet["B2"]._style == _base_workbook()["Form"]["B2"]._style
    assert workbook["Other"]["A1"].value == "untouched"
    workbook.close()


@pytest.mark.parametrize("existing_value", ["already present", "=1+1"])
def test_rejects_nonempty_or_formula_cells(existing_value):
    workbook = _base_workbook()
    workbook.active["A1"] = existing_value
    template = _workbook_bytes(workbook)
    write = {"sheetName": "Form", "cellAddress": "A1", "value": "filled", "dataType": "text"}

    with pytest.raises(ValueError):
        apply_xlsx_cell_values(template, [write])


def test_rejects_hidden_or_unknown_worksheets_and_duplicate_coordinates():
    workbook = _base_workbook()
    workbook["Other"].sheet_state = "hidden"
    template = _workbook_bytes(workbook)
    hidden_write = {
        "sheetName": "Other",
        "cellAddress": "B1",
        "value": "text",
        "dataType": "text",
    }
    with pytest.raises(ValueError):
        apply_xlsx_cell_values(template, [hidden_write])

    with pytest.raises(ValueError):
        apply_xlsx_cell_values(
            template,
            [{**hidden_write, "sheetName": "Missing"}],
        )

    duplicate = {"sheetName": "Form", "cellAddress": "A2", "value": "x", "dataType": "text"}
    with pytest.raises(ValueError):
        apply_xlsx_cell_values(template, [duplicate, {**duplicate, "cellAddress": "a2"}])


@pytest.mark.parametrize(
    "member_name, member_value",
    [
        ("../outside.xml", b"<outside />"),
        ("xl/vbaProject.bin", b"macro"),
    ],
)
def test_rejects_unsafe_paths_and_macro_members(member_name, member_value):
    template = _workbook_bytes(_base_workbook())
    output = BytesIO()
    with ZipFile(BytesIO(template)) as source, ZipFile(output, "w") as target:
        for item in source.infolist():
            target.writestr(item, source.read(item))
        target.writestr(member_name, member_value)

    with pytest.raises(ValueError):
        apply_xlsx_cell_values(output.getvalue(), [])


def test_rejects_external_relationships_and_macro_enabled_content_type():
    template = _workbook_bytes(_base_workbook())
    workbook_rels = _read_member(template, "xl/_rels/workbook.xml.rels")
    external_rels = workbook_rels.replace(
        b"</Relationships>",
        b'<Relationship Id="rIdExternal" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/externalLink" Target="https://example.invalid/book.xlsx" TargetMode="External"/></Relationships>',
    )
    with pytest.raises(ValueError):
        apply_xlsx_cell_values(
            _replace_member(template, "xl/_rels/workbook.xml.rels", external_rels), []
        )

    content_types = _read_member(template, "[Content_Types].xml").replace(
        b"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml",
        b"application/vnd.ms-excel.sheet.macroEnabled.main+xml",
    )
    with pytest.raises(ValueError):
        apply_xlsx_cell_values(_replace_member(template, "[Content_Types].xml", content_types), [])


def test_rejects_encrypted_or_non_xlsx_files():
    with pytest.raises(ValueError):
        apply_xlsx_cell_values(bytes.fromhex("D0CF11E0A1B11AE1") + b"encrypted", [])

    with pytest.raises(ValueError):
        apply_xlsx_cell_values(b"not an office package", [])


def test_rejects_unregistered_worksheet_extensions():
    template = _workbook_bytes(_base_workbook())
    sheet_xml = _read_member(template, "xl/worksheets/sheet1.xml")
    extended_sheet = sheet_xml.replace(
        b"</worksheet>",
        b'<extLst><ext uri="urn:unknown:extension"/></extLst></worksheet>',
    )

    with pytest.raises(ValueError):
        apply_xlsx_cell_values(
            _replace_member(template, "xl/worksheets/sheet1.xml", extended_sheet), []
        )


def _prepared_workbook_application():
    return {
        "target": {
            "nodeInstanceId": "node",
            "accountId": 7,
            "flowId": "flow",
            "flowInstanceId": "instance",
        },
        "selected": [{"fieldId": "field", "value": "value"}],
        "requestHash": "a" * 64,
        "leaseToken": "stage-lease",
    }


def test_failed_registration_cleans_only_a_fenced_unreferenced_stage(monkeypatch):
    staged = {"storageKey": "pending.xlsx"}
    prepared = _prepared_workbook_application()
    expected_storage_key = memory_fill_artifacts._artifact_identity(
        prepared["target"], "operation", prepared["requestHash"], prepared["leaseToken"]
    )[1]
    deleted = []
    released = []
    fake_storage = type("Storage", (), {"delete_object": lambda self, key: deleted.append(key)})()
    monkeypatch.setattr(memory_agent_fill, "prepare_workbook_fill", lambda *args: prepared)
    monkeypatch.setattr(
        memory_agent_fill,
        "finalize_workbook_fill",
        lambda *args: (_ for _ in ()).throw(RuntimeError("registration failed")),
    )
    monkeypatch.setattr(
        memory_agent_fill, "claim_workbook_stage_cleanup", lambda *args: "cleanup-lease"
    )
    monkeypatch.setattr(
        memory_agent_fill,
        "release_workbook_stage_cleanup",
        lambda *args: released.append(args[-1]),
    )
    monkeypatch.setattr(memory_fill_artifacts, "stage_workbook", lambda *args, **kwargs: staged)
    monkeypatch.setattr(memory_fill_artifacts, "get_object_storage", lambda: fake_storage)

    with pytest.raises(RuntimeError, match="registration failed"):
        memory_fill_artifacts.apply_workbook_fill("node", 7, "operation", "plan", ["item"])

    assert deleted == [expected_storage_key]
    assert released == ["cleanup-lease"]


def test_lost_registration_response_preserves_referenced_stage(monkeypatch):
    prepared = _prepared_workbook_application()
    deleted = []
    fake_storage = type("Storage", (), {"delete_object": lambda self, key: deleted.append(key)})()
    monkeypatch.setattr(memory_agent_fill, "prepare_workbook_fill", lambda *args: prepared)
    monkeypatch.setattr(
        memory_agent_fill,
        "finalize_workbook_fill",
        lambda *args: (_ for _ in ()).throw(TimeoutError("response lost after commit")),
    )
    # The owner finds the committed receipt or attachment and refuses a cleanup lease.
    monkeypatch.setattr(memory_agent_fill, "claim_workbook_stage_cleanup", lambda *args: None)
    monkeypatch.setattr(
        memory_fill_artifacts,
        "stage_workbook",
        lambda *args, **kwargs: {"storageKey": "already-attached.xlsx"},
    )
    monkeypatch.setattr(memory_fill_artifacts, "get_object_storage", lambda: fake_storage)

    with pytest.raises(TimeoutError, match="response lost"):
        memory_fill_artifacts.apply_workbook_fill("node", 7, "operation", "plan", ["item"])

    assert deleted == []


def test_cleanup_claim_fences_stage_and_preserves_an_attached_file(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "database_path", str(tmp_path / "memory-fill.db"))
    timestamp = "2026-12-02T00:00:00+00:00"
    expiry = "2026-12-02T01:00:00+00:00"
    with get_connection() as connection, connection:
        connection.executescript(SCHEMA)
        connection.execute(
            """INSERT INTO student_accounts
               (id,student_no,name,password_hash,created_at,updated_at)
               VALUES (1,'S1','Student','-',?,?)""",
            (timestamp, timestamp),
        )
        connection.execute(
            "INSERT INTO flows(id,name,created_at,updated_at) VALUES ('flow','Flow',?,?)",
            (timestamp, timestamp),
        )
        connection.execute(
            """INSERT INTO flow_versions
               (id,flow_id,version_no,config_snapshot,config_hash,published_by,published_at)
               VALUES ('version','flow',1,'{}','hash','teacher',?)""",
            (timestamp,),
        )
        connection.execute(
            """INSERT INTO flow_instances
               (id,flow_version_id,student_account_id,started_at,last_active_at)
               VALUES ('instance','version',1,?,?)""",
            (timestamp, timestamp),
        )
        connection.execute(
            """INSERT INTO node_instances(id,flow_instance_id,node_key,status)
               VALUES ('node','instance','upload','draft')"""
        )
        connection.execute(
            """INSERT INTO memory_fill_operations
               (id,operation_id,node_instance_id,student_account_id,operation_kind,status,
                request_json,scope_json,lease_token,lease_until,created_at,updated_at,expires_at)
               VALUES ('task','operation','node',1,'workbook','ready','{}','{}',
                       'stage-lease',? ,?,?,?)""",
            (expiry, timestamp, timestamp, expiry),
        )

    cleanup_token = memory_agent_fill.claim_workbook_stage_cleanup.__wrapped__(
        "node", 1, "operation", "a" * 64, "stage-lease", "private/staged.xlsx", "staged-id"
    )
    assert cleanup_token
    with get_connection() as connection:
        operation = connection.execute(
            "SELECT lease_token FROM memory_fill_operations WHERE id='task'"
        ).fetchone()
    assert operation["lease_token"] == cleanup_token
    assert memory_agent_fill.release_workbook_stage_cleanup.__wrapped__(
        "node", 1, "operation", cleanup_token
    )

    with get_connection() as connection, connection:
        connection.execute(
            "UPDATE memory_fill_operations SET lease_token='attached-stage' WHERE id='task'"
        )
        connection.execute(
            """INSERT INTO student_uploaded_files
               (id,node_instance_id,student_account_id,storage_key,original_name,content_type,
                size_bytes,sha256,etag,created_at)
               VALUES ('attached-id','node',1,'private/attached.xlsx','filled.xlsx',
                       'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                       10,'hash','etag',?)""",
            (timestamp,),
        )
    protected = memory_agent_fill.claim_workbook_stage_cleanup.__wrapped__(
        "node",
        1,
        "operation",
        "b" * 64,
        "attached-stage",
        "private/attached.xlsx",
        "unrelated-id",
    )
    assert protected is None
    with get_connection() as connection:
        operation = connection.execute(
            "SELECT lease_token FROM memory_fill_operations WHERE id='task'"
        ).fetchone()
    assert operation["lease_token"] == "attached-stage"
    with get_connection() as connection, connection:
        connection.execute(
            """UPDATE memory_fill_operations SET status='applied',
               receipt_json='{"fileId":"success-id","status":"applied"}' WHERE id='task'"""
        )
    assert (
        memory_agent_fill.claim_workbook_stage_cleanup.__wrapped__(
            "node", 1, "operation", "b" * 64, "attached-stage", "private/success.xlsx", "success-id"
        )
        is None
    )


_EXTENSION_CASES = {
    "alternate-content": (
        b'<mc:AlternateContent xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006">'
        b'<mc:Choice Requires="x15"><x15ac:absPath xmlns:x15ac="http://schemas.microsoft.com/office/spreadsheetml/2010/11/ac" url="/tmp/x"/></mc:Choice>'
        b"<mc:Fallback/></mc:AlternateContent>"
    ),
    "x14-data-validation": (
        b'<extLst><ext uri="{CCE6A557-97BC-4b89-ADB6-D9C93CAAB3DF}" '
        b'xmlns:x14="http://schemas.microsoft.com/office/spreadsheetml/2009/9/main">'
        b'<x14:dataValidations count="1"><x14:dataValidation type="list"/></x14:dataValidations></ext>'
        b"</extLst>"
    ),
}


def test_accepts_standard_excel_workbook_extensions():
    template = _workbook_bytes(_base_workbook())
    workbook_xml = _read_member(template, "xl/workbook.xml")
    extended = workbook_xml.replace(
        b"</workbook>",
        b"".join(_EXTENSION_CASES.values()) + b"</workbook>",
    )

    result = apply_xlsx_cell_values(
        _replace_member(template, "xl/workbook.xml", extended),
        [{"sheetName": "Form", "cellAddress": "A2", "value": "kept", "dataType": "text"}],
    )

    written = _read_member(result, "xl/workbook.xml")
    for payload in _EXTENSION_CASES.values():
        assert payload in written
    reopened = load_workbook(BytesIO(result))
    assert reopened["Form"]["A2"].value == "kept"


def test_still_rejects_unknown_foreign_workbook_namespace():
    template = _workbook_bytes(_base_workbook())
    workbook_xml = _read_member(template, "xl/workbook.xml")
    polluted = workbook_xml.replace(
        b"</workbook>",
        b'<evil xmlns="urn:attacker:payload">x</evil></workbook>',
    )

    with pytest.raises(ValueError):
        apply_xlsx_cell_values(_replace_member(template, "xl/workbook.xml", polluted), [])

    sheet_xml = _read_member(template, "xl/worksheets/sheet1.xml")
    polluted_sheet = sheet_xml.replace(
        b"</worksheet>",
        b'<evil xmlns="urn:attacker:payload">x</evil></worksheet>',
    )
    with pytest.raises(ValueError):
        apply_xlsx_cell_values(
            _replace_member(template, "xl/worksheets/sheet1.xml", polluted_sheet), []
        )
