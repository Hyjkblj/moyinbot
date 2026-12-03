"""Small Python gateway used by the compiled form-fill Core runner."""

from __future__ import annotations

import json
import sys

from app.core.extension_state import StateUnavailable
from app.repositories import memory_agent_fill as fill
from app.repositories import memory_agent_queries as queries
from app.repositories.personal_filling import FillingAccessDenied, FillingRulesNotFound
from app.services.memory_fill_artifacts import inspect_workbook_target
from app.services.object_storage import ObjectStorageError


MAX_REQUEST_BYTES = 16 * 1024
MAX_RESPONSE_BYTES = 32 * 1024


def main() -> None:
    raw = sys.stdin.buffer.read(MAX_REQUEST_BYTES + 1)
    if len(raw) > MAX_REQUEST_BYTES:
        raise ValueError("Fill gateway request exceeds size limit")
    request = json.loads(raw.decode("utf-8"))
    if not isinstance(request, dict) or set(request) != {"action", "input", "scope"}:
        raise ValueError("Invalid Fill gateway request")
    if not isinstance(request["action"], str) or not isinstance(request["input"], dict):
        raise ValueError("Invalid Fill gateway request")
    try:
        action, scope = request["action"], request["scope"]
        inspection = None
        if action == "inspect_workbook":
            inspection = fill.workbook_inspection_target(scope)
            inspect_workbook_target(inspection["target"])
        result = fill.execute_fill_action(action, request["input"], scope,
                                          inspection["targetHash"] if inspection else None)
    except (fill.MemoryFillAccessError, FillingAccessDenied, FillingRulesNotFound):
        result = queries.result("forbidden")
    except fill.MemoryFillConflict:
        result = queries.result("stale_reference")
    except (ObjectStorageError, StateUnavailable, OSError):
        result = queries.result("unavailable")
    except ValueError:
        result = queries.result("invalid_request")
    encoded = json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(encoded) > MAX_RESPONSE_BYTES:
        raise ValueError("Fill gateway response exceeds size limit")
    sys.stdout.buffer.write(encoded)


if __name__ == "__main__":
    main()
