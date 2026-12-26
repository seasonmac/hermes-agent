"""Synthetic native workers and archived public records exercise the private PASS path offline."""
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import sys

import pytest

import private_mission as mission
from private_fixed_sample import eligible_url
from private_html_smoke import CHROME
from private_mission_portfolio import audit
from private_mission_transport import identity
from private_sample_collect import META, materialize
from private_release_channel import Channel, make_key
from private_snapshot_review import previous_stop
from test_private_collector_input import snapshot
from test_private_peer_browser import PeerRoute


class SyntheticRoute(PeerRoute):
    def __init__(self, owner, pages, blobs):
        super().__init__(owner)
        self.pages = pages
        self.blobs = blobs
        self.submissions = []

    def capture(self, packet, source):
        assert packet["mission"] == "synthetic-prior"
        return (self.blobs / source["sha256"]).read_bytes()

    def invoke(self, argv, **kwargs):
        if "-c" in argv:
            return super().invoke(argv, **kwargs)
        packet = json.loads(kwargs["input"])
        inputs = packet["payload"]
        if "--query-only" not in argv:
            self.submissions.append(packet)
        captures = []
        if "public_request_channels" in inputs:
            if "collector_snapshot" in inputs:
                assert inputs["worker_limits"]["max_reads"] == 0
                answer = {"assignments": [{"owner": "mac", "objective": "Check synthetic question 47"}],
                          "rationale": "Investigate one frozen record."}
            else:
                captures = [self.pages[c["url"]] for c in inputs["public_request_channels"]]
                answer = {"assignments": [], "rationale": "Synthetic index alone is insufficient."}
        elif "parent_source_evidence" in inputs:
            if "collector_snapshot" in inputs["parent_source_evidence"]:
                assert inputs["worker_limits"]["max_reads"] == 0
                answer = {"proposal": "Private synthetic reader", "criteria": "The frozen record has a body",
                          "sources": [eligible_url(47)], "work_item": {"task": "Read the local observation"}}
            else:
                answer = {"stop_reason": "Synthetic peer upheld the index-only stop."}
        elif "children" in inputs:
            answer = {"summary": "Synthetic lead summarized the recorded child outcomes."}
        else:
            return super().invoke(argv, **kwargs)
        turn = "synthetic-" + packet["attempt"]
        text = json.dumps(answer)
        return json.dumps(dict(identity(packet), hostname=self.config["hostname"], source_sha256=self.config["sha256"],
                               status="completed", native_id=turn, final_response=text, captures=captures,
                               turns=[dict(turn_id=turn, response=text)])).encode()


@pytest.mark.skipif(not Path(CHROME).is_file(), reason="requires local Chrome for offline private QA")
def test_frozen_sample_peer_proposal_releases_one_reviewed_build_and_replays_offline(tmp_path, monkeypatch):
    material = tmp_path / "synthetic-api"
    index = json.loads(Path(snapshot(material)["index_path"]).read_bytes())
    pages = {c["url"]: {k: c[k] for k in META if k in c} for c in index["captures"]}
    blobs = material / "captures"
    routes = {name: SyntheticRoute(name, pages, blobs) for name in ("mac", "ubuntu")}
    monkeypatch.setattr(mission, "Route", lambda cfg: routes[cfg["hostname"]])
    config = dict(mission="synthetic-prior", goal="Exercise only the synthetic private workflow", lead="ubuntu",
                  slots=8, planner_research=True, private_research_v2=True, parent_source_handoff=True,
                  independent_browser_qa=True, independent_stop_review_v1={"slots": 5},
                  public_request_channels=[{"url": u} for u in index["index_members"]], browser_python=sys.executable,
                  nodes={n: r.config for n, r in routes.items()}, closed_nodes={n: {} for n in routes})
    previous = tmp_path / "prior"
    old = mission.run_contract(previous, config)
    assert old["stop_challenge"]["status"] == "independent_challenger_upheld_stop"
    for url in index["index_members"]:
        pin = pages[url]["sha256"]
        mission.save(previous / "market-sources" / pin, (blobs / pin).read_bytes())

    def fixture_get(url, destination, *, follow_redirects):
        assert not follow_redirects
        pin = pages[url]["sha256"]
        mission.save(destination / "captures" / pin, (blobs / pin).read_bytes())
        return pages[url]

    supplied = tmp_path / "supplement"
    materialize(previous, supplied, allow_get=True, fetch=fixture_get, sleep=lambda _: None)
    manifest = supplied / "snapshot.json"
    key = tmp_path / "private-staging.key"
    make_key(key)
    staging = dict(directory=str(tmp_path / "private-staging"), signing_key=str(key))
    config = dict(config, mission="synthetic-positive", private_release_channel=staging, public_sample_snapshot={
        "index_path": str(manifest), "index_sha256": sha256(manifest.read_bytes()).hexdigest()},
        snapshot_reassessment_v1=dict(previous_stop(previous), original_state=str(previous)))
    state = tmp_path / "positive"
    observation = mission.run_contract(state, config)
    result, = observation["projects"]
    child, = audit(state)["children"]
    assert (child["owner"], child["reviewer"], child["verdict"], child["starts"]) == ("mac", "ubuntu", "PASS", 1)
    assert child["sources"] == [{"url": eligible_url(47), "sha256": pages[eligible_url(47)]["sha256"]}]
    assert child["release_pass"] and child["package_sha256"] == result["candidate"]["sha256"]
    receipt, = observation["private_staging"]
    assert receipt["package_sha256"] == child["package_sha256"]
    assert Channel(staging).current(child["child"])[1] == (state / "packages" / (child["package_sha256"] + ".zip")).read_bytes()
    assert not (tmp_path / "positive.stop-review").exists()
    assert all(outcome["state"] == "blocked" for outcome in result["external"].values())
    builds = [p for p in routes["mac"].submissions if "approved_input" in p["payload"]]
    build, = builds
    accepted = build["payload"]["approved_input"]
    assert (accepted["revision"], accepted["decision_id"], accepted["work_item"]) == (
        result["revision"], result["decision"]["decision_id"], {"task": "Read the local observation"})
    assert accepted["sources"] == result["sources"]

    for route in routes.values():
        monkeypatch.setattr(route, "invoke", lambda *a, **kw: pytest.fail("cold replay contacted a worker"))
        monkeypatch.setattr(route, "capture", lambda *a, **kw: pytest.fail("cold replay fetched another source"))
    assert mission.run_contract(state, config) == observation
    with sqlite3.connect((state / "mission.sqlite").as_uri() + "?mode=ro", uri=True) as db:
        assert db.execute("SELECT attempt FROM native_development_attempts").fetchall() == [(result["build_attempt"],)]
        assert db.execute("SELECT count(*) FROM release_intents").fetchone() == (0,)
