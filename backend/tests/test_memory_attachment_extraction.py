"""Non-PDF files become located evidence, then reusable, revocable OA memories."""
import copy
import hashlib
import io
import json
import uuid
from contextlib import closing

import pytest
from docx import Document
from openpyxl import Workbook

from app.core.database import get_connection
from app.repositories import memory_agent_queries as queries, memory_document_sources as sources, memory_flow_sessions
from app.repositories.memory_consistency_sources import form_prefill_memories, audit_memories
from app.services.memory_agent_gateway import execute_request, execute_document_request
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
        import xlwt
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
def attachment(query_state):
    tx, (first, _) = query_state
    data = sample("docx")
    now = queries.now()
    node = {"id": "file-node", "kind": "file", "title": "开题报告"}
    with closing(get_connection()) as conn, conn:
        conn.execute("ALTER TABLE student_accounts ADD COLUMN phone TEXT")
        conn.execute("UPDATE student_accounts SET phone='13000000001' WHERE id=1")
        conn.execute("INSERT INTO teacher_accounts(id,employee_no,name,password_hash,created_at,updated_at) VALUES(1,'001','教师','-',?,?)", (now, now))
        conn.execute("UPDATE flows SET owner_id=1")
        conn.execute("UPDATE flow_versions SET config_snapshot=?", (json.dumps({"nodes": [node], "edges": []}),))
        conn.execute("UPDATE flow_instances SET status='completed',completed_at=? WHERE id='instance-1'", (now,))
        conn.execute("INSERT INTO node_instances(id,flow_instance_id,node_key,status,attempt_no) VALUES('source-node','instance-1','file-node','approved',1)")
        conn.execute("INSERT INTO node_submissions(id,node_instance_id,attempt_no,idempotency_key,payload_snapshot,status,submitted_at) VALUES('submission','source-node',1,'source-key','{}','approved',?)", (now,))
        conn.execute("INSERT INTO student_uploaded_files(id,node_instance_id,student_account_id,submission_id,storage_key,original_name,content_type,size_bytes,sha256,etag,created_at) VALUES('file','source-node',1,'submission','private/file','开题.docx','application/octet-stream',?,?,'etag',?)", (len(data), hashlib.sha256(data).hexdigest(), now))
        conn.execute("INSERT INTO flows(id,name,status,owner_id,created_at,updated_at) VALUES('target-flow','论文内容','published',1,?,?)", (now, now))
        conn.execute("INSERT INTO flow_versions(id,flow_id,version_no,config_snapshot,config_hash,published_by,published_at) VALUES('target-version','target-flow',1,?,'target-hash',1,?)", (json.dumps({"nodes": [{"id": "form", "kind": "form", "title": "学生信息", "infoFields": [{"id": "major", "type": "text", "label": "所学专业", "required": False}]}], "edges": []}), now))
        conn.execute("INSERT INTO flow_roster_entries(flow_id,student_no,name,created_at,updated_at,updated_by) VALUES('target-flow','1','Alice',?,?,1)", (now, now))
        conn.execute("INSERT INTO flow_instances(id,flow_version_id,student_account_id,started_at,last_active_at) VALUES('target-instance','target-version',1,?,?)", (now, now))
        conn.execute("INSERT INTO node_instances(id,flow_instance_id,node_key,status) VALUES('target-node','target-instance','form','available')")
    parent = memory_flow_sessions._append_flow_event(first["path"], first["meta"], first["flow"],
        event_type="attachment.registered", key="attachment", actor="student", occurred_at=now,
        source={"entityType": "node_submission", "nodeKey": "file-node", "nodeInstanceId": "source-node", "submissionId": "submission", "attemptNo": 1},
        payload={"attachment": {"resourceId": "file", "resourceType": "student_upload", "role": "submission", "originalName": "开题.docx", "sha256": hashlib.sha256(data).hexdigest(), "sizeBytes": len(data), "sourceVersion": 1}})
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


def test_fragment_issue_and_commit_cross_actual_json_owner_ipc(attachment, monkeypatch):
    from app.core import extension_state
    from app.core.config import settings
    env = attachment
    # Preserve this fixture's seed in a real owner journal, then remove the
    # in-process test transaction so every command goes through authenticated IPC.
    store = extension_state.JournalStore(env["tx"].owner.root)
    seeded = extension_state.Transaction(store)
    for key, value in {**env["tx"].owner.data, **env["tx"].changes}.items():
        seeded.changes[key] = copy.deepcopy(value)
    store.commit(seeded, uuid.uuid4().hex, {"seed": True})
    store.log.close()
    store.lock.close()
    monkeypatch.setenv("DATABASE_PATH", settings.database_path)
    token = extension_state._active.set(None)
    try:
        parsed = read_file(env)
        assert parsed["status"] == "ok", parsed
        reference = parsed["data"]["fragments"][0]["memoryEvidenceRef"]
        validated = call(env, "validate_memory_patch", patch_for(env, reference))
        assert validated["status"] == "ok", validated
        committed = call(env, "commit_memory_patch", {"validatedPatchRef": validated["data"]["validatedPatchRef"],
            "validationHash": validated["data"]["validationHash"], "operationId": env["scope"]["operationId"]})
        assert committed["status"] == "ok", committed
    finally:
        extension_state.shutdown_existing()
        extension_state._active.reset(token)
