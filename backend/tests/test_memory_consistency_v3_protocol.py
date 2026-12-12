import pytest

from app.domain.memory_consistency_protocol import evaluate_pairs, pair_ref, validate_comparison_page
from app.domain.memory_consistency import private_submission, should_run_consistency
from app.domain.memory_fact_semantics import semantic_descriptor


OBS = {"observationRef": "cell-1", "locator": {"sheet": "表1", "cell": "A2"}}
GROUP = {"targetRef": "dorm", "membersComplete": True, "candidates": [
    {"candidateRef": "A"}, {"candidateRef": "B"},
]}


def page(phase, rows):
    return {
        "protocolVersion": 3, "phase": phase, "snapshotRef": "s1", "batchRef": phase,
        "alignments": rows if phase == "align" else [],
        "decisions": rows if phase == "compare" else [],
        "coveredPairs": [row["pairRef"] for row in rows], "remainingPairs": [],
    }


def alignment(identity="same_fact"):
    return page("align", [{"pairRef": pair_ref("dorm", "cell-1"), "targetRefs": ["dorm"],
                           "observationRef": "cell-1", "identity": identity}])


def comparisons(second):
    return page("compare", [{"pairRef": pair_ref("dorm", "cell-1", candidate),
                             "targetRef": "dorm", "observationRef": "cell-1",
                             "candidateRef": candidate, "status": status}
                            for candidate, status in (("A", "incompatible"), ("B", second))])


@pytest.mark.parametrize(("second", "expected"), [
    ("match", "passed"), ("incompatible", "conflict"), ("value_unresolved", "incomplete"),
])
def test_outcome_requires_comparison_of_every_eligible_value(second, expected):
    result = evaluate_pairs([GROUP], [OBS], [alignment(), comparisons(second)], [], {"status": "complete"})
    assert result["outcome"] == expected
    assert result["matchedRefs"] == (["B"] if second == "match" else [])


def test_completed_identity_skip_is_distinct_from_missing_response():
    skip = evaluate_pairs([GROUP], [OBS], [alignment("identity_unconfirmed")], [], {"status": "complete"})
    missing = evaluate_pairs([GROUP], [OBS], [], [], {"status": "complete"})
    assert skip["outcome"] == "passed"
    assert skip["reasonCodes"] == ["identity_unconfirmed"]
    assert missing["outcome"] == "incomplete"
    assert missing["reasonCodes"] == ["response_incomplete"]


def test_complete_empty_history_can_pass_but_partial_history_waits():
    assert evaluate_pairs([], [OBS], [], [], {"status": "complete"})["reasonCodes"] == ["no_comparable_memory"]
    assert evaluate_pairs([], [OBS], [], [], {"status": "partial"})["outcome"] == "incomplete"


def test_wrong_candidate_reference_is_rejected():
    output = comparisons("match")
    batch = {**output, "pairs": [dict(row) for row in output["decisions"]]}
    output["decisions"][1]["candidateRef"] = "other-student"
    with pytest.raises(ValueError):
        validate_comparison_page(batch, output)


def test_excel_admission_and_teacher_visibility_are_independent():
    mixed = [{"id": "workbook", "original_name": "登记.XLSX"}, {"id": "other", "original_name": "说明.pdf"}]
    assert should_run_consistency({"kind": "file"}, mixed) == {
        "applicable": True, "admittedFileIds": ["workbook"], "excludedFormats": [".pdf"],
    }
    assert not should_run_consistency({"kind": "answer_sheet"}, [])["applicable"]
    assert private_submission({"kind": "answer_sheet"})


def test_generic_number_label_cannot_inherit_student_number_identity():
    source = {"label": "编号", "entityRole": "student_self"}
    assert semantic_descriptor({"predicate": "f1", "value": "00123"}, source)["identityStatus"] == "unresolved"
    source["label"] = "学号"
    assert semantic_descriptor({"predicate": "f1", "value": "00123"}, source)["valueType"] == "identifier"
def test_harmless_extra_key_from_model_is_ignored():
    output = alignment()
    output["result"] = []
    validated = validate_comparison_page({**output, "pairs": [{"pairRef": pair_ref("dorm", "cell-1"),
                                                              "targetRef": "dorm", "observationRef": "cell-1"}]},
                                         {k: v for k, v in output.items() if k != "pairs"})
    assert validated["alignments"][0]["identity"] == "same_fact"


def test_missing_required_key_is_still_rejected():
    output = alignment()
    del output["coveredPairs"]
    with pytest.raises(ValueError):
        validate_comparison_page({**output, "pairs": [{"pairRef": pair_ref("dorm", "cell-1"),
                                                       "targetRef": "dorm", "observationRef": "cell-1"}]}, output)
