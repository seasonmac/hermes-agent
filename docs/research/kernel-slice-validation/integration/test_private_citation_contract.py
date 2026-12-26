"""Prospective group reports must preserve the difference between observed demand and an admissible slice."""
import pytest

from private_group_stop_reason import describe
from private_mission import run_contract


@pytest.mark.parametrize("settings", [
    {"group_citation_handoff_v1": "yes", "group_demand_alignment_v1": True},
    {"group_citation_handoff_v1": True},
])
def test_citation_contract_keeps_the_existing_demand_gate(tmp_path, settings):
    with pytest.raises(ValueError, match="group_citation_handoff_v1"):
        run_contract(tmp_path, settings)
    assert not (tmp_path / "mission.sqlite").exists()


@pytest.mark.parametrize("settings", [
    {"group_proposer_selector_repair_v1": True},
    {"group_proposer_selector_repair_v1": "yes", "group_proposer_citation_repair_v1": True,
     "group_citation_handoff_v1": True, "group_demand_alignment_v1": True,
     "group_review_evidence_handoff_v2": True, "private_acceptance_coverage_v1": True},
])
def test_selector_repair_requires_boolean_opt_in_and_existing_citation_repair(tmp_path, settings):
    with pytest.raises(ValueError, match="group_proposer_selector_repair_v1"):
        run_contract(tmp_path, settings)
    assert not (tmp_path / "mission.sqlite").exists()


def test_attributed_stop_reports_do_not_claim_the_investigator_did_not_read_primary_records():
    raw = {"archive_reason": "[NO_PRIMARY] I read firsthand accounts but could not substantiate an eligible use."}
    assert describe(raw) == "缺少直接描述该需求的一手资料"
    assert describe(raw, citation_handoff=True) == "调查者未能用一手资料证实符合本轮条件的需求"
    raw["archive_reason"] = "[UNTESTABLE] The requested capability cannot be exercised in private QA."
    assert describe(raw, citation_handoff=True) == "调查者认为私有环境无法独立验证所需能力"
