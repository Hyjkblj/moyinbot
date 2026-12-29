"""Read-only projections for the student's own web assistant."""

import re
import unicodedata
from pathlib import Path

from app.core.extension_state import command, current_state, state_root, subject_key
from app.repositories import memory_agent_queries as queries

MAX_SCAN = 256
MAX_RESULTS = 6
MAX_SOURCE_BYTES = 2 * 1024 * 1024
MEMORY_TYPES = {"preference", "fact", "learning_event", "goal"}
CONTENT_FIELDS = {"name", "summary", "text", "value", "predicate", "entityType", "aliases",
                  "qualifiers", "description", "fieldLabel", "label", "title", "preference"}


def _subject(account_id=None, expected=None, *, user_id=None, user_generation=None):
    if user_id is not None or user_generation is not None:
        if not user_id or not user_generation:
            raise queries.MemoryAccessError("forbidden")
        from app.repositories.users import resolve_user_subject
        try:
            subject = resolve_user_subject(user_id, user_generation)["subjectKey"]
            if account_id is not None and int(subject.split(":", 2)[1]) != int(account_id):
                raise ValueError("account adapter changed")
        except (ValueError, KeyError) as exc:
            raise queries.MemoryAccessError("forbidden") from exc
    else:
        subject = subject_key("student", account_id)
    if (expected is not None and subject != expected) or current_state().get(f"deletions/{subject}") is not None:
        raise queries.MemoryAccessError("forbidden")
    if current_state().get(f"subjects/{subject}/profile", {}).get("enabled") is False:
        raise queries.MemoryAccessError("forbidden")
    return subject


def _eligible(row, subject, at):
    if not isinstance(row, dict) or row.get("status") != "active" or row.get("subjectKey", subject) != subject:
        return False
    uses = row.get("allowedUses")
    purpose = row.get("consentScope")
    return (row.get("memoryType") in MEMORY_TYPES
            and ((isinstance(uses, list) and "student_assistant" in uses)
                 or (uses is None and purpose in {"student_assistant", "assistant_context"}))
            and (not row.get("validFrom") or queries._time(row["validFrom"]) <= at)
            and (not row.get("validUntil") or at < queries._time(row["validUntil"])))


def _projection(value):
    if isinstance(value, dict):
        return {key: item for key, item in value.items()
                if key in CONTENT_FIELDS and isinstance(item, (str, int, float, bool, list, dict))}
    return value if isinstance(value, (str, int, float, bool)) else None


def _chat_content(subject, row, at):
    content = _projection(row.get("content"))
    if not isinstance(content, dict) or content.get("category") != "fact":
        return content
    subject_ref = content.pop("subjectMemoryRef", None)
    if not queries._ref(subject_ref):
        return content
    entity = current_state().get(f"subjects/{subject}/memories/{subject_ref}")
    if not _eligible(entity, subject, at):
        return content
    projection = _projection(entity.get("content"))
    if not isinstance(projection, dict) or projection.get("category") != "entity":
        return content
    display = {key: projection[key] for key in ("name", "entityType", "aliases", "qualifiers")
               if key in projection}
    content["subject"] = display
    return content


def _record(subject, ref, row, at, source_budget):
    if not _eligible(row, subject, at):
        return None
    projected = _chat_content(subject, row, at)
    if not projected or len(queries.canonical(projected)) > 2400:
        return None
    # Explicit, active self-saved facts have their own record as provenance.
    # Derived facts must still have verifiable, currently authorized sources.
    version_parts = []
    if row.get("sourceSessionRefs") or row.get("evidenceRefs"):
        sessions = row.get("sourceSessionRefs")
        watermarks = row.get("sourceWatermarks")
        if (not isinstance(sessions, list) or not 1 <= len(sessions) <= 8
                or not all(queries._ref(item) for item in sessions) or not isinstance(watermarks, dict)):
            return None
        binding = None
        evidence_subject = None
        for session in sessions:
            if session.startswith("stubuddy-"):
                from app.repositories.stubuddy import source_records
                meta, events, _ = source_records(subject, session)
                source_budget[session] = len(queries.canonical([meta, events]))
                if sum(source_budget.values()) > MAX_SOURCE_BYTES:
                    raise queries.MemoryAccessError("limit_exceeded")
                if evidence_subject is not None and evidence_subject != meta.get("subject"):
                    return None
                evidence_subject = meta.get("subject")
                continue
            if session.startswith("unified-task-"):
                from app.repositories import unified_memory_sources
                alias = current_state().get("userAliases/" + subject.replace(":", "/"), {})
                pair = {"userId": alias.get("userId"), "accountGeneration": alias.get("userGeneration")}
                meta, event = unified_memory_sources.source_records(subject, pair, session)
                source_budget[session] = len(queries.canonical([meta, event]))
                if sum(source_budget.values()) > MAX_SOURCE_BYTES:
                    raise queries.MemoryAccessError("limit_exceeded")
                if evidence_subject is not None and evidence_subject != meta.get("subject"):
                    return None
                evidence_subject = meta.get("subject")
                continue
            path = state_root() / "sessions" / "flow" / (session + ".jsonl")
            chat = not path.is_file()
            if chat:
                path = queries._chat_path(session)
            if path not in source_budget:
                source_budget[path] = path.stat().st_size
            if sum(source_budget.values()) > MAX_SOURCE_BYTES:
                raise queries.MemoryAccessError("limit_exceeded")
            meta, _, _ = queries._read_records(path)
            if evidence_subject is not None and evidence_subject != meta.get("subject"):
                return None
            evidence_subject = meta.get("subject")
            if chat:
                origin = meta.get("chat") or {}
                candidate = {key: origin.get(key) for key in ("bindingId", "bindingGeneration")}
                if binding is not None and binding != candidate:
                    return None
                binding = candidate
        _, user, generation = subject.split(":", 2)
        scope = {"taskId": "student-chat-evidence", "operationId": "student-chat-evidence",
                 "taskKind": "extract", "purpose": "memory_extraction",
                 "subject": evidence_subject or {"userId": user, "accountGeneration": generation},
                 "authorizedSessionRefs": sessions, "sourceWatermarks": watermarks,
                 "callBudget": {"maxCalls": 1, "maxReferences": 64, "maxResultBytes": 32768}}
        if binding is not None:
            scope["bindingRef"] = binding
        if queries.authorize_scope(scope) != subject:
            raise queries.MemoryAccessError("forbidden")
        verified = queries.memory_record(scope, ref)
        if not verified or not verified["evidenceVerified"]:
            return None
        version_parts = verified["sourceVersions"]
    else:
        source_type = row.get("sourceType")
        if source_type not in {"manual", "explicit_command", "chat_extraction", "confirmed_chat"}:
            return None
        if source_type in {"chat_extraction", "confirmed_chat"}:
            # Some retained personal summaries have no auditable source Session.
            # They remain usable only as a qualified memory record, never as
            # evidence of the exact original wording.
            version_parts = ["stored-summary-without-source-session"]
    return {"fingerprint": queries.digest([row, version_parts, projected]), "memoryType": row["memoryType"],
            "content": projected, "validFrom": row.get("validFrom"), "validUntil": row.get("validUntil"),
            "evidenceVerified": version_parts != ["stored-summary-without-source-session"],
            "basis": "原始来源未留存的记忆摘要" if version_parts == ["stored-summary-without-source-session"]
            else "来源已复核的个人记忆" if version_parts else "本人已保存的记忆"}


def _normalize(value):
    return unicodedata.normalize("NFKC", value).casefold()


def _score(terms, row, content):
    text = _normalize(queries.canonical(content).decode())
    aliases = row.get("aliases")
    labels = [content.get(key) for key in ("name", "predicate", "fieldLabel", "label", "title")] if isinstance(content, dict) else []
    if isinstance(aliases, list):
        labels.extend(aliases[:16])
    labels = [_normalize(value) for value in labels if isinstance(value, str)]
    score = 0
    for term in terms:
        if term in labels:
            score += 12
        elif term in text or any(term in label for label in labels):
            score += 6
        elif re.fullmatch(r"[\u3400-\u9fff]{4,}", term):
            grams = {term[index:index + 2] for index in range(len(term) - 1)}
            hits = sum(gram in text for gram in grams)
            if hits >= max(2, (len(grams) + 1) // 2):
                score += hits
    return score


@command(read_only=True)
def search(account_id: int, expected_subject: str, terms: list[str], memory_type: str | None, *,
           user_id: str | None = None, user_generation: str | None = None):
    subject = _subject(account_id, expected_subject, user_id=user_id, user_generation=user_generation)
    at = queries._time(queries.now())
    terms = list(dict.fromkeys(_normalize(term.strip()) for term in terms if term.strip()))
    prefix = f"subjects/{subject}/memories/"
    records = current_state().scan(prefix, limit=MAX_SCAN + 1)
    partial = len(records) > MAX_SCAN
    ranked = []
    for key, row in records[:MAX_SCAN]:
        try:
            if not _eligible(row, subject, at) or (memory_type and row["memoryType"] != memory_type):
                continue
            projected = _chat_content(subject, row, at)
            if projected is None:
                continue
            score = _score(terms, row, projected) if terms else 1
            if score:
                ranked.append((score, key.removeprefix(prefix), row))
        except (ValueError, TypeError, queries.MemoryAccessError):
            partial = True
    ranked.sort(key=lambda hit: (-hit[0], hit[1]))
    partial |= len(ranked) > MAX_RESULTS
    results = []
    source_budget: dict[Path | str, int] = {}
    for _, ref, row in ranked[:MAX_RESULTS]:
        try:
            detail = _record(subject, ref, row, at, source_budget)
        except (OSError, ValueError, TypeError, queries.MemoryAccessError):
            detail = None
        if detail is None:
            partial = True
        else:
            results.append({"ref": ref, **detail})
    return {"items": results, "partial": partial}


@command(read_only=True)
def identity(account_id: int | None = None, *, user_id: str | None = None,
             user_generation: str | None = None):
    return _subject(account_id, user_id=user_id, user_generation=user_generation)


@command(read_only=True)
def revalidate(account_id: int, expected_subject: str, expected: dict[str, str], *,
               user_id: str | None = None, user_generation: str | None = None):
    subject = _subject(account_id, expected_subject, user_id=user_id, user_generation=user_generation)
    at = queries._time(queries.now())
    source_budget: dict[Path | str, int] = {}
    for ref, fingerprint in expected.items():
        if not queries._ref(ref):
            return False
        row = current_state().get(f"subjects/{subject}/memories/{ref}")
        try:
            detail = _record(subject, ref, row, at, source_budget)
        except (OSError, ValueError, TypeError, queries.MemoryAccessError):
            return False
        if detail is None or detail["fingerprint"] != fingerprint:
            return False
    return True
