import pytest

from app.services.memory_consistency_v3 import _batch, _unfinished_detail


@pytest.mark.parametrize("phase", ["align", "compare"])
def test_v3_model_request_batches_one_pair(phase):
    pairs = [
        {"pairRef": f"pair-{index}", "targetRef": "target", "observationRef": f"observation-{index}"}
        for index in range(1, 4)
    ]

    remaining_pairs = iter(pairs)
    batch = _batch(phase, remaining_pairs, "snapshot")

    assert batch is not None
    assert [pair["pairRef"] for pair in batch["pairs"]] == ["pair-1"]

    next_batch = _batch(phase, remaining_pairs, "snapshot")

    assert next_batch is not None
    assert [pair["pairRef"] for pair in next_batch["pairs"]] == ["pair-2"]


@pytest.mark.parametrize(
    ("phase", "rows", "remaining", "expected"),
    [
        ("align", [], ["pair-ref"],
         "Model comparison unfinished (phase=align, issued=1, covered=0, remaining=1, value_unresolved=0)"),
        ("compare", [{"status": "value_unresolved"}], [],
         "Model comparison unfinished (phase=compare, issued=1, covered=1, remaining=0, value_unresolved=1)"),
    ],
)
def test_unfinished_diagnostic_reports_phase_and_counts_without_pair_data(phase, rows, remaining, expected):
    batch = {"phase": phase, "pairs": [{"pairRef": "private-pair-ref"}]}
    output = {"alignments": rows if phase == "align" else [],
              "decisions": rows if phase == "compare" else [],
              "coveredPairs": ["private-pair-ref"] if rows else [], "remainingPairs": remaining}

    detail = _unfinished_detail(batch, output)

    assert detail == expected
    assert "private-pair-ref" not in detail
