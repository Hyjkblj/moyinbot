from app.services.memory_consistency_v3 import _host_alignment


def _batch(attribute="专业名称", observation_attribute="专业名称"):
    return {
        "protocolVersion": 3,
        "snapshotRef": "snapshot",
        "batchRef": "batch",
        "phase": "align",
        "alignmentContextVersion": 1,
        "pairs": [{
            "pairRef": "pair",
            "targetRef": "target",
            "observationRef": "observation",
            "observationLabel": "专业名称",
            "descriptor": {"studentAttribute": attribute},
            "observationContext": {"studentAttribute": observation_attribute},
        }],
    }


def test_student_attribute_same_label_is_aligned_without_model():
    result = _host_alignment(_batch())
    assert result["alignments"] == [{
        "pairRef": "pair",
        "observationRef": "observation",
        "targetRefs": ["target"],
        "identity": "same_fact",
    }]


def test_student_attribute_marker_must_match():
    assert _host_alignment(_batch(observation_attribute="学号")) is None
