"""Isolated HTTP registration -> ordinary-user task -> real lifecycle workers.

The only seeded records are the registration allowlist and synthetic verified
phone fixtures. No production account/session, queue job, patch or receipt is
injected. Model credentials are read privately; reports contain aggregates only.
"""
import argparse
import asyncio
import copy
import json
import logging
import os
import secrets
import time
import uuid
from pathlib import Path


def private_json(path, value):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)


def configure(args):
    root = args.root.resolve(strict=True)
    if os.environ.get("MOYIN_PREFLIGHT_GUARD_ACTIVE") != "1":
        raise RuntimeError("Isolation guard required")
    from dotenv import dotenv_values
    config = dotenv_values(args.config)
    keep = ("ASSISTANT_CHAT_API_KEY", "ASSISTANT_CHAT_BASE_URL", "ASSISTANT_CHAT_MODEL")
    for key in keep:
        if config.get(key):
            os.environ[key] = config[key]
    os.environ.update(
        DATABASE_PATH=str(root / "data/app.db"), STORAGE_ROOT=str(root / "data"),
        AUDIT_TEMP_ROOT=str(root / "tmp"), MOYIN_MEMORY_CHAT_ROOT=str(root / "chat"),
        APP_ENV="test", SUPER_ADMINS=json.dumps([{
            "name": "Isolated bootstrap", "account": "98999", "password": secrets.token_urlsafe(24),
        }]), INITIAL_ADMIN_NAME="", INITIAL_ADMIN_ACCOUNT="", INITIAL_ADMIN_PASSWORD="",
        ASSISTANT_CHAT_ENABLED="true", MEMORY_HISTORY_BACKFILL_ENABLED="false",
        OSS_BUCKET="", OSS_ACCESS_KEY_ID="", OSS_ACCESS_KEY_SECRET="", BOT_API_KEY=secrets.token_urlsafe(40),
        ALIYUN_PNVS_ACCESS_KEY_ID="", ALIYUN_PNVS_ACCESS_KEY_SECRET="",
        UNIFIED_IDENTITY_READ="true", UNIFIED_IDENTITY_WRITE="true", UNIFIED_TASK_PRIVATE="true",
        UNIFIED_TASK_VISIBILITY="true", UNIFIED_MEMORY_EVENTS="true", UNIFIED_WORKSPACE="true", UNIFIED_DRIVE="true",
    )
    from app.core.config import settings
    if Path(settings.database_path) != root / "data/app.db" or not settings.assistant_chat_api_key:
        raise RuntimeError("Sandbox database or provider configuration invalid")
    return root


def owner_snapshot(root):
    from app.core.extension_state import checkpoint_state
    checkpoint_state()
    state = root / "data/extensions-json"
    pointer = json.loads((state / "current.json").read_text())
    generation = state / "checkpoints" / pointer["generation"]
    result = {}
    for item in json.loads((generation / "manifest.json").read_text())["files"]:
        result.update(json.loads((generation / item["name"]).read_text()))
    return result


async def run(root, report, with_worker=False, *, answer="27软件工程3班", min_candidates=1, max_candidates=None):
    from contextlib import closing

    import httpx
    from app.core.database import get_connection
    from app.main import app
    from app.services.memory_agent_gateway import execute_request

    class Metrics(logging.Handler):
        def emit(self, record):
            if record.msg == "MemoryAgent %s metrics %s":
                report.setdefault("runnerResults", []).append({"status": record.args[0], "metrics": record.args[1]})
    handler = Metrics()
    logger = logging.getLogger("app.services.memory_agent_worker")
    logger.setLevel(logging.INFO)
    logger.addHandler(handler)
    stage = "lifespan"
    server, server_task = None, None
    async def req(client, method, path, body=None, expected=200, key=None):
        response = await client.request(method, "/api" + path, json=body,
            headers={"Idempotency-Key": key or uuid.uuid4().hex})
        report.setdefault("http", []).append({"method": method, "route": path.split("/")[1], "status": response.status_code})
        if response.status_code != expected:
            raise AssertionError(f"{stage}: {method} {path.split('/')[1]} expected {expected} got {response.status_code}")
        return response.json() if response.content else None
    try:
        async with app.router.lifespan_context(app):
            report["lifespanStarted"] = True
            if with_worker:
                import uvicorn
                server = uvicorn.Server(uvicorn.Config(app, uds=str(root / "acceptance.sock"), lifespan="off", access_log=False, log_level="warning"))
                server_task = asyncio.create_task(server.serve())
                while not server.started:
                    if server_task.done():
                        await server_task
                        raise RuntimeError("Isolated socket server did not start")
                    await asyncio.sleep(0.1)
            # Let the normal worker initialize its discovery start boundary.
            await asyncio.sleep(1)
            clients = [httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://acceptance.invalid") for _ in range(3)]
            try:
                stage = "registration"
                people = []
                for index, client in enumerate(clients):
                    number = "qa" + uuid.uuid4().hex[:18]
                    name = f"隔离验收用户{index + 1}"
                    password = secrets.token_urlsafe(24)
                    with closing(get_connection()) as db, db:
                        db.execute("INSERT INTO registration_allowlist(class_name,student_no,name,created_at) VALUES ('QA',?,?,datetime('now'))", (number, name))
                    registered = await req(client, "POST", "/auth/student/register", {"studentNo": number, "name": name, "password": password}, 201)
                    # Simulated verified phone fixture; no SMS or real phone is used.
                    with closing(get_connection()) as db, db:
                        db.execute("UPDATE student_accounts SET phone=? WHERE id=?", (f"1999000{index:04d}", registered["id"]))
                    await req(client, "DELETE", "/auth/account-session", expected=204)
                    await req(client, "POST", "/auth/account-login", {"identifier": number, "name": name, "password": password})
                    person = await req(client, "POST", "/auth/user-session", {"credentialChoice": "student"})
                    assert person["systemRole"] == "user" and not person["capabilities"]
                    people.append(person)
                report["ordinaryRegisteredUsers"] = len(people)
                sender, receiver, outsider = clients
                if with_worker:
                    from app.services.bot_integration import (
                        consume_bind_code,
                        create_bind_code,
                    )
                    code, _ = await asyncio.to_thread(create_bind_code, account_role="student", account_id=people[1]["accountId"], created_by_teacher_id=1)
                    await asyncio.to_thread(consume_bind_code, code=code, corp_id="qa-acceptance", platform="wecom_ai_bot", wecom_user_id="synthetic-receiver")
                    private_json(root / "private-bot-config.json", {"key": os.environ["BOT_API_KEY"], "socket": str(root / "acceptance.sock")})
                stage = "publish"
                task = await req(sender, "POST", "/tasks", {"name": "模拟个人信息收集", "description": "请填写本人班级，模拟数据仅用于隔离验收。", "stepKind": "form", "resultVisibility": "receiver_only"}, 201)
                path = "/tasks/" + task["taskId"]
                draft = await req(sender, "GET", path)
                await req(sender, "PUT", path + "/recipients", {"userIds": [people[1]["userId"]], "expectedRecipientRevision": draft["recipientRevision"], "expectedAclRevision": draft["aclRevision"]})
                draft = await req(sender, "GET", path)
                publish = {"expected" + key[0].upper() + key[1:]: draft[key] for key in ("draftRevision", "draftConfigHash", "aclRevision", "recipientRevision")}
                key = uuid.uuid4().hex
                first = await req(sender, "POST", path + "/publish", publish, 201, key)
                assert await req(sender, "POST", path + "/publish", publish, 201, key) == first
                await req(outsider, "GET", path, expected=404)
                stage = "submit"
                entered = await req(receiver, "POST", path + "/enter")
                instance_path = "/task-instances/" + entered["instanceId"]
                instance = await req(receiver, "GET", instance_path)
                node = "/task-nodes/" + instance["nodeInstanceId"]
                stage = "sequence-capture"
                capture_url = "/workflow-runtime/sequence-session?instance_id=" + entered["instanceId"]
                capture = await req(receiver, "GET", capture_url)
                await req(outsider, "GET", capture_url, expected=403)
                from app.services.security import utc_now_iso
                event = {"eventId": "qa-field-" + uuid.uuid4().hex, "eventType": "task.field.changed", "occurredAt": utc_now_iso(),
                         "context": {"nodeInstanceId": instance["nodeInstanceId"]},
                         "payload": {"fieldId": "response", "before": "", "after": answer}}
                batch = {"subjectToken": capture["subjectToken"], "events": [event]}
                assert (await req(receiver, "POST", "/workflow-runtime/sequence-events", batch))["accepted"] == [event["eventId"]]
                assert (await req(receiver, "POST", "/workflow-runtime/sequence-events", batch))["duplicates"] == [event["eventId"]]
                report["sequenceCaptureAndReplay"] = True
                stage = "submit"
                body = {"payload": {"response": answer}, "expectedDraftRevision": 0, "expectedAssignmentRevision": instance["assignmentRevision"]}
                saved = await req(receiver, "PUT", node + "/draft", body)
                body["expectedDraftRevision"] = saved["draftRevision"]
                await req(outsider, "POST", node + "/submit", body, 404)
                key = uuid.uuid4().hex
                submitted = await req(receiver, "POST", node + "/submit", body, 201, key)
                assert await req(receiver, "POST", node + "/submit", body, 201, key) == submitted
                assert (await req(receiver, "GET", instance_path))["instanceStatus"] == "completed"
                report.update(taskCompleted=True, publishReplayIdentical=True, submitReplayIdentical=True, outsiderTaskDenied=True)
                stage = "automatic-memory"
                deadline = time.monotonic() + 100
                jobs = []
                while time.monotonic() < deadline:
                    state = await asyncio.to_thread(owner_snapshot, root)
                    jobs = [v for k, v in state.items() if "/memoryAgent/jobs/" in k and v.get("scope", {}).get("subject", {}).get("userId") == people[1]["userId"]]
                    if jobs and jobs[0]["status"] in {"completed", "failed"}:
                        break
                    await asyncio.sleep(2)
                report["automaticJobs"] = [{key: job.get(key) for key in ("status", "attempts", "lastError", "result", "validationHash")} for job in jobs]
                report["automaticJobs"] = [{k: v for k, v in row.items() if k != "validationHash"} for row in report["automaticJobs"]]
                assert len(jobs) == 1 and jobs[0]["status"] == "completed", "Automatic job did not complete"
                job = jobs[0]
                records = [v for k, v in state.items() if "/memoryAgent/operations/" in k and v.get("receipt", {}).get("operationId") == job["operationId"]]
                assert len(records) == 1, "Durable MemoryAgent receipt missing"
                receipt = records[0]["receipt"]
                assert receipt["memoryRefs"], "No extracted memories"
                handle = {k: records[0][k] for k in ("validatedPatchRef", "validationHash")}
                handle["operationId"] = job["operationId"]
                def call(action, value, scope=None):
                    return execute_request({"action": action, "input": value, "scope": scope or job["scope"]})
                # A completed durable job no longer owns a write lease. Its
                # persisted receipt remains evidence, but a new commit request
                # must be rejected rather than reopening the job.
                replay = await asyncio.to_thread(call, "commit_memory_patch", handle)
                report["completedJobReplayStatus"] = replay["status"]
                assert replay["status"] == "stale_reference", replay
                detail = await asyncio.to_thread(call, "get_memory_details", {"memoryRefs": receipt["memoryRefs"]})
                memories = detail.get("data", {}).get("memories", [])
                assert len(memories) == len(receipt["memoryRefs"]) and all(m.get("evidenceVerified") for m in memories)
                report.update(automaticReceiptPersisted=True, extractedMemoryCount=len(memories), evidenceVerified=True)
                bad = copy.deepcopy(job["scope"])
                bad["subject"]["accountGeneration"] = "invalid-generation"
                assert (await asyncio.to_thread(call, "commit_memory_patch", handle, bad))["status"] == "forbidden"
                assert (await asyncio.to_thread(call, "commit_memory_patch", {**handle, "validationHash": "0" * 64}))["status"] == "stale_reference"
                report.update(staleGenerationDenied=True, completedJobWriteDenied=True)
                stage = "graph"
                graph = await req(receiver, "GET", "/workspace/memory/graph/bootstrap")
                report["graph"] = {k: graph.get(k) for k in ("status", "coverage", "stats")}
                assert graph["stats"]["candidateEntityCount"] >= min_candidates
                if max_candidates is not None:
                    assert graph["stats"]["candidateEntityCount"] <= max_candidates
                assert sum(item["metrics"]["modelCalls"] for item in report["runnerResults"]) > 0
                memory_url = "/workspace/memory/memories/" + receipt["memoryRefs"][-1] + "?snapshotId=" + graph["snapshotId"]
                await req(receiver, "GET", memory_url)
                await req(outsider, "GET", memory_url, expected=409)
                report["publicMemoryDetailAndIsolation"] = True
                if with_worker:
                    stage = "notification-worker"
                    deadline = time.monotonic() + 100
                    while not (root / "notification-report.json").exists() and time.monotonic() < deadline:
                        await asyncio.sleep(0.5)
                    notification = json.loads((root / "notification-report.json").read_text())
                    assert notification["passed"], notification
                    report["notification"] = notification
                stage = "revoke"
                recipients = await req(sender, "GET", path + "/recipients")
                assignment = recipients["items"][0]
                current = await req(sender, "GET", path)
                await req(sender, "DELETE", path + "/recipients/" + str(assignment["id"]), {"expectedRecipientRevision": current["recipientRevision"], "expectedAssignmentRevision": assignment["revision"]})
                assert (await asyncio.to_thread(call, "get_session_events", {"sessionRef": job["sourceSessionRef"]}))["status"] == "forbidden"
                report["revokedSourceDenied"] = True
                await req(receiver, "GET", capture_url, expected=403)
                await req(receiver, "POST", "/workflow-runtime/sequence-events", batch, expected=422)
                await req(receiver, "GET", memory_url, expected=409)
                report["revokedCaptureAndSnapshotDenied"] = True
            finally:
                for client in clients:
                    await client.aclose()
    except Exception as error:
        report.update(failedStage=stage, errorType=type(error).__name__, error=str(error)[:220])
        raise
    finally:
        if server is not None:
            server.should_exit = True
            await server_task
        logger.removeHandler(handler)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--with-notification-worker", action="store_true")
    parser.add_argument("--scenario", choices=("class", "no-entity", "unicode", "repeated"), default="class")
    args = parser.parse_args()
    os.umask(0o077)
    root = configure(args)
    report = {"schemaVersion": 1, "productionBusinessDataUsed": False, "productionDatabaseWritten": False, "phoneVerification": "synthetic verified phone fixture; SMS not exercised", "queueAndReceiptInjected": False}
    try:
        cases = {
            "class": ("27软件工程3班", 1, None),
            "no-entity": ("暂无可补充的信息。", 0, 0),
            "unicode": ("😀我日常使用Python完成练习。", 1, None),
            "repeated": ("Python 和 Python", 0, None),
        }
        answer, minimum, maximum = cases[args.scenario]
        report["scenario"] = args.scenario
        asyncio.run(run(root, report, args.with_notification_worker, answer=answer,
                        min_candidates=minimum, max_candidates=maximum))
        report["passed"] = True
    finally:
        from app.core.extension_state import shutdown_existing
        shutdown_existing()
        private_json(root / "acceptance-report.json", report)
        print(json.dumps(report, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
