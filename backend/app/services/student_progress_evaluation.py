"""Offline evaluation of frozen forecasts; never reconstruct features from live state.

Prediction rows use accountId, flowVersionId, asOf, horizonDays (default 14),
completionProbability, predictedFinishAt, modelVersion and optional featureCutoffAt.
Outcome rows use accountId, flowVersionId, observedThrough and completedAt (nullable).
Snake case equivalents are accepted. Each outcome must cover the entire horizon,
including positive outcomes, and training/validation horizons are purged at cutoffs.
"""

from __future__ import annotations

import json
import math
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime, timedelta
from statistics import mean
from typing import Any


def _field(row: Mapping[str, Any], camel: str, snake: str, default: Any = None) -> Any:
    return row.get(camel, row.get(snake, default))


def _time(value: Any, name: str) -> datetime:
    if not isinstance(value, (str, datetime)):
        raise TypeError(f"{name} must be an ISO timestamp with a timezone")
    try:
        parsed = datetime.fromisoformat(value) if isinstance(value, str) else value
    except ValueError as exc:
        raise ValueError(f"{name} must be an ISO timestamp with a timezone") from exc
    if parsed.tzinfo is None:
        raise ValueError(f"{name} must include a timezone")
    return parsed.astimezone(UTC)


def _identity(row: Mapping[str, Any]) -> tuple[str, str]:
    values = (
        _field(row, "accountId", "account_id"),
        _field(row, "flowVersionId", "flow_version_id"),
    )
    if any(
        isinstance(value, bool) or not isinstance(value, (str, int)) or not str(value).strip()
        for value in values
    ):
        raise ValueError("accountId and flowVersionId are required")
    return str(values[0]), str(values[1])


def _probability(value: Any) -> float | None:
    if value is None:
        return None
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or not 0 <= value <= 1
    ):
        raise ValueError("completionProbability must be null or a finite number in [0, 1]")
    return float(value)


def _metrics(samples: list[dict[str, Any]]) -> dict[str, Any]:
    probabilities = [item for item in samples if item["probability"] is not None]
    completed = [item for item in samples if item["outcome"] == 1]
    date_predictions = [item for item in completed if item["predicted"] is not None]
    intervals = [item for item in completed if item["interval"] is not None]
    calibration = []
    for index in range(10):
        bucket = [item for item in probabilities if min(9, int(item["probability"] * 10)) == index]
        calibration.append(
            {
                "lower": index / 10,
                "upper": (index + 1) / 10,
                "count": len(bucket),
                "meanProbability": mean(item["probability"] for item in bucket) if bucket else None,
                "observedRate": mean(item["outcome"] for item in bucket) if bucket else None,
            }
        )
    return {
        "eligibleCount": len(samples),
        "completedWithinHorizonCount": len(completed),
        "probabilityCount": len(probabilities),
        "noProbabilityCount": len(samples) - len(probabilities),
        "probabilityCoverage": len(probabilities) / len(samples) if samples else None,
        "brierScore": mean((item["probability"] - item["outcome"]) ** 2 for item in probabilities)
        if probabilities
        else None,
        "finishDateCount": len(date_predictions),
        "finishDateCoverageAmongCompletions": len(date_predictions) / len(completed)
        if completed
        else None,
        "finishDateMaeHours": mean(
            abs((item["predicted"] - item["completed"]).total_seconds()) / 3600
            for item in date_predictions
        )
        if date_predictions
        else None,
        "intervalCount": len(intervals),
        "intervalCoverageAmongCompletions": mean(
            item["interval"][0] <= item["completed"] <= item["interval"][1] for item in intervals
        )
        if intervals
        else None,
        "coldStartCount": sum(item["coldStart"] for item in samples),
        "expectedCalibrationError": sum(
            item["count"] * abs(item["meanProbability"] - item["observedRate"])
            for item in calibration
            if item["count"]
        )
        / len(probabilities)
        if probabilities
        else None,
        "calibration": calibration,
    }


def evaluate_progress(
    predictions: Iterable[Mapping[str, Any]],
    outcomes: Iterable[Mapping[str, Any]],
    *,
    evaluated_at: str | datetime,
    train_end: str | datetime,
    validation_end: str | datetime,
) -> dict[str, Any]:
    """Measure frozen predictions using only fully observed, purged horizons.

    ``train``/``validation``/``test`` are report slices, not fitting operations.
    Negative labels require explicit completedAt=null and continuous observation
    through asOf+horizonDays. Retrospective label timestamps may be later than the
    split cutoff; only completion within the prediction horizon determines y.
    """
    evaluated = _time(evaluated_at, "evaluatedAt")
    train = _time(train_end, "trainEnd")
    validation = _time(validation_end, "validationEnd")
    if not train < validation <= evaluated:
        raise ValueError("Require trainEnd < validationEnd <= evaluatedAt")

    labels: dict[tuple[str, str], tuple[datetime, datetime | None]] = {}
    for row in outcomes:
        identity = _identity(row)
        if identity in labels:
            raise ValueError("Duplicate outcome accountId/flowVersionId")
        observed = _time(_field(row, "observedThrough", "observed_through"), "observedThrough")
        if observed > evaluated:
            raise ValueError("observedThrough must not exceed evaluatedAt")
        if "completedAt" not in row and "completed_at" not in row:
            raise ValueError("Outcome must explicitly include completedAt (null if unfinished)")
        raw_completed = _field(row, "completedAt", "completed_at")
        completed = _time(raw_completed, "completedAt") if raw_completed is not None else None
        if completed is not None and completed > observed:
            raise ValueError("completedAt must not exceed observedThrough")
        labels[identity] = observed, completed

    counts: Counter[str] = Counter()
    samples: list[dict[str, Any]] = []
    seen: set[tuple[Any, ...]] = set()
    for row in predictions:
        counts["predictionCount"] += 1
        identity = _identity(row)
        as_of = _time(_field(row, "asOf", "as_of"), "asOf")
        horizon = _field(row, "horizonDays", "horizon_days", 14)
        if isinstance(horizon, bool) or not isinstance(horizon, int) or not 1 <= horizon <= 365:
            raise ValueError("horizonDays must be an integer in [1, 365]")
        model = str(_field(row, "modelVersion", "model_version", "unknown"))
        key = (*identity, as_of, horizon, model)
        if key in seen:
            raise ValueError("Duplicate prediction account/version/asOf/horizon/model")
        seen.add(key)
        cutoff = _time(
            _field(row, "featureCutoffAt", "feature_cutoff_at", as_of), "featureCutoffAt"
        )
        if cutoff > as_of:
            raise ValueError("featureCutoffAt exceeds asOf: future feature leakage")
        if "featureCutoffAt" not in row and "feature_cutoff_at" not in row:
            counts["implicitFeatureCutoffCount"] += 1
        probability = _probability(_field(row, "completionProbability", "completion_probability"))
        raw_predicted = _field(row, "predictedFinishAt", "predicted_finish_at")
        predicted = _time(raw_predicted, "predictedFinishAt") if raw_predicted is not None else None
        raw_interval = _field(row, "confidenceInterval", "confidence_interval", {})
        if not raw_interval and row.get("confidence_interval_json"):
            raw_interval = json.loads(row["confidence_interval_json"])
        interval = None
        if raw_interval:
            if not isinstance(raw_interval, Mapping):
                raise ValueError("confidenceInterval must be an object")
            interval = (
                _time(raw_interval.get("lower"), "interval.lower"),
                _time(raw_interval.get("upper"), "interval.upper"),
            )
            if interval[0] > interval[1]:
                raise ValueError("confidenceInterval lower must not exceed upper")
        horizon_end = as_of + timedelta(days=horizon)
        split = "train" if as_of < train else "validation" if as_of < validation else "test"
        split_end = (
            train if split == "train" else validation if split == "validation" else evaluated
        )
        if as_of > evaluated:
            counts["futurePredictionCount"] += 1
            continue
        if horizon_end > evaluated:
            counts["immatureHorizonCount"] += 1
            continue
        if horizon_end > split_end:
            counts["purgedBoundaryCount"] += 1
            continue
        label = labels.get(identity)
        if label is None:
            counts["missingOutcomeCount"] += 1
            continue
        observed, completed = label
        if observed < horizon_end:
            counts["incompleteObservationCount"] += 1
            continue
        if completed is not None and completed <= as_of:
            counts["alreadyCompletedCount"] += 1
            continue
        evidence = row.get("evidence", {})
        if not evidence and row.get("evidence_json"):
            evidence = json.loads(row["evidence_json"])
        cold_start = _field(row, "coldStart", "cold_start", None)
        if cold_start is None:
            cold_start = isinstance(evidence, Mapping) and evidence.get("submissionCount") == 0
        if not isinstance(cold_start, bool):
            raise TypeError("coldStart must be boolean")
        samples.append(
            {
                "split": split,
                "model": model,
                "probability": probability,
                "predicted": predicted,
                "interval": interval,
                "completed": completed,
                "outcome": int(completed is not None and completed <= horizon_end),
                "coldStart": cold_start,
            }
        )

    models: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in samples:
        models[item["model"]].append(item)
    return {
        "reportVersion": "progress-evaluation-v1",
        "status": "observational_only" if samples else "no_eligible_samples",
        "evaluatedAt": evaluated.isoformat(),
        "splitPolicy": {
            "trainEnd": train.isoformat(),
            "validationEnd": validation.isoformat(),
            "horizonMustRemainWithinSplit": True,
            "fitsModel": False,
        },
        "counts": {
            name: counts[name]
            for name in (
                "predictionCount",
                "implicitFeatureCutoffCount",
                "futurePredictionCount",
                "immatureHorizonCount",
                "purgedBoundaryCount",
                "missingOutcomeCount",
                "incompleteObservationCount",
                "alreadyCompletedCount",
            )
        },
        "overall": _metrics(samples),
        "bySplit": {
            split: _metrics([item for item in samples if item["split"] == split])
            for split in ("train", "validation", "test")
        },
        "byModel": {
            model: {
                split: _metrics([item for item in items if item["split"] == split])
                for split in ("train", "validation", "test")
            }
            for model, items in sorted(models.items())
        },
        "limitations": [
            "No fitting or calibration is performed; metrics describe supplied frozen forecasts only.",
            "Input provenance and featureCutoffAt are exporter assertions; live state is never replayed.",
            "Repeated snapshots of one student are correlated; no independent-sample uncertainty is claimed.",
            "Finish-date MAE and interval coverage use completions within the horizon only and exclude censored outcomes.",
            "No psychological, cognitive or causal claims follow from these workflow metrics.",
        ],
    }


def render_markdown(report: Mapping[str, Any]) -> str:
    """Render an aggregate report without student identifiers or raw records."""

    def number(value: Any) -> str:
        return "—" if value is None else f"{value:.4f}" if isinstance(value, float) else str(value)

    lines = [
        "# 学业进度离线评估",
        "",
        f"状态：`{report['status']}`；评估截止：{report['evaluatedAt']}。",
        "",
        "仅评估冻结预测，未训练模型；所有标签须覆盖完整预测窗口，跨时间分割边界的窗口已剔除。",
        "",
        "| 时间分组 | 有效样本 | 概率覆盖率 | Brier | 完成日期 MAE（小时） | 冷启动 |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for name, metrics in [("overall", report["overall"]), *report["bySplit"].items()]:
        lines.append(
            "| "
            + " | ".join(
                number(value)
                for value in (
                    name,
                    metrics["eligibleCount"],
                    metrics["probabilityCoverage"],
                    metrics["brierScore"],
                    metrics["finishDateMaeHours"],
                    metrics["coldStartCount"],
                )
            )
            + " |"
        )
    lines.extend(["", "过滤计数：", ""])
    lines.extend(f"- `{name}`：{value}" for name, value in report["counts"].items())
    lines.extend(["", "完整 JSON 报告包含各模型、校准分桶、区间覆盖率和时间分割配置。", ""])
    lines.extend(f"- {item}" for item in report["limitations"])
    return "\n".join(lines) + "\n"
