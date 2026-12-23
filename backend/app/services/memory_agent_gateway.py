"""Fixed bridge for scoped Memory tools and approved attachment evidence."""
import copy
import json
import sqlite3
import sys

from app.core.extension_state import StateConflict, StateUnavailable, command, current_state
from app.domain.sequence_contract import encode
from app.repositories import memory_agent_operations as operations
from app.repositories import memory_agent_queries as queries

MAX_REQUEST_BYTES = 64 * 1024
MAX_RESPONSE_BYTES = 32 * 1024
_ACTIONS = {"get_entity_taxonomy", "get_session_events", "search_sessions", "search_memories", "search_entities", "get_memory_details",
            "validate_memory_patch", "commit_memory_patch"}


@command
def execute_request(request):
    if (not isinstance(request, dict) or set(request) != {"action", "input", "scope"}
            or not isinstance(request["action"], str) or request["action"] not in _ACTIONS or not isinstance(request["input"], dict)
            or not isinstance(request["scope"], dict)):
        return queries.result("invalid_request")
    tx = current_state()
    saved_changes, saved_deleted = copy.deepcopy(tx.changes), set(tx.deleted)
    def rollback(status, **kwargs):
        tx.changes, tx.deleted = saved_changes, saved_deleted
        return queries.result(status, **kwargs)
    try:
        if len(encode(request)) > MAX_REQUEST_BYTES:
            return queries.result("limit_exceeded")
        action, input_value, scope = (request[key] for key in ("action", "input", "scope"))
        subject = queries.authorize_scope(scope)
        operations.prune_expired_validations(subject)
        if action == "validate_memory_patch":
            response = operations.validate_patch(input_value, scope)
        elif action == "commit_memory_patch":
            try:
                response = operations.commit_patch(input_value, scope)
            except queries.MemoryAccessError as error:
                if error.status in {"stale_reference", "forbidden"}:
                    return rollback(error.status, issues=[{"code": error.code}])
                return rollback(error.status, issues=[{"code": error.code}])
        else:
            response = queries.dispatch_query(action, input_value, scope)
            queries.issue_result_evidence(response, scope)
        if len(encode(response)) > MAX_RESPONSE_BYTES:
            if action == "commit_memory_patch":
                return queries.result("retryable", {"operationStatus": "unknown", "operationId": scope["operationId"]},
                                      issues=[{"code": "retry_exact_commit_handle"}])
            return queries.result("limit_exceeded")
        return response
    except queries.MemoryAccessError as error:
        return rollback(error.status, issues=[{"code": error.code}])
    except StateConflict:
        return rollback("stale_reference")
    except (TypeError, ValueError, KeyError, RecursionError):
        return rollback("invalid_request")
    except (OSError, sqlite3.Error, StateUnavailable):
        return rollback("unavailable", retryable=True)


def main():
    raw = sys.stdin.buffer.read(MAX_REQUEST_BYTES + 1)
    try:
        if len(raw) > MAX_REQUEST_BYTES:
            response = queries.result("limit_exceeded")
        else:
            request = json.loads(raw)
            if isinstance(request, dict) and request.get("action") in {"inspect_document", "read_evidence"}:
                response = execute_document_request(request)
            else:
                response = execute_request(request)
    except (UnicodeError, ValueError, RecursionError):
        response = queries.result("invalid_request")
    except (StateUnavailable, OSError):
        response = queries.result("unavailable", retryable=True)
    sys.stdout.buffer.write(encode(response))


def execute_document_request(request, *, read_file=None):
    """Download/parse outside the JSON owner, with owner checks on both sides."""
    from app.repositories import memory_document_sources as sources
    from app.services.memory_document_evidence import execute_request as read_document
    try:
        if (set(request) != {"action", "input", "scope"} or not isinstance(request["input"], dict)
                or set(request["input"]) - {"evidenceRef", "cursor", "locator"}):
            return queries.result("invalid_request")
        scope, input_value = request["scope"], request["input"]
        reference = input_value.get("evidenceRef")
        prepared = sources.prepare_document_read(scope, reference)
        action = "inspect" if request["action"] == "inspect_document" else "read"
        filters = {key: value for key, value in input_value.items() if key != "cursor"}
        offset, expected = decode_document_cursor(scope, action, filters, input_value.get("cursor"))
        result = read_document({"action": action, "context": prepared["context"], "evidenceRef": reference,
                                "locator": input_value.get("locator"), "offset": offset,
                                **({"expectedSha256": expected} if expected else {})}, read_file=read_file)
        if result.get("status") != "ok":
            return queries.result("unavailable", result, issues=[{"code": result.get("status", "unavailable")}])
        next_offset = result.pop("nextOffset", None)
        response = sources.issue_document_read(scope, reference, prepared, result, action=action,
                                               offset=offset, next_offset=next_offset, locator=input_value.get("locator"))
        if next_offset is not None:
            response["data"]["nextCursor"] = encode_document_cursor(scope, action, filters, next_offset, result["sha256"])
        if len(encode(response)) > MAX_RESPONSE_BYTES:
            return queries.result("limit_exceeded")
        return response
    except queries.MemoryAccessError as error:
        return queries.result(error.status, issues=[{"code": error.code}])
    except (TypeError, ValueError, KeyError, OSError, sqlite3.Error, StateUnavailable):
        return queries.result("unavailable")


@command
def encode_document_cursor(scope, action, filters, offset, sha256):
    return queries._cursor(scope, "document:" + action, filters, sha256, offset)


@command
def decode_document_cursor(scope, action, filters, cursor):
    # _offset verifies the signature, scope and filters; use the original file
    # digest carried by that signed cursor, then recheck bytes during reading.
    if cursor is None:
        return 0, None
    import base64
    try:
        body = cursor.split(".")[0]
        payload = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
        digest = payload["content"]
        if not isinstance(digest, str) or len(digest) != 64:
            raise ValueError
        return queries._offset(scope, "document:" + action, filters, digest, cursor), digest
    except (ValueError, TypeError, KeyError, AttributeError) as error:
        raise queries.MemoryAccessError("stale_reference") from error


if __name__ == "__main__":
    from app.services.memory_agent_gateway import main as _main
    _main()
