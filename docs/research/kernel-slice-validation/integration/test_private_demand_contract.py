"""A partial demand gate must fail before dispatch or ledger initialization."""
import pytest

from private_mission import run_contract


@pytest.mark.parametrize("overrides", [
    {"group_demand_alignment_v1": "yes"},
    {"group_review_evidence_handoff_v2": False},
    {"private_acceptance_coverage_v1": False},
])
def test_demand_alignment_requires_source_handoff_and_peer_coverage(tmp_path, overrides):
    cfg = {"group_demand_alignment_v1": True, "group_review_evidence_handoff_v2": True,
           "private_acceptance_coverage_v1": True, **overrides}
    with pytest.raises(ValueError, match="group_demand_alignment_v1"):
        run_contract(tmp_path, cfg)
    assert not (tmp_path / "mission.sqlite").exists()
