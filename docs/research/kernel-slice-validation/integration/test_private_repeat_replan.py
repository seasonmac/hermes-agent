import json
from hashlib import sha256

import pytest

import private_mission
from private_feishu_service import run_one_private_round, run_private
from private_group_rounds import verified_rounds
from test_private_group_source_supplement import ResearchStation
from test_private_investigation_history import API, GAP, OTHER, REVISIT, Investigator


WEB = "https://softwarerecs.stackexchange.com/questions/17/offline-notebook"
NEW_QUOTE = "The installed app forgets the input on exit."


class Planner(Investigator):
    def body(self, url):
        raw = super().body(url)
        if self.scenario in ("changed", "unavailable") and url == REVISIT:
            data = json.loads(raw)
            data["items"][0]["body"] += " " + NEW_QUOTE
            return json.dumps(data).encode()
        return raw

    def capture(self, packet, cap):
        if self.scenario == "unavailable" and packet["payload"].get("group_opportunity_history"):
            raise OSError("worker receipt bytes temporarily unavailable")
        return super().capture(packet, cap)

    def receipt(self, packet, *, submit):
        receipt = super().receipt(packet, submit=submit)
        payload = packet["payload"]
        if "public_request_channels" not in payload:
            return receipt
        history = payload.get("group_opportunity_history")
        source = REVISIT
        if self.scenario == "different" and packet["mission"].endswith(".r2"):
            source = OTHER
        objective = f"Investigate the request at {source} and its unresolved gap."
        assignment = dict(owner="ubuntu", objective=objective)
        if source != OTHER:
            assignment["primary_request_url"] = WEB
        if history:
            previous = [c for r in history["previous_rounds"] for c in r["proposals"]][-1]
            assignment["new_evidence"] = dict(prior_investigation=previous["result_sha256"], gap=GAP,
                                              url=source, quote=NEW_QUOTE)
        raw = self.body(source)
        receipt["captures"] = [dict(url=source, requested_url=source, status=200, bytes=len(raw),
                                    sha256=sha256(raw).hexdigest(), truncated=False, mime="application/json")]
        answer = dict(assignments=[assignment], rationale="Check the original request.")
        receipt["turns"][-1]["response"] = receipt["final_response"] = json.dumps(answer)
        return receipt


@pytest.mark.parametrize(("scenario", "later_projects"), [
    ("same", [0, 0]), ("different", [0, 1]), ("changed", [1, 1]), ("unavailable", [0, 0]),
])
def test_repeat_replanning_bounds_dispatch_and_preserves_independent_review(tmp_path, monkeypatch, scenario, later_projects):
    routes = {"mac": Planner("mac", scenario), "ubuntu": Investigator("ubuntu", "unrelated")}
    monkeypatch.setattr(private_mission, "Route", lambda cfg: routes[cfg["hostname"]])
    config = dict(mission="private-repeat-replan", lead="mac", goal="Investigate public requests", slots=8,
                  private_research_v2=True, planner_research=True, parent_source_handoff=True,
                  group_goal_research_v1=True, group_source_supplement_v1=True, group_evidence_handoff_v1=True,
                  group_ledger_summary_v1=True, independent_browser_qa=True, independent_stop_review_v1={"slots": 3},
                  group_opportunity_rounds_v1={"additional_rounds": 2}, group_repeat_replan_v1=True,
                  public_request_channels=[{"url": ResearchStation.index}],
                  nodes={n: r.config for n, r in routes.items()}, closed_nodes={n: {} for n in routes})
    result = run_private(tmp_path, config)
    states = [tmp_path / f"opportunity-round-{n}" for n in (1, 2)]
    observations = [json.loads((s / "observation.json").read_bytes()) for s in states]
    assert [len(o["projects"]) for o in observations] == later_projects
    for observation in observations:
        if observation["projects"]:
            child, = observation["projects"]
            assert child["development_starts"] == 0
            assert child["release_blocked"] == "unverified_new_opportunity"
    if not later_projects[0]:
        later_plan = next(p for p in routes["mac"].sent if p["mission"].endswith(".r2"))
        prior = later_plan["payload"]["group_opportunity_history"]["previous_rounds"][-1]
        assert prior["repeat_planning_stop"]["primary_record"] == "se:softwarerecs:17"
        assert prior["ledger_facts"]["development_starts"] == 0
        assert not states[0].with_name(states[0].name + ".stop-review").exists()
    if scenario == "same":
        assert "同一公开请求" in result["body"]
        assert result["repeat_planning_stop"]["primary_record"] == "se:softwarerecs:17"
    verified_rounds(tmp_path, config, result)
    if scenario == "unavailable":
        round_state = states[0]
        completion = round_state / "group-round-completion.json"
        stopped = json.loads(completion.read_bytes())
        completion.unlink()
        routes["mac"].scenario = "changed"
        round_config = json.loads((round_state / "contract.json").read_bytes())
        assert run_one_private_round(round_state, round_config) == stopped
        completion.write_text(json.dumps(stopped))
    for route in routes.values():
        monkeypatch.setattr(route, "receipt", lambda *a, **kw: pytest.fail("duplicate native planning"))
    assert run_private(tmp_path, config) == result
    if scenario == "same":
        path = states[0] / "observation.json"
        edited = observations[0]
        edited["repeat_planning_stop"]["prior_investigation"] = "invented"
        path.write_text(json.dumps(edited))
        with pytest.raises(ValueError, match="differs from verified native evidence"):
            verified_rounds(tmp_path, config, result)
