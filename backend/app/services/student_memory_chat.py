"""Moyin owns the student scope and every chat tool call."""

import asyncio
import json
import logging
import os
from pathlib import Path

from fastapi import HTTPException

from app.core.config import settings
from app.core.extension_state import StateUnavailable
from app.repositories import memory_agent_queries, student_chat_memory
from app.repositories.assistant_context import AssistantContextConflict
from app.services import assistant_chat
from app.services.memory_consistency_runner import model_config

logger = logging.getLogger(__name__)
MAX_MESSAGE_BYTES = 65_536
MAX_CALLS = 5


class Conversation:
    def __init__(self, account_id, subject, *, user_id=None, user_generation=None):
        self.account_id = account_id
        self.subject = subject
        self.user_id = user_id
        self.user_generation = user_generation
        self.calls = 0
        self.searches = 0
        self.partial = False
        self.unavailable = False
        self.issued = {}
        self.citations = {}
        self.disclosed = {}

    async def execute(self, name, args):
        self.calls += 1
        if self.calls > MAX_CALLS:
            self.partial = True
            return {"status": "limit_exceeded"}
        if not isinstance(args, dict):
            return {"status": "invalid_request"}
        if name == "search_memories":
            result = await self._search(args)
        elif name == "get_memory_details":
            result = await self._details(args)
        else:
            return {"status": "forbidden"}
        return result

    async def _search(self, args):
        terms = args.get("terms")
        kind = args.get("memoryType")
        if (set(args) - {"terms", "memoryType"} or not isinstance(terms, list) or len(terms) > 8
                or any(not isinstance(term, str) or not term.strip() or len(term) > 60 for term in terms)
                or (kind is not None and (not isinstance(kind, str) or kind not in student_chat_memory.MEMORY_TYPES))
                or (not terms and not kind)):
            return {"status": "invalid_request"}
        self.searches += 1
        if self.searches > 2:
            self.partial = True
            return {"status": "limit_exceeded"}
        try:
            result = await asyncio.to_thread(
                student_chat_memory.search, self.account_id, self.subject, terms, kind,
                user_id=self.user_id, user_generation=self.user_generation)
        except memory_agent_queries.MemoryAccessError as error:
            if error.status == "forbidden":
                raise AssistantContextConflict("学生或记忆授权已变化") from None
            self.unavailable = True
            return {"status": "unavailable"}
        except (StateUnavailable, TimeoutError, OSError):
            self.unavailable = True
            return {"status": "unavailable"}
        hits = []
        self.partial |= result["partial"]
        for item in result["items"]:
            previous = self.disclosed.setdefault(item["ref"], item["fingerprint"])
            if previous != item["fingerprint"]:
                raise AssistantContextConflict("记忆来源已变化")
            ref = f"memory-{len(self.issued) + 1}"
            self.issued[ref] = item
            # Candidate labels are enough to select details. Keep value/body in the detail call.
            content = item["content"]
            labels = {key: value[:100] for key, value in content.items()
                      if key in {"name", "predicate", "title", "label", "fieldLabel"}
                      and isinstance(value, str)} if isinstance(content, dict) else {}
            hits.append({"ref": ref, "memoryType": item["memoryType"], "labels": labels,
                         "validFrom": item["validFrom"], "validUntil": item["validUntil"]})
        return {"status": "partial" if result["partial"] else "ok", "matches": hits}

    async def _details(self, args):
        refs = args.get("memoryRefs")
        if (set(args) != {"memoryRefs"} or not isinstance(refs, list) or not 1 <= len(refs) <= 6
                or any(not isinstance(ref, str) or ref not in self.issued for ref in refs)
                or len(set(refs)) != len(refs)):
            return {"status": "invalid_request"}
        details = []
        for ref in refs:
            row = self.issued[ref]
            value = row["content"] if isinstance(row["content"], str) else json.dumps(
                row["content"], ensure_ascii=False, separators=(",", ":"))
            self.citations[ref] = {"id": ref, "label": "个人记忆 · " + row["basis"],
                                   "excerpt": value + ("（起始 " + row["validFrom"][:10] + "）" if row["validFrom"] else "")}
            details.append({"citationId": ref, **{key: row[key]
                           for key in ("memoryType", "content", "validFrom", "validUntil", "evidenceVerified")}})
        await self.verify()
        return {"status": "ok", "memories": details}

    async def verify(self):
        try:
            current = await asyncio.to_thread(student_chat_memory.revalidate,
                self.account_id, self.subject, self.disclosed,
                user_id=self.user_id, user_generation=self.user_generation)
        except memory_agent_queries.MemoryAccessError:
            current = False
        if not current:
            raise AssistantContextConflict("记忆授权或来源已变化")

    def result(self, text):
        if not isinstance(text, str) or len(text) > 12_000:
            raise ValueError("Invalid student chat response")
        text = text.strip()
        if text.startswith("```json") and text.endswith("```"):
            text = text[7:-3].strip()
        value = json.loads(text)
        if (not isinstance(value, dict) or set(value) != {"answer", "citationIds", "actionIds"}
                or not isinstance(value["answer"], str) or not value["answer"].strip() or len(value["answer"]) > 4000):
            raise ValueError("Invalid student chat response")
        for key in ("citationIds", "actionIds"):
            refs = value[key]
            if not isinstance(refs, list) or len(refs) > 24 or any(not isinstance(ref, str) for ref in refs):
                raise ValueError("Invalid student chat references")
        return value

    def fingerprints(self):
        return dict(self.disclosed)


async def generate(account_id, payload, snapshot, material, *, user_id=None, user_generation=None):
    config = model_config()
    subject = await asyncio.to_thread(student_chat_memory.identity, account_id,
                                      user_id=user_id, user_generation=user_generation)
    conversation = Conversation(account_id, subject, user_id=user_id, user_generation=user_generation)
    runner = Path(__file__).resolve().parents[2] / "runtime" / "memory-agent" / "student-chat-runner.mts"
    if not runner.is_file():
        raise FileNotFoundError("Student chat runtime is unavailable")
    node = os.environ.get("MEMORY_AGENT_NODE_EXECUTABLE") or settings.audit_node_executable or "node"
    timeout = min(config["timeoutSeconds"], 32)
    env = {key: value for key, value in os.environ.items() if key.upper() in {
        "PATH", "SYSTEMROOT", "WINDIR", "TMP", "TEMP", "SSL_CERT_FILE", "SSL_CERT_DIR", "NODE_EXTRA_CA_CERTS",
    }}
    env.update(DEEPSEEK_API_KEY=config["apiKey"], DEEPSEEK_BASE_URL=config["baseUrl"], DSH_MODEL=config["model"],
               MOYIN_STUDENT_CHAT_TIMEOUT_MS=str(round(timeout * 1000)),
               MOYIN_STUDENT_CHAT_MAX_TOKENS=str(settings.assistant_chat_max_output_tokens))
    process = await asyncio.create_subprocess_exec(
        node, str(runner), stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL, env=env, limit=MAX_MESSAGE_BYTES)

    async def send(value):
        data = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()
        if len(data) >= MAX_MESSAGE_BYTES:
            raise ValueError("Student chat request exceeded budget")
        process.stdin.write(data + b"\n")
        await process.stdin.drain()

    try:
        async with asyncio.timeout(timeout + 1):
            await send(material)
            for _ in range(MAX_CALLS + 2):
                raw = await process.stdout.readline()
                if not raw:
                    break
                event = json.loads(raw)
                if not isinstance(event, dict):
                    break
                if event.get("type") == "tool":
                    reply = await conversation.execute(event.get("name"), event.get("args"))
                    await send(reply)
                elif event.get("type") == "final":
                    return conversation.result(event.get("text")), conversation
                elif event.get("type") == "error" and event.get("status") == 429:
                    raise HTTPException(429, "模型服务繁忙，请稍后重试", headers={"Retry-After": "30"})
                else:
                    break
            raise ValueError("Student chat runtime returned no answer")
    except HTTPException:
        raise
    except (OSError, ValueError, TimeoutError, StateUnavailable) as error:
        logger.warning("Student memory runner unavailable (%s)", type(error).__name__)
        fallback = await assistant_chat.generate(payload, snapshot)
        if fallback is not None:
            fallback["memoryUnavailable"] = True
        return fallback, None
    finally:
        process.stdin.close()
        if process.returncode is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
        await process.wait()


async def generate_reply(account_id, payload, snapshot, *, user_id=None, user_generation=None):
    material = json.loads(assistant_chat.messages(payload, snapshot)[-1]["content"])
    try:
        return await generate(account_id, payload, snapshot, material,
                              user_id=user_id, user_generation=user_generation)
    except memory_agent_queries.MemoryAccessError as error:
        if error.status == "forbidden":
            raise AssistantContextConflict("学生或记忆授权已变化") from None
        logger.info("Student memory chat identity unavailable")
    except (OSError, ValueError, TimeoutError, StateUnavailable) as error:
        logger.warning("Student memory chat unavailable (%s)", type(error).__name__)
    generated = await assistant_chat.generate(payload, snapshot)
    if generated is not None:
        generated["memoryUnavailable"] = True
    return generated, None
