"""One group goal can use verified lead records without spending unused rounds after a peer stop."""
import json
from hashlib import sha256

import pytest

import private_mission
from private_feishu_service import run_private
from private_group_rounds import verified_rounds
from private_mission_transport import identity
from test_private_mission import RecordedGateway


class ResearchStation(RecordedGateway):
    index = "https://public.example/questions"
    source = "https://public.example/questions/36"

    def __init__(self, name, scenario):
        super().__init__(name)
        self.scenario = scenario
        self.sent = []

    def body(self, url):
        if url == self.index and self.scenario == "previous":
            return b'{"items":[]}'
        if url == self.index and self.scenario == "malformed":
            return b'{"kind":"github_issue_search","rows":"not a list"}'
        if url == self.index:
            return json.dumps({"items": [{"link": self.source, "body": "A firsthand report."}]}).encode()
        return b"The user reports the task is already solved."

    def capture(self, packet, cap):
        return self.body(cap["url"])

    def receipt(self, packet, *, submit):
        p = packet["payload"]
        reads = []
        if "public_request_channels" in p:
            initial = "group_opportunity_history" not in p
            reads = [self.source if initial and self.scenario == "previous" else self.index]
            if self.scenario in {"stop", "offline", "no-read", "challenge-fetch", "challenge-stop"}:
                answer = {"rationale": "All observed tasks already have a solution.",
                          "assignments": [], "stop_further_rounds": True}
            else:
                answer = {"rationale": "Check whether the reported task is still unresolved.",
                          "assignments": [{"owner": "ubuntu", "objective": "Check the lead from the user index."}]}
        elif "children" in p:
            answer = {"summary": "The evidence does not establish a new need."}
        elif "review_packet" in p:
            answer = {"revision": p["review_packet"]["revision"], "verdict": "HOLD",
                      "reason": "The verified source identifies an existing solution."}
        elif "original_decision" in p and not self.scenario.startswith("challenge-"):
            answer = {"stop_reason": "The observed record or lack of access supports ending this investigation."}
        elif self.scenario == "previous" and "group_opportunity_history" not in p and not p.get("revision_of"):
            answer = {"stop_reason": "I did not find an open issue in this first round."}
        else:
            citation = self.source if self.scenario != "unrelated" else "https://public.example/questions/37"
            if p.get("revision_of"):
                reads = [citation]
            answer = {"proposal": "Investigate this recorded need", "criteria": "Still unresolved",
                      "sources": [citation], "work_item": {"task": "Investigate the reported task."}}
        if self.scenario == "challenge-stop" and p.get("revision_of"):
            answer = {"stop_reason": "The additional source confirms that the task is solved."}
        if submit:
            self.sent.append(packet)
        captures = [dict(url=u, requested_url=u, status=200, bytes=len(self.body(u)),
                         sha256=sha256(self.body(u)).hexdigest(), truncated=False,
                         mime="application/json" if u == self.index else "text/plain") for u in reads]
        if self.scenario == "offline" and reads:
            captures = [{"requested_url": u, "error": "TimeoutError"} for u in reads]
        if self.scenario == "no-read":
            captures = []
        native_id = "turn-" + packet["attempt"]
        text = json.dumps(answer)
        return dict(identity(packet), native_id=native_id, hostname=self.config["hostname"],
                    source_sha256=self.config["sha256"], status="completed", final_response=text,
                    turns=[dict(turn_id=native_id, response=text)], captures=captures)


def setup_routes(monkeypatch, scenario):
    routes = {n: ResearchStation(n, scenario) for n in ("mac", "ubuntu")}
    monkeypatch.setattr(private_mission, "Route", lambda cfg: routes[cfg["hostname"]])
    config = dict(mission="private-goal", goal="Discover unresolved public requests.", lead="mac", slots=8,
                  private_research_v2=True, planner_research=True, parent_source_handoff=True,
                  independent_browser_qa=True, public_request_channels=[{"url": ResearchStation.index}],
                  group_goal_research_v1=True, numbered_public_indexes_v1=True, group_source_supplement_v1=True,
                  nodes={n:r.config for n,r in routes.items()}, closed_nodes={n:{} for n in routes})
    return routes, config


@pytest.mark.parametrize("scenario", ["index", "previous", "unrelated", "malformed"])
def test_only_original_goal_records_reach_one_proposer_supplement_and_independent_review(tmp_path, monkeypatch, scenario):
    routes, config = setup_routes(monkeypatch, scenario)
    state = tmp_path / "origin"
    outcome = state
    if scenario == "previous":
        config["group_opportunity_rounds_v1"] = {"additional_rounds": 1}
        outcome = state / "opportunity-round-1"
    completion = run_private(state, config)
    subject, = json.loads((outcome / "observation.json").read_bytes())["projects"]
    supplements = [p for p in routes["ubuntu"].sent if p["payload"].get("revision_reason")]
    if scenario in {"unrelated", "malformed"}:
        assert not supplements and subject["release_blocked"] == "unverified_proposer_sources"
    else:
        assert len(supplements) == 1
        assert supplements[0]["payload"]["numbered_index_urls"] == [ResearchStation.source]
        assert subject["decision"]["verdict"] == "HOLD"
        assert subject["sources"][0]["sha256"] == sha256(routes["ubuntu"].body(ResearchStation.source)).hexdigest()
    assert subject["development_starts"] == 0
    for route in routes.values():
        monkeypatch.setattr(route, "receipt", lambda *a, **kw: pytest.fail("duplicate native work"))
    assert run_private(state, config) == completion


@pytest.mark.parametrize(("scenario", "expected_rounds"), [("stop", 1), ("offline", 1), ("no-read", 3)])
def test_native_whole_goal_stop_needs_observed_evidence_and_independent_confirmation(tmp_path, monkeypatch, scenario, expected_rounds):
    routes, config = setup_routes(monkeypatch, scenario)
    config.update(independent_stop_review_v1={"slots": 5}, group_opportunity_rounds_v1={"additional_rounds": 2})
    state = tmp_path / "origin"
    completion = run_private(state, config)
    chain, _ = verified_rounds(state, config, completion)
    assert len(chain["results"]) == expected_rounds
    assert len(routes["ubuntu"].sent) == expected_rounds
    assert "同伴独立复核后维持停止" in completion["body"]


def test_imported_group_with_colliding_round_id_cannot_authorize_a_new_read():
    from types import SimpleNamespace

    from private_group_rounds import round_contract
    from private_proposer_recheck import needed

    citation = "https://public.example/other-goal"
    original = dict(mission="current", group_goal_research_v1=True, numbered_public_indexes_v1=True,
                    group_source_supplement_v1=True, group_opportunity_rounds_v1={"additional_rounds": 2},
                    previous_group_ref={}, group_opportunity_history_v1={
                        "previous_group": {"mission": "current.r1"},
                        "previous_rounds": [{"mission": "current.r1", "sources": [{"url": citation}]}]})
    current = [{"mission": "current", "sources": []}, {"mission": "current.r1", "sources": []}]
    cfg, _ = round_contract(original, current)
    attempt = SimpleNamespace(payload={"parent_source_evidence": {"captures": []},
                                       "group_opportunity_history": cfg["group_opportunity_history_v1"]})
    assert needed(SimpleNamespace(config=cfg), attempt, {"captures": []}, {"sources": [citation]}) == []

@pytest.mark.parametrize(("scenario", "status"), [("challenge-fetch", "independent_review_held"),
                                                  ("challenge-stop", "independent_challenger_upheld_stop")])
def test_stop_challenger_supplements_within_its_own_child_budget(tmp_path, monkeypatch, scenario, status):
    routes, cfg = setup_routes(monkeypatch, scenario)
    cfg["independent_stop_review_v1"] = {"slots": 3}
    state = tmp_path / "origin"
    returned = run_private(state, cfg)
    assert json.loads((state / "observation.json").read_bytes())["stop_challenge"]["status"] == status
    assert len(routes["ubuntu"].sent) == 2
    for route in routes.values():
        monkeypatch.setattr(route, "receipt", lambda *a, **kw: pytest.fail("replayed stop review"))
    assert run_private(state, cfg) == returned
