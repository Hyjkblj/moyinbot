"""Evaluate frozen JSONL forecasts and outcomes without connecting to Moyin.

Example (use deploy/run_isolated.ps1 on Windows):
  python deploy/evaluate_student_progress.py --predictions frozen.jsonl
    --outcomes outcomes.jsonl --evaluated-at 2027-01-01T00:00:00Z
    --train-end 2026-10-01T00:00:00Z --validation-end 2026-11-01T00:00:00Z
    --output-json report.json --output-md report.md
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.services.student_progress_evaluation import evaluate_progress, render_markdown


def _read_jsonl(path: Path) -> tuple[list[dict[str, Any]], str]:
    raw = path.read_bytes()
    rows = []
    for line_number, line in enumerate(raw.decode("utf-8-sig").splitlines(), 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError as exc:
            raise ValueError(f"{path.name}:{line_number}: invalid JSON") from exc
        if not isinstance(row, dict):
            raise TypeError(f"{path.name}:{line_number}: row must be an object")
        rows.append(row)
    return rows, hashlib.sha256(raw).hexdigest()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--predictions", type=Path, required=True)
    parser.add_argument("--outcomes", type=Path, required=True)
    parser.add_argument("--evaluated-at", required=True)
    parser.add_argument("--train-end", required=True)
    parser.add_argument("--validation-end", required=True)
    parser.add_argument("--output-json", type=Path, required=True)
    parser.add_argument("--output-md", type=Path, required=True)
    args = parser.parse_args(argv)
    inputs = {args.predictions.resolve(), args.outcomes.resolve()}
    outputs = {args.output_json.resolve(), args.output_md.resolve()}
    if inputs & outputs or len(outputs) != 2:
        parser.error("Output paths must be distinct and must not overwrite inputs")
    try:
        predictions, prediction_hash = _read_jsonl(args.predictions)
        outcomes, outcome_hash = _read_jsonl(args.outcomes)
        report = evaluate_progress(
            predictions,
            outcomes,
            evaluated_at=args.evaluated_at,
            train_end=args.train_end,
            validation_end=args.validation_end,
        )
    except (OSError, ValueError, TypeError) as exc:
        parser.error(str(exc))
    report["inputs"] = {
        "predictionsSha256": prediction_hash,
        "outcomesSha256": outcome_hash,
    }
    for output in (args.output_json, args.output_md):
        output.parent.mkdir(parents=True, exist_ok=True)
    args.output_json.write_text(
        json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    args.output_md.write_text(render_markdown(report), encoding="utf-8")
    print(
        f"{report['status']}: {report['overall']['eligibleCount']} eligible frozen predictions"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
