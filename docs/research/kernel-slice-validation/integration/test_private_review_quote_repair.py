"""A missing request quotation can only be supplied by the original independent reviewer."""

from contextlib import closing
import json
import sqlite3

import pytest

from collab_runtime.store import digest
import private_mission
from private_feishu_service import run_private
from private_mission_portfolio import audit
from private_mission_transport import identity
from test_private_group_evidence_preflight import Station
from test_private_group_source_supplement import setup_routes


def test_coordinate_passages_keep_the_original_display_budget():
    from private_review_quote_repair import LIMIT, _bounded_passages

    assert _bounded_passages([" " * LIMIT, "outside the displayed budget"]) == []
    assert _bounded_passages(["\n", "title"]) == ["title"]


class Reviewer(Station):
    def __init__(self, node, scenario):
        super().__init__(node, True)
        self.scenario = scenario

    def invoke(self, argv, **kwargs):
        if "-c" in argv:
            return super().invoke(argv, **kwargs)
        packet = json.loads(kwargs["input"])
        p = packet["payload"]
        if not p.get("original_review_attempt"):
            raw = super().invoke(argv, **kwargs)
            if "review_packet" not in p:
                return raw
            receipt = json.loads(raw)
            vote = json.loads(receipt["final_response"])
            del vote["request_quote"]
            if self.scenario == "invalid-original":
                vote["request_quote"] = "An invented quotation."
            if self.scenario == "original-hold":
                vote["verdict"] = "HOLD"
            receipt["final_response"] = receipt["turns"][-1]["response"] = json.dumps(vote)
            return json.dumps(receipt).encode()
        if "--query-only" not in argv:
            self.submitted.append(p)
        if self.scenario == "hold":
            vote = dict(verdict="HOLD", reason="[INSUFFICIENT] I cannot verify the requester's need.")
        elif self.scenario == "stop":
            vote = dict(stop_reason="[INSUFFICIENT] Source does not support this.")
        else:
            vote = dict(
                verdict="PASS", request_quote=self.quote if self.scenario != "bad-quote" else "Absent from the source."
            )
            if self.scenario.startswith("span-"):
                parts = p["primary_source"].get("passages", [])
                span = next(([i, part.index(self.quote), part.index(self.quote) + len(self.quote)]
                             for i, part in enumerate(parts) if self.quote in part), [0, 0, len(self.quote)])
                del vote["request_quote"]
                vote["request_quote_span"] = [span, span] if self.scenario == "span-spliced" else span
            if self.scenario == "changes-vote":
                vote["coverage"] = ["invented"]
        vote.update(revision=p["review_packet"]["revision"], original_vote_sha256=p["original_vote_sha256"])
        if self.scenario == "wrong-pin":
            vote["original_vote_sha256"] = "0" * 64
        text = json.dumps(vote)
        turn = "quote-" + packet["attempt"]
        receipt = dict(
            identity(packet),
            hostname=self.config["hostname"],
            source_sha256=self.config["sha256"],
            status="completed",
            native_id=turn,
            captures=[],
            final_response=text,
            turns=[dict(turn_id=turn, response=text)],
        )
        if self.scenario == "failed":
            receipt.update(status="failed", error="FormatError", detail="no valid terminal output")
        return json.dumps(receipt).encode()


@pytest.mark.parametrize(
    "scenario",
    [
        "hold",
        "stop",
        "wrong-pin",
        "bad-quote",
        "changes-vote",
        "failed",
        "budget",
        "coverage",
        "invalid-original",
        "original-hold",
        "legacy",
        "span-valid",
        "span-spliced",
    ],
)
def test_quote_supplement_preserves_the_original_vote_and_all_other_gates(tmp_path, monkeypatch, scenario):
    _, cfg = setup_routes(monkeypatch, "index")
    routes = {n: Reviewer(n, scenario) for n in ("ubuntu", "mac")}
    monkeypatch.setattr(private_mission, "Route", lambda cfg: routes[cfg["hostname"]])
    cfg.update(
        group_evidence_handoff_v1=True,
        group_primary_evidence_identity_v1=True,
        group_stack_question_identity_v1=True,
        private_acceptance_coverage_v1=True,
        nodes={n: r.config for n, r in routes.items()},
    )
    if scenario != "legacy":
        cfg["group_review_quote_repair_v1"] = True
    if scenario.startswith("span-"):
        cfg["group_review_quote_coordinates_v1"] = True
    if scenario == "budget":
        cfg["slots"] = 3
    completion = run_private(tmp_path, cfg)
    (outcome,) = json.loads((tmp_path / "observation.json").read_bytes())["projects"]
    repairs = [p for p in routes["mac"].submitted if p.get("original_review_attempt")]
    assert len(repairs) == int(scenario not in {"budget", "legacy", "invalid-original", "original-hold"})
    assert not any(p.get("original_review_attempt") for p in routes["ubuntu"].submitted)
    assert outcome["development_starts"] == 0
    if repairs:
        (p,) = repairs
        assert "request_quote" not in p["original_vote"] and digest(p["original_vote"]) == p["original_vote_sha256"]
        assert p["original_vote"]["revision"] == p["review_packet"]["revision"]
        assert p["worker_limits"]["max_reads"] == 0
        if scenario.startswith("span-"):
            assert p["primary_source"]["passages"]
            assert ["revision", "original_vote_sha256", "verdict", "request_quote_span"] in p["worker_limits"]["final_shapes"]
    if scenario in {"hold", "original-hold"}:
        assert outcome["decision"]["verdict"] == "HOLD"
        if repairs:
            assert outcome["decision"]["review_attempt"] != p["original_review_attempt"]
    elif scenario in {"coverage", "span-valid"}:
        assert outcome["release_blocked"] == "unverified_development_conditions"
        assert outcome["raw_review"]["attempt"] == p["original_review_attempt"]
    else:
        assert outcome["release_blocked"] == "unverified_new_opportunity"
        if scenario in {"wrong-pin", "bad-quote", "changes-vote", "failed", "budget", "stop", "span-spliced"}:
            assert "quote supplement" in outcome["reason"]
    assert audit(tmp_path)["children"][0]["starts"] == 0
    assert run_private(tmp_path, cfg) == completion
    assert len([p for p in routes["mac"].submitted if p.get("original_review_attempt")]) == len(repairs)


def test_crash_after_supplement_settlement_replays_evidence_and_never_submits_another_vote(tmp_path, monkeypatch):
    import private_group_rounds
    from private_review_quote_repair import audit_proof

    _, cfg = setup_routes(monkeypatch, "index")
    routes = {n: Reviewer(n, "hold") for n in ("ubuntu", "mac")}
    monkeypatch.setattr(private_mission, "Route", lambda c: routes[c["hostname"]])
    cfg.update(
        group_evidence_handoff_v1=True,
        group_primary_evidence_identity_v1=True,
        group_stack_question_identity_v1=True,
        group_review_quote_repair_v1=True,
        nodes={n: r.config for n, r in routes.items()},
    )
    with monkeypatch.context() as fault:

        def crash(*args):
            raise KeyboardInterrupt("crash before the gate decides")

        fault.setattr(private_group_rounds, "check_native_vote", crash)
        with pytest.raises(KeyboardInterrupt):
            run_private(tmp_path, cfg)
    run_private(tmp_path, cfg)
    (outcome,) = json.loads((tmp_path / "observation.json").read_bytes())["projects"]
    supplements = [p for p in routes["mac"].submitted if p.get("original_review_attempt")]
    (p,) = supplements
    original = p["original_review_attempt"]
    decision = outcome["decision"]
    with closing(sqlite3.connect((tmp_path / "mission.sqlite").as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        trace = audit_proof(db, outcome["mission"], decision["revision"], original)
    assert trace["outcome"] == "hold" and trace["attempt"] == decision["review_attempt"]
    file = tmp_path / "receipts" / (digest(trace["attempt"]) + ".json")
    receipt = json.loads(file.read_bytes())
    receipt["unrecorded_extra_field"] = "modified after settlement"
    file.write_text(json.dumps(receipt))
    with pytest.raises(ValueError):
        audit(tmp_path)


def test_a_standalone_turn_cannot_spend_a_quote_supplement_without_an_original_denied_vote(tmp_path, monkeypatch):
    from collab_runtime.store import Rejected
    from private_review_quote_repair import STEP

    _, cfg = setup_routes(monkeypatch, "index")
    routes = {n: Reviewer(n, "hold") for n in ("ubuntu", "mac")}
    monkeypatch.setattr(private_mission, "Route", lambda c: routes[c["hostname"]])
    cfg.update(
        group_stack_question_identity_v1=True,
        group_review_quote_repair_v1=True,
        group_evidence_handoff_v1=True,
        group_primary_evidence_identity_v1=True,
        nodes={n: r.config for n, r in routes.items()},
    )
    run = private_mission.Run(tmp_path, cfg)
    with pytest.raises((ValueError, Rejected), match="authorized quote supplement"):
        run.turn("fabricated", STEP, "mac", {"response_contract": "arbitrary"})
    assert not routes["mac"].submitted


def test_challenge_reviewer_withdraws_its_own_pass_within_the_authorized_child_budget(tmp_path, monkeypatch):
    from private_stop_challenge import adjudicate

    _, cfg = setup_routes(monkeypatch, "index")
    routes = {n: Reviewer(n, "hold") for n in ("ubuntu", "mac")}
    monkeypatch.setattr(private_mission, "Route", lambda c: routes[c["hostname"]])
    cfg.update(
        group_evidence_handoff_v1=True,
        group_primary_evidence_identity_v1=True,
        group_stack_question_identity_v1=True,
        group_review_quote_repair_v1=True,
        independent_stop_review_v1={"slots": 4},
        nodes={n: r.config for n, r in routes.items()},
    )
    invoke = routes["mac"].invoke

    def stop_parent(argv, **kwargs):
        raw = invoke(argv, **kwargs)
        if "-c" not in argv and "public_request_channels" in json.loads(kwargs["input"])["payload"]:
            receipt = json.loads(raw)
            text = json.dumps({"rationale": "I do not see a supported request.", "assignments": []})
            receipt["turns"][-1]["response"] = receipt["final_response"] = text
            return json.dumps(receipt).encode()
        return raw

    routes["mac"].invoke = stop_parent
    state = tmp_path / "origin"
    run_private(state, cfg)
    archive = tmp_path / "origin.stop-review"
    child = json.loads((archive / "challenge-result.json").read_bytes())
    assert adjudicate(archive, json.loads((archive / "contract.json").read_bytes()), child) == "independent_review_held"
    repairs = [p for p in routes["mac"].submitted if p.get("original_review_attempt")]
    assert len(repairs) == 1 and child["decision"]["review_attempt"] != repairs[0]["original_review_attempt"]
    assert child["development_starts"] == 0
