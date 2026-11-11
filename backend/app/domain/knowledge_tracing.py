"""BKT baseline fitted by grouped student splits; never learns from weak emotion."""
from __future__ import annotations

import itertools
import math

from app.domain.sequence_contract import digest
from app.domain.sequence_contract import timestamp

VERSION = "bkt-grid-p1-v1"


def update_bkt(p, correct, parameters):
    if type(correct) is not bool:
        raise ValueError("知识追踪只接受真实二元正误")
    p0, slip, guess, learn = [float(parameters[k]) for k in ("initial", "slip", "guess", "learn")]
    if (any(not math.isfinite(x) or not 0 < x < 1 for x in (p0, slip, guess, learn))
            or slip + guess >= 1 or not 0 <= p <= 1):
        raise ValueError("知识追踪参数无效")
    prediction = p * (1 - slip) + (1 - p) * guess
    posterior = p * (1 - slip) / prediction if correct else p * slip / (1 - prediction)
    return prediction, posterior + (1 - posterior) * learn


def validate_dataset(rows, manifest):
    if not isinstance(rows, list) or len(rows) > 100_000:
        raise ValueError("拟合数据格式或规模无效")
    if (not isinstance(manifest, dict) or not isinstance(manifest.get("datasetVersion"), str)
            or not manifest["datasetVersion"] or not isinstance(manifest.get("authorizations"), dict)
            or not isinstance(manifest.get("reviewedBy"), str) or not manifest["reviewedBy"].strip()):
        raise ValueError("缺少受控数据集版本、授权清单或运维复核记录")
    frozen = timestamp(manifest.get("frozenAt"))
    seen, groups, versions = set(), {"train": set(), "validation": set()}, {}
    for row in rows:
        if (not isinstance(row, dict) or row.get("split") not in groups
                or not isinstance(row.get("studentGroup"), str) or not row["studentGroup"]
                or not isinstance(row.get("skillId"), str) or not row["skillId"]
                or type(row.get("correct")) is not bool or row.get("mappingValidated") is not True
                or row.get("assistance") != "none" or row.get("attemptKind") != "independent"
                or not isinstance(row.get("occurredAt"), str) or not isinstance(row.get("outcomeId"), str)
                or not isinstance(row.get("mappingVersion"), str) or not row["mappingVersion"]
                or not isinstance(row.get("rubricVersion"), str) or not row["rubricVersion"]
                or not isinstance(row.get("availableAt"), str) or not isinstance(row.get("featureCutoffAt"), str)
                or not isinstance(row.get("disclosedAt"), str)):
            raise ValueError("缺少经验证映射、独立作答或学生分组信息")
        occurred = timestamp(row["occurredAt"])
        available, cutoff, disclosed = map(timestamp, (row["availableAt"], row["featureCutoffAt"], row["disclosedAt"]))
        if not cutoff < occurred or available < occurred or disclosed < available or disclosed > frozen:
            raise ValueError("未来作答或反馈的时间边界无效")
        authorization = manifest["authorizations"].get(row["studentGroup"])
        if (not isinstance(authorization, dict) or authorization.get("trainingAllowed") is not True
                or authorization.get("revoked") is not False
                or not isinstance(authorization.get("authorizationVersion"), str)
                or not authorization["authorizationVersion"]
                or timestamp(authorization.get("validFrom")) > cutoff
                or timestamp(authorization.get("validUntil")) < frozen):
            raise ValueError("拟合样本缺少覆盖本次冻结时点的有效训练授权")
        identity = (row["studentGroup"], row["outcomeId"])
        if identity in seen:
            raise ValueError("同一作答不能重复更新或跨集合")
        seen.add(identity)
        groups[row["split"]].add(row["studentGroup"])
        version_key = row["skillId"]
        version = (row["mappingVersion"], row["rubricVersion"])
        if version_key in versions and versions[version_key] != version:
            raise ValueError("同一知识点的映射或评分量规版本不一致")
        versions[version_key] = version
    if groups["train"] & groups["validation"]:
        raise ValueError("训练和验证必须按学生隔离")
    return groups


def _loss(rows, parameters):
    states, losses, briers = {}, [], []
    outcomes = iter(sorted(rows, key=lambda r: (timestamp(r["disclosedAt"]), r["outcomeId"])))
    pending = next(outcomes, None)
    for row in sorted(rows, key=lambda r: (timestamp(r["featureCutoffAt"]), r["outcomeId"])):
        # Only feedback already disclosed at this prediction's cutoff updates
        # state. A delayed grade must not teach the preceding prediction.
        cutoff = timestamp(row["featureCutoffAt"])
        while pending is not None and timestamp(pending["disclosedAt"]) <= cutoff:
            state_key = pending["studentGroup"], pending["skillId"]
            _, state = update_bkt(states.get(state_key, parameters["initial"]), pending["correct"], parameters)
            states[state_key] = state
            pending = next(outcomes, None)
        key = row["studentGroup"], row["skillId"]
        prediction, _ = update_bkt(states.get(key, parameters["initial"]), row["correct"], parameters)
        probability = prediction if row["correct"] else 1 - prediction
        losses.append(-math.log(max(1e-10, probability)))
        briers.append((prediction - row["correct"]) ** 2)
    return {"logLoss": sum(losses) / len(losses), "brier": sum(briers) / len(briers)} if losses else None


def fit_baseline(rows, manifest):
    groups = validate_dataset(rows, manifest)
    train, validation = [[r for r in rows if r["split"] == split] for split in ("train", "validation")]
    if train and validation and max(timestamp(r["disclosedAt"]) for r in train) > min(timestamp(r["featureCutoffAt"]) for r in validation):
        raise ValueError("训练标签披露时间晚于验证窗口，不能用于验证基线")
    if len(groups["train"]) < 10 or len(groups["validation"]) < 5 or len(train) < 200 or len(validation) < 50:
        raise ValueError("独立学生及作答样本不足，保留客观表现，不拟合掌握概率")
    candidates = [dict(zip(("initial", "slip", "guess", "learn"), values)) for values in
        itertools.product((0.2, 0.5, 0.8), (0.05, 0.15, 0.3), (0.1, 0.2, 0.3), (0.03, 0.1, 0.25))]
    best = min(candidates, key=lambda p: _loss(train, p)["logLoss"])
    metrics = _loss(validation, best)
    rate = (sum(r["correct"] for r in train) + 1) / (len(train) + 2)
    baseline = -sum(math.log(rate if r["correct"] else 1 - rate) for r in validation) / len(validation)
    return {"version": VERSION, "parameters": best, "datasetHash": digest(rows),
        "datasetManifest": manifest, "manifestHash": digest(manifest),
        "trainStudents": len(groups["train"]), "validationStudents": len(groups["validation"]),
        "trainResponses": len(train), "validationResponses": len(validation), "metrics": metrics,
        "constantBaselineLogLoss": baseline, "improvesBaseline": metrics["logLoss"] < baseline,
        "mappingVersions": sorted({r["mappingVersion"] for r in rows}),
        "rubricVersions": sorted({r["rubricVersion"] for r in rows}),
        "releaseStatus": "candidate", "calibrated": False,
        "limitations": ["no_test_set_evaluation", "minimum_counts_do_not_prove_validity", "requires_reviewed_skill_mapping"]}
