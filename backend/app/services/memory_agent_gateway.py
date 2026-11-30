"""Fixed local bridge for the six scoped MemoryAgent tools."""
import json
import sqlite3
import sys

from app.core.extension_state import StateConflict, StateUnavailable, command, current_state
import copy
from app.domain.sequence_contract import encode
from app.repositories import memory_agent_operations as operations
from app.repositories import memory_agent_queries as queries

MAX_REQUEST_BYTES = 64 * 1024
MAX_RESPONSE_BYTES = 32 * 1024
_ACTIONS = {"get_session_events", "search_sessions", "search_memories", "get_memory_details",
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
            response = execute_request(json.loads(raw))
    except (UnicodeError, ValueError, RecursionError):
        response = queries.result("invalid_request")
    except (StateUnavailable, OSError):
        response = queries.result("unavailable", retryable=True)
    sys.stdout.buffer.write(encode(response))


if __name__ == "__main__":
    from app.services.memory_agent_gateway import main as _main
    _main()
