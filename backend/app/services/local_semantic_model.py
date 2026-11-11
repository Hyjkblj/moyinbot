"""Frozen ONNX NLI adapter. Never downloads, runs remote code or calls a provider."""
from __future__ import annotations

import hashlib
import json
import threading
from pathlib import Path

from app.domain.assessment_signals import EMOTIONS, POLICY
from app.domain.sequence_contract import digest

REPOSITORY = "onnx-community/multilingual-MiniLMv2-L6-mnli-xnli-ONNX"
REVISION = "ca5daf3d11b6c4b3143b1f4602a2edfb64c3ad7e"
FILES = {
    "onnx/model_quantized.onnx": {"sha256": "55614f3c7da74184742eaa0006b978744437aa91de9ba4913db42f94d7844a8f", "size": 107415176},
    "tokenizer.json": {"sha256": "d0091a328b3441d754e481db5a390d7f3b8dabc6016869fd13ba350d23ddc4cd", "size": 17082832},
    "config.json": {"gitBlob": "c6b2a9ebeec877127ad50a3c88469599e6a887d0", "size": 989},
}
MODEL_VERSION = "minilm-xnli-onnx:" + REVISION
_lock = threading.Lock()
_cached = None
_release_checked = None


class ModelUnavailable(ValueError):
    pass


class InputUnavailable(ModelUnavailable):
    pass


def model_root():
    from app.core.config import settings
    return Path(settings.cognitive_semantic_model_root).resolve()


def verify_artifacts(root):
    for name, spec in FILES.items():
        path = root / name
        if path.is_symlink() or not path.resolve().is_relative_to(root.resolve()) or not path.is_file():
            raise ModelUnavailable("model_artifact_missing")
        if path.stat().st_size != spec["size"]:
            raise ModelUnavailable("model_artifact_size_mismatch")
        if "sha256" in spec:
            hasher = hashlib.sha256()
            with path.open("rb") as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    hasher.update(chunk)
            if hasher.hexdigest() != spec["sha256"]:
                raise ModelUnavailable("model_artifact_hash_mismatch")
        else:
            raw = path.read_bytes()
            if hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest() != spec["gitBlob"]:
                raise ModelUnavailable("model_config_hash_mismatch")
    config = json.loads((root / "config.json").read_bytes())
    if not isinstance(config, dict) or config.get("id2label") != {"0": "entailment", "1": "neutral", "2": "contradiction"}:
        raise ModelUnavailable("model_label_mapping_mismatch")


def release_status():
    global _release_checked
    root = model_root()
    fingerprint = digest([MODEL_VERSION, FILES, POLICY, EMOTIONS])
    path = root / "release.json"
    if not path.is_file() or path.is_symlink():
        return {"status": "candidate", "modelVersion": MODEL_VERSION, "fingerprint": fingerprint,
            "reason": "independent_semantic_review_pending"}
    try:
        if path.stat().st_size > 64 * 1024:
            raise ValueError()
        release = json.loads(path.read_bytes())
        report_path = root / "validation-report.json"
        if report_path.is_symlink() or not report_path.is_file() or report_path.stat().st_size > 1024 * 1024:
            raise ValueError()
        report = json.loads(report_path.read_bytes())
        if not isinstance(release, dict) or not isinstance(report, dict):
            raise ValueError()
        approved = (release.get("status") == "approved" and release.get("fingerprint") == fingerprint
            and release.get("reportHash") == digest(report) and report.get("fingerprint") == fingerprint
            and report.get("independentChineseBenchmark") is True
            and report.get("evidenceGateReview") is True and report.get("licenseReview") is True
            and isinstance(report.get("reviewedBy"), str) and bool(report["reviewedBy"].strip()))
        if approved:
            artifact_key = tuple((name, (root / name).stat().st_size, (root / name).stat().st_mtime_ns)
                for name in FILES)
            if _release_checked != (str(root), fingerprint, artifact_key):
                verify_artifacts(root)
                _release_checked = str(root), fingerprint, artifact_key
        return {"status": "approved" if approved else "candidate", "modelVersion": MODEL_VERSION,
            "fingerprint": fingerprint, "reason": None if approved else "independent_semantic_review_pending"}
    except (ValueError, TypeError, OSError, AttributeError, ModelUnavailable):
        return {"status": "candidate", "modelVersion": MODEL_VERSION, "fingerprint": fingerprint,
            "reason": "invalid_release_manifest"}


class FrozenSemanticModel:
    version = MODEL_VERSION

    def __init__(self, root):
        verify_artifacts(root)
        try:
            import onnxruntime as ort
            from tokenizers import Tokenizer
        except ImportError as exc:
            raise ModelUnavailable("local_inference_dependency_missing") from exc
        options = ort.SessionOptions()
        options.intra_op_num_threads = 2
        options.inter_op_num_threads = 1
        self.session = ort.InferenceSession(str(root / "onnx/model_quantized.onnx"), sess_options=options,
            providers=["CPUExecutionProvider"])
        self.tokenizer = Tokenizer.from_file(str(root / "tokenizer.json"))
        self.tokenizer.no_truncation()
        self.inputs = [x.name for x in self.session.get_inputs()]

    def score(self, text):
        import numpy as np
        predictions = {}
        for dimension, (_, hypothesis) in EMOTIONS.items():
            encoded = self.tokenizer.encode(text, hypothesis)
            if len(encoded.ids) > 512:
                raise InputUnavailable("semantic_input_token_limit")
            available = {"input_ids": encoded.ids, "attention_mask": encoded.attention_mask,
                "token_type_ids": encoded.type_ids}
            if any(name not in available for name in self.inputs):
                raise ModelUnavailable("model_input_contract_mismatch")
            values = {name: np.asarray([available[name]], dtype=np.int64) for name in self.inputs}
            logits = np.asarray(self.session.run(None, values)[0])[0]
            probabilities = np.exp(logits - np.max(logits))
            predictions[dimension] = (probabilities / probabilities.sum()).tolist()
        return predictions


def published_model():
    global _cached
    release = release_status()
    if release["status"] != "approved":
        raise ModelUnavailable(release["reason"])
    with _lock:
        root = model_root()
        key = str(root), release["fingerprint"]
        if _cached is None or _cached[0] != key:
            _cached = key, FrozenSemanticModel(root)
        return _cached[1]
