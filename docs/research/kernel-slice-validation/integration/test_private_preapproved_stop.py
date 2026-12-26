import json
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from threading import Event

import pytest

import private_mission as mission
from private_mission_transport import identity
from test_private_mission import RecordedGateway


class SourceGateway(RecordedGateway):
    def __init__(self, name, entered, resume):
        super().__init__(name)
        self.entered, self.resume = entered, resume
        self.submitted = []
        self.assignments = []
        self.propose = False

    def receipt(self, packet, *, submit):
        inputs = packet["payload"]
        captures = []
        if "public_request_channels" in inputs:
            answer = {"rationale": "The primary account describes a resolved issue.", "assignments": self.assignments}
            captures = [{"status":200,"url":self.url,"mime":"text/plain","truncated":False,
                         "bytes":len(self.raw),"sha256":sha256(self.raw).hexdigest()}]
        elif "children" in inputs:
            answer = {"summary": "Stop after reviewing the single primary account."}
        elif "review_packet" in inputs:
            answer = {"revision":inputs["review_packet"]["revision"], "verdict":"HOLD",
                      "reason":"A single resolved observation is insufficient."}
        elif "parent_source_evidence" in inputs:
            self.entered.set()
            assert self.resume.wait(5)
            answer = {"stop_reason": "I independently agree with the original conclusion."}
            if self.propose:
                answer = {"proposal":"Investigate the same record", "criteria":"A repeated observed task",
                          "sources":[self.url], "work_item":{"task":"Check the recorded observation"}}
                captures = [{"status":200,"url":self.url,"truncated":False,"bytes":len(self.raw),
                             "sha256":sha256(self.raw).hexdigest()}]
        else:
            raise AssertionError(inputs)
        if submit:
            self.submitted.append(packet)
        native = "native-" + packet["attempt"]
        text = json.dumps(answer)
        return dict(identity(packet), status="completed", hostname=self.config["hostname"],
                    source_sha256=self.config["sha256"], native_id=native, captures=captures,
                    final_response=text, turns=[dict(turn_id=native,response=text)])


def test_fresh_entry_preapproved_stop_handoff_serializes_and_replays_offline(tmp_path, monkeypatch):
    entered, resume = Event(), Event()
    routes = {n: SourceGateway(n, entered, resume) for n in ("mac", "ubuntu")}
    config = dict(mission="market", goal="Research the reported need", lead="ubuntu", slots=8,
                  private_research_v2=True, planner_research=True, parent_source_handoff=True,
                  independent_browser_qa=True, public_request_channels=[RecordedGateway.url],
                  nodes={n:r.config for n,r in routes.items()}, closed_nodes={n:{} for n in routes})
    monkeypatch.setattr(mission, "Route", lambda cfg: routes[cfg["hostname"]])
    parent = tmp_path / "parent"
    parent.mkdir()
    approved = dict(config, independent_stop_review_v1={"slots":5})
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(mission.run_contract, parent, approved)
        try:
            assert entered.wait(5)
            second = pool.submit(mission.run_contract, parent, approved)
        finally:
            resume.set()
        assert first.result() == second.result()
    result = json.loads((parent / "observation.json").read_text())
    assert result["projects"] == [] and result["stop_challenge"]["status"] == "independent_challenger_upheld_stop"
    peer, = routes["mac"].submitted
    assert peer["mission"] == "market.1" and len(routes["ubuntu"].submitted) == 2
    inputs = peer["payload"]
    assert inputs["original_decision"]["rationale"] == result["plan"]["rationale"]
    source, = inputs["parent_source_evidence"]["captures"]
    assert source["excerpt"].encode() == RecordedGateway.raw
    assert source["sha256"] == sha256(RecordedGateway.raw).hexdigest()
    with mission.Kernel(parent / "mission.sqlite").store.transaction(write=False) as db:
        contract, returned = db.execute("SELECT contract,result FROM private_stop_challenges").fetchone()
        assert json.loads(returned) == result["stop_challenge"]
        assert json.loads(contract)["slots"] == 5
    for route in routes.values():
        monkeypatch.setattr(route, "receipt", lambda *a, **k: pytest.fail("cold replay contacted worker"))
        monkeypatch.setattr(route, "capture", lambda *a, **k: pytest.fail("cold replay reread remote capture"))
    assert mission.run_contract(parent, approved) == result
    (tmp_path / "parent.stop-review" / "challenge-result.json").unlink()
    with pytest.raises(ValueError, match="terminal checkpoint missing"):
        mission.run_contract(parent, approved)


def test_old_frozen_stop_never_runs_an_automatic_challenge(tmp_path, monkeypatch):
    resume = Event()
    resume.set()
    routes = {n: SourceGateway(n, Event(), resume) for n in ("mac", "ubuntu")}
    config = dict(mission="old", goal="Research", lead="ubuntu", slots=8, planner_research=True,
                  parent_source_handoff=True, public_request_channels=[RecordedGateway.url],
                  nodes={n:r.config for n,r in routes.items()}, closed_nodes={n:{} for n in routes})
    monkeypatch.setattr(mission, "Route", lambda cfg: routes[cfg["hostname"]])
    original = mission.run_contract(tmp_path, config)
    assert "stop_challenge" not in original
    assert original == mission.run_contract(tmp_path, config)
    retroactive = dict(config, independent_browser_qa=True, private_research_v2=True, independent_stop_review_v1={"slots":5})
    with pytest.raises(ValueError, match="contract changed"):
        mission.run_contract(tmp_path, retroactive)
    mission.store(tmp_path / "contract.json", retroactive)
    with pytest.raises(ValueError, match="before the original plan"):
        mission.run_contract(tmp_path, retroactive)
    assert not routes["mac"].submitted


def test_authorization_only_applies_to_zero_native_assignments(tmp_path, monkeypatch):
    resume = Event()
    resume.set()
    routes = {n: SourceGateway(n, Event(), resume) for n in ("mac", "ubuntu")}
    routes["ubuntu"].assignments = [{"owner":"mac", "objective":"Check the reported task"}]
    config = dict(mission="assigned", goal="Research", lead="ubuntu", slots=8, planner_research=True,
                  parent_source_handoff=True, public_request_channels=[RecordedGateway.url],
                  private_research_v2=True, independent_browser_qa=True, independent_stop_review_v1={"slots":5},
                  nodes={n:r.config for n,r in routes.items()}, closed_nodes={n:{} for n in routes})
    monkeypatch.setattr(mission, "Route", lambda cfg: routes[cfg["hostname"]])
    result = mission.run_contract(tmp_path / "parent", config)
    assert "stop_challenge" not in result
    assert len(result["projects"]) == 1
    assert not (tmp_path / "parent.stop-review").exists()


@pytest.mark.parametrize(("slots", "status"), [(1, "stop_review_budget_exhausted"), (2, "independent_review_held")])
def test_peer_proposal_uses_its_own_budget_and_original_independent_gate(tmp_path, monkeypatch, slots, status):
    resume = Event()
    resume.set()
    routes = {n: SourceGateway(n, Event(), resume) for n in ("mac", "ubuntu")}
    routes["mac"].propose = True
    config = dict(mission="bounded", goal="Research", lead="ubuntu", slots=8, planner_research=True,
                  parent_source_handoff=True, public_request_channels=[RecordedGateway.url],
                  private_research_v2=True, independent_browser_qa=True, independent_stop_review_v1={"slots":slots},
                  nodes={n:r.config for n,r in routes.items()}, closed_nodes={n:{} for n in routes})
    monkeypatch.setattr(mission, "Route", lambda cfg: routes[cfg["hostname"]])
    parent = tmp_path / "parent"
    outcome = mission.run_contract(parent, config)
    assert outcome["stop_challenge"]["status"] == status
    assert outcome["stop_challenge"]["development_starts"] == 0
    child_turns = [p for r in routes.values() for p in r.submitted if p["mission"] == "bounded.1"]
    assert len(child_turns) == slots
    for route in routes.values():
        monkeypatch.setattr(route, "receipt", lambda *a, **k: pytest.fail("budget already exhausted"))
    assert mission.run_contract(parent, config) == outcome
