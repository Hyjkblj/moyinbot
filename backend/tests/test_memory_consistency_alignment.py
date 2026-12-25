from app.domain.memory_fact_semantics import student_attribute_key
from app.services.memory_consistency_v3 import _host_alignment


def _batch(attribute="academic_program:major_name", observation_attribute="academic_program:major_name",
           observation_label="专业名称"):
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
            "observationLabel": observation_label,
            "descriptor": {"studentAttribute": attribute},
            "observationContext": {"studentAttribute": observation_attribute},
        }],
    }


def test_student_attribute_alias_is_aligned_without_model():
    result = _host_alignment(_batch(observation_label="专业"))
    assert result["alignments"] == [{
        "pairRef": "pair",
        "observationRef": "observation",
        "targetRefs": ["target"],
        "identity": "same_fact",
    }]


def test_student_attribute_marker_must_match():
    assert _host_alignment(_batch(observation_attribute="person:student_no")) is None


def test_student_attribute_aliases_share_canonical_key():
    assert student_attribute_key("专业") == student_attribute_key("专业名称") == "program:program_name"
    assert student_attribute_key("学院") == student_attribute_key("学院名称") == "student:college_name"
    assert student_attribute_key("学号") == "student:student_no"
