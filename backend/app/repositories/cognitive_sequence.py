"""Private student sequence. Payloads live in checksummed immutable JSON segments.

Only the authenticated extension writer mutates these files. An uncommitted
segment is an orphan, never a successfully accepted event.
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
from pathlib import Path

from app.core.extension_state import (
    StateConflict, StateUnavailable, _atomic_file, _sync_directory, command, current_state, subject_key,
)
from app.domain.sequence_contract import digest, encode, normalize, now, timestamp

MAX_BATCH = 1024 * 1024
MAX_REASSEMBLED = 64 * 1024 * 1024
CHAT_COMMAND_OR_LINK = re.compile(
    r"^\s*(?:[/／]|moyin\b)|https?://|绑定码|配对码|\b(?:bind|pair)\s*code\b", re.I,
)


def prefix(subject):
    return "subjects/" + subject + "/sequence/"


def _canonical_student_account(account_id=None, *, user_id=None, user_generation=None):
    if user_id is not None or user_generation is not None:
        if not user_id or not user_generation:
            raise ValueError("用户主体无效")
        from app.repositories.users import resolve_account_id_for_user
        return resolve_account_id_for_user(user_id, user_generation)
    if account_id is None:
        raise ValueError("缺少学生账号")
    return int(account_id)


def archive_path(root: Path, subject: str, name: str) -> Path:
    if not re.fullmatch(r"[a-f0-9]{64}\.json", name):
        raise ValueError("归档文件名无效")
    base = root / "cognitive-archive"
    folder = base / hashlib.sha256(subject.encode()).hexdigest()
    for candidate in (base, folder, folder / name):
        if candidate.is_symlink():
            raise StateUnavailable("归档不允许符号链接")
    if not (folder / name).resolve().is_relative_to(root.resolve()):
        raise StateUnavailable("归档路径越界")
    return folder / name


def write_blob(subject, value):
    name = digest(value) + ".json"
    path = archive_path(current_state().owner.root, subject, name)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.parent.chmod(0o700)
    if not path.exists():
        _atomic_file(path, value)
    elif hashlib.sha256(path.read_bytes()).hexdigest() != name[:-5]:
        raise StateUnavailable("归档已有文件校验失败")
    return name


def read_blob(subject, name):
    raw = archive_path(current_state().owner.root, subject, name).read_bytes()
    if hashlib.sha256(raw).hexdigest() != name[:-5]:
        raise StateUnavailable("归档段校验失败")
    return json.loads(raw)


def _append(subject, events):
    tx = current_state()
    base = prefix(subject)
    accepted, duplicates, fresh = [], [], []
    pending = {}
    for event in events:
        if not isinstance(event, dict):
            raise ValueError("事件格式无效")
        cutoff = tx.get(prefix(subject) + "privateErasureAt")
        if (cutoff and str(event.get("eventType", "")).startswith("chat.")
                and event.get("eventType") not in {"chat.received", "chat.preprocessed"}
                and str(event.get("occurredAt", "")) <= cutoff):
            raise StateConflict("该私有派生记录已撤销，拒绝旧副本重传")
        # Normalize before comparing: ingestion fields never participate in identity.
        normalized = normalize(event, subject, 0)
        content = {k: v for k, v in normalized.items() if k not in {"ingestSeq", "ingestedAt"}}
        checksum = digest(content)
        key = base + "events/" + hashlib.sha256(event["eventId"].encode()).hexdigest()
        old = pending.get(key) or tx.get(key)
        if old:
            if old["contentHash"] != checksum:
                raise StateConflict("同一事件编号已存在不同内容")
            duplicates.append(event["eventId"])
            continue
        normalized["ingestSeq"] = tx.next_seq("cognitiveEvents")
        normalized["ingestedAt"] = now()
        # Source clocks may be unreliable; retention uses server ingestion time.
        entry = {"eventId": event["eventId"], "eventType": event["eventType"],
                 "occurredAt": normalized["occurredAt"], "ingestSeq": normalized["ingestSeq"],
                 "ingestedAt": normalized["ingestedAt"],
                 "contentHash": checksum, "position": len(fresh)}
        pending[key] = entry
        fresh.append(normalized)
        accepted.append(event["eventId"])
    if fresh:
        segment = write_blob(subject, {"schemaVersion": 1, "events": fresh})
        for key, entry in pending.items():
            tx.put(key, {**entry, "segment": segment})
            order = entry["occurredAt"] + "/" + f'{entry["ingestSeq"]:020d}'
            tx.put(base + "time/" + order, {"eventId": entry["eventId"],
                "occurredAt": entry["occurredAt"], "ingestSeq": entry["ingestSeq"]})
            if entry["eventType"] in TASK_LABELS:
                source_event = fresh[entry["position"]]
                tx.put(base + "timeline/" + order, {"eventId": entry["eventId"],
                    "occurredAt": entry["occurredAt"], "ingestSeq": entry["ingestSeq"], "title": TASK_LABELS[entry["eventType"]],
                    **_task_names(subject, source_event)})
        tx.put(base + "segments/" + segment[:-5], {"segment": segment, "count": len(fresh)})
        coverage = tx.get(base + "coverage", {})
        coverage.update(status="partial", lastAcceptedAt=now(),
            historicalGaps=["pre_capture_chat_metadata", "overwritten_drafts_and_deleted_files"],
            consistency="sql_json_reconciliation_with_explicit_unknowns")
        tx.put(base + "coverage", coverage)
    return {"accepted": accepted, "duplicates": duplicates}


def _task_names(subject, event):
    from app.core.database import get_connection
    from app.core.extension_state import subject_identity
    context = event.get("context", {})
    node_id = context.get("nodeInstanceId")
    instance_id = context.get("flowInstanceId") or context.get("flow_instance_id")
    if event.get("eventType") == "task.enter_flow.completed":
        result = event.get("payload", {}).get("result")
        if isinstance(result, dict):
            instance_id = result.get("id")
    _, account_id = subject_identity(subject)
    with get_connection() as conn:
        row = conn.execute("""SELECT f.name,v.config_snapshot,n.node_key FROM flow_instances i
            JOIN flow_versions v ON v.id=i.flow_version_id JOIN flows f ON f.id=v.flow_id
            LEFT JOIN node_instances n ON n.id=? AND n.flow_instance_id=i.id
            WHERE i.student_account_id=? AND (i.id=? OR n.id=?) LIMIT 1""", (node_id, account_id, instance_id, node_id)).fetchone()
    if row is None:
        return {"flowName": None, "nodeName": None}
    node = next((n for n in json.loads(row["config_snapshot"]).get("nodes", []) if n.get("id") == row["node_key"]), {})
    return {"flowName": row["name"], "nodeName": node.get("title")}


def _fragment(subject, event, binding_id, bound_at, original_handler=None):
    """Encrypted, bounded transport staging; completed receipts contain no text."""
    from cryptography.fernet import Fernet
    from datetime import UTC, datetime, timedelta
    tx = current_state()
    data = event.get("payload", {})
    if not isinstance(data, dict):
        raise ValueError("事件分片格式无效")
    cutoff = tx.get(prefix(subject) + "privateErasureAt")
    if cutoff and str(event.get("occurredAt", "")) <= cutoff:
        raise StateConflict("删除前未完成的私有分片不可重新导入")
    index, total = data.get("index"), data.get("total")
    if (not isinstance(event.get("eventId"), str) or not 1 <= len(event["eventId"]) <= 200
            or not isinstance(index, int) or isinstance(index, bool)
            or not isinstance(total, int) or isinstance(total, bool)
            or not 1 <= total <= 2048 or not 0 <= index < total
            or not isinstance(data.get("fragmentId"), str) or not 1 <= len(data["fragmentId"]) <= 200
            or not isinstance(data.get("data"), str)
            or not re.fullmatch(r"[a-f0-9]{64}", str(data.get("contentHash", "")))):
        raise ValueError("事件分片格式无效")
    group = digest([binding_id, bound_at, data["fragmentId"], data["contentHash"]])
    base = prefix(subject) + "fragments/" + group + "/"
    info = {"total": total, "contentHash": data["contentHash"], "fragmentId": data["fragmentId"]}
    stored_info = tx.get(base + "info")
    if stored_info and any(stored_info.get(k) != v for k, v in info.items()):
        raise StateConflict("事件分片清单冲突")
    chunk_hash = hashlib.sha256(data["data"].encode("utf-8")).hexdigest()
    receipt_key = prefix(subject) + "fragmentReceipts/" + digest(event["eventId"])
    receipt = {"group": group, "index": index, "chunkHash": chunk_hash}
    previous_receipt = tx.get(receipt_key)
    if previous_receipt and previous_receipt != receipt:
        raise StateConflict("同一分片编号已存在不同内容")
    old = tx.get(base + str(index))
    if old and old["chunkHash"] != chunk_hash:
        raise StateConflict("事件分片内容冲突")
    if stored_info and stored_info.get("completed"):
        tx.put(receipt_key, receipt)
        return event["eventId"]
    size_bytes = len(data["data"].encode("utf-8"))
    total_bytes = int((stored_info or {}).get("receivedBytes", 0)) + (0 if old else size_bytes)
    if total_bytes > MAX_REASSEMBLED:
        raise ValueError("完整事件超过64MiB，须使用附件受控引用")
    transfer_key = (stored_info or {}).get("transferKey") or Fernet.generate_key().decode("ascii")
    received_at = (stored_info or {}).get("receivedAt") or now()
    expires_at = (stored_info or {}).get("expiresAt") or (datetime.now(UTC) + timedelta(hours=24)).isoformat()
    tx.put(base + "info", {**info, "receivedBytes": total_bytes, "transferKey": transfer_key,
        "receivedAt": received_at, "expiresAt": expires_at})
    if not old:
        encrypted = Fernet(transfer_key.encode()).encrypt(data["data"].encode("utf-8")).decode("ascii")
        tx.put(base + str(index), {"segment": write_blob(subject, {"encryptedTransfer": encrypted}),
            "eventId": event["eventId"], "chunkHash": chunk_hash, "sizeBytes": size_bytes})
    tx.put(receipt_key, receipt)
    parts = [tx.get(base + str(i)) for i in range(total)]
    if all(parts):
        chunks = [Fernet(transfer_key.encode()).decrypt(read_blob(subject, part["segment"])["encryptedTransfer"].encode()).decode("utf-8") for part in parts]
        raw = "".join(chunks)
        if hashlib.sha256(raw.encode("utf-8")).hexdigest() != info["contentHash"]:
            raise StateConflict("事件重组哈希不匹配")
        original = json.loads(raw)
        if not isinstance(original, dict) or original.get("eventType") == "archive.fragment":
            raise ValueError("不能嵌套事件分片")
        if original.get("eventId") != info["fragmentId"]:
            raise StateConflict("事件分片与原事件编号不一致")
        if original_handler:
            original_handler(original)
        else:
            _validate_chat_time(original, bound_at)
            _append(subject, [original])
        # Retain hashes for retries, crypto-erase the transport key and remove
        # body references only after the sanitized original has been committed.
        for i, part in enumerate(parts):
            tx.put(base + str(i), {"chunkHash": part["chunkHash"], "eventId": part["eventId"], "sizeBytes": part["sizeBytes"]})
        tx.put(base + "info", {**info, "receivedBytes": total_bytes, "receivedAt": received_at, "completed": True})
        request_archive_cleanup(subject)
    return event["eventId"]


def _validate_chat_time(event, bound_at):
    from app.domain.sequence_contract import timestamp
    if not isinstance(event, dict) or not isinstance(event.get("eventType"), str):
        raise ValueError("聊天事件格式无效")
    if timestamp(event.get("occurredAt")) < timestamp(bound_at):
        raise StateConflict("事件早于本次绑定，已隔离")
    if event.get("eventType", "").startswith("task."):
        raise ValueError("机器人不能声明正式任务事实")


@command
def ingest_chat(account_id=None, binding_id=None, bound_at=None, generation=None, events=None, *,
                user_id=None, user_generation=None):
    tx = current_state()
    if user_id is not None or user_generation is not None:
        from app.repositories.users import resolve_user_subject
        if not user_id or not user_generation:
            raise ValueError("用户主体不完整")
        subject = resolve_user_subject(user_id, user_generation)["subjectKey"]
        if account_id is not None and int(subject.split(":", 2)[1]) != int(account_id):
            raise StateConflict("账号映射已变化")
    else:
        account_id = _canonical_student_account(account_id)
        subject = subject_key("student", account_id)
    binding = tx.get("bindings/" + binding_id)
    if (not binding or binding.get("subjectKey") != subject or binding.get("status") != "active"
            or binding.get("boundAt") != bound_at or binding.get("generation") != generation):
        raise StateConflict("绑定代次已变化，旧事件不能归到当前用户")
    if not isinstance(events, list) or not 1 <= len(events) <= 100 or len(encode(events)) > MAX_BATCH:
        raise ValueError("单批事件须在1MiB以内且最多100条")
    ordinary, fragments = [], []
    for event in events:
        if not isinstance(event, dict):
            raise ValueError("聊天事件格式无效")
        if event.get("eventType") == "archive.fragment":
            fragments.append(_fragment(subject, event, binding_id, bound_at))
        else:
            _validate_chat_time(event, bound_at)
            ordinary.append(event)
    result = _append(subject, ordinary)
    result["accepted"].extend(fragments)
    return result


@command
def append_task_events(account_id=None, events=None, *, user_id=None, user_generation=None):
    account_id = _canonical_student_account(account_id, user_id=user_id, user_generation=user_generation)
    return _append(subject_key("student", account_id), events)


@command
def subject_session(account_id=None, instance_id=None, *, user_id=None, user_generation=None):
    from app.repositories.sequence_authorization import capture_subject, formal_instance
    subject = capture_subject(account_id, user_id=user_id, user_generation=user_generation)
    if instance_id is not None:
        from app.core.database import get_connection
        with get_connection() as conn:
            formal_instance(conn, subject, instance_id=instance_id,
                            user_id=user_id, user_generation=user_generation)
    return {"subjectToken": digest(subject), "collectionVersion": 1}


def _indices(subject, watermark=None):
    return [entry for _, entry in current_state().scan(prefix(subject) + "events/")
            if watermark is None or entry["ingestSeq"] <= watermark]


def _event(subject, entry):
    event = read_blob(subject, entry["segment"])["events"][entry["position"]]
    content = {k: v for k, v in event.items() if k not in {"ingestSeq", "ingestedAt"}}
    if digest(content) != entry["contentHash"]:
        raise StateUnavailable("事件索引校验失败")
    return event


def recent_wecom_student_messages(subject, binding, *, since, before, limit=4):
    """Read a small, consent-bounded slice from the existing chat event index."""
    from app.repositories.student_reflection import DIAGNOSTIC, SENSITIVE

    def has_attachment(value):
        if isinstance(value, dict):
            kind = str(value.get("type", "")).casefold()
            if kind in {"file", "image", "record", "audio", "video"}:
                return True
            return any(has_attachment(value.get(key)) for key in ("message", "components"))
        if isinstance(value, list):
            return any(has_attachment(item) for item in value)
        return False

    tx = current_state()
    base = prefix(subject)
    lower = timestamp(since)
    ceiling = timestamp(before)
    time_prefix = base + "time/"
    entries = tx.scan(time_prefix, after=time_prefix + ceiling + "/\uffff", limit=1024, reverse=True)
    receipts = {}
    for _, index in entries:
        occurred_at = index.get("occurredAt")
        if not isinstance(occurred_at, str) or occurred_at < lower or occurred_at > ceiling:
            continue
        event_id = index.get("eventId")
        if not isinstance(event_id, str):
            continue
        stored = tx.get(base + "events/" + hashlib.sha256(event_id.encode()).hexdigest())
        if not isinstance(stored, dict):
            continue
        event = _event(subject, stored)
        event_type = event.get("eventType")
        actor = event.get("actor", {})
        source = event.get("source", {})
        source_metadata = event.get("sourceMetadata", {})
        if (event_type not in {"chat.received", "chat.preprocessed"}
                or actor.get("role") not in {"user", "student", "teacher"} or source.get("system") != "astrbot"
                or source_metadata.get("platform") != "wecom_ai_bot"
                or source_metadata.get("channelId") != binding.get("channelId")):
            continue
        context = event.get("context", {})
        receipt_id = context.get("receiptId")
        message_id = context.get("messageId")
        payload = event.get("payload", {})
        if not isinstance(receipt_id, str) or not receipt_id:
            receipt_id = message_id if isinstance(message_id, str) and message_id else event_id
        receipt = receipts.setdefault(receipt_id, {"messageId": message_id})
        received_at = context.get("receivedAt")
        if isinstance(received_at, str):
            receipt["receivedAt"] = timestamp(received_at)
        if event_type == "chat.received":
            original = payload.get("original", {})
            receipt["receivedAt"] = occurred_at
            receipt["hasAttachment"] = receipt.get("hasAttachment", False) or (
                has_attachment(original.get("message")) if isinstance(original, dict) else False
            )
            receipt["receivedText"] = original.get("message_str") if isinstance(original, dict) else None
        elif isinstance(payload.get("message_str"), str):
            receipt["hasAttachment"] = receipt.get("hasAttachment", False) or has_attachment(payload.get("message"))
            receipt["preprocessedText"] = payload["message_str"]

    eligible = {}
    for receipt_id, receipt in receipts.items():
        received_at = receipt.get("receivedAt")
        message = receipt.get("preprocessedText") or receipt.get("receivedText")
        if (receipt.get("hasAttachment") or not isinstance(received_at, str) or not lower <= received_at <= ceiling
                or not isinstance(message, str) or not message.strip()
                or re.search(r"\[(?:文件|图片|音频|视频)(?:[:：]|接收失败)", message)
                or CHAT_COMMAND_OR_LINK.search(message) or SENSITIVE.search(message)
                or DIAGNOSTIC.search(message)):
            continue
        message_id = receipt.get("messageId")
        key = message_id if isinstance(message_id, str) and message_id else receipt_id
        eligible[key] = (received_at, key, message.strip()[:500])
    return [{"id": event_id, "text": message}
            for _, event_id, message in sorted(eligible.values())[-max(1, min(int(limit), 4)):]]


TASK_LABELS = {"task.flow.snapshot": "流程状态更新", "task.node.snapshot": "节点状态更新",
    "task.submission.snapshot": "提交状态更新", "task.draft.snapshot": "暂存状态更新",
    "task.material.snapshot": "材料记录更新", "task.download.snapshot": "模板下载记录",
    "task.audit.snapshot": "审核状态更新", "task.field.changed": "修改填写内容",
    "task.validation.failed": "填写校验未通过", "task.enter_flow.completed": "进入流程",
    "task.save_node_draft.completed": "暂存完成", "task.submit_node.completed": "提交操作完成",
    "task.replace_uploaded_file.completed": "替换上传材料", "task.add_pending_scan.completed": "上传材料",
    "task.delete_pending_scan.completed": "删除待提交材料", "task.reorder_pending_scans.completed": "调整材料顺序",
    "task.record_template_download.completed": "下载模板", "task.retry_audit_job.completed": "申请重新审核"}


@command
def task_timeline(account_id=None, before=None, limit=30, *, user_id=None, user_generation=None):
    if user_id is not None or user_generation is not None:
        from app.repositories.student_insight_timeline import insights_timeline
        return insights_timeline(account_id, before=before, limit=limit, all_retained=True,
                                 user_id=user_id, user_generation=user_generation)
    account_id = _canonical_student_account(account_id, user_id=user_id, user_generation=user_generation)
    subject = subject_key("student", account_id)
    base = prefix(subject) + "timeline/"
    after = base + before[0] + "/" + f'{before[1]:020d}' if before else None
    size = max(1, min(int(limit), 100))
    entries = [v for _, v in current_state().scan(base, after=after, limit=size + 1, reverse=True)]
    chosen = entries[:size]
    # Construct an allowlisted DTO. Never forward any payload/raw/context reference.
    items = [{"id": digest(e["eventId"]), "at": e["occurredAt"], "title": e["title"],
        "flowName": e.get("flowName"), "nodeName": e.get("nodeName")} for e in chosen]
    last = chosen[-1] if chosen else None
    return {"items": items, "nextCursor": [last["occurredAt"], last["ingestSeq"], last["eventId"]]
            if last and len(entries) > len(chosen) else None}


def referenced_files(owner):
    paths = set()
    for key, record in owner.data.items():
        if key.startswith("subjects/") and "/sequence/" in key and isinstance(record, dict) and "segment" in record:
            path = archive_path(owner.root, key.split("/")[1], record["segment"])
            if hashlib.sha256(path.read_bytes()).hexdigest() != record["segment"][:-5]:
                raise StateUnavailable("备份归档段校验失败")
            paths.add(path)
    return sorted(paths)


def cleanup_deleted_archives(owner):
    # Only called after durable tombstone/checkpoint, or startup merge of the latest ledger.
    from app.repositories.memory_flow_sessions import cleanup_deleted_flow_sessions
    cleanup_deleted_flow_sessions(owner)
    for key in owner.data:
        if key.startswith("deletions/"):
            folder = archive_path(owner.root, key[10:], "0" * 64 + ".json").parent
            if folder.exists():
                shutil.rmtree(folder)
                _sync_directory(folder.parent)


def cleanup_unreferenced(owner, subjects):
    referenced = set(referenced_files(owner))
    for subject in subjects:
        folder = archive_path(owner.root, subject, "0" * 64 + ".json").parent
        for path in folder.glob("*.json"):
            if path not in referenced and not path.is_symlink():
                path.unlink()
        if folder.exists():
            _sync_directory(folder)


def request_archive_cleanup(subject):
    tx = current_state()
    tx.put(prefix(subject) + "cleanupPending", True)
    tx.archive_cleanup_subjects.add(subject)


def _erase_assistant_derivatives(subject, cutoff=None):
    """Memory deletion removes archived derivative copies, including reflections.

    Chat source records follow their own retention/whole-account deletion policy.
    No trained artifacts exist in P0.
    """
    tx = current_state()
    from app.repositories.student_assessment import invalidate_assessment
    invalidate_assessment(subject)
    cutoff = cutoff or now()
    entries = _indices(subject)
    def derived(entry):
        return entry.get("ingestedAt", entry["occurredAt"]) <= cutoff and (entry["eventType"].startswith("assistant.") or (
            entry["eventType"].startswith("chat.") and entry["eventType"] not in {"chat.received", "chat.preprocessed"}))
    affected = {e["segment"] for e in entries if derived(e)}
    if affected:
        tx.put(prefix(subject) + "revision", int(tx.get(prefix(subject) + "revision", 0)) + 1)
    for segment in affected:
        survivors = []
        for key, entry in tx.scan(prefix(subject) + "events/"):
            if entry["segment"] != segment:
                continue
            if derived(entry):
                tx.delete(key)
                tx.delete(prefix(subject) + "time/" + entry["occurredAt"] + "/" + f'{entry["ingestSeq"]:020d}')
            else:
                survivors.append((key, entry, _event(subject, entry)))
        tx.delete(prefix(subject) + "segments/" + segment[:-5])
        if survivors:
            name = write_blob(subject, {"schemaVersion": 1, "events": [e for _, _, e in survivors]})
            tx.put(prefix(subject) + "segments/" + name[:-5], {"segment": name, "count": len(survivors)})
            for position, (key, entry, _) in enumerate(survivors):
                tx.put(key, {**entry, "segment": name, "position": position})
    request_archive_cleanup(subject)
    tx.put(prefix(subject) + "privateErasureAt", cutoff)
    groups = [key.rsplit("/", 1)[0] + "/" for key, value in tx.scan(prefix(subject) + "fragments/")
        if key.endswith("/info") and value.get("receivedAt", "") <= cutoff]
    for group in groups:
        for key, _ in tx.scan(group):
            tx.delete(key)


def privacy_ledger_path(owner):
    return owner.root.parent / "cognitive-privacy-erasures.json"


def _privacy_ledger(owner):
    path = privacy_ledger_path(owner)
    if path.is_symlink():
        raise StateUnavailable("私人删除账本不能是符号链接")
    if not path.exists():
        return {"schemaVersion": 1, "subjects": {}}
    ledger = json.loads(path.read_bytes())
    if ledger.get("schemaVersion") != 1 or not isinstance(ledger.get("subjects"), dict):
        raise StateUnavailable("私人删除账本格式无效")
    return ledger


def record_private_erasure(subject, memory_key):
    """Write the independent restore fence before touching archival derivatives."""
    owner = current_state().owner
    try:
        ledger = _privacy_ledger(owner)
        prior = ledger["subjects"].get(subject, {})
        cutoff = max(now(), prior.get("cutoff", ""))
        ledger["subjects"][subject] = {"cutoff": cutoff,
            "memoryKeys": sorted(set(prior.get("memoryKeys", [])) | {memory_key})}
        _atomic_file(privacy_ledger_path(owner), ledger)
        current_state()._mark_memory_graph_changed(subject, privacy_fence=True)
        return cutoff
    except BaseException:
        owner.failed = True
        raise


def _remove_old_private_copies(subject, cutoff, memory_keys):
    tx = current_state()
    tx._mark_memory_graph_changed(subject, privacy_fence=True)
    from app.repositories.stubuddy import erase_private
    erase_private(subject, cutoff)
    # Existing memory deletion already discards source turns. Also retire old
    # reflection evidence and replay receipts so a restored backup cannot revive it.
    for key in memory_keys:
        record = tx.get(key)
        if record is not None:
            tx.changes[key] = {**record, "content": "[erased]", "status": "deleted", "deletedAt": cutoff}
    # Uncommitted model proposals can retain the same erased source plaintext.
    from app.repositories.memory_agent_jobs import cancel_erased_chat_jobs
    cancel_erased_chat_jobs(subject)
    for key, value in tx.scan(f"subjects/{subject}/memoryAgent/"):
        if ("/validations/" in key or "/issued/" in key) and value.get("createdAt", "") <= cutoff:
            tx.delete(key)
    for namespace in ("reflections/", "turns/", "affectEvents/", "receipts/"):
        for key, value in tx.scan(namespace):
            if isinstance(value, dict) and (value.get("subjectKey") == subject or subject in value.get("subjects", [])):
                when = value.get("createdAt") or value.get("at") or ""
                if when <= cutoff:
                    tx.delete(key)


def settle_archive_cleanup(owner, subjects):
    """Delete the durable job only after checkpoint and physical cleanup succeed."""
    import uuid
    from app.core.extension_state import Transaction, _active
    cleanup_unreferenced(owner, subjects)
    tx = Transaction(owner)
    token = _active.set(tx)
    try:
        for subject in subjects:
            tx.delete(prefix(subject) + "cleanupPending")
        owner.commit(tx, uuid.uuid4().hex, {"archiveCleanupCompleted": len(subjects)})
    finally:
        _active.reset(token)


def resume_archive_privacy(owner):
    """Runs before IPC accepts traffic, including after restoring an older backup."""
    import uuid
    from app.core.extension_state import Transaction, _active
    ledger = _privacy_ledger(owner)
    if not privacy_ledger_path(owner).exists():
        if owner.data.get("control/cognitivePrivacyLedgerInitialized"):
            raise StateUnavailable("缺少最新私人删除账本，禁止恢复后开放服务")
        _atomic_file(privacy_ledger_path(owner), ledger)
    tx = Transaction(owner)
    token = _active.set(tx)
    try:
        tx.put("control/cognitivePrivacyLedgerInitialized", True)
        from app.repositories.memory_agent_operations import prune_expired_validations
        prune_expired_validations()
        for subject, intent in ledger["subjects"].items():
            if tx.get("deletions/" + subject):
                continue
            cutoff = intent["cutoff"]
            _remove_old_private_copies(subject, cutoff, intent["memoryKeys"])
            _erase_assistant_derivatives(subject, cutoff)
        pending = {key.split("/")[1] for key, value in tx.scan("subjects/")
            if key.endswith("/sequence/cleanupPending") and value}
        owner.commit(tx, uuid.uuid4().hex, {"privacyFencesRecovered": len(ledger["subjects"])})
        if pending or tx.checkpoint_requested:
            owner.checkpoint(compact_deleted=True)
        if pending:
            settle_archive_cleanup(owner, pending)
    finally:
        _active.reset(token)


def capture_extension_change(key, before, after):
    tx = current_state()
    subject = key.split("/")[1] if key.startswith("subjects/") else after.get("subjectKey")
    if not isinstance(subject, str) or not subject.startswith("student:") or tx.get("deletions/" + subject):
        return
    if "/memories/" in key and after.get("status") == "deleted":
        cutoff = record_private_erasure(subject, key)
        try:
            _remove_old_private_copies(subject, cutoff, [key])
            _erase_assistant_derivatives(subject, cutoff)
        except BaseException:
            tx.owner.failed = True
            raise
        payload = {"sourceKey": key, "status": "deleted", "content": "[erased]"}
    else:
        payload = {"sourceKey": key, "before": before, "after": after}
    kind = "memory" if "/memories/" in key else "profile" if key.endswith("/profile") else "affect" if key.endswith("/affect") else "reflection"
    _append(subject, [{"eventId": "extension:" + str(tx.next_seq("cognitiveExtensionChanges")),
        "eventType": "assistant." + kind + ".changed", "occurredAt": now(),
        "source": {"system": "moyin", "backfilled": False}, "actor": {"role": "system"},
        "payload": payload, "quality": {"meaning": "assistant_state_not_student_label"}}])


@command
def export_index_page(account_id=None, cursor=None, watermark=None, limit=100, expected_subject=None,
                      expected_revision=None, *, user_id=None, user_generation=None):
    account_id = _canonical_student_account(account_id, user_id=user_id, user_generation=user_generation)
    subject = subject_key("student", account_id)
    if expected_subject and subject != expected_subject:
        raise StateConflict("导出期间账号代次变化")
    revision = int(current_state().get(prefix(subject) + "revision", 0))
    if expected_revision is not None and revision != expected_revision:
        raise StateConflict("导出期间发生删除或保留期清理，请重新导出")
    watermark = watermark if watermark is not None else int(current_state().get("control/sequences/cognitiveEvents", 0))
    base = prefix(subject) + "time/"
    after = base + cursor[0] + "/" + f'{cursor[1]:020d}' if cursor else None
    size = max(1, min(int(limit), 100))
    scanned = [v for _, v in current_state().scan(base, after=after, limit=size)]
    chosen = [e for e in scanned if e["ingestSeq"] <= watermark]
    last = scanned[-1] if scanned else None
    return {"entries": [{"eventId": e["eventId"]} for e in chosen], "watermark": watermark, "subjectKey": subject, "archiveRevision": revision,
        "cursor": [last["occurredAt"], last["ingestSeq"], last["eventId"]] if last else cursor,
        "done": len(scanned) < size}


@command
def export_event_slice(account_id=None, expected_subject=None, event_id=None, offset=0, size=256 * 1024, *,
                       user_id=None, user_generation=None):
    import base64
    account_id = _canonical_student_account(account_id, user_id=user_id, user_generation=user_generation)
    subject = subject_key("student", account_id)
    if subject != expected_subject:
        raise StateConflict("导出期间账号代次变化")
    entry = current_state().get(prefix(subject) + "events/" + hashlib.sha256(event_id.encode()).hexdigest())
    if entry is None:
        raise StateConflict("导出事件已删除")
    raw = encode(_event(subject, entry))
    if not 0 <= offset < len(raw):
        raise ValueError("导出偏移无效")
    part = raw[offset:offset + max(1, min(size, 256 * 1024))]
    return {"data": base64.b64encode(part).decode("ascii"), "done": offset + len(part) >= len(raw),
        "sha256": hashlib.sha256(raw).hexdigest()}


@command
def quality_report(account_id=None, expected_subject=None, expected_revision=None, *,
                   user_id=None, user_generation=None):
    account_id = _canonical_student_account(account_id, user_id=user_id, user_generation=user_generation)
    subject = subject_key("student", account_id)
    if expected_subject and subject != expected_subject:
        raise StateConflict("账号代次变化")
    tx = current_state()
    revision = int(tx.get(prefix(subject) + "revision", 0))
    if expected_revision is not None and revision != expected_revision:
        raise StateConflict("导出期间发生删除或保留期清理，请重新导出")
    from app.core.config import settings
    counts = {}
    for entry in _indices(subject):
        counts[entry["eventType"]] = counts.get(entry["eventType"], 0) + 1
    pending = [v for _, v in tx.scan(prefix(subject) + "operations/")]
    return {"subjectKey": subject, "eventCounts": counts, "archiveRevision": revision,
        "coverage": tx.get(prefix(subject) + "coverage", {"status": "unverified"}),
        "reconciliation": tx.get("control/cognitiveReconciliation"),
        "auditCoverage": tx.get("control/cognitiveAuditCoverage"),
        "sourceCoverage": {k.rsplit("/", 1)[-1]: v for k, v in tx.scan("control/cognitiveSourceCoverage/")},
        "unconfirmedOperations": [{"operationId": v["operationId"], "requestedAt": v["requestedAt"], "state": "commit_unknown"} for v in pending],
        "fragmentGroups": len(tx.scan(prefix(subject) + "fragments/")),
        "capacityStatus": "real_volume_validation_pending",
        "retentionDays": settings.cognitive_archive_retention_days,
        "retentionBasis": "server_ingestedAt",
        "checkedAt": now()}


@command
def maintain_archive():
    """Bounded metadata sweep, expiring transport keys and archived events."""
    from datetime import UTC, datetime, timedelta
    from app.core.config import settings
    tx = current_state()
    cursor = tx.get("control/cognitiveRetentionCursor", "")
    page = tx.scan("subjects/", after=cursor or None, limit=200)
    cutoff = (datetime.now(UTC) - timedelta(days=settings.cognitive_archive_retention_days)).isoformat()
    affected = {}
    expired_groups = []
    for key, value in page:
        if ("/assessment/signals/" in key or key.endswith("/assessment/latest")) and value.get("expiresAt", "9999") <= now():
            tx.delete(key)  # Includes inactive accounts in the global metadata sweep.
        if "/sequence/events/" in key and value.get("ingestedAt", value["occurredAt"]) < cutoff:
            affected.setdefault(key.split("/")[1], []).append(key)
        if "/sequence/fragments/" in key and key.endswith("/info") and value.get("expiresAt", "9999") < now():
            expired_groups.append(key.rsplit("/", 1)[0] + "/")
    for subject, keys in affected.items():
        _remove_event_records(subject, set(keys))
        state = tx.get(prefix(subject) + "coverage", {})
        state.update(status="partial", retentionAppliedAt=now(), retentionDays=settings.cognitive_archive_retention_days)
        tx.put(prefix(subject) + "coverage", state)
    for group_prefix in expired_groups:
        for key, _ in tx.scan(group_prefix):
            tx.delete(key)
        subject = group_prefix.split("/")[1]
        request_archive_cleanup(subject)
        coverage = tx.get(prefix(subject) + "coverage", {})
        coverage["expiredIncompleteTransfers"] = int(coverage.get("expiredIncompleteTransfers", 0)) + 1
        tx.put(prefix(subject) + "coverage", coverage)
    tx.put("control/cognitiveRetentionCursor", page[-1][0] if page else "")
    return {"expiredEvents": sum(map(len, affected.values())), "expiredTransfers": len(expired_groups)}


def _remove_event_records(subject, keys):
    tx = current_state()
    from app.repositories.student_assessment import invalidate_assessment
    invalidate_assessment(subject)
    entries = tx.scan(prefix(subject) + "events/")
    affected = {v["segment"] for k, v in entries if k in keys}
    if affected:
        tx.put(prefix(subject) + "revision", int(tx.get(prefix(subject) + "revision", 0)) + 1)
    for segment in affected:
        survivors = []
        for key, entry in entries:
            if entry["segment"] != segment:
                continue
            order = entry["occurredAt"] + "/" + f'{entry["ingestSeq"]:020d}'
            if key in keys:
                tx.delete(key)
                tx.delete(prefix(subject) + "time/" + order)
                tx.delete(prefix(subject) + "timeline/" + order)
            else:
                survivors.append((key, entry, _event(subject, entry)))
        tx.delete(prefix(subject) + "segments/" + segment[:-5])
        if survivors:
            name = write_blob(subject, {"schemaVersion": 1, "events": [e for _, _, e in survivors]})
            tx.put(prefix(subject) + "segments/" + name[:-5], {"segment": name, "count": len(survivors)})
            for position, (key, entry, _) in enumerate(survivors):
                tx.put(key, {**entry, "segment": name, "position": position})
    request_archive_cleanup(subject)
