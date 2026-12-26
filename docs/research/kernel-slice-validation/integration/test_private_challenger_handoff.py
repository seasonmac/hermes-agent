"""A later autonomous planner receives a peer's actual reads and attributed reason for stopping."""
import json
from hashlib import sha256

import pytest

from collab_runtime.store import digest
from private_feishu_service import run_private
from test_private_group_source_supplement import setup_routes
from test_private_round_review_handoff import contract


def test_own_reads_explain_round_stop_without_proving_group_stop(tmp_path, monkeypatch):
    routes, cfg = setup_routes(monkeypatch, "stop")
    cfg = dict(contract(cfg), group_citation_handoff_v1=True, group_demand_alignment_v1=True)
    lead, peer = routes["mac"], routes["ubuntu"]
    planning, challenging = lead.receipt, peer.receipt
    reason = "[INSUFFICIENT] The original requester reports the problem has been resolved."
    def no_parent_reads(packet, *, submit):
        receipt = planning(packet, submit=submit)
        if "public_request_channels" in packet["payload"]:
            urls = [peer.index, peer.source]
            if "group_opportunity_history" in packet["payload"]:
                urls.append("https://public.example/other/private-topic")
            receipt["captures"] = []
        return receipt

    def peer_reads(packet, *, submit):
        receipt = challenging(packet, submit=submit)
        if "original_decision" in packet["payload"]:
            answer = dict(stop_reason=reason, stop_basis=dict(kind="insufficient_evidence", url=peer.source,
                          quote="already solved"))
            receipt["final_response"] = receipt["turns"][-1]["response"] = json.dumps(answer)
            urls = [peer.index, peer.source]
            if "group_opportunity_history" in packet["payload"]:
                urls.append("https://public.example/other/private-topic")
            receipt["captures"] = [
                dict(url=u, requested_url=u, status=200, bytes=len(peer.body(u)), sha256=sha256(peer.body(u)).hexdigest(),
                     truncated=False, mime="application/json" if u == peer.index else "text/plain")
                for u in urls]
        return receipt
    monkeypatch.setattr(lead, "receipt", no_parent_reads)
    monkeypatch.setattr(peer, "receipt", peer_reads)
    state = tmp_path / "origin"
    completed = run_private(state, cfg)
    plans = [p["payload"] for p in lead.sent if "public_request_channels" in p["payload"]]
    assert len(plans) == 2 and "group_opportunity_history" not in plans[0]
    prior, = plans[1]["group_opportunity_history"]["previous_rounds"]
    assert prior["peer"]["stop_basis"] is None and prior["planning_observations"]["captures"] == []
    assert "challenger_observations" in prior
    observed = prior["challenger_observations"]
    assert observed["attempt"] == prior["native_narrative_refs"]["peer_stop"]["attempt"]
    assert observed["opinion"] == reason and observed["opinion_sha256"] == digest(reason)
    index, source = observed["captures"]
    assert index["role"] == "discovery_index" and "excerpt" not in index
    assert source["role"] == "other_read" and source["excerpt"] == peer.body(peer.source).decode()
    assert source["sha256"] == sha256(peer.body(peer.source)).hexdigest()
    first_peer = next(p["payload"] for p in peer.sent if "original_decision" in p["payload"])
    assert set(first_peer["stop_response_examples"]) == {"stop_this_investigation"}
    final = json.loads((state/"opportunity-round-1"/"group-round-result.json").read_bytes())
    handed = final["challenger_observations"]
    assert "private-topic" not in json.dumps(final["sources"])
    assert "private-topic" not in json.dumps(handed) and handed["out_of_scope_reads"] == 1
    assert "opinion" not in handed and handed["opinion_sha256"] == digest(reason)
    assert prior["ledger_facts"]["development_starts"] == 0
    for station in routes.values():
        monkeypatch.setattr(station, "receipt", lambda *a, **kw: pytest.fail("duplicate native work"))
        monkeypatch.setattr(station, "capture", lambda *a, **kw: pytest.fail("new source fetch"))
    assert run_private(state, cfg) == completed
    peer_state = state.with_name(state.name+".stop-review")
    (peer_state/"investigation-sources"/source["sha256"]).write_bytes(b"changed source")
    with pytest.raises(ValueError, match="bytes"):
        run_private(state, cfg)
