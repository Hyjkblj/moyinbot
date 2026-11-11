"""Versioned P1 signals. No score here is a measured emotion probability."""
from __future__ import annotations

import math
import re
from datetime import datetime, timedelta

from app.domain.sequence_contract import digest, timestamp, now

POLICY = "student-assessment-p1-v1"
EMOTIONS = {
    "positive": ("积极或愉悦", "说话者本人现在感到开心或愉悦。"),
    "calm": ("平静", "说话者本人现在感到平静和放松。"),
    "frustration": ("挫败", "说话者本人现在感到烦躁或挫败。"),
    "worry": ("担忧或紧张", "说话者本人现在感到担忧或紧张。"),
}
# Rules only veto evidence. Classification is supplied by a frozen model.
UNSAFE_CONTEXT = re.compile(r"[“”‘’\"「」『』]|(?:他说|她说|他们|有人|题目|例句|假设|如果|假如|例如|比如|翻译|扮演|角色|引用|转述|歌词|小说|故事|以前|之前|过去|上周|昨天|曾经|当时|将来|以后|明天|不是我|才怪|呵呵|反讽|讽刺)")
NEGATED = re.compile(r"(?:不|没|无|别|并非|未必|谈不上|一点也不|不再|不怎么|不能说|难道|哪有|不可能|不会|从不)")
SELF_NOW = re.compile(r"我(?:现在|此刻|目前|今天|这会儿)?(?:感觉|感到|觉得|有点|有些|很|挺|特别|非常|好|真|太|正|是)")


def gate_text(text):
    """Conservative attribution; uncertain quotes, negation and sarcasm abstain."""
    if not isinstance(text, str) or not text.strip():
        return "no_personal_language"
    if len(text) > 600:
        return "input_too_long"
    if not re.search(r"[\u4e00-\u9fff]", text):
        return "out_of_distribution"
    if UNSAFE_CONTEXT.search(text) or NEGATED.search(text) or "?" in text or "？" in text:
        return "ambiguous_context"
    if not SELF_NOW.search(text):
        return "no_current_self_attribution"
    return None


def extract_emotion_signals(snapshot, model):
    signals, excluded = [], {}
    cutoff = datetime.fromisoformat(snapshot["featureCutoffAt"])
    for item in snapshot["messages"]:
        reason = gate_text(item["text"])
        if reason:
            excluded[reason] = excluded.get(reason, 0) + 1
            continue
        if not (snapshot["windowStart"] <= timestamp(item["occurredAt"]) <= snapshot["featureCutoffAt"]
                and timestamp(item["availableAt"]) <= snapshot["featureCutoffAt"]):
            excluded["outside_cutoff"] = excluded.get("outside_cutoff", 0) + 1
            continue
        from app.services.local_semantic_model import InputUnavailable
        try:
            predictions = model.score(item["text"])
        except InputUnavailable:
            excluded["input_token_limit"] = excluded.get("input_token_limit", 0) + 1
            continue
        for dimension, values in predictions.items():
            # NLI neutral is distinct from contradiction and from calm.
            if (dimension not in EMOTIONS or len(values) != 3
                    or any(not math.isfinite(x) or not 0 <= x <= 1 for x in values)):
                raise ValueError("语义模型输出格式无效")
            entailment, neutral, contradiction = values
            if entailment < 0.80 or entailment - max(neutral, contradiction) < 0.35:
                continue
            signals.append({
                "signalId": digest([POLICY, item["evidenceGroup"], dimension, model.version]),
                "signalType": "weak_emotion", "subjectKey": snapshot["subjectKey"],
                "featureCutoffAt": snapshot["featureCutoffAt"], "generatedAt": now(),
                "occurredAt": item["occurredAt"], "availableAt": item["availableAt"],
                "generator": {"kind": "frozen_local_nli", "modelVersion": model.version,
                    "signalPolicyVersion": POLICY, "hypothesisVersion": POLICY},
                "targets": {"emotion." + dimension: {"value": entailment,
                    "valueType": "uncalibrated_soft_score", "observed": True}},
                "evidenceRefs": [item["eventId"]], "evidenceGroups": [item["evidenceGroup"]],
                "evidenceSpan": {"start": 0, "end": len(item["text"]), "textHash": digest(item["text"])},
                "quality": {"status": "weak", "conflict": False}, "isGroundTruth": False,
            })
    dimensions = []
    for dimension, (label, _) in EMOTIONS.items():
        key = "emotion." + dimension
        evidence = [s for s in signals if key in s["targets"]]
        fresh = [s for s in evidence if cutoff - datetime.fromisoformat(s["occurredAt"]) <= timedelta(hours=24)]
        total = weighted = 0.0
        for signal in evidence:
            hours = max(0, (cutoff - datetime.fromisoformat(signal["occurredAt"])).total_seconds() / 3600)
            weight = math.exp(-math.log(2) * hours / 24)
            total += weight
            weighted += weight * signal["targets"][key]["value"]
        dimensions.append({"dimension": dimension, "label": label,
            "value": round(weighted / total, 6) if total and fresh else None,
            "observed": bool(fresh), "evidenceCount": len(evidence),
            "freshEvidenceCount": len(fresh), "missingReason": None if fresh else "insufficient_fresh_evidence"})
    # Different dimensions can coexist. This model cannot establish a logical
    # contradiction between them, so it must not invent a conflict or neutral.
    conflict = False
    return {"signals": signals, "dimensions": dimensions, "excluded": excluded,
        "status": "conflicting_evidence" if conflict else "observed" if any(d["observed"] for d in dimensions) else "insufficient_evidence",
        "calibrated": False, "conflict": conflict}


def future_objective_target(observations, cutoff_at, horizon_end, frozen_at):
    """Future Y only. Unknown/mature-but-unobserved is never a negative label."""
    cutoff, horizon, frozen = map(timestamp, (cutoff_at, horizon_end, frozen_at))
    if not cutoff < horizon or frozen < cutoff:
        raise ValueError("目标窗口无效")
    eligible = [o for o in observations if cutoff < timestamp(o["occurredAt"]) <= horizon
        and timestamp(o["availableAt"]) <= frozen and timestamp(o.get("disclosedAt", o["availableAt"])) <= frozen
        and o.get("authority") == "objective_outcome"]
    eligible.sort(key=lambda o: (timestamp(o["occurredAt"]), o["outcomeId"]))
    return {"target": eligible[0] if eligible else None,
        "status": "observed" if eligible else "censored" if frozen < horizon else "missing",
        "featureCutoffAt": cutoff, "horizonEnd": horizon, "frozenAt": frozen,
        "policyVersion": POLICY}
