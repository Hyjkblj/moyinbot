"""Resolve and read a document for a trusted, job-scoped CoreAgent gateway."""
import hashlib
import json
import re
import sqlite3
import sys
from contextlib import closing

from app.core.database import get_connection
from app.core.extension_state import state_root
from app.domain.node_assets import node_asset_references
from app.domain.workflow_runtime import node_by_key
from app.repositories.effective_files import effective_files
from app.repositories.flow_roster import RosterAccessError, assert_student_roster_access
from app.repositories.flow_runtime_state import version_config
from app.repositories.memory_flow_sessions import (
    _flow_version_ids,
    _meta,
    _read_ledger,
    _same_scope,
    _session_path,
    _session_scope,
)
from app.services.object_storage import (
    ObjectStorageError,
    ObjectStorageLimitExceeded,
    get_object_storage,
)

MAX_FILE_BYTES = 25 * 1024 * 1024
MAX_REQUEST_BYTES = 16 * 1024
MAX_LEDGER_BYTES = 64 * 1024 * 1024
MAX_RESPONSE_BYTES = 32 * 1024
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")


class EvidenceError(Exception):
    """A public tool status without backend details."""


def _identifier(value):
    return isinstance(value, str) and 0 < len(value) <= 512 and "\0" not in value


def _sha256(value):
    return isinstance(value, str) and _SHA256.fullmatch(value) is not None


def _authorize(context, evidence_ref):
    if not _sha256(evidence_ref) or context.get("purpose") != "memory_extraction":
        raise EvidenceError("forbidden")
    subject, flow = context.get("subject"), context.get("flow")
    if not isinstance(subject, dict) or not isinstance(flow, dict):
        raise EvidenceError("forbidden")
    user_id = subject.get("userId")
    account_generation = subject.get("accountGeneration")
    unified_user = isinstance(user_id, str) and user_id.startswith("u_")
    if unified_user:
        if not _identifier(user_id) or not _identifier(account_generation):
            raise EvidenceError("forbidden")
        account_id = None
    else:
        if not isinstance(user_id, str) or not re.fullmatch(r"[1-9][0-9]{0,18}", user_id):
            raise EvidenceError("forbidden")
        account_id = int(user_id)
    watermark = context.get("asOfSessionSeq")
    instance_id = flow.get("flowInstanceId")
    if (account_id is not None and account_id >= 2**63) or not _identifier(instance_id) \
            or type(watermark) is not int or watermark < 1:
        raise EvidenceError("forbidden")

    with closing(get_connection()) as connection, connection:
        connection.execute("BEGIN")
        scope = (_session_scope(connection, None, instance_id,
                                user_id=user_id, user_generation=account_generation)
                 if unified_user else _session_scope(connection, account_id, instance_id))
        if scope is None or scope[0] != subject:
            raise EvidenceError("forbidden")
        active_flow = scope[1]
        version_ids = _flow_version_ids(connection, active_flow)
        session_id, path = _session_path(active_flow, subject)
        active_meta = _meta(session_id, subject, active_flow)
        if not _same_scope({**active_meta, "flow": flow}, active_meta, version_ids=version_ids):
            raise EvidenceError("forbidden")
        if not unified_user:
            assert_student_roster_access(connection, active_flow["flowId"], account_id)

        # The owner writes this deletion fence atomically before removing SQL rows.
        deletion_file = state_root().parent / "extension-deletions.json"
        try:
            deletions = json.loads(deletion_file.read_bytes())
        except FileNotFoundError:
            deletions = {"schemaVersion": 1, "subjects": {}}
        if deletions.get("schemaVersion") != 1 or not isinstance(deletions.get("subjects"), dict):
            raise EvidenceError("unavailable")
        if scope[2] in deletions["subjects"]:
            raise EvidenceError("forbidden")

        if session_id != context.get("sessionId"):
            raise EvidenceError("forbidden")
        if path.is_symlink() or path.parent.is_symlink():
            raise EvidenceError("unavailable")
        if path.stat().st_size > MAX_LEDGER_BYTES:
            raise EvidenceError("limit_exceeded")
        events, _ = _read_ledger(path, active_meta, version_ids=version_ids)
        if watermark > len(events):
            raise EvidenceError("stale_reference")
        event = next((item for item in events[:watermark] if item["eventId"] == evidence_ref), None)
        if not event or event["eventType"] != "attachment.registered" or context["purpose"] not in event["allowedUses"]:
            raise EvidenceError("forbidden")
        resource = event["payload"].get("attachment")
        if not isinstance(resource, dict) or not _identifier(resource.get("resourceId")):
            raise EvidenceError("unavailable")

        file = _current_file(
            connection, account_id, event["sourceRef"], resource, active_flow["flowVersionId"],
            user_id=user_id if unified_user else None,
            user_generation=account_generation if unified_user else None,
        )
        if not _sha256(resource.get("sha256")) or resource["sha256"] != file["sha256"]:
            raise EvidenceError("stale_reference")
        if resource.get("sizeBytes") != file["size_bytes"]:
            raise EvidenceError("stale_reference")
        if not 0 < file["size_bytes"] <= MAX_FILE_BYTES:
            raise EvidenceError("limit_exceeded")
        return file["storage_key"], file["original_name"], file["size_bytes"], file["sha256"], resource["sourceVersion"]


def _current_file(connection, account_id, source, resource, active_version_id, *,
                  user_id=None, user_generation=None):
    node = connection.execute(
        "SELECT id FROM node_instances WHERE id = ? AND flow_instance_id = ? AND node_key = ?",
        (source["nodeInstanceId"], source["flowInstanceId"], source["nodeKey"]),
    ).fetchone()
    if node is None:
        raise EvidenceError("stale_reference")
    resource_id = resource["resourceId"]
    if resource["resourceType"] == "user_upload" and resource.get("role") == "submission":
        if not _identifier(user_id) or not _identifier(user_generation):
            raise EvidenceError("forbidden")
        file = connection.execute(
            """SELECT u.* FROM receiver_uploaded_files u
               JOIN node_submissions s ON s.id = u.submission_id AND s.node_instance_id = u.node_instance_id
               JOIN node_instances n ON n.id = s.node_instance_id
               WHERE u.id = ? AND u.receiver_user_id = ? AND u.receiver_user_generation = ?
                 AND u.node_instance_id = ? AND s.id = ? AND s.attempt_no = ?
                 AND s.attempt_no > n.attempt_reset_no
                 AND s.status='approved' AND n.status='approved' AND s.attempt_no=n.attempt_no""",
            (resource_id, user_id, user_generation, node["id"],
             source.get("submissionId"), source.get("attemptNo")),
        ).fetchone()
        if file is None or resource.get("sourceVersion") != source.get("attemptNo"):
            raise EvidenceError("stale_reference")
        if effective_files(connection, [file])[0].get("content_version"):
            raise EvidenceError("stale_reference")
        return file

    if resource["resourceType"] == "student_upload" and resource.get("role") == "submission":
        file = connection.execute(
            """SELECT u.* FROM student_uploaded_files u
               JOIN node_submissions s ON s.id = u.submission_id AND s.node_instance_id = u.node_instance_id
               JOIN node_instances n ON n.id = s.node_instance_id
               WHERE u.id = ? AND u.student_account_id = ? AND u.node_instance_id = ?
                 AND s.id = ? AND s.attempt_no = ? AND s.attempt_no > n.attempt_reset_no
                 AND s.status='approved' AND n.status='approved' AND s.attempt_no=n.attempt_no""",
            (resource_id, account_id, node["id"], source.get("submissionId"), source.get("attemptNo")),
        ).fetchone()
        if file is None or resource.get("sourceVersion") != source.get("attemptNo"):
            raise EvidenceError("stale_reference")
        if effective_files(connection, [file])[0].get("content_version"):
            raise EvidenceError("stale_reference")
        return file

    if resource["resourceType"] != "flow_asset":
        raise EvidenceError("unavailable")
    version = source.get("publishedFlowVersionId", source["flowVersionId"])
    if resource.get("sourceVersion") != version:
        raise EvidenceError("stale_reference")
    config_node = node_by_key(version_config(connection, active_version_id), source["nodeKey"])
    references = node_asset_references(config_node)
    file = connection.execute(
        "SELECT * FROM flow_assets WHERE id = ? AND flow_id = ? AND node_key = ?",
        (resource_id, source["flowId"], source["nodeKey"]),
    ).fetchone()
    if file is None or (file["asset_kind"], resource_id) not in references:
        raise EvidenceError("stale_reference")
    return file


def execute_request(request, *, read_file=None):
    if not isinstance(request, dict):
        return {"status": "invalid_request", "coverage": "partial"}
    action, context, ref = (request.get(key) for key in ("action", "context", "evidenceRef"))
    offset, locator, expected = (request.get(key) for key in ("offset", "locator", "expectedSha256"))
    if (action not in ("inspect", "read") or not isinstance(context, dict)
            or type(offset) is not int or not 0 <= offset <= 2**53 - 1
            or (locator is not None and (action == "inspect" or not isinstance(locator, dict)))
            or (expected is not None and not _sha256(expected))
            or (offset != 0 and expected is None)):
        return {"status": "invalid_request", "coverage": "partial"}
    try:
        file = _authorize(context, ref)
        storage_key, filename, size, digest, version = file
        if expected is not None and digest != expected:
            raise EvidenceError("stale_reference")
        if read_file is None:
            read_file = get_object_storage().read_object_bounded
        data = read_file(storage_key, size)
        if len(data) != size or hashlib.sha256(data).hexdigest() != digest:
            raise EvidenceError("stale_reference")

        from app.services.memory_document_parser import inspect_attachment, read_attachment

        result = (inspect_attachment(data, filename, offset=offset) if action == "inspect"
                  else read_attachment(data, filename, locator, offset=offset))
        if _authorize(context, ref) != file:
            raise EvidenceError("stale_reference")
        return {**result, "evidenceRef": ref, "sourceVersion": version, "sha256": digest}
    except EvidenceError as error:
        status = str(error)
    except RosterAccessError:
        status = "forbidden"
    except KeyError:
        status = "stale_reference"
    except ObjectStorageLimitExceeded:
        status = "limit_exceeded"
    except (AttributeError, ObjectStorageError, OSError, ValueError, sqlite3.Error):
        status = "unavailable"
    return {"status": status, "coverage": "partial"}


def main():
    raw = sys.stdin.buffer.read(MAX_REQUEST_BYTES + 1)
    try:
        result = (execute_request(json.loads(raw)) if len(raw) <= MAX_REQUEST_BYTES
                  else {"status": "limit_exceeded", "coverage": "partial"})
    except (UnicodeError, ValueError, RecursionError):
        result = {"status": "invalid_request", "coverage": "partial"}
    encoded = json.dumps(result, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
    if len(encoded) > MAX_RESPONSE_BYTES:
        encoded = b'{"status":"limit_exceeded","coverage":"partial"}'
    sys.stdout.buffer.write(encoded)


if __name__ == "__main__":
    main()
