"""Export frozen progress JSONL through a read-only SQLite connection.

No live progress is calculated and no completion labels are inferred. Windows
outputs and temporary files must stay on D:. The destination must not exist.
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_FIELDS = {
    "snapshotId",
    "accountId",
    "flowId",
    "flowInstanceId",
    "flowVersionId",
    "flowName",
    "asOf",
    "featureCutoffAt",
    "horizonDays",
    "progressState",
    "declaredRequired",
    "completedRequired",
    "totalRequired",
    "remainingRequired",
    "pace7d",
    "pace30d",
    "medianSubmitHours",
    "overdueHours",
    "rejectionRate",
    "lastActiveAt",
    "predictedFinishAt",
    "completionProbability",
    "confidenceInterval",
    "predictionKind",
    "coldStart",
    "calibrated",
    "modelVersion",
    "evidence",
    "confidence",
}


def _time(value: Any) -> datetime:
    if not isinstance(value, str):
        raise TypeError("Timestamp must be an ISO string with a timezone")
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ValueError("Timestamp must include a timezone")
    return parsed.astimezone(UTC)


def _payload(row: sqlite3.Row) -> dict[str, Any]:
    payload = json.loads(row["payload_json"])
    if not isinstance(payload, dict):
        raise TypeError("Frozen snapshot payload must be an object")
    if (
        str(payload.get("accountId")) != str(row["account_id"])
        or payload.get("flowVersionId") != row["flow_version_id"]
        or payload.get("modelVersion") != row["model_version"]
        or _time(payload.get("asOf")) != _time(row["as_of"])
    ):
        raise ValueError(
            "Frozen snapshot identity or time differs from stored metadata"
        )
    if _time(payload.get("featureCutoffAt")) > _time(payload["asOf"]):
        raise ValueError("Frozen snapshot featureCutoffAt exceeds asOf")
    return {key: value for key, value in payload.items() if key in _FIELDS}


def export_frozen_progress(
    database: Path,
    output: Path,
    *,
    start: str | None = None,
    until: str | None = None,
) -> int:
    """Export [start, until) without refreshing or changing source records.

    Writes stream into a temporary file beside the destination; os.link creates
    the final file atomically and fails if another writer already created it.
    This requires a filesystem supporting hard links, such as local NTFS.
    """
    database = database.resolve(strict=True)
    output = output.resolve()
    if output == database:
        raise ValueError("Output must not overwrite the database")
    if output.exists():
        raise FileExistsError("Output already exists; select a new output path")
    if os.name == "nt" and output.drive.casefold() != "d:":
        raise ValueError("Windows output and temporary files must stay on D:")
    lower = _time(start) if start is not None else None
    upper = _time(until) if until is not None else None
    if lower is not None and upper is not None and lower >= upper:
        raise ValueError("Require --from earlier than --until")
    output.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    temporary_path: Path | None = None
    # as_uri quotes path delimiters such as # and ? before appending URI options.
    connection = sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)
    try:
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only = ON")
        connection.execute("BEGIN")
        rows = connection.execute(
            """SELECT account_id, flow_version_id, as_of, model_version, payload_json
               FROM student_progress_snapshots
               WHERE payload_json IS NOT NULL AND model_version != 'rules-v1'
               ORDER BY as_of, account_id, flow_version_id, id"""
        )
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            dir=output.parent,
            prefix=f".{output.name}.",
            suffix=".tmp",
            delete=False,
        ) as stream:
            temporary_path = Path(stream.name)
            for row in rows:
                as_of = _time(row["as_of"])
                if (lower is not None and as_of < lower) or (
                    upper is not None and as_of >= upper
                ):
                    continue
                stream.write(
                    json.dumps(
                        _payload(row),
                        ensure_ascii=False,
                        allow_nan=False,
                        separators=(",", ":"),
                    )
                    + "\n"
                )
                count += 1
            stream.flush()
            os.fsync(stream.fileno())
        os.link(temporary_path, output)
    finally:
        connection.close()
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
    return count


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--from", dest="start")
    parser.add_argument("--until")
    args = parser.parse_args(argv)
    try:
        count = export_frozen_progress(
            args.database, args.output, start=args.start, until=args.until
        )
    except (OSError, sqlite3.Error, ValueError, TypeError) as exc:
        parser.error(str(exc))
    print(
        f"Exported {count} frozen progress snapshots; completion labels were not inferred"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
