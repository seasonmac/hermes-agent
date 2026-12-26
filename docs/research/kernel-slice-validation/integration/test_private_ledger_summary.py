"""A narrative cannot establish private completion or a whole-goal stop."""
import json

import pytest

from private_feishu_service import run_private
from private_group_rounds import verified_rounds
from test_private_group_source_supplement import setup_routes

CLAIM = "We built a package and independent preflight passed."


@pytest.mark.parametrize("scenario", ["index", "stop"])
def test_only_measured_progress_reaches_next_planner_and_stop_challenger(tmp_path, monkeypatch, scenario):
    routes, cfg = setup_routes(monkeypatch, scenario)
    cfg.update(group_ledger_summary_v1=True, group_opportunity_rounds_v1={"additional_rounds": 1})
    if scenario == "stop":
        cfg["independent_stop_review_v1"] = {"slots": 5}

    for route in routes.values():
        original = route.receipt
        def injected(packet, *, submit, original=original):
            receipt = original(packet, submit=submit)
            native = json.loads(receipt["final_response"])
            for name in ("summary", "rationale", "stop_reason", "reason"):
                if name in native:
                    native[name] = CLAIM
            text = json.dumps(native)
            receipt.update(final_response=text)
            receipt["turns"][-1]["response"] = text
            return receipt
        monkeypatch.setattr(route, "receipt", injected)

    state = tmp_path / "origin"
    completion = run_private(state, cfg)
    chain, _ = verified_rounds(state, cfg, completion)
    assert len(chain["results"]) == 2, "a free-text assertion closed the group early"
    assert CLAIM not in completion["body"]
    first = json.loads((state / "group-round-result.json").read_bytes())
    public_summary = json.loads((state / "observation.json").read_bytes())["parent_summary"]
    from private_mission_observation import report
    assert CLAIM not in json.dumps(public_summary) and CLAIM not in json.dumps(first)
    assert CLAIM not in json.dumps(report(state)["planning"])
    assert CLAIM not in json.dumps(json.loads((state / "observation.json").read_bytes())["plan"])
    assert public_summary["native_summary_sha256"]
    assert any(CLAIM in p.read_text() for p in (state / "receipts").glob("*.json"))
    for node in routes.values():
        for p in node.sent:
            for key in ("original_decision", "group_opportunity_history"):
                if key in p["payload"]:
                    assert CLAIM not in json.dumps(p["payload"][key])
    facts = first["ledger_facts"]
    assert facts["development_starts"] == facts["packages"] == facts["private_preflight_passes"] == 0
    child, = facts["projects"]
    assert child["private_preflight"] == "not_run"
    if scenario == "index":
        assert child["independent_opinion"]["verdict"] == child["admission"] == "HOLD"
    else:
        assert child["independent_opinion"] is None and child["admission"] == "not_admitted"
    for route in routes.values():
        monkeypatch.setattr(route, "receipt", lambda *a, **kw: pytest.fail("duplicate native work"))
    assert run_private(state, cfg) == completion


def test_cited_stop_can_end_the_group_without_implying_a_private_release(tmp_path, monkeypatch):
    routes, cfg = setup_routes(monkeypatch, "stop")
    cfg.update(group_ledger_summary_v1=True, group_opportunity_rounds_v1={"additional_rounds": 2},
               independent_stop_review_v1={"slots": 5})
    peer = routes["ubuntu"]
    original = peer.receipt
    def cited(packet, *, submit):
        receipt = original(packet, submit=submit)
        if "original_decision" in packet["payload"]:
            response = {"stop_reason": "Insufficient evidence in the source.",
                        "stop_basis": {"kind": "insufficient_evidence", "url": peer.index, "quote": "A firsthand report."}}
            receipt["final_response"] = receipt["turns"][-1]["response"] = json.dumps(response)
        return receipt
    monkeypatch.setattr(peer, "receipt", cited)
    state = tmp_path / "origin"
    completion = run_private(state, cfg)
    chain, _ = verified_rounds(state, cfg, completion)
    assert len(chain["results"]) == 1
    assert "同伴以当前来源为据" in completion["body"]
    assert "私有预检通过 0 个" in completion["body"]
    with pytest.raises(ValueError, match="group reply"):
        verified_rounds(state, cfg, dict(completion, body=CLAIM))


def test_new_projection_of_old_round_leaves_original_contract_and_receipts_replayable(tmp_path, monkeypatch):
    from private_ledger_summary import project_history

    routes, config = setup_routes(monkeypatch, "index")
    config["group_opportunity_rounds_v1"] = {"additional_rounds": 1}
    state = tmp_path / "old"
    done = run_private(state, config)
    frozen = (state / "group-round-result.json").read_bytes()
    record = dict(json.loads(frozen), summary=CLAIM, group_outcome=CLAIM, lead_rationale=CLAIM)
    projected = project_history(state, record)
    assert CLAIM not in json.dumps(projected)
    assert projected["native_narrative_refs"]["summary"]["native_turn"]
    assert (state / "group-round-result.json").read_bytes() == frozen
    assert run_private(state, config) == done
    verified_rounds(state, config, done)
