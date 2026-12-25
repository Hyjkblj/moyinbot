"""Student memory fill through the HTTP, JSON owner and draft database boundaries."""

import asyncio
import hashlib
import json
import os
import subprocess
import sys
import sqlite3
from contextlib import closing
from io import BytesIO

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from openpyxl import Workbook, load_workbook
from test_memory_agent_integration import BACKEND, NODE, IsolatedOwner

from app.api.routes.student_memory_fill import router
from app.core.config import settings
from app.core import private_task_migration
from app.core.database import SCHEMA, _apply_unified_identity_anchors, get_connection
from app.core.extension_state import state_root, subject_key
from app.repositories import flow_instances, memory_agent_fill, memory_flow_sessions, memory_prefill_jobs
from app.repositories.flow_instances import get_instance, save_node_draft
from app.repositories.memory_agent_queries import digest
from app.services import memory_consistency_runner, memory_fill_artifacts, memory_prefill_worker
from app.services.memory_agent_fill_worker import run_one_memory_fill_job
from app.services.memory_fill_application_worker import run_one_memory_fill_application
from app.services.object_storage import UploadedObject
from app.services.security import create_session


def test_semantic_prefill_uses_only_verified_unique_source_spans():
    memories = [
        {"ref": "m1", "memoryRef": "record-1", "label": "专业班级",
         "value": "软件工程专业，2024级1班", "status": "active"},
        {"ref": "m2", "memoryRef": "record-2", "label": "专业班级",
         "value": "软件工程专业，2024级2班", "status": "active"},
    ]
    match = {"sources": [{"ref": "m1", "value": "软件工程专业"},
                         {"ref": "m2", "value": "软件工程专业"}]}

    selected, value = memory_agent_fill._verified_semantic_prefill(match, memories, "专业班级")

    assert selected["memoryRef"] == "record-1"
    assert value == "软件工程专业"
    assert memory_agent_fill._verified_semantic_prefill(
        {"sources": [{"ref": "m1", "value": "网络工程"}]}, memories, "专业班级",
    ) is None
    assert memory_agent_fill._verified_semantic_prefill(
        {"sources": [{"ref": "m1", "value": "工程"}]}, memories, "专业班级",
    ) is None
    assert memory_agent_fill._verified_semantic_prefill(
        {"sources": [{"ref": "m1", "value": "软件工程专业"}]}, memories, "专业班级",
    ) is None


def test_semantic_prefill_rejects_the_full_value_for_a_component_field():
    memories = [{
        "ref": "m1", "memoryRef": "record-1", "label": "专业班级",
        "value": "24软件工程3班", "status": "active",
    }]

    assert memory_agent_fill._verified_semantic_prefill(
        {"sources": [{"ref": "m1", "value": "24软件工程3班"}]}, memories, "专业名称",
    ) is None
    selected, value = memory_agent_fill._verified_semantic_prefill(
        {"sources": [{"ref": "m1", "value": "软件工程"}]}, memories, "专业名称",
    )
    assert selected["memoryRef"] == "record-1"
    assert value == "软件工程"


def test_prefill_queue_targets_only_ready_forms_missing_text_values():
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    connection.executescript("""
        CREATE TABLE flow_preview_sessions(flow_instance_id TEXT);
        CREATE TABLE student_accounts(id INTEGER, account_kind TEXT, status TEXT);
        CREATE TABLE node_instances(id TEXT, node_key TEXT, attempt_no INTEGER, status TEXT, flow_instance_id TEXT);
        CREATE TABLE node_drafts(node_instance_id TEXT, payload TEXT);
        CREATE TABLE memory_prefill_jobs(
            id TEXT, node_instance_id TEXT, student_account_id INTEGER, attempt_no INTEGER,
            status TEXT, attempts INTEGER, lease_token TEXT, lease_until TEXT,
            created_at TEXT, updated_at TEXT
        );
    """)
    connection.execute("INSERT INTO student_accounts VALUES (1,'normal','active')")
    connection.executemany(
        "INSERT INTO node_instances VALUES (?,?,?,?,?)",
        [
            ("ready", "ready-form", 0, "available", "instance"),
            ("locked", "locked-form", 0, "locked", "instance"),
            ("complete", "complete-form", 0, "draft", "instance"),
        ],
    )
    connection.execute("INSERT INTO node_drafts VALUES ('complete','{\"major\":\"软件工程\"}')")
    config = {"nodes": [
        {"id": "ready-form", "kind": "form", "infoFields": [
            {"id": "major", "label": "专业", "type": "text", "required": False},
        ]},
        {"id": "locked-form", "kind": "form", "infoFields": [
            {"id": "major", "label": "专业", "type": "text", "required": False},
        ]},
        {"id": "complete-form", "kind": "form", "infoFields": [
            {"id": "major", "label": "专业", "type": "text", "required": False},
        ]},
    ]}

    memory_prefill_jobs.enqueue_available(connection, "instance", 1, config)

    jobs = connection.execute("SELECT node_instance_id,status FROM memory_prefill_jobs").fetchall()
    assert [(row["node_instance_id"], row["status"]) for row in jobs] == [("ready", "queued")]
    connection.close()


def test_flow_entry_prepares_only_available_forms_with_missing_text_answers(monkeypatch):
    fields = [{"id": "major", "label": "专业", "type": "text", "required": False}]
    instance = {
        "config": {"nodes": [
            {"id": "ready-form", "kind": "form", "infoFields": fields},
            {"id": "locked-form", "kind": "form", "infoFields": fields},
            {"id": "complete-form", "kind": "form", "infoFields": fields},
            {"id": "file-node", "kind": "file"},
        ]},
        "nodeInstances": [
            {"id": "ready", "nodeKey": "ready-form", "status": "available", "draft": {}},
            {"id": "locked", "nodeKey": "locked-form", "status": "locked", "draft": {}},
            {"id": "complete", "nodeKey": "complete-form", "status": "draft", "draft": {"major": "软件工程"}},
            {"id": "file", "nodeKey": "file-node", "status": "available", "draft": {}},
        ],
    }
    prepared = []
    queued = []
    monkeypatch.setattr(flow_instances, "get_instance", lambda *_: instance)
    monkeypatch.setattr(memory_prefill_jobs, "enqueue", lambda nodes, account_id: queued.append((nodes, account_id)))

    async def prefill(node_instance_id, account_id):
        prepared.append((node_instance_id, account_id))
        return "instance"

    monkeypatch.setattr(memory_consistency_runner, "prefill_form", prefill)
    result = asyncio.run(memory_consistency_runner.prefill_available_forms("instance", 1))

    assert result is instance
    assert prepared == []
    assert queued == [(["ready"], 1)]
    finished = []
    monkeypatch.setattr(memory_prefill_jobs, "claim_next", lambda: {
        "node_instance_id": "ready", "student_account_id": 1, "attempts": 1, "leaseToken": "lease",
    })
    monkeypatch.setattr(memory_prefill_jobs, "finish", lambda job, status: finished.append((job["node_instance_id"], status)))
    assert asyncio.run(memory_prefill_worker.run_one_memory_prefill_job())
    assert prepared == [("ready", 1)]
    assert finished == [("ready", "completed")]


@pytest.mark.parametrize("mode", ["preview", "on-open", "default"])
def test_cross_flow_fill_uses_approved_field_values_and_revalidates_source(tmp_path, monkeypatch, mode):
    automatic = mode != "preview"
    database_path = str(tmp_path / "cross-flow.db")
    monkeypatch.setattr(settings, "database_path", database_path)
    monkeypatch.setattr(settings, "assistant_chat_enabled", mode in {"preview", "on-open"})
    monkeypatch.setattr(settings, "assistant_chat_base_url", "https://model.invalid")
    monkeypatch.setattr(settings, "assistant_chat_api_key", "test-only")
    monkeypatch.setattr(settings, "assistant_chat_model", "test-model")
    monkeypatch.setenv("DATABASE_PATH", database_path)
    created = "2026-01-02T10:00:00.000Z"
    topic_pair = (
        ("thesis_topic", "专业班级", "research_question", "专业名称", "24软件工程3班")
        if mode == "on-open"
        else ("thesis_topic", "研究主题", "research_question", "拟研究问题", "课题原值")
    )
    pairs = (
        topic_pair,
        ("thesis_advisor", "指导教师", "academic_supervisor", "论文导师", "导师原值"),
        ("thesis_category", "研究类别", "discipline_category", "所属学科门类", "类别原值"),
    )
    answers = {source_id: value for source_id, _, _, _, value in pairs}
    proposal = {"id": "proposal-form", "kind": "form", "title": "开题",
                "infoFields": [{"id": key, "label": label, "type": "text"}
                               for key, label, _, _, _ in pairs]}
    main = {"id": "main-form", "kind": "form", "title": "正文",
            "infoFields": [{"id": key, "label": label, "type": "text"}
                           for _, _, key, label, _ in pairs],
            "memoryFill": {"fields": [
                {"fieldId": target_id, "predicate": target_id, "sourcePolicy": "approved_flow",
                 "sourceForm": {"flowVersionId": "proposal-version", "nodeKey": proposal["id"], "fieldId": source_id}}
                for source_id, _, target_id, _, _ in pairs
            ]}}
    if mode == "default":
        del main["memoryFill"]
        main["infoFields"][0]["label"] = "研究主题"
        main["infoFields"][1]["label"] = "指导教师"
    with closing(get_connection()) as db, db:
        db.executescript(SCHEMA)
        _apply_unified_identity_anchors(db)
        private_task_migration.migrate_private_tasks()
        db.execute("ALTER TABLE student_accounts ADD COLUMN phone TEXT")
        db.execute("ALTER TABLE student_accounts ADD COLUMN phone_verified_at TEXT")
        db.execute("""INSERT INTO student_accounts(id,student_no,name,password_hash,phone,created_at,updated_at)
                      VALUES (1,'001','Student','-','13000000001',?,?)""", (created, created))
        for name, node, flow_status, node_status, attempt in (
            ("proposal", proposal, "completed", "approved", 1),
            ("main", main, "in_progress", "available", 0),
        ):
            db.execute("""INSERT INTO flows(id,name,owner_id,status,created_at,updated_at)
                          VALUES (?,?,'teacher','published',?,?)""",
                       (name, "论文开题" if name == "proposal" else "论文开题确认", created, created))
            db.execute("""INSERT INTO flow_versions(id,flow_id,version_no,config_snapshot,config_hash,published_by,published_at)
                          VALUES (?,?,1,?,'config','teacher',?)""",
                       (f"{name}-version", name, json.dumps({"nodes": [node], "edges": []}), created))
            db.execute("""INSERT INTO flow_roster_entries(flow_id,student_no,name,created_at,updated_at,updated_by)
                          VALUES (?,'001','Student',?,?,'teacher')""", (name, created, created))
            db.execute("""INSERT INTO flow_instances(id,flow_version_id,student_account_id,status,started_at,last_active_at)
                          VALUES (?,?,1,?,?,?)""", (f"{name}-instance", f"{name}-version", flow_status, created, created))
            db.execute("""INSERT INTO node_instances(id,flow_instance_id,node_key,status,attempt_no)
                          VALUES (?,?,?,?,?)""", (f"{name}-node", f"{name}-instance", node["id"], node_status, attempt))
        db.execute("""INSERT INTO node_submissions(id,node_instance_id,attempt_no,idempotency_key,payload_snapshot,status,submitted_at)
                      VALUES ('submission','proposal-node',1,'submission',?,'approved',?)""",
                   (json.dumps(answers), created))
        student, flow, subject = memory_flow_sessions._session_scope(db, 1, "proposal-instance")

    session, ledger = memory_flow_sessions._session_path(flow, student)
    evidence = memory_flow_sessions._append_flow_event(
        ledger, memory_flow_sessions._meta(session, student, flow), flow, event_type="flow.node_submitted",
        key="node-submission:submission", actor="student", occurred_at=created,
        source={"entityType": "node_submission", "nodeKey": "proposal-form", "nodeInstanceId": "proposal-node",
                "submissionId": "submission", "attemptNo": 1},
        payload={"payloadSnapshot": answers},
    )
    memory = {"status": "proposed", "version": 1, "memoryType": "fact", "createdAt": created,
              "sourceType": "business_event", "sourceSessionRefs": [session],
              "sourceWatermarks": {session: 1}, "evidenceRefs": [evidence["eventId"]],
              "evidenceDigests": {evidence["eventId"]: digest(evidence)}}
    records = {
        "topic": {"category": "fact", "predicate": "model_topic", "value": answers["thesis_topic"],
                  "qualifiers": {"context": "proposal"}},
        "advisor": {"category": "entity", "entityType": "person", "name": answers["thesis_advisor"]},
        "wrong": {"category": "fact", "predicate": "research_question", "value": "其他内容"},
    }
    owner = IsolatedOwner(state_root(), os.environ.copy())
    owner.offline({f"subjects/{subject}/memories/{key}": {**memory, "content": content}
                   for key, content in records.items()})

    async def match_mapped_sources(task, _config, *, prefill=False, **_):
        assert prefill is True
        assert all(set(memory) == {"ref", "label", "value", "flowTitle", "nodeTitle"}
                   for memory in task["memories"])
        matches = {}
        for field in task["fields"]:
            source = next(item for item in task["memories"] if item["ref"] == field["sourceRef"])
            value = "软件工程" if field["label"] == "专业名称" else source["value"]
            matches[field["ref"]] = {"sources": [{"ref": source["ref"], "value": value}]}
        return {"matches": matches}

    if mode == "on-open":
        monkeypatch.setattr(memory_consistency_runner, "_run_matching", match_mapped_sources)

    async def runner(job, **_):
        scope = job["scope"]

        async def action(name, inputs):
            result = await asyncio.to_thread(memory_agent_fill.execute_fill_action, name, inputs, scope)
            assert result["status"] == "ok", result
            return result["data"]

        target = await action("get_fill_target", {})
        mapped = {field["label"]: field["mappedMemoryRefs"] for field in target["fields"]}
        assert mapped["拟研究问题"] == ["topic"]
        assert mapped["论文导师"] == ["advisor"]
        assert len(mapped["所属学科门类"]) == 1
        assert set(target["memoryRefs"]) == {"topic", "advisor", *mapped["所属学科门类"]}
        resolved = await action("resolve_memory_variables", {"variables": [
            {"targetItemRef": field["fieldRef"], "memoryRefs": field["mappedMemoryRefs"], "query": field["label"]}
            for field in target["fields"]
        ]})
        plan = await action("preview_fill_patch", {"assignments": [
            {"fieldRef": row["targetItemRef"], "resolutionRef": row["resolutionRef"]}
            for row in resolved["resolutions"]
        ]})
        return {"operationId": scope["operationId"], "status": "ready", "fillPlanRef": plan["fillPlanRef"]}

    app = FastAPI()
    app.include_router(router)
    base = "/node-instances/main-node/memory-fill"
    try:
        owner.start()
        if automatic:
            with TestClient(app) as client:
                assert client.post(base + "/prefill").status_code == 401
                client.cookies.set("oa_session", create_session(1))
                assert client.post(base + "/prefill", headers={"X-Flow-Preview-Token": "preview"}).status_code == 403
                with closing(get_connection()) as db, db:
                    db.execute("UPDATE flow_roster_entries SET status='revoked' WHERE flow_id='proposal'")
                response = client.post(base + "/prefill")
                assert response.status_code == 200, response.text
                assert response.json()["nodeInstances"][0]["draftRevision"] == 0
                with closing(get_connection()) as db, db:
                    db.execute("UPDATE flow_roster_entries SET status='active' WHERE flow_id='proposal'")

                response = client.post(base + "/prefill")
                assert response.status_code == 200, response.text
                assert response.headers["cache-control"] == "no-store"
                filled = response.json()["nodeInstances"][0]
                assert filled["draftRevision"] == 1
                topic_value = "软件工程" if mode == "on-open" else answers["thesis_topic"]
                assert filled["draft"] == {"research_question": topic_value,
                                           "academic_supervisor": answers["thesis_advisor"]}
                assert {item["fieldId"] for item in filled["draftMemoryFill"]} == set(filled["draft"])
                assert all("开题" in item["sourceDescription"] for item in filled["draftMemoryFill"])
                assert client.post(base + "/prefill").json()["nodeInstances"][0]["draftRevision"] == 1

                saved = save_node_draft("main-node", 1, {"research_question": "学生自己的主题",
                                                        "academic_supervisor": ""},
                                        expected_draft_revision=1)["nodeInstances"][0]
                reopened = client.post(base + "/prefill").json()["nodeInstances"][0]
                assert reopened["draftRevision"] == saved["draftRevision"]
                assert reopened["draft"] == saved["draft"]
                assert reopened["draftMemoryFill"] == []
            return
        repair = {
            "scope": {"taskId": "repair-thesis", "operationId": "repair-thesis", "taskKind": "extract",
                      "purpose": "memory_extraction", "subject": student, "authorizedSessionRefs": [session],
                      "sourceWatermarks": {session: 1},
                      "callBudget": {"maxCalls": 8, "maxReferences": 24, "maxResultBytes": 98_304}},
            "sequence": 1, "submissionId": "submission", "fieldIds": ["thesis_category"],
        }
        result = subprocess.run(
            [str(NODE), str(BACKEND / "runtime/memory-agent/core/plugins/memory/approved-form-refresh.js")],
            input=json.dumps(repair), capture_output=True, encoding="utf-8", cwd=BACKEND,
            env={**owner.env, "MOYIN_BACKEND_DIRECTORY": str(BACKEND), "MOYIN_BACKEND_PYTHON": sys.executable},
            timeout=40,
        )
        assert result.returncode == 0, result.stderr
        assert json.loads(result.stdout) == {"fieldCount": 1}
        assert answers["thesis_category"] not in result.stdout
        with TestClient(app) as client:
            client.cookies.set("oa_session", create_session(1))
            expected = {target_id: value for _, _, target_id, _, value in pairs}

            def preview(operation):
                response = client.post(base + "/previews", json={"operationId": operation, "fieldIds": list(expected)})
                assert response.status_code == 202, response.text
                assert asyncio.run(run_one_memory_fill_job(runner=runner))
                response = client.get(f"{base}/previews/{operation}")
                assert response.status_code == 200, response.text
                data = response.json()
                assert {item["fieldId"]: item["value"] for item in data["items"]} == expected
                assert all("开题" in item["sourceDescription"] for item in data["items"])
                return {"operationId": operation, "fillPlanRef": data["fillPlanRef"],
                        "itemRefs": [item["itemRef"] for item in data["items"]],
                        "expectedDraftRevision": data["draftRevision"]}

            revoked = preview("revoked-source")
            with closing(get_connection()) as db, db:
                db.execute("UPDATE flow_roster_entries SET status='revoked' WHERE flow_id='proposal'")
            assert client.post(base + "/applications", json=revoked).status_code == 409
            with closing(get_connection()) as db, db:
                assert db.execute("SELECT COUNT(*) FROM node_drafts").fetchone()[0] == 0
                db.execute("UPDATE flow_roster_entries SET status='active' WHERE flow_id='proposal'")

            response = client.post(base + "/applications", json=preview("approved-source"))
            assert response.status_code == 200, response.text
            with closing(get_connection()) as db:
                draft = db.execute("SELECT payload,memory_fill_json FROM node_drafts WHERE node_instance_id='main-node'").fetchone()
            assert json.loads(draft["payload"]) == expected
            assert {item["memoryStatus"] for item in json.loads(draft["memory_fill_json"]).values()} == {"proposed"}
    finally:
        owner.stop()


def test_student_fill_is_private_idempotent_and_rejects_stale_draft(tmp_path, monkeypatch):
    database_path = str(tmp_path / "app.db")
    chat_root = tmp_path / "chat-root"
    monkeypatch.setattr(settings, "database_path", database_path)
    monkeypatch.setattr(settings, "assistant_chat_enabled", True)
    monkeypatch.setattr(settings, "assistant_chat_api_key", "test-only")
    monkeypatch.setattr(settings, "assistant_chat_model", "test-model")
    monkeypatch.setenv("DATABASE_PATH", database_path)
    monkeypatch.setenv("MOYIN_MEMORY_CHAT_ROOT", str(chat_root))
    created = "2024-01-02T10:00:00.000Z"
    node = {
        "id": "form", "kind": "form", "title": "Registration",
        "infoFields": [{"id": "code", "label": "Code", "type": "text", "required": True}],
        "memoryFill": {"fields": [
            {"fieldId": "code", "predicate": "registration_code", "sourcePolicy": "student_chat"},
        ]},
    }
    template_path = tmp_path / "Registration.xlsx"
    workbook = Workbook()
    workbook.active.title = "Registration"
    workbook.save(template_path)
    workbook.close()
    template_bytes = template_path.read_bytes()
    template_sha = hashlib.sha256(template_bytes).hexdigest()
    template_key = "private/template.xlsx"
    xlsx_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    workbook_node = {
        "id": "upload", "kind": "file", "title": "Registration workbook",
        "fileExtensions": "xlsx",
        "templateAsset": {"assetId": "template", "contentType": xlsx_type,
                          "originalName": template_path.name, "sha256": template_sha,
                          "sizeBytes": len(template_bytes)},
        "memoryFill": {"templateSha256": template_sha, "cells": [{
            "fieldId": "code", "fieldLabel": "Code", "sheetName": "Registration",
            "cellAddress": "B3", "dataType": "text", "predicate": "registration_code",
            "sourcePolicy": "student_chat",
        }]},
    }
    config = json.dumps({"nodes": [node, workbook_node], "edges": []})
    objects = {template_key: template_bytes}

    class InMemoryStorage:
        def read_object_bounded(self, key, limit):
            data = objects[key]
            assert len(data) <= limit
            return data

        def put_object_if_absent(self, key, stream, content_type):
            assert content_type == xlsx_type
            if key in objects:
                return None
            objects[key] = stream.read()
            return UploadedObject("uploaded")

    monkeypatch.setattr(memory_fill_artifacts, "get_object_storage", InMemoryStorage)
    with closing(get_connection()) as db, db:
        db.executescript(SCHEMA)
        _apply_unified_identity_anchors(db)
        private_task_migration.migrate_private_tasks()
        db.execute("ALTER TABLE student_accounts ADD COLUMN phone TEXT")
        db.execute("ALTER TABLE student_accounts ADD COLUMN phone_verified_at TEXT")
        db.execute(
            "INSERT INTO flows(id,name,status,created_at,updated_at) VALUES ('flow','Flow','published',?,?)",
            (created, created),
        )
        db.execute(
            """INSERT INTO flow_versions(id,flow_id,version_no,config_snapshot,config_hash,published_by,published_at)
               VALUES ('version','flow',1,?,'config','teacher',?)""",
            (config, created),
        )
        for account, name in [(1, "Alice"), (2, "Bob")]:
            db.execute(
                """INSERT INTO student_accounts(id,student_no,name,password_hash,phone,created_at,updated_at)
                   VALUES (?,?,?,'-',?,?,?)""",
                (account, str(account), name, f"1300000000{account}", created, created),
            )
            db.execute(
                """INSERT INTO flow_roster_entries(flow_id,student_no,name,created_at,updated_at,updated_by)
                   VALUES ('flow',?,?,?,?,'teacher')""",
                (str(account), name, created, created),
            )
            db.execute(
                """INSERT INTO flow_instances(id,flow_version_id,student_account_id,started_at,last_active_at)
                   VALUES (?,'version',?,?,?)""",
                (f"instance-{account}", account, created, created),
            )
            db.execute(
                "INSERT INTO node_instances(id,flow_instance_id,node_key,status) VALUES (?,?,'form','available')",
                (f"node-{account}", f"instance-{account}"),
            )
        db.execute(
            """INSERT INTO teacher_accounts(id,employee_no,name,password_hash,created_at,updated_at)
               VALUES (1,'T1','Teacher','-',?,?)""",
            (created, created),
        )
        db.execute(
            """INSERT INTO flow_assets
               (id,asset_kind,flow_id,node_key,storage_key,original_name,content_type,size_bytes,
                sha256,etag,created_by,created_at)
               VALUES ('template','template','flow','upload',?,?,?,?,?,'template-etag',1,?)""",
            (template_key, template_path.name, xlsx_type, len(template_bytes), template_sha, created),
        )
        db.execute(
            """INSERT INTO node_instances(id,flow_instance_id,node_key,status)
               VALUES ('workbook-node','instance-1','upload','available')"""
        )
        db.execute(
            """INSERT INTO node_template_download_events
               (node_instance_id,template_asset_id,student_account_id,downloaded_at)
               VALUES ('workbook-node','template',1,?)""",
            (created,),
        )

    subject = subject_key("student", 1)
    generation = subject.rsplit(":", 1)[-1]
    session_id = "private-session"
    binding = {
        "bindingId": "binding", "bindingGeneration": "generation", "platformId": "adapter",
        "messageType": "FriendMessage", "peerKey": "adapter:FriendMessage:wecom_ai_bot_wecomai_alice",
    }
    identity = hashlib.sha256(
        json.dumps(["1", generation, *binding.values()], separators=(",", ":")).encode(),
    ).hexdigest()
    ledger = chat_root / "chat" / identity / f"{session_id}.jsonl"
    ledger.parent.mkdir(parents=True)
    meta = {
        "recordType": "session_meta", "schemaVersion": 1, "sessionId": session_id, "sessionType": "astrbot_chat",
        "subject": {"userId": "1", "accountGeneration": generation}, "purpose": "student_assistant",
        "status": "active", "createdAt": created,
        "chat": {**binding, "conversationEpisodeId": session_id, "boundary": "initial", "startedAt": created},
    }
    event = {
        "recordType": "session_event", "schemaVersion": 1, "payloadVersion": 1, "sessionId": session_id,
        "sessionType": "astrbot_chat", "sessionSeq": 1, "eventId": "message-event",
        "idempotencyKey": "message-key", "eventType": "chat.user_message", "actor": "student",
        "occurredAt": created, "recordedAt": created, "allowedUses": ["memory_extraction"],
        "quality": {"sourceConfirmed": True, "time": "source"},
        "sourceRef": {"system": "astrbot", **binding, "messageId": "message-1"},
        "payload": {"text": "My registration code is 00123."},
    }
    ledger.write_text("".join(json.dumps(row) + "\n" for row in [meta, event]), encoding="utf-8")
    owner = IsolatedOwner(state_root(), os.environ.copy())
    owner.offline({
        "bindings/binding": {
            "subjectKey": subject, "status": "active", "generation": "generation", "platform": "wecom_ai_bot",
            "platformId": "adapter", "externalUserId": "alice", "boundAt": created,
        },
        f"subjects/{subject}/memories/code-memory": {
            "subjectKey": subject, "status": "proposed", "version": 1, "memoryType": "fact",
            "createdAt": created, "sourceType": "chat_extraction",
            "content": {"category": "fact", "predicate": "registration_code", "value": "00123"},
            "sourceSessionRefs": [session_id], "sourceWatermarks": {session_id: 1},
            "evidenceRefs": ["message-event"], "evidenceDigests": {"message-event": digest(event)},
        },
    })

    async def runner(job, **_):
        scope = job["scope"]

        def action(name, args, inspected_hash=None):
            result = memory_agent_fill.execute_fill_action(name, args, scope, inspected_hash)
            assert result["status"] == "ok", result
            return result["data"]

        target = await asyncio.to_thread(action, "get_fill_target", {})
        assert target["memoryRefs"] == ["code-memory"]
        if target["kind"] == "workbook":
            inspection = await asyncio.to_thread(memory_agent_fill.workbook_inspection_target, scope)
            await asyncio.to_thread(memory_fill_artifacts.inspect_workbook_target, inspection["target"])
            cells = await asyncio.to_thread(action, "inspect_workbook", {}, inspection["targetHash"])
            ref_key = "cellRef"
            field_ref = cells["cells"][0][ref_key]
        else:
            ref_key = "fieldRef"
            field_ref = target["fields"][0][ref_key]
        resolved = await asyncio.to_thread(action, "resolve_memory_variables", {
            "variables": [{"targetItemRef": field_ref, "memoryRefs": ["code-memory"], "query": "registration_code"}],
        })
        assert resolved["resolutions"][0]["status"] == "resolved", resolved
        preview = await asyncio.to_thread(action, "preview_fill_patch", {
            "assignments": [{ref_key: field_ref, "resolutionRef": resolved["resolutions"][0]["resolutionRef"]}],
        })
        return {"operationId": job["operationId"], "status": "ready", "fillPlanRef": preview["fillPlanRef"]}

    app = FastAPI()
    app.include_router(router)
    base = "/node-instances/node-1/memory-fill"
    try:
        owner.start()
        with TestClient(app) as client:
            alice_token = create_session(1)
            client.cookies.set("oa_session", alice_token)

            def preview(operation_id):
                requested = client.post(base + "/previews", json={"operationId": operation_id, "fieldIds": ["code"]})
                assert requested.status_code == 202, requested.text
                assert asyncio.run(run_one_memory_fill_job(runner=runner))
                response = client.get(base + "/previews/" + operation_id)
                assert response.status_code == 200, response.text
                data = response.json()
                assert data["status"] == "ready", data
                assert len(data["items"]) == 1
                assert data["items"][0]["value"] == "00123"
                assert data["items"][0]["memoryStatus"] == "proposed"
                return {"operationId": operation_id, "fillPlanRef": data["fillPlanRef"],
                        "itemRefs": [data["items"][0]["itemRef"]], "expectedDraftRevision": data["draftRevision"]}

            first = preview("first-fill")
            stale = preview("stale-fill")
            client.cookies.set("oa_session", create_session(2))
            assert client.get(base + "/previews/first-fill").status_code == 404
            assert client.post(base + "/applications", json=first).status_code == 404
            client.cookies.set("oa_session", alice_token)

            applied = client.post(base + "/applications", json=first)
            assert applied.status_code == 200, applied.text
            assert applied.json()["draftRevision"] == 1
            assert client.post(base + "/applications", json=first).json() == applied.json()
            changed = {**first, "itemRefs": ["other-item"]}
            assert client.post(base + "/applications", json=changed).status_code == 409
            assert client.post(base + "/applications", json=stale).status_code == 409
            with closing(get_connection()) as db:
                draft = db.execute("SELECT payload,memory_fill_json,revision FROM node_drafts").fetchone()
                assert json.loads(draft["payload"]) == {"code": "00123"}
                assert draft["revision"] == 1
                assert json.loads(draft["memory_fill_json"])["code"]["memoryRef"] == "code-memory"

            save_node_draft("node-1", 1, {"code": "manual"}, expected_draft_revision=1)
            with closing(get_connection()) as db:
                draft = db.execute("SELECT payload,memory_fill_json,revision FROM node_drafts").fetchone()
                assert json.loads(draft["payload"]) == {"code": "manual"}
                assert json.loads(draft["memory_fill_json"]) == {}
                assert draft["revision"] == 2

            workbook_base = "/node-instances/workbook-node/memory-fill"
            operation = "workbook-fill"
            response = client.post(workbook_base + "/previews", json={
                "operationId": operation, "targetKind": "workbook",
            })
            assert response.status_code == 202, response.text
            assert asyncio.run(run_one_memory_fill_job(runner=runner))
            response = client.get(workbook_base + "/previews/" + operation)
            assert response.status_code == 200, response.text
            workbook_preview = response.json()
            assert workbook_preview["status"] == "ready", workbook_preview
            item, = workbook_preview["items"]
            assert (item["sheetName"], item["cellAddress"], item["value"]) == (
                "Registration", "B3", "00123",
            )
            selection = {
                "operationId": operation, "fillPlanRef": workbook_preview["fillPlanRef"],
                "itemRefs": [item["itemRef"]], "expectedDraftRevision": workbook_preview["draftRevision"],
            }
            application = workbook_base + "/applications"
            queued = client.post(application, json=selection)
            assert queued.status_code == 202, queued.text
            assert client.post(application, json=selection).json() == queued.json()
            pending = client.get(application + "/" + operation)
            assert pending.json() == {"operationId": operation, "status": "processing", "receipt": None}
            assert asyncio.run(run_one_memory_fill_application())
            completed = client.get(application + "/" + operation)
            assert completed.status_code == 200, completed.text
            result = completed.json()
            assert result["status"] == "applied", result
            receipt = result["receipt"]
            assert receipt["operationId"] == operation and receipt["draftRevision"] == 1
            replay = client.post(application, json=selection)
            assert replay.status_code == 200, replay.text
            assert replay.json() == receipt
            assert not asyncio.run(run_one_memory_fill_application())

            with closing(get_connection()) as db:
                attachment, = db.execute(
                    """SELECT id,storage_key,sha256,submission_id FROM student_uploaded_files
                       WHERE node_instance_id='workbook-node' AND student_account_id=1"""
                ).fetchall()
                draft = db.execute(
                    "SELECT payload,revision FROM node_drafts WHERE node_instance_id='workbook-node'"
                ).fetchone()
            assert attachment["submission_id"] is None
            assert attachment["id"] == receipt["artifactRef"] == json.loads(draft["payload"])["file"]["fileId"]
            assert draft["revision"] == receipt["draftRevision"]
            output = objects[attachment["storage_key"]]
            assert hashlib.sha256(output).hexdigest() == attachment["sha256"] == receipt["sha256"]
            assert objects[template_key] == template_bytes
            assert len(objects) == 2
            filled = load_workbook(BytesIO(output), read_only=True)
            try:
                cell = filled["Registration"]["B3"]
                assert cell.value == "00123" and cell.data_type == "s"
            finally:
                filled.close()
    finally:
        owner.stop()


def test_workbook_source_list_is_projected_only_for_matching_pending_draft_file(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "database_path", str(tmp_path / "app.db"))
    now = "2026-12-01T10:00:00+00:00"
    config = {"nodes": [{"id": "upload", "kind": "file", "title": "Workbook"}], "edges": []}
    encoded = json.dumps(config)
    with closing(get_connection()) as db, db:
        db.executescript(SCHEMA)
        _apply_unified_identity_anchors(db)
        private_task_migration.migrate_private_tasks()
        db.execute(
            "INSERT INTO student_accounts(id,student_no,name,password_hash,created_at,updated_at) VALUES (1,'S1','Alice','-',?,?)",
            (now, now),
        )
        db.execute(
            "INSERT INTO flows(id,name,owner_id,status,created_at,updated_at) VALUES ('flow','Flow','teacher','published',?,?)",
            (now, now),
        )
        db.execute(
            """INSERT INTO flow_versions(id,flow_id,version_no,config_snapshot,config_hash,published_by,published_at)
               VALUES ('version','flow',1,?,'hash','teacher',?)""",
            (encoded, now),
        )
        db.execute(
            """INSERT INTO flow_roster_entries(flow_id,student_no,name,status,created_at,updated_at,updated_by)
               VALUES ('flow','S1','Alice','active',?,?,'teacher')""",
            (now, now),
        )
        db.execute(
            """INSERT INTO flow_instances(id,flow_version_id,student_account_id,status,started_at,last_active_at)
               VALUES ('instance','version',1,'in_progress',?,?)""",
            (now, now),
        )
        db.execute(
            """INSERT INTO node_instances(id,flow_instance_id,node_key,status,attempt_no)
               VALUES ('node','instance','upload','draft',1)"""
        )
        db.execute(
            """INSERT INTO student_uploaded_files
               (id,node_instance_id,student_account_id,storage_key,original_name,content_type,size_bytes,
                sha256,etag,created_at) VALUES ('artifact','node',1,'private/artifact','filled.xlsx',
                'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',10,'digest-1','etag',?)""",
            (now,),
        )
        db.execute(
            """INSERT INTO node_drafts(node_instance_id,payload,memory_fill_json,revision,updated_at)
               VALUES ('node',?,?,1,?)""",
            (json.dumps({"file": {"fileId": "artifact", "name": "filled.xlsx", "size": 10,
                                "type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}}),
             json.dumps({"file": {"answerKey": "file", "fileId": "artifact", "fileSha256": "digest-1",
                                  "items": [{"fieldId": "student-number", "fieldLabel": "学号",
                                             "memoryStatus": "proposed", "sourceDescription": "来源于本人企微私聊记录",
                                             "sheetName": "登记表", "cellAddress": "B3"}]}}), now),
        )
    visible = get_instance("instance", 1)["nodeInstances"][0]
    assert visible["draftMemoryFill"] == []
    assert visible["draftMemoryFileSources"] == [{
        "fieldId": "student-number", "status": "proposed",
        "sourceDescription": "来源于本人企微私聊记录", "fieldLabel": "学号",
        "sheetName": "登记表", "cellAddress": "B3",
    }]

    with closing(get_connection()) as db, db:
        db.execute("UPDATE student_uploaded_files SET sha256='digest-2' WHERE id='artifact'")
    replaced = get_instance("instance", 1)["nodeInstances"][0]
    assert replaced["draftMemoryFill"] == []
    assert replaced["draftMemoryFileSources"] == []
