"""A literal user request and a native PASS do not bypass the frozen acceptance conditions."""
import json

import pytest

import private_mission
from private_feishu_service import run_private
from private_group_rounds import round_history
from test_private_group_evidence_preflight import Station
from test_private_group_source_supplement import setup_routes


@pytest.mark.parametrize("missing", ["group_ledger_summary_v1", "group_review_quote_repair_v1"])
def test_partial_review_handoff_policy_cannot_dispatch(tmp_path, monkeypatch, missing):
    _, cfg = setup_routes(monkeypatch, "stop")
    cfg.update(group_ledger_summary_v1=True, group_review_quote_repair_v1=True, group_stack_question_identity_v1=True,
               group_primary_evidence_identity_v1=True, group_evidence_handoff_v1=True, group_review_evidence_handoff_v2=True)
    del cfg[missing]
    with pytest.raises(ValueError, match="group_review_evidence_handoff_v2"):
        private_mission.run_contract(tmp_path, cfg)
    assert not (tmp_path / "mission.sqlite").exists()


class ExampleStation(Station):
    def invoke(self, argv, **kwargs):
        raw = super().invoke(argv, **kwargs)
        if "-c" in argv:
            return raw
        data = json.loads(raw)
        vote = json.loads(data["final_response"])
        if "work_item" in vote:
            vote["work_item"]["acceptance_conditions"] = [
                dict(condition="Display saved text", input="fill text", expected="short note"),
                dict(condition="Change the display setting", input="large", expected="large"),
            ]
        elif vote.get("verdict") == "PASS" and "request_quote" in vote:
            vote["coverage"] = [
                dict(condition=1, supported=True, method="Display note", action=dict(op="fill", value="fill text"),
                     assertion=dict(op="assert_text", contains="short note")),
                dict(condition=2, supported=True, method="Change size", action=dict(op="select", value="large"),
                     assertion=dict(op="assert_text", contains="short note")),
            ]
        else:
            return raw
        data["final_response"] = data["turns"][-1]["response"] = json.dumps(vote)
        return json.dumps(data).encode()


def test_group_history_retains_specific_unproven_condition_after_valid_quote(tmp_path, monkeypatch):
    _, config = setup_routes(monkeypatch, "index")
    nodes = {name: ExampleStation(name, True) for name in ("mac", "ubuntu")}
    monkeypatch.setattr(private_mission, "Route", lambda cfg: nodes[cfg["hostname"]])
    config.update(group_evidence_handoff_v1=True, group_primary_evidence_identity_v1=True,
                  group_stack_question_identity_v1=True, group_review_quote_repair_v1=True,
                  group_ledger_summary_v1=True, group_review_evidence_handoff_v2=True,
                  private_acceptance_coverage_v1=True, private_literal_examples_v1=True)
    result = run_private(tmp_path, config)
    history = round_history(tmp_path, result)
    project, = history["ledger_facts"]["projects"]
    assert project["independent_opinion"]["verdict"] == "PASS" and project["admission"] == "not_admitted"
    assert project["development_starts"] == 0 and project["private_preflight"] == "not_run"
    assert project["finding"] and "条件 2" in project["finding"] and project["finding"] in history["summary"]
