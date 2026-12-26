"""The parent derives a QA-only successor from an actual terminal, failed peer check."""

import json
from pathlib import Path
import sys

import pytest

from private_correction_stage import assess_candidate, sealed_regression
from private_html_smoke import CHROME
from private_mission import Run, store
from private_regression_replay import fingerprint
from test_private_peer_expectation import Gateway, WORK


def stage_fixture(tmp_path, monkeypatch, preauthorize=True):
    source = tmp_path / "source"
    source.mkdir()
    grant = {
        "scope": "peer_expectation_review",
        "slots": 2,
        "state": str(tmp_path / "qa"),
    }
    routes = {n: Gateway(n) for n in ("mac", "ubuntu")}
    cfg = dict(
        nodes={n: r.config for n, r in routes.items()},
        closed_nodes={},
        mission="source",
        slots=8,
        peer_browser_revision_v1={"required_acceptance": WORK["acceptance_conditions"]},
        authorization={"qa_followup": grant},
        browser_python=sys.executable,
    )
    suite = {
        "cases": [
            {
                "name": "octet",
                "input": {"text": "é"},
                "expect": {"equals": "6Q=="},
                "field": "#enc-input",
                "button": "#enc-btn",
                "output": "#enc-out",
            }
        ],
        "peer": {"segments": [], "steps": []},
        "sources": {},
    }
    suite["suite_sha256"] = fingerprint(suite)
    cfg["frozen_qa"] = {"suite_sha256": suite["suite_sha256"]}
    store(source / "contract.json", cfg)
    store(source / "authorization.json", cfg["authorization"])
    store(source / "frozen-qa.json", suite)
    run = Run(source, cfg)
    if preauthorize:
        from collab_runtime.store import digest
        from private_correction_followup import seal_grant

        run.kernel.bootstrap(
            "source", "pair:" + digest("source"), ["mac", "ubuntu"], cfg["slots"]
        )
        seal_grant(run, "source")
    run.routes = run.closed_routes = routes
    monkeypatch.setattr(run, "assess_build", lambda m, s, w, b, o, n: b)
    build = run.project("source", {"owner": "ubuntu", "objective": "encode"})
    with run.kernel.store.transaction(write=False) as db:
        frozen = json.loads(
            db.execute("SELECT packet FROM native_review_revisions").fetchone()[0]
        )
        decision = json.loads(
            db.execute("SELECT body FROM native_review_decisions").fetchone()[0]
        )
    parent = {
        "hold": {
            "reviewer": {"agent": "mac"},
            "verdict": "HOLD",
            "candidate_sha256": "0" * 64,
            "reason": "old",
        },
        "frozen": frozen,
    }
    result = assess_candidate(
        run,
        parent,
        decision,
        build,
        1,
        lambda h, s, d: sealed_regression(run, suite, h, s, d),
    )
    assert result["release_blocked"] == "independent_browser_failed"
    store(source / "engineering-result.json", result)
    store(source / "candidate-1.json", result)
    return source, result, grant, run


def test_missing_grant_blocks_before_child_or_model(tmp_path):
    import importlib.util

    assert importlib.util.find_spec("private_correction_followup"), (
        "no parent QA followup admission"
    )
    from private_correction_followup import dispatch_followup

    store(tmp_path / "contract.json", {"mission": "old", "authorization": {}})
    assert dispatch_followup(tmp_path)["reason"] == "missing_qa_authorization"


@pytest.mark.skipif(not Path(CHROME).is_file(), reason="requires Chrome")
def test_parent_derives_current_peer_and_refuses_superseded_package(
    tmp_path, monkeypatch
):
    import private_correction_followup as flow

    source, result, grant, run = stage_fixture(tmp_path, monkeypatch)
    calls = []

    def dispatch(state, target, mission, checksum, peer):
        calls.append((state, target, mission, checksum, peer))
        return {"private_preflight": "HOLD", "candidate_sha256": checksum}

    monkeypatch.setattr(flow, "execute_qa", dispatch)
    import shutil

    archived = tmp_path / "archived"
    shutil.copytree(source, archived)
    output = flow.dispatch_followup(archived)
    assert output["private_preflight"] == "HOLD"
    assert calls[0][1] == Path(grant["state"]) and calls[0][3:] == (
        result["candidate"]["sha256"],
        result["independent_peer"]["attempt"],
    )
    with run.kernel.store.transaction(write=False) as db:
        packet = json.loads(
            db.execute("SELECT packet FROM native_review_revisions").fetchone()[0]
        )
    run.gate.freeze(
        "source",
        packet["proposal_attempt"],
        {Gateway.url: b"new source evidence"},
        expected_version=1,
    )
    assert flow.dispatch_followup(archived)["reason"] == "source_no_longer_current"
    assert len(calls) == 1


@pytest.mark.skipif(not Path(CHROME).is_file(), reason="requires Chrome")
def test_adding_a_grant_after_terminal_cannot_dispatch(tmp_path, monkeypatch):
    import private_correction_followup as flow

    source, _, _, _ = stage_fixture(tmp_path, monkeypatch, preauthorize=False)
    monkeypatch.setattr(
        flow, "execute_qa", lambda *args: pytest.fail("unfunded QA dispatch")
    )
    assert (
        flow.dispatch_followup(source)["reason"] == "qa_authorization_not_preexisting"
    )


@pytest.mark.skipif(not Path(CHROME).is_file(), reason="requires Chrome")
def test_normal_parent_dispatch_cold_reopens_same_two_turn_qa_only_result(
    tmp_path, monkeypatch
):
    import sqlite3
    from private_mission_transport import identity
    import private_peer_preflight as preflight
    from private_correction_stage import report_followup

    source, _, grant, original = stage_fixture(tmp_path, monkeypatch)
    sent = []

    class QA(Gateway):
        def invoke(self, argv, **kwargs):
            if "-c" not in argv:
                packet = json.loads(kwargs["input"])
                payload = packet["payload"]
                if "--query-only" not in argv:
                    sent.append(packet["attempt"])
                if "corrected_peer_status" in payload:
                    reply = {
                        "candidate_sha256": payload["candidate_sha256"],
                        "verdict": "PASS",
                        "reason": "Inspected",
                    }
                    native = "native-" + packet["attempt"]
                    body = json.dumps(reply)
                    return json.dumps(
                        dict(
                            identity(packet),
                            status="completed",
                            hostname=self.config["hostname"],
                            source_sha256=self.config["sha256"],
                            native_id=native,
                            final_response=body,
                            turns=[{"turn_id": native, "response": body}],
                            usage={},
                            captures=[],
                        )
                    ).encode()
            return super().invoke(argv, **kwargs)

    def open_qa(path, config):
        qa = Run(path, config)
        qa.routes = qa.closed_routes = {n: QA(n) for n in config["nodes"]}
        return qa

    monkeypatch.setattr(preflight, "Run", open_qa)
    report_followup(source, original.config)
    output = Path(grant["state"]) / "private-preflight.json"
    first = output.read_bytes()
    assert json.loads(first)["private_preflight"] == "HOLD"
    assert len(sent) == len(set(sent)) == 2
    report_followup(source, json.loads((source / "contract.json").read_bytes()))
    assert output.read_bytes() == first and len(sent) == 2
    with sqlite3.connect(Path(grant["state"]) / "mission.sqlite") as db:
        assert db.execute("SELECT count(*) FROM attempts").fetchone()[0] == 2
        assert (
            db.execute("SELECT count(*) FROM native_development_attempts").fetchone()[0]
            == 0
        )
        assert db.execute("SELECT count(*) FROM release_intents").fetchone()[0] == 0


def test_conflicting_oracle_also_requires_real_product_output_to_match_reference():
    from private_correction_followup import reference_conflict
    from test_private_peer_expectation import OLD, STEPS

    failed = [{"case": 1, "step": 3, "assertion": OLD, "ready_mismatch": True}]
    assert not reference_conflict(
        WORK, [{"steps": STEPS}], failed, "wrong product output"
    )
