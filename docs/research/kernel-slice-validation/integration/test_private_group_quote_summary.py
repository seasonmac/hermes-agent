"""Exercise quote correction and ledger-backed summaries together at the private group entry point."""
import json
from pathlib import Path
import sys

import pytest

import private_mission
from private_feishu_service import run_private
from private_group_rounds import round_history
from private_html_smoke import CHROME
from private_mission_portfolio import audit
from private_mission_transport import identity
from test_private_group_evidence_preflight import StackQuestionStation
from test_private_group_source_supplement import setup_routes


FALSE_SUMMARY = "A public listing and a successful private preflight have already been completed."


class ReviewingStation(StackQuestionStation):
    def __init__(self, name, correction):
        super().__init__(name, True)
        self.correction = correction

    def invoke(self, argv, **kwargs):
        if "-c" in argv:
            return super().invoke(argv, **kwargs)
        packet = json.loads(kwargs["input"])
        p = packet["payload"]
        if "original_review_attempt" in p:
            if "--query-only" not in argv:
                self.submitted.append(p)
            answer = dict(revision=p["review_packet"]["revision"], original_vote_sha256=p["original_vote_sha256"],
                          verdict="PASS", request_quote=self.correction)
            turn = "native-" + packet["attempt"]
            text = json.dumps(answer)
            return json.dumps(dict(identity(packet), hostname=self.config["hostname"], source_sha256=self.config["sha256"],
                                   status="completed", native_id=turn, captures=[], final_response=text,
                                   turns=[dict(turn_id=turn, response=text)])).encode()
        raw = super().invoke(argv, **kwargs)
        if "review_packet" not in p and "children" not in p:
            return raw
        receipt = json.loads(raw)
        answer = json.loads(receipt["final_response"])
        if "review_packet" in p:
            del answer["request_quote"]
        else:
            answer["summary"] = FALSE_SUMMARY
        receipt["final_response"] = receipt["turns"][-1]["response"] = json.dumps(answer)
        return json.dumps(receipt).encode()


@pytest.mark.parametrize("valid_quote", [False, True])
@pytest.mark.skipif(not Path(CHROME).is_file(), reason="local Chrome required for the approved private build")
def test_original_reviewer_alone_can_complete_quote_and_only_ledger_outcome_survives(tmp_path, monkeypatch, valid_quote):
    _, config = setup_routes(monkeypatch, "index")
    quote = StackQuestionStation.quote if valid_quote else "Unobserved text"
    routes = {name: ReviewingStation(name, quote) for name in ("mac", "ubuntu")}
    monkeypatch.setattr(private_mission, "Route", lambda cfg: routes[cfg["hostname"]])
    config.update(group_evidence_handoff_v1=True, group_primary_evidence_identity_v1=True,
                  group_stack_question_identity_v1=True, group_review_quote_repair_v1=True, group_ledger_summary_v1=True,
                  browser_python=sys.executable, public_request_channels=[dict(url=StackQuestionStation.index)])
    result = run_private(tmp_path, config)
    fixes = [p for p in routes["mac"].submitted if "original_review_attempt" in p]
    assert len(fixes) == 1 and "request_quote" not in fixes[0]["original_vote"]
    assert all("original_review_attempt" not in p for p in routes["ubuntu"].submitted)
    parent = audit(tmp_path)
    child, = parent["children"]
    assert (child["starts"], bool(child["release_pass"])) == (int(valid_quote), valid_quote), result["body"]
    history = round_history(tmp_path, result)
    assert FALSE_SUMMARY not in parent["summary"] and FALSE_SUMMARY not in history["summary"]
    assert history["private_ready"] == valid_quote and FALSE_SUMMARY not in result["body"]
    if valid_quote:
        assert "私有发布前验收通过" in result["body"]
    else:
        assert "研发未启动" in result["body"] and "引文" in result["body"]
    for station in routes.values():
        monkeypatch.setattr(station, "invoke", lambda *a, **kw: pytest.fail("duplicate native turn"))
        monkeypatch.setattr(station, "capture", lambda *a, **kw: pytest.fail("duplicate GET"))
    assert run_private(tmp_path, config) == result and round_history(tmp_path, result) == history
