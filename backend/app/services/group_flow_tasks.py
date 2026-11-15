"""Fixed-template group drafts, with durable source bytes and restartable work."""
from __future__ import annotations

import asyncio
import hashlib
import logging
from io import BytesIO
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory

from app.core.config import settings
from app.core.extension_state import StateUnavailable
from app.repositories import group_flow_tasks as tasks
from app.services.announcement_file_validation import inspect_announcement_file
from app.services.flow_document_parser import MAX_BYTES, inspect_document, parse_document
from app.services.object_storage import ObjectStorageError, get_object_storage

logger = logging.getLogger(__name__)


def _source_bytes(storage, storage_key: str, size: int, digest: str, suffix: str) -> bytes:
    root = Path(settings.audit_temp_root or (Path(settings.storage_root) / "group-flow-temp")).resolve()
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    with TemporaryDirectory(prefix="source-", dir=root) as temporary:
        source = Path(temporary) / ("source" + suffix)
        storage.download_to_file(storage_key, source)
        if source.stat().st_size != size or source.stat().st_size > MAX_BYTES:
            raise tasks.GroupFlowError("原始通知文件大小校验失败，尚未创建流程")
        with source.open("rb") as stream:
            data = stream.read(MAX_BYTES + 1)
        if len(data) != size or hashlib.sha256(data).hexdigest() != digest:
            raise tasks.GroupFlowError("原始通知文件摘要校验失败，尚未创建流程")
        return data


def enqueue_group_flow(scope: dict[str, str], message_id: str, filename: str,
                       class_name: str, instruction: str, data: bytes):
    """Persist an authorized task before storing the original private attachment.

    The same source-message identity and bytes reuse a single task. A request
    interrupted during upload can be retried; it never overwrites a ready draft.
    """
    tasks.check_permission(scope, class_name)
    media_type = inspect_document(data, filename)
    size, digest = inspect_announcement_file(BytesIO(data), PurePosixPath(filename).suffix.lower())
    prepared = tasks.prepare_task(scope, message_id, filename, class_name, instruction, digest, size)
    if not prepared["uploadRequired"]:
        return prepared["task"]
    # Keep receiving metadata on upload failure so an exact request can retry.
    # Never delete the shared deterministic object: a concurrent exact retry may
    # already have adopted it into a native announcement asset.
    storage = get_object_storage()
    uploaded = storage.put_object_if_absent(prepared["storageKey"], BytesIO(data), media_type)
    if uploaded is None:
        _source_bytes(storage, prepared["storageKey"], size, digest, PurePosixPath(filename).suffix.lower())
    return tasks.mark_uploaded(prepared["task"]["id"], scope, media_type, uploaded.etag if uploaded else "")


def process_one_group_flow() -> bool:
    task = tasks.claim_task()
    if task is None:
        return False
    task_id, token = task["id"], task["leaseToken"]
    try:
        data = _source_bytes(get_object_storage(), task["storageKey"], task["sizeBytes"], task["sha256"],
                             PurePosixPath(task["fileName"]).suffix.lower())
        blocks = parse_document(data, {"documentId": task_id, "fileName": task["fileName"]})
        # Complete bounded parser result, never the chat cache's shortened excerpt.
        text = "\n\n".join(block["text"] for block in blocks)
        tasks.commit_draft(task_id, token, text)
    except StateUnavailable:
        # SQL may already have committed. Let the durable lease recover and let
        # commit_draft verify its audit identity rather than marking a false fail.
        raise
    except ObjectStorageError:
        tasks.fail_task(task_id, token, "通知文件存储暂不可用，系统将有限重试；持续失败请重新发起", retry=True)
    except ValueError as exc:
        # Parser and repository validation exceptions contain bounded, fixed
        # business messages; no source text, provider response or paths are used.
        tasks.fail_task(task_id, token, str(exc))
    except Exception:
        logger.error("Group draft processing interrupted; task=%s", task_id)
        # An unexpected SQL/IPC outcome may already have committed. Keep its
        # lease for idempotent recovery after transient failure/restart.
        raise
    return True


async def run_group_flow_worker(stop: asyncio.Event) -> None:
    """Process one durable task at a time, finishing work before shutdown."""
    while not stop.is_set():
        try:
            processed = await asyncio.to_thread(process_one_group_flow)
        except Exception:
            logger.warning("Group draft worker unavailable; durable tasks retained")
            processed = False
        try:
            await asyncio.wait_for(stop.wait(), timeout=0.2 if processed else 2.0)
        except TimeoutError:
            pass
