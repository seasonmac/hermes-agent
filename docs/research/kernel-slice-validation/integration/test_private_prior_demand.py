"""A later autonomous candidate can recover an independent HOLD from a completed round of a blocked job."""
import json
from pathlib import Path

import pytest

import private_mission
from collab_runtime.store import digest, record
from private_feishu_service import PrivateBridge, run_one_private_round
from private_group_rounds import drive
from test_private_feishu_service import setup, event
from test_private_group_source_supplement import setup_routes
from test_private_stack_question_identity import QuestionStation, document, item, API, WEB, QUOTE


def test_same_request_recovers_native_hold_without_importing_topics(tmp_path, monkeypatch):
    cfg, policy = setup(tmp_path)
    _, template = setup_routes(monkeypatch, "index")
    routes = {n: QuestionStation(n, document(item())) for n in ("ubuntu", "mac")}
    monkeypatch.setattr(private_mission, "Route", lambda cfg: routes[cfg["hostname"]])
    template.update(nodes={n:r.config for n,r in routes.items()}, group_evidence_handoff_v1=True,
                    group_stack_question_identity_v1=True, group_primary_evidence_identity_v1=True,
                    group_opportunity_rounds_v1={"additional_rounds":1}, group_ledger_summary_v1=True,
                    public_request_channels=[{"url":QuestionStation.index}])
    path = Path(policy["template"])
    path.write_text(json.dumps(template))
    bridge = PrivateBridge(cfg, policy)
    old = "private-original"
    def queue(bridge, mid):
        bridge.inbound("mac", event(f"[Mission {mid}] Discover independently.", message_id="om_"+mid))
        with bridge.kernel.store.transaction(write=False) as db:
            return json.loads(db.execute("SELECT contract FROM private_group_jobs WHERE mission=?", (mid,)).fetchone()[0])

    empty = "private-blocked-before-start"
    queue(bridge, empty)
    with bridge.kernel.store.transaction() as db:
        record(db, empty, "private_work_blocked", empty, reason="PermissionError")
    original = queue(bridge, old)
    root = Path(policy["state_root"])/old
    def one_round(folder, config):
        if folder != root:
            raise RuntimeError("later round blocked")
        return run_one_private_round(folder, config)
    with pytest.raises(RuntimeError, match="later round blocked"):
        drive(root, original, one_round)
    with bridge.kernel.store.transaction() as db:
        record(db, old, "private_work_blocked", old, reason="RuntimeError")
    assert not (root/"group-rounds-completed.json").exists()
    path.write_text(json.dumps(dict(template, group_demand_alignment_v1=True,
                                    group_review_evidence_handoff_v2=True, group_review_quote_repair_v1=True,
                                    private_acceptance_coverage_v1=True, private_ordered_inputs_v1=True)))
    second = PrivateBridge(cfg, policy)
    current = queue(second, "private-current")
    assert "prior_demand_snapshot_v1" in current
    from private_prior_demand import audit_snapshot, selected_history, previously_observed

    review, = [p for p in routes["mac"].submitted if "review_packet" in p]
    packet, evidence = review["review_packet"], review["primary_request_evidence"]
    findings = selected_history(current, packet, evidence)
    prior, = findings
    assert (prior["request_key"], prior["origin_mission"], prior["child"], prior["verdict"], prior["private_accepted"]) == (
        "se:diy:42", old, old+".1", "HOLD", False)
    assert prior["reason"] and prior["native_turn"] and prior["review_attempt"]
    assert previously_observed(current, prior, QUOTE)
    assert not previously_observed(current, prior, "unseen evidence")
    for unrelated in (None, dict(evidence, source_url=API.replace("diy","travel"))):
        assert selected_history(current, packet, unrelated) == []
    assert WEB not in json.dumps(current["prior_demand_snapshot_v1"])
    with second.kernel.store.transaction(write=False) as db:
        audit_snapshot(db, current)
    # Horizon is fixed even when the following job acquires another genuine same-request HOLD.
    path.write_text(json.dumps(template))
    later = PrivateBridge(cfg, policy)
    for i in range(4):
        mid = f"private-later-{i}"
        queue(later, mid)
        later.process(mid, lambda state, c: drive(state, c, run_one_private_round), lambda _: "om_reply"+str(i))
    with second.kernel.store.transaction(write=False) as db:
        audit_snapshot(db, current)
    assert selected_history(current, packet, evidence) == findings
    overflow = queue(second, "private-overflow")
    bounded = selected_history(overflow, packet, evidence)
    assert len(bounded) == 8 and bounded[0]["history_incomplete"]["total"] > 8
    # Even a self-consistent edited worker file must agree with the authenticated native result.
    receipt_file = root/"receipts"/(digest(prior["review_attempt"])+".json")
    old_bytes = receipt_file.read_bytes()
    forged = json.loads(old_bytes)
    forged["turns"][-1]["response"] = forged["final_response"] = json.dumps({"verdict":"PASS"})
    receipt_file.write_text(json.dumps(forged))
    with second.kernel.store.transaction(write=False) as db, pytest.raises(ValueError):
        audit_snapshot(db, current)
    receipt_file.write_bytes(old_bytes)
    cached = root/"group-round-result.json"
    changed = json.loads(cached.read_bytes())
    changed["proposals"][0]["verdict"] = "PASS"
    cached.write_text(json.dumps(changed))
    with second.kernel.store.transaction(write=False) as db, pytest.raises(ValueError, match="round"):
        audit_snapshot(db, current)
