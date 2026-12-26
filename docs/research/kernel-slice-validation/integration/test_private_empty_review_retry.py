"""One more closed submission for a proven empty independent review, with its original evidence."""

from contextlib import closing
import json
import sqlite3

import pytest

import private_mission
from collab_runtime.store import digest
from private_mission_transport import NativeTurnFailed
from test_private_group_evidence_preflight import Station
from test_private_group_source_supplement import setup_routes


FLAG = "group_empty_review_retry_v1"
STEP = "independent-review-empty-retry"


class EmptyReviewer(Station):
    def __init__(self, node, scenario):
        super().__init__(node, scenario == "coverage")
        self.scenario = scenario
        self.requests = []

    def invoke(self, argv, **kwargs):
        if "-c" not in argv:
            packet = json.loads(kwargs["input"])
            payload = packet["payload"]
            if payload.get("original_review_attempt"):
                vote = dict(revision=payload["revision"], verdict="HOLD", reason="Withdrawing my unsubstantiated PASS.",
                            original_vote_sha256=payload["original_vote_sha256"])
                text = json.dumps(vote)
                from private_mission_transport import identity
                answer = dict(identity(packet), hostname=self.config["hostname"], source_sha256=self.config["sha256"],
                              status="completed", native_id="supplement", captures=[], final_response=text,
                              turns=[dict(turn_id="supplement", response=text)])
                if "--query-only" not in argv:
                    self.submitted.append(payload)
                return json.dumps(answer).encode()
        raw = super().invoke(argv, **kwargs)
        if "-c" in argv:
            return raw
        packet = json.loads(kwargs["input"])
        if "review_packet" not in packet["payload"]:
            return raw
        self.requests.append((packet, "--query-only" in argv))
        receipt = json.loads(raw)
        successor = packet["attempt"] == "turn:" + digest([packet["mission"], STEP])
        if successor and self.scenario == "crash" and "--query-only" not in argv:
            raise KeyboardInterrupt("lost successor before receipt")
        receipt.update(mode="closed", fingerprint=digest([packet, "closed"]), max_reads=0,
                       native_id_kind="turn", native_entry="AIAgent.run_conversation", finished_at="2026-11-22",
                       model_mode="live_configured_provider")
        if successor and self.scenario not in {"twice", "ambiguous-second", "length"}:
            if self.scenario in {"malformed", "quote"}:
                vote = json.loads(receipt["final_response"])
                if self.scenario == "quote":
                    vote.pop("request_quote")
                    vote["verdict"] = "PASS"
                else:
                    vote.pop("verdict")
                receipt["final_response"] = receipt["turns"][-1]["response"] = json.dumps(vote)
            return json.dumps(receipt).encode()
        receipt.pop("final_response")
        wire = dict(round=1, http_status=200, finish_reason="stop", returned_reasoning=True, reasoning_tokens=3,
                    visible_bytes=0, visible_sha256=None, tool_calls=False, provider_response_id="provider-response")
        receipt.update(status="failed", detail="native turn unspecified", error="RuntimeError",
                       native_completed=False, native_exit_reason="unspecified", provider_requests=[wire], format_repairs=0)
        receipt["turns"] = [dict(turn_id=receipt["native_id"], native_completed=False,
                                 native_exit_reason="unspecified", response=None)]
        if self.scenario == "zero-reasoning":
            wire.update(returned_reasoning=False, reasoning_tokens=0)
        elif self.scenario == "unreported-reasoning":
            del wire["reasoning_tokens"]
        if (successor and self.scenario == "length") or (not successor and self.scenario.startswith("original-length")):
            exit_reason = "interrupted_during_api_call" if self.scenario == "original-length-interrupted" else "provider_output_limit"
            receipt["native_exit_reason"] = receipt["turns"][0]["native_exit_reason"] = exit_reason
            receipt["detail"] = f"native turn {exit_reason}"
            wire["finish_reason"] = "length"
            if self.scenario == "original-length-visible":
                wire.update(visible_bytes=9, visible_sha256="f" * 64)
        if self.scenario in {"ambiguous", "ambiguous-second"} and (self.scenario == "ambiguous" or successor):
            del wire["visible_bytes"]
        return json.dumps(receipt).encode()


def stations(monkeypatch, tmp_path, scenario):
    _, cfg = setup_routes(monkeypatch, "index")
    routes = {n: EmptyReviewer(n, scenario) for n in ("ubuntu", "mac")}
    monkeypatch.setattr(private_mission, "Route", lambda c: routes[c["hostname"]])
    cfg.update(group_evidence_handoff_v1=True, group_primary_evidence_identity_v1=True,
               group_stack_question_identity_v1=True, group_review_quote_repair_v1=True,
               group_ledger_summary_v1=True, group_review_evidence_handoff_v2=True,
               private_acceptance_coverage_v1=True, nodes={n: r.config for n, r in routes.items()})
    if scenario != "legacy":
        cfg[FLAG] = True
    if scenario == "budget":
        cfg["slots"] = 3
    private_mission.store(tmp_path / "contract.json", cfg)
    return routes, private_mission.Run(tmp_path, cfg)


@pytest.mark.parametrize("scenario", ["hold", "coverage", "twice", "budget", "crash", "ambiguous", "ambiguous-second", "legacy",
                                      "malformed", "length", "quote", "zero-reasoning", "unreported-reasoning",
                                      "original-length-interrupted", "original-length-limit", "original-length-visible"])
def test_review_retry_keeps_one_independent_packet_and_one_extra_reservation(tmp_path, monkeypatch, scenario):
    routes, run = stations(monkeypatch, tmp_path, scenario)
    captured = []
    def capture_project(project, assignment, **dispatch):
        captured.append((project, assignment, dispatch))
        raise KeyboardInterrupt("pause at the child boundary")
    with monkeypatch.context() as m:
        m.setattr(run, "project", capture_project)
        with pytest.raises(KeyboardInterrupt):
            run.run()
    (project, assignment, dispatch), = captured
    def execute():
        return run.project(project, assignment, **dispatch)
    if scenario == "crash":
        with pytest.raises(KeyboardInterrupt):
            execute()
        run = private_mission.Run(tmp_path, run.config)
    if scenario in {"ambiguous", "ambiguous-second", "legacy", "original-length-visible"}:
        with pytest.raises(NativeTurnFailed):
            execute()
    else:
        result = execute()
        if scenario in {"hold", "crash", "zero-reasoning", "unreported-reasoning",
                        "original-length-interrupted", "original-length-limit"}:
            assert result["decision"]["verdict"] == "HOLD"
            assert result["decision"]["review_attempt"] == "turn:" + digest([project, STEP])
        elif scenario == "quote":
            assert result["decision"]["verdict"] == "HOLD"
            assert result["decision"]["review_attempt"] == "turn:" + digest([project, "independent-review-quote"])
            correction, = [p for p in routes["mac"].submitted if p.get("original_review_attempt")]
            assert correction["original_review_attempt"] == "turn:" + digest([project, STEP])
        elif scenario == "coverage":
            assert result["release_blocked"] == "unverified_development_conditions"
        else:
            assert result["release_blocked"] == "independent_review_unavailable"
            assert result["review_failure"]["reason"] == {"twice": "retry_empty", "budget": "no_remaining_slot",
                                                         "length": "retry_failed", "malformed": "retry_failed"}[scenario]
        assert result["development_starts"] == 0
        assert execute() == result
    packets = [p for p, query in routes["mac"].requests if not query]
    expected = 1 if scenario in {"budget", "ambiguous", "legacy", "original-length-visible"} else 2
    assert len(packets) == expected
    if expected == 2:
        assert packets[0]["payload"] == packets[1]["payload"]
        assert packets[0]["attempt"] != packets[1]["attempt"]
    assert not routes["ubuntu"].requests
    if scenario == "coverage":
        from private_acceptance_coverage import blocked_admission
        from private_group_rounds import native_novelty
        replacement = packets[1]["attempt"]
        path = tmp_path / "receipts" / (digest(replacement) + ".json")
        native = json.loads(path.read_bytes())
        path.write_text(json.dumps(dict(native, finished_at="different terminal")))
        with closing(sqlite3.connect((tmp_path / "mission.sqlite").as_uri() + "?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            with pytest.raises(ValueError, match="changed independent review receipt"):
                blocked_admission(db, project, result["revision"])
            with pytest.raises(ValueError, match="changed independent review receipt"):
                native_novelty(db, project, result["revision"], replacement)
