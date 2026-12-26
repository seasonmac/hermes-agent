"""Crash at the native submission boundary and reopen the normal private Mission runner."""
import json
import multiprocessing
import os
from pathlib import Path
import sqlite3
import sys
from unittest.mock import patch

import pytest

import private_mission as mission
from private_html_smoke import CHROME
from private_mission_portfolio import audit
from private_mission_observation import report
from test_private_mission_lineage import ParentGateway
from test_private_peer_browser import PeerRoute


class Worker(PeerRoute):
    def __init__(self, node, interrupt, store):
        super().__init__(node)
        self.planner = ParentGateway(node, [{"owner": "mac", "objective": "Investigate"}])
        self.interrupt = interrupt
        self.store = store

    def invoke(self, argv, **kwargs):
        if "-c" in argv:
            return super().invoke(argv, **kwargs)
        packet = json.loads(kwargs["input"])
        key = packet["attempt"]
        payload = packet["payload"]
        receipt = self.store / (key.replace(":", "-") + ".json")
        if "--query-only" in argv:
            return receipt.read_bytes()
        assert not receipt.exists(), "an already-submitted native attempt was submitted again"
        if payload["response_contract"] == mission.PLANNING or "children" in payload:
            raw = self.planner.invoke(argv, **kwargs)
        else:
            raw = super().invoke(argv, **kwargs)
        with receipt.open("xb") as handle:
            handle.write(raw)
        if self.interrupt and self.interrupt in payload:
            os._exit(77)
        return raw


def setup(state, *, slots, interrupt=None):
    store = state / "simulated-nodes"
    store.mkdir(exist_ok=True)
    nodes = {node: Worker(node, interrupt, store) for node in ("mac", "ubuntu")}
    config = dict(mission="recovery", goal="Review an observation", lead="ubuntu", slots=slots,
                  independent_browser_qa=True, browser_python=sys.executable,
                  nodes={name: worker.config for name, worker in nodes.items()})
    return nodes, config


def run_in_process(state, interrupt):
    nodes, config = setup(state, slots=5, interrupt=interrupt)
    with patch.object(mission, "Route", lambda cfg: nodes[cfg["hostname"]]):
        mission.run_contract(state, config)


def launch(state, interrupt=None):
    process = multiprocessing.get_context("spawn").Process(target=run_in_process, args=(state, interrupt))
    process.start()
    process.join(30)
    if process.is_alive():
        process.terminate()
        process.join()
        pytest.fail("cold runner did not exit")
    return process.exitcode


@pytest.mark.skipif(not Path(CHROME).is_file(), reason="requires local Chrome for private QA")
@pytest.mark.parametrize("interrupt,expected_starts", [("objective", 0), ("approved_input", 1), ("qa_candidate", 1)])
def test_reopened_runner_queries_dispatched_peer_and_continues_original_build(tmp_path, interrupt, expected_starts):
    assert launch(tmp_path, interrupt) == 77
    with sqlite3.connect(tmp_path / "mission.sqlite") as db:
        assert db.execute("SELECT count(*) FROM native_development_attempts").fetchone() == (expected_starts,)
        assert db.execute("SELECT count(*) FROM private_parent_summaries").fetchone() == (0,)
    assert launch(tmp_path) == 0
    result = json.loads((tmp_path / "observation.json").read_bytes())
    child, = result["projects"]
    assert child["release_acceptance"]["verdict"] == "PASS" and child["development_starts"] == 1
    assert len(list((tmp_path / "simulated-nodes").glob("*.json"))) == 7
    assert launch(tmp_path) == 0
    assert json.loads((tmp_path / "observation.json").read_bytes()) == result
    with sqlite3.connect(tmp_path / "mission.sqlite") as db:
        assert db.execute("SELECT count(*) FROM release_intents").fetchone() == (0,)
        assert db.execute("SELECT count(*) FROM native_development_attempts").fetchone() == (1,)
        assert db.execute("SELECT count(*) FROM journal WHERE event='child_returned'").fetchone() == (1,)


@pytest.mark.parametrize("slots,expected_starts", [(1, 0), (2, 0), (3, 1)])
def test_budget_ends_original_mission_without_an_extra_review_or_build(tmp_path, monkeypatch, slots, expected_starts):
    if expected_starts and not Path(CHROME).is_file():
        pytest.skip("requires local Chrome for build smoke")
    nodes, config = setup(tmp_path, slots=slots)
    monkeypatch.setattr(mission, "Route", lambda cfg: nodes[cfg["hostname"]])
    outcome = mission.run_contract(tmp_path, config)
    child, = outcome["projects"]
    assert child["release_blocked"] == "budget_exhausted"
    assert child["development_starts"] == expected_starts
    assert child["attempt_budget"]["slots"] == slots
    assert len(child["attempt_budget"]["attempts"]) == slots
    assert "release_acceptance" not in child
    if slots == 1:
        assert outcome["parent_exit"]["reason"] == "budget_exhausted" and "parent_summary" not in outcome
        audited = audit(tmp_path)
        assert audited["parent_exit"] == outcome["parent_exit"] and audited["summary_turn"] is None
        assert audited["children"][0]["release_blocked"] == "budget_exhausted"
        assert report(tmp_path)["parent_exit"] == outcome["parent_exit"]
    else:
        assert outcome["parent_summary"]["native_id"]
    for node in nodes.values():
        monkeypatch.setattr(node, "invoke", lambda *a, **k: pytest.fail("settled budget contacted worker"))
    assert mission.run_contract(tmp_path, config) == outcome
