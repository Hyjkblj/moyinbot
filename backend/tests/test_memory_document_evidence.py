import hashlib
import io
import json
from contextlib import closing

import pymupdf
import pytest

from app.core.config import settings
from app.core.database import SCHEMA, get_connection
from app.repositories import memory_flow_sessions
from app.services import memory_document_evidence
from app.services.memory_document_evidence import execute_request
from app.services.object_storage import ObjectStorage, ObjectStorageLimitExceeded


@pytest.fixture
def evidence(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "database_path", str(tmp_path / "app.db"))
    with pymupdf.open() as pdf:
        pdf.new_page().insert_text((40, 40), "Synthetic attachment")
        data = pdf.tobytes()
    digest = hashlib.sha256(data).hexdigest()
    created = "2026-11-28T10:00:00.000Z"
    node = {"id": "node", "kind": "file", "templateAsset": {"assetId": "template"}}
    config = json.dumps({"nodes": [node], "edges": []})
    with closing(get_connection()) as connection, connection:
        connection.executescript(SCHEMA)
    from app.core.private_task_migration import migrate_private_tasks
    from app.core.flow_actor_migration import migrate_flow_actors
    migrate_private_tasks()
    migrate_flow_actors()
    with closing(get_connection()) as connection, connection:
        for column in ("user_id", "user_generation"):
            connection.execute(f"ALTER TABLE student_accounts ADD COLUMN {column} TEXT")
        connection.execute("CREATE UNIQUE INDEX idx_student_accounts_unified_user ON student_accounts(user_id, user_generation) WHERE user_id IS NOT NULL")
        connection.execute("INSERT INTO teacher_accounts (id,employee_no,name,password_hash,created_at,updated_at) VALUES (1,'10001','Teacher','-',?,?)", (created, created))
        for student_id, name in [(1, "Alice"), (2, "Bob")]:
            connection.execute("INSERT INTO student_accounts (id,student_no,name,password_hash,created_at,updated_at) VALUES (?,?,?,'-',?,?)", (student_id, str(student_id), name, created, created))
        connection.execute("INSERT INTO flows (id,name,status,created_at,updated_at) VALUES ('flow','Flow','published',?,?)", (created, created))
        connection.execute("INSERT INTO flow_versions (id,flow_id,version_no,config_snapshot,config_hash,published_by,published_at) VALUES ('version','flow',1,?,'config','1',?)", (config, created))
        connection.execute("INSERT INTO flow_roster_entries (flow_id,student_no,name,created_at,updated_at,updated_by) VALUES ('flow','1','Alice',?,?,'1')", (created, created))
        connection.execute("INSERT INTO flow_instances (id,flow_version_id,student_account_id,started_at,last_active_at) VALUES ('instance','version',1,?,?)", (created, created))
        connection.execute("INSERT INTO node_instances (id,flow_instance_id,node_key,status,attempt_no) VALUES ('node-instance','instance','node','approved',1)")
        connection.execute(
            """INSERT INTO node_submissions
               (id,node_instance_id,attempt_no,idempotency_key,payload_snapshot,status,submitted_at)
               VALUES ('submission','node-instance',1,'key','{}','approved',?)""",
            (created,),
        )
        connection.execute("INSERT INTO student_uploaded_files (id,node_instance_id,student_account_id,submission_id,storage_key,original_name,content_type,size_bytes,sha256,etag,created_at) VALUES ('file','node-instance',1,'submission','private/file','source.pdf','application/pdf',?,?,'etag',?)", (len(data), digest, created))
        connection.execute("INSERT INTO flow_assets (id,asset_kind,flow_id,node_key,storage_key,original_name,content_type,size_bytes,sha256,etag,created_by,created_at) VALUES ('template','template','flow','node','private/template','template.pdf','application/pdf',?,?,'etag',1,?)", (len(data), digest, created))
        subject, flow, _ = memory_flow_sessions._session_scope(connection, 1, "instance")
    session_id, path = memory_flow_sessions._session_path(flow, subject)
    meta = memory_flow_sessions._meta(session_id, subject, flow)
    source = {"nodeKey": "node", "nodeInstanceId": "node-instance"}
    events = {}
    for resource, kind, role, version, details in [
        ("file", "student_upload", "submission", 1, {"entityType": "node_submission", "submissionId": "submission", "attemptNo": 1}),
        ("template", "flow_asset", "template", "version", {"entityType": "node_instance"}),
    ]:
        record = memory_flow_sessions._append_flow_event(
            path, meta, flow, event_type="attachment.registered", key=resource,
            actor="system", occurred_at=created, source={**source, **details},
            payload={"attachment": {"resourceId": resource, "resourceType": kind, "role": role,
                                    "sha256": digest, "sizeBytes": len(data), "sourceVersion": version}},
        )
        events[resource] = record["eventId"]
    context = {"sessionId": session_id, "subject": subject, "flow": flow,
               "purpose": "memory_extraction", "asOfSessionSeq": 2}
    return {"action": "read", "context": context, "evidenceRef": events["file"],
            "locator": {"format": "pdf", "fromPage": 1}, "offset": 0}, events, data


@pytest.mark.parametrize("resource", ["file", "template"])
def test_reads_exact_attachment_with_source_metadata(evidence, resource):
    request, events, data = evidence
    keys = []

    def read_file(key, limit):
        keys.append(key)
        assert len(data) <= limit
        return data

    result = execute_request({**request, "evidenceRef": events[resource]}, read_file=read_file)
    assert result["status"] == "ok"
    assert result["evidenceRef"] == events[resource]
    assert result["sha256"] == hashlib.sha256(data).hexdigest()
    assert "Synthetic attachment" in json.dumps(result["fragments"])
    assert keys == ["private/" + resource]


def test_republished_session_reads_the_retained_submission_attachment(evidence):
    request, events, data = evidence
    with closing(get_connection()) as connection, connection:
        connection.execute(
            """INSERT INTO flow_versions(id,flow_id,version_no,config_snapshot,config_hash,published_by,published_at)
               SELECT 'replacement',flow_id,2,?,'new-config',published_by,published_at
               FROM flow_versions WHERE id='version'""",
            (json.dumps({"nodes": [{"id": "node", "kind": "file"}], "edges": []}),),
        )
        connection.execute("UPDATE flow_instances SET flow_version_id='replacement'")
        connection.execute("UPDATE flow_versions SET status='disabled' WHERE id='version'")
    result = execute_request(request, read_file=lambda *_: data)
    assert result["status"] == "ok"
    assert result["evidenceRef"] == events["file"]
    old_template = execute_request({**request, "evidenceRef": events["template"]}, read_file=lambda *_: data)
    assert old_template == {"status": "stale_reference", "coverage": "partial"}


@pytest.mark.parametrize("condition", ["student", "watermark", "roster", "file_hash", "cursor_hash", "asset_removed", "frozen"])
def test_refuses_stale_or_unauthorized_reference_before_downloading(evidence, condition, tmp_path):
    request, events, _ = evidence
    context = request["context"]
    with closing(get_connection()) as connection, connection:
        if condition == "student":
            context["subject"] = {**context["subject"], "userId": "2"}
        elif condition == "watermark":
            context["asOfSessionSeq"] = 0
        elif condition == "roster":
            connection.execute("UPDATE flow_roster_entries SET status='revoked'")
        elif condition == "file_hash":
            connection.execute("UPDATE student_uploaded_files SET sha256=?", ("0" * 64,))
        elif condition == "cursor_hash":
            request["expectedSha256"] = "0" * 64
        elif condition == "asset_removed":
            request["evidenceRef"] = events["template"]
            connection.execute("UPDATE flow_versions SET config_snapshot=?", (json.dumps({"nodes": [{"id": "node", "kind": "file"}]}),))
        elif condition == "frozen":
            subject = context["subject"]
            identity = f"student:{subject['userId']}:{subject['accountGeneration']}"
            (tmp_path / "extension-deletions.json").write_text(json.dumps({"schemaVersion": 1, "subjects": {identity: {"status": "deleting"}}}))

    def forbidden_read(*args):
        pytest.fail("storage must not be read")

    result = execute_request(request, read_file=forbidden_read)
    assert result["status"] == ("stale_reference" if condition in {"file_hash", "cursor_hash", "asset_removed"} else "forbidden")
    assert "fragments" not in result


def test_discards_parsed_text_if_roster_access_changes_during_download(evidence):
    request, _, data = evidence

    def read_file(*args):
        with closing(get_connection()) as connection, connection:
            connection.execute("UPDATE flow_roster_entries SET status='revoked'")
        return data

    assert execute_request(request, read_file=read_file) == {"status": "forbidden", "coverage": "partial"}


def test_bounded_oss_stream_closes_when_content_exceeds_limit():
    response = io.BytesIO(b"too many bytes")
    response.status = 200

    class Bucket:
        def get_object(self, key):
            assert key == "private/file"
            return response

    storage = ObjectStorage.from_bucket(Bucket(), prefix="private", expires=60)
    with pytest.raises(ObjectStorageLimitExceeded):
        storage.read_object_bounded("private/file", 4)
    assert response.closed


def test_evidence_reports_storage_limit_without_treating_reference_as_stale(evidence, monkeypatch):
    request, _, _ = evidence

    class Storage:
        def read_object_bounded(self, *_args):
            raise ObjectStorageLimitExceeded("too large")

    monkeypatch.setattr(memory_document_evidence, "get_object_storage", lambda: Storage())
    assert execute_request(request) == {"status": "limit_exceeded", "coverage": "partial"}
