"""Non-PDF files become located evidence, then reusable, revocable OA memories."""
import copy
import hashlib
import io
import json
import os
import subprocess
from contextlib import closing
from pathlib import Path

import pytest
from docx import Document
from openpyxl import Workbook

from app.core.database import get_connection
from app.repositories import memory_agent_queries as queries
from app.repositories import memory_document_sources as sources
from app.repositories import memory_flow_sessions
from app.repositories.memory_consistency_sources import (
    audit_memories,
    form_prefill_memories,
    read_global_variable_collection,
)
from app.services.memory_agent_gateway import execute_document_request, execute_request
from app.services.memory_document_parser import read_attachment

pytest_plugins = ("test_memory_agent_gateway",)


def sample(format_name):
    output = io.BytesIO()
    if format_name == "docx":
        document = Document()
        document.add_paragraph("专业：软件工程")
        document.save(output)
    elif format_name == "xlsx":
        book = Workbook()
        book.active.append(["专业", "软件工程"])
        book.active["A2"] = 123
        book.active["A2"].number_format = "00000"
        book.active["B2"] = "=1+1"
        book.save(output)
    elif format_name == "xls":
        xlwt = pytest.importorskip("xlwt")
        book = xlwt.Workbook()
        sheet = book.add_sheet("信息")
        sheet.write(0, 0, "专业")
        sheet.write(0, 1, "软件工程")
        sheet.write(1, 0, 123, xlwt.easyxf(num_format_str="00000"))
        sheet.write(1, 1, xlwt.Formula("1+1"))
        book.save(output)
    elif format_name in {"csv", "tsv"}:
        delimiter = "," if format_name == "csv" else "\t"
        return f"专业{delimiter}编号\r\n软件工程{delimiter}00123\r\n".encode("utf-8-sig")
    else:
        return "# 学生信息\n专业：软件工程\n".encode()
    return output.getvalue()


@pytest.mark.parametrize("format_name", ["docx", "xlsx", "xls", "md", "markdown", "txt", "csv", "tsv"])
def test_reads_supported_formats_with_literal_values_and_locations(format_name):
    parsed = read_attachment(sample(format_name), "信息." + format_name)
    assert parsed["status"] == "ok", parsed
    assert "软件工程" in json.dumps(parsed, ensure_ascii=False)
    assert all(fragment["locator"]["format"] == format_name for fragment in parsed["fragments"])
    if format_name in {"xls", "xlsx"}:
        assert any(fragment.get("displayValue", fragment.get("value")) == "00123" for fragment in parsed["fragments"])
        assert any(fragment.get("valueType") == "formula" for fragment in parsed["fragments"])


def test_markdown_retains_code_and_quote_types_and_signed_continuation_is_needed_for_long_text():
    parsed = read_attachment(b"# Info\n```python\nx = 1\n# not a fact\n> not a quote\n~~~\n```\n> example\nvalue\n", "source.md")
    assert {item["kind"] for item in parsed["fragments"]} >= {"heading", "code", "quote", "text"}
    assert all(item["kind"] == "code" for item in parsed["fragments"] if item["locator"]["line"] in {3, 4, 5, 6})
    first = read_attachment(("value\n" * 50).encode(), "source.txt")
    assert first["coverage"] == "partial" and first["nextOffset"] == 20
    second = read_attachment(("value\n" * 50).encode(), "source.txt", offset=first["nextOffset"])
    assert second["fragments"][0]["locator"]["line"] == 21


@pytest.fixture
def attachment(query_state, request):
    tx, (first, _) = query_state
    filename = "开题.docx"
    if getattr(request, "param", None) == "class":
        filename = "学籍.xlsx"
        book, output = Workbook(), io.BytesIO()
        book.active.append(["班级名", "24软件工程3班"])
        book.save(output)
        data = output.getvalue()
    else:
        data = sample("docx")
    now = queries.now()
    node = {"id": "file-node", "kind": "file", "title": "开题报告"}
    with closing(get_connection()) as conn, conn:
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(student_accounts)")}
        if "phone" not in columns:
            conn.execute("ALTER TABLE student_accounts ADD COLUMN phone TEXT")
        conn.execute("UPDATE student_accounts SET phone='13000000001' WHERE id=1")
        conn.execute("INSERT OR IGNORE INTO teacher_accounts(id,employee_no,name,password_hash,created_at,updated_at) VALUES(1,'001','教师','-',?,?)", (now, now))
        conn.execute("UPDATE flows SET owner_id=1")
        conn.execute("UPDATE flow_versions SET config_snapshot=?", (json.dumps({"nodes": [node], "edges": []}),))
        conn.execute("UPDATE flow_instances SET status='completed',completed_at=? WHERE id='instance-1'", (now,))
        conn.execute("INSERT INTO node_instances(id,flow_instance_id,node_key,status,attempt_no) VALUES('source-node','instance-1','file-node','approved',1)")
        conn.execute("INSERT INTO node_submissions(id,node_instance_id,attempt_no,idempotency_key,payload_snapshot,status,submitted_at) VALUES('submission','source-node',1,'source-key','{}','approved',?)", (now,))
        conn.execute("INSERT INTO student_uploaded_files(id,node_instance_id,student_account_id,submission_id,storage_key,original_name,content_type,size_bytes,sha256,etag,created_at) VALUES('file','source-node',1,'submission','private/file',?,'application/octet-stream',?,?,'etag',?)", (filename, len(data), hashlib.sha256(data).hexdigest(), now))
        conn.execute("INSERT INTO flows(id,name,status,owner_id,created_at,updated_at) VALUES('target-flow','论文内容','published',1,?,?)", (now, now))
        conn.execute("INSERT INTO flow_versions(id,flow_id,version_no,config_snapshot,config_hash,published_by,published_at) VALUES('target-version','target-flow',1,?,'target-hash',1,?)", (json.dumps({"nodes": [{"id": "form", "kind": "form", "title": "学生信息", "infoFields": [{"id": "major", "type": "text", "label": "所学专业", "required": False}]}], "edges": []}), now))
        conn.execute("INSERT INTO flow_roster_entries(flow_id,student_no,name,created_at,updated_at,updated_by) VALUES('target-flow','1','Alice',?,?,1)", (now, now))
        conn.execute("INSERT INTO flow_instances(id,flow_version_id,student_account_id,started_at,last_active_at) VALUES('target-instance','target-version',1,?,?)", (now, now))
        conn.execute("INSERT INTO node_instances(id,flow_instance_id,node_key,status) VALUES('target-node','target-instance','form','available')")
    parent = memory_flow_sessions._append_flow_event(first["path"], first["meta"], first["flow"],
        event_type="attachment.registered", key="attachment", actor="student", occurred_at=now,
        source={"entityType": "node_submission", "nodeKey": "file-node", "nodeInstanceId": "source-node", "submissionId": "submission", "attemptNo": 1},
        payload={"attachment": {"resourceId": "file", "resourceType": "student_upload", "role": "submission", "originalName": filename, "sha256": hashlib.sha256(data).hexdigest(), "sizeBytes": len(data), "sourceVersion": 1}})
    scope = copy.deepcopy(first["scope"])
    scope["sourceWatermarks"][first["sid"]] = 26
    response = execute_request({"action": "get_session_events", "scope": scope, "input": {"sessionRef": first["sid"], "fromSeq": 26}})
    assert parent["eventId"] in response["evidenceRefs"]
    return {"tx": tx, "session": first, "scope": scope, "data": data, "parent": parent}


def read_file(env, action="read_evidence", **input_value):
    return execute_document_request({"action": action, "scope": env["scope"], "input": {
        "evidenceRef": env["parent"]["eventId"], **input_value}}, read_file=lambda *_: env["data"])


def patch_for(env, reference, value="软件工程"):
    base = {"memoryType": "fact", "evidenceRefs": [reference], "sourceSessionRefs": [env["session"]["sid"]]}
    return {"baseRevisions": {}, "memories": [
        {**base, "localRef": "major-entity", "content": {"category": "entity", "entityType": "major", "name": value}},
        {**base, "localRef": "major-value", "content": {"category": "fact", "subjectLocalRef": "major-entity", "predicate": "专业", "value": value}},
    ], "relations": [], "continuations": []}


def call(env, action, input_value):
    return execute_request({"action": action, "input": input_value, "scope": env["scope"]})


def test_attachment_to_memory_to_cross_flow_prefill_and_audit_then_rejection(attachment):
    env = attachment
    inspected = read_file(env, "inspect_document")
    assert inspected["status"] == "ok" and not inspected["evidenceRefs"]
    parsed = read_file(env)
    assert parsed["status"] == "ok", parsed
    reference = parsed["data"]["fragments"][0]["memoryEvidenceRef"]
    validated = call(env, "validate_memory_patch", patch_for(env, reference))
    assert validated["status"] == "ok", validated
    commit = {**{k: validated["data"][k] for k in ("validatedPatchRef", "validationHash")}, "operationId": env["scope"]["operationId"]}
    committed = call(env, "commit_memory_patch", commit)
    assert committed["status"] == "ok", committed
    target = {"student_account_id": 1, "owner_id": 1, "submission_id": "target-submission", "node_instance_id": "target-node", "flow_id": "target-flow"}
    with closing(get_connection()) as conn:
        result = form_prefill_memories(conn, env["session"]["subject"], target)
        assert len(result["items"]) == 1, result
        assert result["items"][0]["value"] == "软件工程"
        assert "开题.docx" in result["items"][0]["documentSource"]
        audit = audit_memories(conn, {"subject": env["session"]["subject"], "row": target})
        assert any(item["value"] == "软件工程" for item in audit["items"])
    from app.repositories import memory_agent_fill
    preview = memory_agent_fill.read_default_form_prefill("target-node", 1)
    assert preview is not None
    memory_agent_fill.apply_default_form_prefill("target-node", 1, preview["fingerprint"],
        {"f1": {"sources": [{"ref": preview["task"]["memories"][0]["ref"], "value": "软件工程"}]}})
    with closing(get_connection()) as conn:
        draft = conn.execute("SELECT payload,memory_fill_json FROM node_drafts WHERE node_instance_id='target-node'").fetchone()
        assert "软件工程" in draft["payload"]
        assert "开题.docx" in draft["memory_fill_json"]
    with closing(get_connection()) as conn, conn:
        conn.execute("UPDATE node_submissions SET status='rejected' WHERE id='submission'")
        conn.execute("UPDATE node_instances SET status='rejected' WHERE id='source-node'")
    assert read_file(env)["status"] in {"forbidden", "stale_reference"}
    assert call(env, "commit_memory_patch", commit)["status"] == "stale_reference"
    with closing(get_connection()) as conn:
        assert not form_prefill_memories(conn, env["session"]["subject"], target)["items"]
        assert not audit_memories(conn, {"subject": env["session"]["subject"], "row": target})["items"]
    sources.reconcile_source_memories(limit=200)
    assert all(value["status"] == "superseded" for _, value in env["tx"].scan(f"subjects/{env['session']['subject']}/memories/"))


def _expand_class_patch(patch):
    backend = Path(__file__).resolve().parents[1]
    node = backend.parent / ".local/node/bin" / ("node.exe" if os.name == "nt" else "node")
    script = """
        import { readFileSync } from 'node:fs';
        import { createPatchPreparer } from './runtime/memory-agent/core/plugins/memory/semantic-parts.js';
        import { parseMemoryInput } from './runtime/memory-agent/core/plugins/memory/protocol.js';
        const patch = JSON.parse(readFileSync(0, 'utf8'));
        const provider = { async complete(request) {
          if (request.model !== 'test' || request.tools.length || !request.messages[0].content.includes('班级名'))
            throw new Error('Missing field context or invalid provider request');
          return { content: JSON.stringify({ parts: [
            { predicate: 'grade_name', label: '年级', value: '24', span: [0,2] },
            { predicate: 'major_name', label: '专业名称', value: '软件工程', span: [2,6] },
            { predicate: 'class_index', label: '班级序号', value: '3班', span: [6,8] }
          ] }) };
        }};
        const expanded = await createPatchPreparer({provider, model:'test'})(patch);
        console.log(JSON.stringify(parseMemoryInput('validate_memory_patch', JSON.stringify(expanded))));
    """
    result = subprocess.run([str(node), "--input-type=module", "-e", script], cwd=backend, timeout=10,
                            input=json.dumps(patch).encode(), capture_output=True, check=True)
    return json.loads(result.stdout)


@pytest.mark.parametrize("attachment", ["class"], indirect=True)
@pytest.mark.parametrize("legacy", [False, True])
def test_xlsx_class_major_provenance_and_draft(attachment, legacy):
    from app.repositories import memory_agent_fill
    from app.repositories.flow_instances import _draft_value_hash
    from app.services.content_template_engine import run_engine
    from app.services.excel_memory_worker import _select

    env = attachment
    original = "24软件工程3班"
    cell = next(row for row in read_file(env)["data"]["fragments"] if row["locator"]["cell"] == "B1")
    patch = patch_for(env, cell["memoryEvidenceRef"], original)
    patch["memories"][0]["content"]["entityType"] = "class"
    patch["memories"][1]["content"].update(predicate="field-1796314991673", qualifiers={"label": "班级名"})
    if not legacy:
        patch = _expand_class_patch(patch)
        assert len(patch["memories"]) == 5
        invalid = copy.deepcopy(patch)
        invalid["memories"][3]["content"]["qualifiers"]["span"] = [2, 5]
        assert call(env, "validate_memory_patch", invalid)["status"] == "insufficient_evidence"
    validated = call(env, "validate_memory_patch", patch)
    assert validated["status"] == "ok", validated
    receipt = call(env, "commit_memory_patch", {
        **{k: validated["data"][k] for k in ("validatedPatchRef", "validationHash")},
        "operationId": env["scope"]["operationId"]})
    assert receipt["status"] == "ok", receipt
    target = {"student_account_id": 1, "owner_id": 1, "submission_id": None,
              "node_instance_id": "target-node", "flow_id": "target-flow"}
    with closing(get_connection()) as conn:
        items = read_global_variable_collection(conn, env["session"]["subject"], target,
                                                purpose="workbook_prefill")["items"]
    by_label = {item["label"]: item for item in items}
    assert by_label["班级名"]["value"] == original
    if not legacy:
        assert by_label["专业名称"]["value"] == "软件工程"
        assert by_label["专业名称"]["evidenceRefs"] == [cell["memoryEvidenceRef"]]
        saved = env["tx"].get(f"subjects/{env['session']['subject']}/memories/{by_label['专业名称']['memoryRef']}")
        assert saved["derivedFromMemoryRef"] == by_label["班级名"]["memoryRef"]
        assert memory_agent_fill._memory_value(saved, {"predicate": "专业名", "dataType": "text"}) == "软件工程"
        fields = [{"fieldId": "A2", "fieldLabel": "所学专业", "dataType": "text", "sheetName": "Sheet"}]
        resolution = run_engine({"action": "resolve_workbook", "fields": fields, "candidates": items,
                                 "allowed": {"A2": [item["ref"] for item in items]}})
        assert _select(fields, items, resolution) == [{"fieldId": "A2", "value": "软件工程"}]

    preview = memory_agent_fill.read_default_form_prefill("target-node", 1)
    ref = next(item["ref"] for item in preview["task"]["memories"] if item["label"] == "班级名")
    for value in (original, "软件工程"):
        memory_agent_fill.apply_default_form_prefill("target-node", 1, preview["fingerprint"],
            {"f1": {"sources": [{"ref": ref, "value": value}]}})
        with closing(get_connection()) as conn:
            draft = conn.execute("SELECT payload,memory_fill_json FROM node_drafts WHERE node_instance_id='target-node'").fetchone()
        if value == original:
            assert draft is None
            continue
        assert json.loads(draft["payload"]) == {"major": "软件工程"}
        lineage = json.loads(draft["memory_fill_json"])["major"]
        assert lineage["valueHash"] == _draft_value_hash("软件工程")
        assert "学籍.xlsx" in lineage["sourceDescription"] and "B1" in lineage["sourceDescription"]
    with closing(get_connection()) as conn, conn:
        conn.execute("UPDATE node_submissions SET status='rejected' WHERE id='submission'")
        for purpose in ("workbook_prefill", "form_prefill"):
            assert not read_global_variable_collection(conn, env["session"]["subject"], target,
                                                       purpose=purpose)["items"]
    if not legacy:
        from app.repositories.student_companion import set_memory_status, update_memory
        parent_ref = by_label["班级名"]["memoryRef"]
        child_key = f"subjects/{env['session']['subject']}/memories/{by_label['专业名称']['memoryRef']}"
        update_memory(1, parent_ref, content="班级已更正")
        assert env["tx"].get(child_key)["status"] == "superseded"
        set_memory_status(1, parent_ref, "deleted")
        assert env["tx"].get(child_key)["content"] == "[erased]"


def test_unread_invented_and_metadata_only_document_facts_are_rejected(attachment):
    env = attachment
    assert call(env, "validate_memory_patch", patch_for(env, "f" * 64))["status"] != "ok"
    assert call(env, "validate_memory_patch", patch_for(env, env["parent"]["eventId"]))["status"] != "ok"
    read = read_file(env)
    ref = read["data"]["fragments"][0]["memoryEvidenceRef"]
    assert call(env, "validate_memory_patch", patch_for(env, ref, "不存在的专业"))["status"] == "insufficient_evidence"
    untyped = patch_for(env, ref)
    untyped["memories"] = [{**untyped["memories"][0], "content": "Invented document claim"}]
    assert call(env, "validate_memory_patch", untyped)["status"] == "insufficient_evidence"
    validated = call(env, "validate_memory_patch", patch_for(env, ref))
    with closing(get_connection()) as conn, conn:
        conn.execute("UPDATE student_uploaded_files SET sha256=? WHERE id='file'", ("0" * 64,))
    assert call(env, "commit_memory_patch", {"validatedPatchRef": validated["data"]["validatedPatchRef"], "validationHash": validated["data"]["validationHash"], "operationId": env["scope"]["operationId"]})["status"] == "stale_reference"


def test_rejected_history_hidden_and_pdf_not_downloaded(attachment):
    env = attachment
    with closing(get_connection()) as conn, conn:
        conn.execute("UPDATE node_submissions SET status='rejected' WHERE id='submission'")
    events = call(env, "get_session_events", {"sessionRef": env["session"]["sid"], "fromSeq": 26})
    assert not events["data"]["events"]
    with closing(get_connection()) as conn, conn:
        conn.execute("UPDATE node_submissions SET status='approved' WHERE id='submission'")
    records = [json.loads(row) for row in env["session"]["path"].read_text(encoding="utf-8").splitlines()]
    records[-1]["payload"]["attachment"]["originalName"] = "deferred.pdf"
    env["session"]["path"].write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in records), encoding="utf-8")
    result = execute_document_request({"action": "read_evidence", "scope": env["scope"], "input": {"evidenceRef": env["parent"]["eventId"]}}, read_file=lambda *_: pytest.fail("PDF must not download"))
    assert result["issues"][0]["code"] == "unsupported_format"


def test_fragment_issue_and_commit_through_authenticated_owner_ipc(attachment, tmp_path, monkeypatch):
    from test_memory_agent_integration import IsolatedOwner
    from app.core import extension_state
    from app.core.config import settings

    env = attachment
    root = env["tx"].owner.root
    owner = IsolatedOwner(root, {**__import__("os").environ, "DATABASE_PATH": settings.database_path})
    owner._stop_stale_root(root)
    store = extension_state.JournalStore(root)
    seeded = extension_state.Transaction(store)
    for key, value in {**env["tx"].owner.data, **env["tx"].changes}.items():
        seeded.changes[key] = copy.deepcopy(value)
    store.commit(seeded, __import__("uuid").uuid4().hex, {"seed": True})
    store.log.close()
    store.lock.close()
    owner.start()
    token = extension_state._active.set(None)
    try:
        monkeypatch.setattr(extension_state, "state_root", lambda: root)
        parsed = read_file(env)
        assert parsed["status"] == "ok", parsed
        reference = parsed["data"]["fragments"][0]["memoryEvidenceRef"]
        validated = call(env, "validate_memory_patch", patch_for(env, reference))
        assert validated["status"] == "ok", validated
        committed = call(
            env,
            "commit_memory_patch",
            {
                "validatedPatchRef": validated["data"]["validatedPatchRef"],
                "validationHash": validated["data"]["validationHash"],
                "operationId": env["scope"]["operationId"],
            },
        )
        assert committed["status"] == "ok", committed
    finally:
        owner.stop()
        extension_state._active.reset(token)
