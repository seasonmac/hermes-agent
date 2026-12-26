"""The review gate consumes the original native proposal after a bounded evidence-only recheck."""
import json
from hashlib import sha256

import pytest
from collab_runtime.store import digest

from test_private_parent_sources import PlanningSource, campaign
from test_private_proposer_recheck import ResearchPeer


class EvidencePeer(ResearchPeer):
    earlier = "https://public.example/requests/18"
    previous_bytes = b'{"request":"Can I stop entering each entry twice?","answers":[]}'

    def __init__(self, scenario):
        super().__init__("fetch")
        self.scenario = scenario
        self.proposal["sources"].append(self.earlier)
        self.proposal["primary_request_url"] = self.earlier
        self.proposal["evidence_gap"] = "Whether any entry remains open."

    def invoke(self, argv, **kwargs):
        raw = super().invoke(argv, **kwargs)
        if "-c" in argv:
            return raw
        p = json.loads(kwargs["input"])["payload"]
        r = json.loads(raw)
        if not p.get("revision_of"):
            cap = dict(url=self.earlier, requested_url=self.earlier, status=200, truncated=False,
                       bytes=len(self.previous_bytes), sha256=sha256(self.previous_bytes).hexdigest(), mime="application/json")
            r["captures"].append(cap)
            if self.scenario == "all-read":
                r["captures"].append(dict(cap, url=PlanningSource.url, requested_url=PlanningSource.url,
                                          bytes=len(PlanningSource.raw), sha256=sha256(PlanningSource.raw).hexdigest()))
            if self.scenario == "failed-original":
                r.update(status="failed", error="FormatError", detail="invalid terminal response")
            return json.dumps(r).encode()
        answer = dict(proposal_sha256=digest(self.proposal),
                      observations=[dict(url=PlanningSource.url, quote="I transcribe each entry twice."),
                                    dict(url=self.earlier, quote='"answers":[]')],
                      counterevidence=["The other list is empty."], unresolved=[])
        if self.scenario == "mismatch":
            answer["proposal_sha256"] = "0" * 64
        if self.scenario == "quote":
            answer["observations"][0]["quote"] = "Everyone wants it"
        if self.scenario == "omit":
            answer["observations"].pop()
        if self.scenario == "redirect":
            r["captures"][0]["url"] += "/other"
        if self.scenario == "unrelated":
            r["captures"].append(dict(r["captures"][0], requested_url=self.earlier, url=self.earlier))
        if self.scenario == "truncated":
            r["captures"][0]["truncated"] = True
        if self.scenario == "failed-http":
            r["captures"][0]["status"] = 403
        if self.scenario == "invalid-final":
            r.update(status="failed", error="ValueError",
                     detail="native response contract: final object lacks required fields in the frozen response contract")
        if self.scenario == "stop":
            answer = {"stop_reason": "The earlier list does not establish the claimed gap."}
        r["final_response"] = r["turns"][-1]["response"] = json.dumps(answer)
        return json.dumps(r).encode()

    def capture(self, packet, cap):
        if cap["url"] == self.earlier:
            return self.previous_bytes
        return b"wrong bytes" if self.scenario == "bytes" else PlanningSource.raw


def run_scenario(tmp_path, scenario):
    run, planner, _, _ = campaign(tmp_path)
    run.config.update(group_goal_research_v1=True, numbered_public_indexes_v1=True,
                      public_request_channels=[], private_research_v2=True, group_evidence_handoff_v1=True)
    # ParentGateway recognizes an exact legacy contract. A live peer consumes the
    # revision it was actually sent, irrespective of appended review instructions.
    original_invoke = planner.invoke
    def invoke(argv, **kwargs):
        if "-c" not in argv:
            packet = json.loads(kwargs["input"])
            if "review_packet" in packet["payload"]:
                from private_mission_transport import identity
                turn = "review-" + packet["attempt"]
                text = json.dumps(dict(revision=packet["payload"]["review_packet"]["revision"], verdict="HOLD",
                                       reason="An empty list alone does not establish need."))
                if "--query-only" not in argv:
                    planner.packets.append(packet)
                return json.dumps(dict(identity(packet), native_id=turn, hostname="ubuntu", source_sha256="fixed-worker",
                                       status="completed", final_response=text, captures=[],
                                       turns=[dict(turn_id=turn, response=text)])).encode()
        return original_invoke(argv, **kwargs)
    planner.invoke = invoke
    peer = EvidencePeer(scenario)
    run.closed_routes = run.routes = {"ubuntu": planner, "mac": peer}
    result, = run.run()["projects"]
    return run, peer, planner, result


def test_review_receives_original_native_proposal_and_separately_bound_evidence(tmp_path):
    run, peer, planner, result = run_scenario(tmp_path, "ok")
    assert result.get("decision", {}).get("verdict") == "HOLD", result
    packet, = [p["payload"] for p in planner.packets if "review_packet" in p["payload"]]
    frozen = packet["review_packet"]
    assert frozen["proposal"] == peer.proposal
    assert frozen["proposal_attempt"] == peer.rechecks[0]["revision_of"]
    assert peer.rechecks[0]["numbered_index_urls"] == [PlanningSource.url]
    prior, = peer.rechecks[0]["prior_firsthand_sources"]
    assert prior["url"] == peer.earlier and '"answers":[]' in prior["excerpt"]
    evidence = packet["proposer_evidence_handoff"]
    assert evidence["recheck_attempt"] != frozen["proposal_attempt"]
    assert evidence["counterevidence"] == ["The other list is empty."]
    assert evidence["proposal_sha256"] == digest(frozen["proposal"])
    assert evidence["recheck_receipt_sha256"]
    assert run.run()["projects"] == [result] and len(peer.rechecks) == 1


@pytest.mark.parametrize(("scenario", "detail"), [
    ("mismatch", "proposal_sha256"), ("quote", "quote"), ("omit", "observation"),
    ("bytes", "bytes"), ("redirect", "redirect"), ("truncated", "truncated"),
    ("unrelated", "unexpected"), ("failed-http", "403"), ("invalid-final", "required fields"),
])
def test_bad_evidence_archives_precise_native_failure_without_admission(tmp_path, scenario, detail):
    run, _, _, result = run_scenario(tmp_path, scenario)
    assert result["release_blocked"] == "unverified_proposer_sources"
    assert detail in result["reason"], result
    assert result["recheck_receipt_sha256"] and result["development_starts"] == 0
    with run.kernel.store.transaction(write=False) as db:
        assert not db.execute("SELECT 1 FROM native_review_revisions").fetchone()
    assert run.run()["projects"] == [result]


def test_proposer_may_stop_on_counterevidence(tmp_path):
    _, _, _, result = run_scenario(tmp_path, "stop")
    assert result["archive_reason"] == "The earlier list does not establish the claimed gap."
    assert result["development_starts"] == 0


def test_all_firsthand_original_sources_do_not_consume_a_supplement(tmp_path):
    _, peer, _, result = run_scenario(tmp_path, "all-read")
    assert not peer.rechecks and result["decision"]["verdict"] == "HOLD"


def test_quote_can_copy_a_decoded_field_seen_before_a_long_json_response_was_clipped():
    from private_evidence_handoff import EvidenceGap, verify

    url = "https://public.example/a"
    raw = json.dumps({"body": '我必须抄录 "twice"', "padding": "x" * 3000, "hidden": "hidden observation"}).encode()
    proposal = {"sources": [url]}
    decision = dict(proposal_sha256=digest(proposal), observations=[{"url": url, "quote": '我必须抄录 "twice"'}],
                    counterevidence=[], unresolved=[])
    captures = {url: (raw, {"mime": "application/json", "url": url})}
    receipt = {"attempt": "source-check"}
    assert verify(proposal, decision, captures, receipt)["observations"] == decision["observations"]
    decision["observations"][0]["quote"] = "hidden observation"
    with pytest.raises(EvidenceGap, match="quote"):
        verify(proposal, decision, captures, receipt)


def test_failed_native_proposal_cannot_use_legacy_recovery_to_skip_firsthand_review(tmp_path):
    # Recovery routes are normally absent on a fresh group job, but can be pinned
    # before a resumed job starts its proposal.
    run, planner, _, _ = campaign(tmp_path)
    run.config.update(group_goal_research_v1=True, numbered_public_indexes_v1=True, public_request_channels=[],
                      private_research_v2=True, group_evidence_handoff_v1=True)
    peer = EvidencePeer("failed-original")
    run.closed_routes = run.routes = {"ubuntu": planner, "mac": peer}
    run.recovery_routes = run.recovery_closed_routes = run.routes
    result, = run.run()["projects"]
    assert result["release_blocked"] == "unverified_proposer_sources"
    assert result["reason"].startswith("original proposal")
    assert result["development_starts"] == 0 and result["proposal_receipt_sha256"]
    with run.kernel.store.transaction(write=False) as db:
        assert not db.execute("SELECT 1 FROM attempts WHERE step='proposal-revision'").fetchone()
        assert not db.execute("SELECT 1 FROM native_review_revisions").fetchone()
    assert run.run()["projects"] == [result]
    from private_mission_portfolio import audit
    (tmp_path / "runner.lock").touch()
    (tmp_path / "contract.json").write_text(json.dumps(run.config))
    child, = audit(tmp_path)["children"]
    assert child["starts"] == 0 and child["reason"] == result["reason"]
