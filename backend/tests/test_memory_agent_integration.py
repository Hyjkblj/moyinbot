"""Actual Node -> Python subprocess -> single-writer IPC integration.

The deterministic provider exercises the real Agent/tool loop without a model
request. Each test owns its database, ledger directory and owner process.
"""
import copy
import asyncio
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
import uuid
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.core import extension_state
from app.core.config import settings
from app.core.database import SCHEMA, get_connection
from app.repositories import memory_agent_jobs, memory_flow_sessions, student_companion
from app.services import memory_agent_worker


BACKEND = Path(__file__).resolve().parents[1]
WORKSPACE = BACKEND.parents[1]
CORE = WORKSPACE / "agent-harness-core"
NODE = WORKSPACE / "moyin" / ".local" / "node" / "bin" / ("node.exe" if os.name == "nt" else "node")
NODE_DRIVER = r"""
import fs from 'node:fs';
import { pathToFileURL } from 'node:url';
const input = JSON.parse(fs.readFileSync(0, 'utf8'));
const { createPythonMemoryGateway, runMemoryExtractionJob } = await import(pathToFileURL(input.core + '/dist/index.js').href);
const gateway = createPythonMemoryGateway({ pythonExecutable: input.python, backendDirectory: input.backend });
const signal = new AbortController().signal;
if (input.mode === 'request') {
  const result = await gateway[input.method](input.input, input.scope, signal);
  process.stdout.write(JSON.stringify(result));
} else {
  let stage = 0;
  let patch;
  let commit;
  const observations = [];
  const toolCall = (name, args) => ({ role: 'assistant', content: null,
    toolCalls: [{ id: 'call-' + stage, name, arguments: JSON.stringify(args) }] });
  const provider = { async complete(request) {
    const last = request.messages.at(-1);
    if (last?.role === 'tool') observations.push(JSON.parse(last.content));
    stage += 1;
    if (stage === 1) return toolCall('get_session_events', { sessionRef: input.scope.authorizedSessionRefs[0] });
    if (stage === 2) return toolCall('search_memories', {});
    if (stage === 3) {
      const refs = observations[0].evidenceRefs;
      patch = { baseRevisions: {}, memories: [
        { localRef: 'preference', memoryType: 'preference', content: input.content,
          evidenceRefs: [refs[0]], sourceSessionRefs: input.scope.authorizedSessionRefs },
        { localRef: 'goal', memoryType: 'goal', content: input.content + ' goal',
          evidenceRefs: [refs[0]], sourceSessionRefs: input.scope.authorizedSessionRefs },
      ], relations: [{ localRef: 'relation', leftMemoryRef: 'preference', rightMemoryRef: 'goal',
        predicate: 'related_to', evidenceRefs: [refs[0]] }], continuations: [] };
      return toolCall('validate_memory_patch', patch);
    }
    if (stage === 4) {
      const validated = observations.at(-1);
      if (validated.status !== 'ok') throw new Error(JSON.stringify({ observations, patch }));
      commit = { validatedPatchRef: validated.data.validatedPatchRef,
        validationHash: validated.data.validationHash, operationId: input.scope.operationId };
      return toolCall('commit_memory_patch', commit);
    }
    return { role: 'assistant', content: 'Internal worker finished.' };
  } };
  const result = await runMemoryExtractionJob({ input: 'Extract only the supplied evidence.',
    scope: input.scope, gateway, provider, model: 'deterministic-integration-provider' });
  process.stdout.write(JSON.stringify({ result, observations, commit, patch }));
}
"""


class IsolatedOwner:
    def __init__(self, root, env):
        self.root, self.env, self.process = root, env, None

    def start(self):
        self.process = subprocess.Popen(
            [sys.executable, "-B", "-c", "from app.core.extension_state import serve; serve()"],
            cwd=BACKEND, env=self.env, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            assert self.process.poll() is None, "isolated JSON owner exited during startup"
            try:
                with extension_state._connect(self.root):
                    return
            except (OSError, EOFError):
                time.sleep(0.02)
        raise AssertionError("isolated JSON owner did not start")

    def stop(self):
        if self.process is None:
            return
        if self.process.poll() is None:
            extension_state.shutdown_existing()
            self.process.wait(timeout=10)
        assert self.process.returncode == 0
        self.process = None

    def offline(self, changes=None):
        self.stop()
        store = extension_state.JournalStore(self.root)
        try:
            if changes:
                tx = extension_state.Transaction(store)
                token = extension_state._active.set(tx)
                try:
                    for key, value in changes.items():
                        tx.put(key, value)
                    store.commit(tx, uuid.uuid4().hex, {"seed": True})
                finally:
                    extension_state._active.reset(token)
            return copy.deepcopy(store.data)
        finally:
            store.log.close()
            store.lock.close()


@pytest.fixture
def bridge_environment(tmp_path, monkeypatch):
    assert NODE.is_file(), "project Node runtime is required"
    assert (CORE / "dist" / "index.js").is_file(), "build Core before the integration suite"
    db_path = tmp_path / "app.db"
    monkeypatch.setattr(settings, "database_path", str(db_path))
    monkeypatch.setenv("DATABASE_PATH", str(db_path))
    monkeypatch.setenv("PYTHONDONTWRITEBYTECODE", "1")
    chat_root = tmp_path / "chat-root"
    monkeypatch.setenv("MOYIN_MEMORY_CHAT_ROOT", str(chat_root))
    created = "2026-11-28T10:00:00.000Z"
    with closing(get_connection()) as conn, conn:
        conn.executescript(SCHEMA)
        for number, name in [(1, "Alice"), (2, "Bob")]:
            conn.execute("INSERT INTO student_accounts (id,student_no,name,password_hash,created_at,updated_at) VALUES (?,?,?,'-',?,?)", (number, str(number), name, created, created))
        conn.execute("INSERT INTO flows (id,name,status,created_at,updated_at) VALUES ('flow','Flow','published',?,?)", (created, created))
        conn.execute("INSERT INTO flow_versions (id,flow_id,version_no,config_snapshot,config_hash,published_by,published_at) VALUES ('version','flow',1,'{}','config','1',?)", (created,))
        for number, name in [(1, "Alice"), (2, "Bob")]:
            conn.execute("INSERT INTO flow_roster_entries (flow_id,student_no,name,created_at,updated_at,updated_by) VALUES ('flow',?,?,?,?,'1')", (str(number), name, created, created))
            conn.execute("INSERT INTO flow_instances (id,flow_version_id,student_account_id,started_at,last_active_at) VALUES (?,'version',?,?,?)", ("instance-" + str(number), number, created, created))
    sessions = []
    for number in [1, 2]:
        with closing(get_connection()) as conn:
            subject, flow, identity = memory_flow_sessions._session_scope(conn, number, "instance-" + str(number))
        sid, path = memory_flow_sessions._session_path(flow, subject)
        meta = memory_flow_sessions._meta(sid, subject, flow)
        content = "Alice prefers mathematics" if number == 1 else "Bob prefers physics"
        event = memory_flow_sessions._append_flow_event(path, meta, flow, event_type="flow.entered", key="event-1", actor="student", occurred_at=created, source={"entityType": "flow_instance"}, payload={"text": content})
        scope = {"taskId": "task-" + str(number), "operationId": "operation-" + str(number), "taskKind": "extract", "purpose": "memory_extraction", "subject": subject, "authorizedSessionRefs": [sid], "sourceWatermarks": {sid: 1}, "callBudget": {"maxCalls": 32, "maxReferences": 64, "maxResultBytes": 196608}}
        sessions.append(SimpleNamespace(scope=scope, subject=identity, sid=sid, path=path, meta=meta, event=event, content=content))
    owner = IsolatedOwner(extension_state.state_root(), os.environ.copy())
    driver = tmp_path / "driver.mjs"
    driver.write_text(NODE_DRIVER, encoding="utf-8")
    def node(**request):
        payload = {"core": str(CORE), "python": sys.executable, "backend": str(BACKEND), **request}
        process = subprocess.run([str(NODE), str(driver)], input=json.dumps(payload), capture_output=True, text=True, encoding="utf-8", cwd=BACKEND, env=owner.env, timeout=40)
        assert process.returncode == 0, process.stderr
        return json.loads(process.stdout)
    try:
        owner.start()
        yield SimpleNamespace(owner=owner, node=node, first=sessions[0], second=sessions[1], chat_root=chat_root)
    finally:
        try:
            owner.stop()
        finally:
            if owner.process is not None and owner.process.poll() is None:
                owner.process.terminate()
                owner.process.wait(timeout=10)


def test_real_agent_bridge_keeps_two_students_separate(bridge_environment):
    env = bridge_environment
    results = []
    for student in [env.first, env.second]:
        completed = env.node(mode="job", scope=student.scope, content=student.content)
        assert completed["result"]["completion"] == "committed", completed
        assert completed["observations"][0]["data"]["events"][0]["payload"]["text"] == student.content
        assert completed["observations"][1]["data"]["memories"] == []
        results.append(completed)
    # Deliberately forge a host allowlist; the Python owner independently checks the student.
    forged = {**env.first.scope, "authorizedSessionRefs": [env.second.sid], "sourceWatermarks": {env.second.sid: 1}}
    denied = env.node(mode="request", method="getSessionEvents", scope=forged, input={"sessionRef": env.second.sid})
    assert denied["status"] == "forbidden"
    own_refs = results[0]["result"]["commitReceipts"][0]["data"]["memoryRefs"]
    denied = env.node(mode="request", method="getMemoryDetails", scope=env.second.scope, input={"memoryRefs": own_refs})
    assert denied["status"] in {"forbidden", "stale_reference"}
    data = env.owner.offline()
    for student, completed in zip([env.first, env.second], results):
        rows = [row for key, row in data.items() if key.startswith("subjects/" + student.subject + "/memories/")]
        assert len(rows) == 2
        assert {row["content"] for row in rows} == {student.content, student.content + " goal"}
        assert {row["status"] for row in rows} == {"proposed"}
        assert all(row["version"] == 1 for row in rows)
        assert len(completed["result"]["commitReceipts"][0]["data"]["relationRefs"]) == 1


def test_lost_commit_reply_recovers_durable_receipt_after_owner_restart(bridge_environment):
    env, student = bridge_environment, bridge_environment.first
    issued = env.node(mode="request", method="getSessionEvents", scope=student.scope, input={"sessionRef": student.sid})
    assert issued["status"] == "ok", issued
    patch = {"baseRevisions": {}, "memories": [{"localRef": "preference", "memoryType": "preference", "content": student.content, "evidenceRefs": [student.event["eventId"]], "sourceSessionRefs": [student.sid]}], "relations": [], "continuations": []}
    validated = env.node(mode="request", method="validateMemoryPatch", scope=student.scope, input=patch)
    assert validated["status"] == "ok", json.dumps(validated)
    commit = {"validatedPatchRef": validated["data"]["validatedPatchRef"], "validationHash": validated["data"]["validationHash"], "operationId": student.scope["operationId"]}
    request = {"method": "app.services.memory_agent_gateway:execute_request", "args": [{"action": "commit_memory_patch", "input": commit, "scope": student.scope}], "kwargs": {}, "operationId": uuid.uuid4().hex}
    # Close after sending the real command, without receiving its successful reply.
    with extension_state._connect(env.owner.root) as connection:
        connection.send_bytes(extension_state._encode(request))
    assert extension_state.status()["pid"] == env.owner.process.pid
    before = env.owner.offline()
    prefix = "subjects/" + student.subject + "/memories/"
    receipts = [row for key, row in before.items() if key.startswith("subjects/" + student.subject + "/memoryAgent/operations/")]
    assert len(receipts) == 1
    assert len([key for key in before if key.startswith(prefix)]) == 1
    env.owner.start()
    for _ in range(2):
        replay = env.node(mode="request", method="commitMemoryPatch", scope=student.scope, input=commit)
        assert replay["status"] == "ok", replay
        assert replay["data"] == receipts[0]["receipt"]
    after = env.owner.offline()
    assert {key: row for key, row in after.items() if key.startswith(prefix)} == {key: row for key, row in before.items() if key.startswith(prefix)}


def test_source_revocation_after_validation_prevents_commit(bridge_environment):
    env, student = bridge_environment, bridge_environment.first
    issued = env.node(mode="request", method="getSessionEvents", scope=student.scope, input={"sessionRef": student.sid})
    assert issued["status"] == "ok", issued
    patch = {"baseRevisions": {}, "memories": [{"localRef": "preference", "memoryType": "preference", "content": student.content, "evidenceRefs": [student.event["eventId"]], "sourceSessionRefs": [student.sid]}], "relations": [], "continuations": []}
    validated = env.node(mode="request", method="validateMemoryPatch", scope=student.scope, input=patch)
    assert validated["status"] == "ok", json.dumps(validated)
    with closing(get_connection()) as conn, conn:
        conn.execute("UPDATE flow_roster_entries SET status='revoked' WHERE student_no='1'")
    commit = {"validatedPatchRef": validated["data"]["validatedPatchRef"], "validationHash": validated["data"]["validationHash"], "operationId": student.scope["operationId"]}
    denied = env.node(mode="request", method="commitMemoryPatch", scope=student.scope, input=commit)
    assert denied["status"] == "forbidden"
    data = env.owner.offline()
    assert not [key for key in data if key.startswith("subjects/" + student.subject + "/memories/")]


def test_account_deletion_tombstone_blocks_receipt_replay(bridge_environment):
    env, student = bridge_environment, bridge_environment.first
    completed = env.node(mode="job", scope=student.scope, content=student.content)
    assert completed["result"]["completion"] == "committed", completed
    env.owner.offline({"deletions/" + student.subject: {"status": "deleting"}})
    env.owner.start()
    replay = env.node(mode="request", method="commitMemoryPatch", scope=student.scope, input=completed["commit"])
    assert replay["status"] == "forbidden"


def test_private_chat_erasure_blocks_old_receipt_and_details(bridge_environment):
    env, student = bridge_environment, bridge_environment.first
    chat = {"bindingId": "integration-binding", "bindingGeneration": "binding-generation",
            "platformId": "adapter-id", "messageType": "FriendMessage",
            "peerKey": "adapter-id:FriendMessage:wecom_ai_bot_wecomai_external-student",
            "conversationEpisodeId": "chat-episode", "boundary": "initial", "startedAt": "2026-11-28T10:00:00Z"}
    binding = {"subjectKey": student.subject, "status": "active", "generation": chat["bindingGeneration"],
               "platform": "wecom_ai_bot", "platformId": "adapter-id", "channelId": "corp-id",
               "externalUserId": "external-student", "boundAt": "2026-11-28T00:00:00Z"}
    env.owner.offline({"bindings/" + chat["bindingId"]: binding})
    identity = hashlib.sha256(json.dumps([student.scope["subject"]["userId"], student.scope["subject"]["accountGeneration"],
        chat["bindingId"], chat["bindingGeneration"], chat["platformId"], chat["messageType"], chat["peerKey"]],
        ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
    path = env.chat_root / "chat" / identity / "chat-episode.jsonl"
    path.parent.mkdir(parents=True)
    meta = {**student.meta, "sessionId": "chat-episode", "sessionType": "astrbot_chat", "chat": chat}
    meta.pop("flow")
    event = {**student.event, "sessionId": "chat-episode", "sessionType": "astrbot_chat", "eventId": "chat-event",
             "eventType": "chat.user_message", "sourceRef": {"system": "astrbot", "messageId": "source-message",
                 **{key: chat[key] for key in ["bindingId", "bindingGeneration", "platformId", "messageType", "peerKey"]}}}
    path.write_text("\n".join(json.dumps(row) for row in [meta, event]) + "\n", encoding="utf-8")
    scope = {**student.scope, "authorizedSessionRefs": ["chat-episode"], "sourceWatermarks": {"chat-episode": 1},
             "bindingRef": {"bindingId": chat["bindingId"], "bindingGeneration": chat["bindingGeneration"]}}
    env.owner.start()
    completed = env.node(mode="job", scope=scope, content=student.content)
    assert completed["result"]["completion"] == "committed", completed
    memory_refs = completed["result"]["commitReceipts"][0]["data"]["memoryRefs"]
    env.owner.offline({"subjects/" + student.subject + "/sequence/privateErasureAt": "2099-01-01T00:00:00Z"})
    env.owner.start()
    replay = env.node(mode="request", method="commitMemoryPatch", scope=scope, input=completed["commit"])
    assert replay["status"] in {"forbidden", "stale_reference"}, replay
    assert "data" not in replay
    details = env.node(mode="request", method="getMemoryDetails", scope=scope, input={"memoryRefs": memory_refs})
    assert details["status"] in {"forbidden", "stale_reference"}, details
    assert "data" not in details


def test_public_memory_erasure_purges_pending_validation_even_after_checkpoint_restore(bridge_environment):
    env, student = bridge_environment, bridge_environment.first
    completed = env.node(mode="job", scope=student.scope, content=student.content)
    assert completed["result"]["completion"] == "committed", completed
    memory_ref = completed["result"]["commitReceipts"][0]["data"]["memoryRefs"][0]
    secret = "uncommitted-private-proposal-" + uuid.uuid4().hex
    pending_scope = {**student.scope, "taskId": "pending-extraction", "operationId": "pending-operation"}
    issued = env.node(mode="request", method="getSessionEvents", scope=pending_scope, input={"sessionRef": student.sid})
    assert issued["status"] == "ok", issued
    patch = {"baseRevisions": {}, "memories": [{"localRef": "pending", "memoryType": "preference", "content": secret,
              "evidenceRefs": [student.event["eventId"]], "sourceSessionRefs": [student.sid]}], "relations": [], "continuations": []}
    validated = env.node(mode="request", method="validateMemoryPatch", scope=pending_scope, input=patch)
    assert validated["status"] == "ok", validated
    extension_state.checkpoint_state()
    env.owner.stop()
    root = env.owner.root
    checkpoint_files = {path.relative_to(root): path.read_bytes() for path in root.rglob("*")
                        if path.is_file() and (path.name == "current.json" or "checkpoints" in path.relative_to(root).parts
                                               or "journal" in path.relative_to(root).parts)}
    assert any(secret.encode() in raw for raw in checkpoint_files.values()), "restore fixture must contain the pending plaintext"
    env.owner.start()
    deleted = student_companion.set_memory_status(1, memory_ref, "deleted")
    assert deleted["status"] == "deleted"
    extension_state.checkpoint_state(compact_deleted=True)
    after_erasure = env.owner.offline()
    validation_prefix = "subjects/" + student.subject + "/memoryAgent/validations/"
    issued_prefix = "subjects/" + student.subject + "/memoryAgent/issued/"
    assert not [key for key in after_erasure if key.startswith((validation_prefix, issued_prefix))]
    assert all(secret.encode() not in path.read_bytes() for path in root.rglob("*") if path.is_file())


def test_durable_worker_invokes_real_core_job_and_finishes_owner_queue(bridge_environment, monkeypatch):
    env = bridge_environment
    student = env.first
    monkeypatch.setattr(settings, "assistant_chat_enabled", True)
    monkeypatch.setattr(settings, "assistant_chat_api_key", "local-test-key")
    monkeypatch.setattr(settings, "assistant_chat_model", "deepseek-flash")
    # The integration job crosses the 30-minute idle window without relying on wall-clock timing.
    env.owner.stop()
    records = [json.loads(line) for line in student.path.read_text(encoding="utf-8").splitlines()]
    records[1]["recordedAt"] = "2026-11-27T10:00:00+00:00"
    student.path.write_text("\n".join(json.dumps(row) for row in records) + "\n", encoding="utf-8")
    env.owner.start()
    queued = memory_agent_jobs.discover_memory_agent_jobs()
    assert queued["queued"] == 1, queued

    async def run_core(job, **_kwargs):
        completed = env.node(mode="job", scope=job["scope"], content=student.content)
        assert completed["result"]["completion"] == "committed", completed
        receipt = completed["result"]["commitReceipts"][0]["data"]
        return {"status": "committed", "operationId": job["operationId"],
                "validationHash": receipt["validationHash"]}

    assert asyncio.run(memory_agent_worker.run_one_memory_agent_job(runner=run_core))
    data = env.owner.offline()
    jobs = [(key, value) for key, value in data.items()
            if key.startswith("subjects/" + student.subject + "/memoryAgent/jobs/")]
    assert len(jobs) == 1
    job = jobs[0][1]
    assert job["status"] == "completed"
    assert job["outcome"] == "committed"
    assert "pendingCommit" not in job
    memories = [(key, value) for key, value in data.items()
                if key.startswith("subjects/" + student.subject + "/memories/")]
    assert len(memories) == 2
    assert all(value["status"] == "proposed" for _, value in memories)
    privacy_path = root.parent / "cognitive-privacy-erasures.json"
    privacy_fence = privacy_path.read_bytes()
    assert student.subject in json.loads(privacy_fence)["subjects"]

    # Restore only this isolated owner's old checkpoint/journal. The separate
    # erasure ledger remains current, as required by the restore protocol.
    for name in ("checkpoints", "journal"):
        target = root / name
        assert target.resolve().parent == root.resolve()
        shutil.rmtree(target)
        target.mkdir()
    for relative, raw in checkpoint_files.items():
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw)
    assert privacy_path.read_bytes() == privacy_fence
    assert any(secret.encode() in path.read_bytes() for path in root.rglob("*") if path.is_file())
    env.owner.start()
    recovered = env.owner.offline()
    assert not [key for key in recovered if key.startswith((validation_prefix, issued_prefix))]
    assert recovered["subjects/" + student.subject + "/memories/" + memory_ref]["status"] == "deleted"
    assert all(secret.encode() not in path.read_bytes() for path in root.rglob("*") if path.is_file())
