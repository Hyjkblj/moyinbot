from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from app.services.student_progress_evaluation import evaluate_progress, render_markdown

OPTIONS = {
    "evaluated_at": "2026-12-01T00:00:00Z",
    "train_end": "2026-10-01T00:00:00Z",
    "validation_end": "2026-11-01T00:00:00Z",
}


def prediction(account: int = 1, **changes):
    return {
        "accountId": account,
        "flowVersionId": "v1",
        "asOf": "2026-09-01T00:00:00Z",
        "featureCutoffAt": "2026-09-01T00:00:00Z",
        "horizonDays": 14,
        "completionProbability": 0.8,
        "predictedFinishAt": "2026-09-08T00:00:00Z",
        "modelVersion": "frozen-baseline",
        **changes,
    }


def outcome(account: int = 1, **changes):
    return {
        "accountId": account,
        "flowVersionId": "v1",
        "observedThrough": "2026-12-01T00:00:00Z",
        "completedAt": "2026-09-10T00:00:00Z",
        **changes,
    }


def test_metrics_include_abstention_and_cold_start_in_coverage():
    rows = [
        prediction(),
        prediction(2, completionProbability=0.2),
        prediction(
            3, completionProbability=None, predictedFinishAt=None, evidence={"submissionCount": 0}
        ),
    ]
    report = evaluate_progress(
        rows, [outcome(), outcome(2, completedAt=None), outcome(3, completedAt=None)], **OPTIONS
    )
    metrics = report["overall"]
    assert metrics["eligibleCount"] == 3
    assert metrics["probabilityCount"] == 2
    assert metrics["noProbabilityCount"] == 1
    assert metrics["probabilityCoverage"] == pytest.approx(2 / 3)
    assert metrics["brierScore"] == pytest.approx(0.04)
    assert metrics["finishDateMaeHours"] == 48
    assert metrics["coldStartCount"] == 1
    assert metrics["expectedCalibrationError"] == pytest.approx(0.2)
    assert report["bySplit"]["train"]["eligibleCount"] == 3
    assert report["bySplit"]["test"]["brierScore"] is None
    assert "accountId" not in render_markdown(report)


def test_horizons_cannot_cross_train_or_validation_cutoffs():
    rows = [
        prediction(1, asOf="2026-09-25T00:00:00Z"),
        prediction(2, asOf="2026-10-25T00:00:00Z"),
        prediction(3, asOf="2026-11-25T00:00:00Z"),
        prediction(4, asOf="2026-11-05T00:00:00Z"),
    ]
    report = evaluate_progress(rows, [outcome(i, completedAt=None) for i in range(1, 5)], **OPTIONS)
    assert report["counts"]["purgedBoundaryCount"] == 2
    assert report["counts"]["immatureHorizonCount"] == 1
    assert report["bySplit"]["test"]["eligibleCount"] == 1


def test_early_positive_still_requires_complete_followup():
    report = evaluate_progress(
        [prediction()], [outcome(observedThrough="2026-09-11T00:00:00Z")], **OPTIONS
    )
    assert report["overall"]["eligibleCount"] == 0
    assert report["counts"]["incompleteObservationCount"] == 1
    assert report["status"] == "no_eligible_samples"


def test_completion_after_horizon_is_negative_and_date_is_censored():
    report = evaluate_progress(
        [prediction()], [outcome(completedAt="2026-10-07T00:00:00Z")], **OPTIONS
    )
    assert report["overall"]["brierScore"] == pytest.approx(0.64)
    assert report["overall"]["finishDateCount"] == 0
    assert report["overall"]["finishDateMaeHours"] is None


def test_already_completed_is_excluded_from_prediction_metrics():
    report = evaluate_progress(
        [prediction()], [outcome(completedAt="2026-08-31T00:00:00Z")], **OPTIONS
    )
    assert report["counts"]["alreadyCompletedCount"] == 1
    assert report["overall"]["eligibleCount"] == 0


@pytest.mark.parametrize(
    "change",
    [
        {"featureCutoffAt": "2026-09-02T00:00:00Z"},
        {"completionProbability": float("nan")},
        {"completionProbability": 1.1},
        {"completionProbability": True},
        {"asOf": "2026-09-01T00:00:00"},
        {"horizonDays": 0},
    ],
)
def test_invalid_forecast_fails_explicitly(change):
    with pytest.raises(ValueError):
        evaluate_progress([prediction(**change)], [outcome()], **OPTIONS)


@pytest.mark.parametrize(
    "change",
    [
        {"observedThrough": "2026-12-02T00:00:00Z"},
        {"observedThrough": "2026-09-02T00:00:00Z"},
    ],
)
def test_invalid_outcome_chronology_fails_explicitly(change):
    with pytest.raises(ValueError):
        evaluate_progress([prediction()], [outcome(**change)], **OPTIONS)


def test_duplicate_predictions_and_outcomes_fail_instead_of_overweighting():
    with pytest.raises(ValueError, match="Duplicate prediction"):
        evaluate_progress([prediction(), prediction()], [outcome()], **OPTIONS)
    with pytest.raises(ValueError, match="Duplicate outcome"):
        evaluate_progress([prediction()], [outcome(), outcome()], **OPTIONS)


def test_snake_case_snapshot_and_interval_fields():
    row = {
        "account_id": 1,
        "flow_version_id": "v1",
        "as_of": "2026-09-01T00:00:00Z",
        "completion_probability": 0.5,
        "model_version": "snake-v1",
        "predicted_finish_at": "2026-09-10T00:00:00Z",
        "confidence_interval_json": json.dumps(
            {"lower": "2026-09-09T00:00:00Z", "upper": "2026-09-11T00:00:00Z"}
        ),
        "evidence_json": '{"submissionCount":0}',
    }
    report = evaluate_progress([row], [outcome()], **OPTIONS)
    assert report["overall"]["intervalCoverageAmongCompletions"] == 1
    assert report["overall"]["finishDateMaeHours"] == 0
    assert report["overall"]["coldStartCount"] == 1
    assert report["counts"]["implicitFeatureCutoffCount"] == 1
    assert "snake-v1" in report["byModel"]


def test_cli_writes_aggregate_reports_and_input_hashes(tmp_path: Path):
    forecasts = tmp_path / "frozen.jsonl"
    outcomes = tmp_path / "outcomes.jsonl"
    forecasts.write_text(json.dumps(prediction()) + "\n", encoding="utf-8")
    outcomes.write_text(json.dumps(outcome()) + "\n", encoding="utf-8")
    output_json = tmp_path / "report.json"
    output_md = tmp_path / "report.md"
    script = Path(__file__).resolve().parents[2] / "deploy/evaluate_student_progress.py"
    result = subprocess.run(
        [
            sys.executable,
            str(script),
            "--predictions",
            str(forecasts),
            "--outcomes",
            str(outcomes),
            "--evaluated-at",
            OPTIONS["evaluated_at"],
            "--train-end",
            OPTIONS["train_end"],
            "--validation-end",
            OPTIONS["validation_end"],
            "--output-json",
            str(output_json),
            "--output-md",
            str(output_md),
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    report = json.loads(output_json.read_text("utf-8"))
    assert len(report["inputs"]["predictionsSha256"]) == 64
    assert report["overall"]["eligibleCount"] == 1
    assert "冻结预测" in output_md.read_text("utf-8")


def test_empty_report_does_not_invent_success():
    report = evaluate_progress([], [], **OPTIONS)
    assert report["status"] == "no_eligible_samples"
    assert report["overall"]["brierScore"] is None
    assert report["overall"]["probabilityCoverage"] is None
    json.dumps(report, allow_nan=False)
