"""A peer checks the current lead's finding; the next planner gets the records behind it."""
import json
from hashlib import sha256

import pytest
from collab_runtime.store import digest

from private_feishu_service import run_private
from test_private_group_source_supplement import setup_routes


def contract(config):
    config.update(group_review_evidence_handoff_v2=True, group_ledger_summary_v1=True,
                  group_evidence_handoff_v1=True, group_primary_evidence_identity_v1=True,
                  group_stack_question_identity_v1=True, group_review_quote_repair_v1=True,
                  private_acceptance_coverage_v1=True, group_novelty_review_shape_v2=True,
                  group_opportunity_rounds_v1={"additional_rounds": 1}, independent_stop_review_v1={"slots": 5})
    return config


def test_stop_reviewer_receives_the_current_attributed_reason_and_current_basis_options(tmp_path, monkeypatch):
    routes, cfg = setup_routes(monkeypatch, "stop")
    peer = routes["ubuntu"]
    original = peer.receipt

    def reviewing(packet, *, submit):
        receipt = original(packet, submit=submit)
        payload = packet["payload"]
        if "original_decision" in payload:
            options = payload.get("stop_response_examples", {})
            if options.get("end_group_if_supported", {}).get("stop_basis", {}).get("kind") == "insufficient_evidence":
                answer = dict(stop_reason="[INSUFFICIENT] Source already describes a solution.",
                              stop_basis=dict(kind="insufficient_evidence", url=peer.index, quote="A firsthand report."))
                receipt["final_response"] = receipt["turns"][-1]["response"] = json.dumps(answer)
        return receipt

    monkeypatch.setattr(peer, "receipt", reviewing)
    state = tmp_path / "origin"
    run_private(state, contract(cfg))
    review = peer.sent[0]["payload"]
    opinion = review["original_decision"].get("planner_opinion")
    assert opinion and opinion["author"] == "mac" and opinion["native_turn"] == review["original_decision"]["parent_plan_turn"]
    assert opinion["excerpt"] == "All observed tasks already have a solution."
    assert opinion["text_sha256"] == digest(opinion["excerpt"])
    assert set(review["stop_response_examples"]["end_group_if_unavailable"]["stop_basis"]) == {"kind", "url"}
    assert ["stop_reason", "stop_basis"] in review["worker_limits"]["final_shapes"]
    assert len(peer.sent) == 1
    result = json.loads((state / "group-round-result.json").read_bytes())
    assert result["peer"]["stop_basis"]["sha256"] == sha256(peer.body(peer.index)).hexdigest()
    assert result["ledger_facts"]["development_starts"] == 0


def test_later_planner_gets_index_rows_from_delivered_packet_and_keeps_uncited_stop_local(tmp_path, monkeypatch):
    routes, cfg = setup_routes(monkeypatch, "stop")
    peer = routes["ubuntu"]
    original = peer.receipt
    lead = routes["mac"]
    lead_original = lead.receipt

    def planning(packet, *, submit):
        receipt = lead_original(packet, submit=submit)
        if "group_opportunity_history" in packet["payload"]:
            receipt["captures"] = []
        return receipt

    def uncited(packet, *, submit):
        receipt = original(packet, submit=submit)
        if "original_decision" in packet["payload"]:
            # The old worker embedded JSON-looking prose and cited a different question.
            reason = '[INSUFFICIENT] stop_basis: {"kind":"insufficient_evidence","url":"https://public.example/old"}'
            answer = dict(stop_reason=reason)
            if "group_opportunity_history" in packet["payload"]:
                answer["stop_basis"] = dict(kind="insufficient_evidence", url=peer.index, quote="A firsthand report.")
            receipt["final_response"] = receipt["turns"][-1]["response"] = json.dumps(answer)
        return receipt
    monkeypatch.setattr(lead, "receipt", planning)
    monkeypatch.setattr(peer, "receipt", uncited)
    state = tmp_path / "origin"
    cfg = contract(cfg)
    completion = run_private(state, cfg)
    planner = [p["payload"] for p in routes["mac"].sent if "public_request_channels" in p["payload"]]
    assert len(planner) == 2
    prior, = planner[-1]["group_opportunity_history"]["previous_rounds"]
    assert prior["peer"]["stop_basis"] is None
    observed = prior.get("planning_observations")
    assert observed and observed["plan_attempt"] == prior["native_narrative_refs"]["planner"]["attempt"]
    index, = observed["captures"]
    assert index["role"] == "discovery_index" and index["url"] == peer.index
    assert peer.source in index["excerpt"] and "A firsthand report." in index["excerpt"]
    assert index["sha256"] == sha256(peer.body(peer.index)).hexdigest()
    assert all(c["url"] != peer.source for c in observed["captures"])
    final = json.loads((state / "opportunity-round-1" / "group-round-result.json").read_bytes())
    assert final["planning_observations"]["captures"] == [] and final["peer"]["stop_basis"] is None
    for station in routes.values():
        monkeypatch.setattr(station, "receipt", lambda *args, **kwargs: pytest.fail("duplicate native work"))
        monkeypatch.setattr(station, "capture", lambda *args: pytest.fail("fetched historical bytes again"))
    assert run_private(state, cfg) == completion
