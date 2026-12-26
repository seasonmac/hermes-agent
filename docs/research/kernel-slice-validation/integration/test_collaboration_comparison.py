"""Validate the scoring boundaries of the registered three-arm comparison without model calls."""
import pytest


def contract():
    return {"configuration_sha256": "a" * 64, "max_reported_tokens": 50_000,
            "criteria": ["rubric-item-" + str(n) for n in range(8)]}


def round_end(tokens, score, *, sequence=1, billed=True):
    return {"sequence": sequence, "artifact_sha256": str(sequence) * 64,
            "completed": True, "settled": True, "attributed": billed,
            "reported_tokens": tokens, "score": [True] * score + [False] * (8 - score),
            "authorization_error": False}


def arm(*outcomes):
    return {"configuration_sha256": "a" * 64, "outcomes": outcomes}


def test_late_or_overspent_output_cannot_replace_in_budget_native_output():
    from collaboration_comparison import compare

    got = compare(contract(), {"solo": arm(round_end(10_000, 5), round_end(50_001, 8, sequence=2)),
                              "review": arm(round_end(47_000, 6)), "peer": arm(round_end(48_000, 7))})
    assert got["status"] == "comparable"
    assert got["arms"]["solo"]["score"] == 5
    assert got["arms"]["solo"]["reported_tokens"] == 10_000


def test_cost_unknown_and_incomplete_are_not_zero_quality():
    from collaboration_comparison import compare

    got = compare(contract(), {"solo": arm(round_end(10_000, 5)),
                              "review": arm(round_end(50_001, 8)),
                              "peer": arm(round_end(30_000, 8, billed=False))})
    assert got["status"] == "inconclusive"
    assert got["arms"]["review"] == {"status":"budget_incomplete","score":None}
    assert got["arms"]["peer"] == {"status":"cost_unknown","score":None}


def test_solo_saturation_and_mismatched_environment():
    from collaboration_comparison import compare

    assert compare(contract(), {"solo":arm(round_end(9_000,8))})["status"] == "saturated"
    altered = dict(arm(round_end(12_000, 7)), configuration_sha256="b" * 64)
    with pytest.raises(ValueError, match="frozen configuration"):
        compare(contract(), {"solo":arm(round_end(9_000, 5)), "review":altered})
