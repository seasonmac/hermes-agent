import json
from hashlib import sha256

import pytest

from private_mission import Run
from private_mission_transport import identity
from test_private_parent_sources import PlanningSource, campaign
from test_private_mission_lineage import ParentGateway


class ResearchPeer(ParentGateway):
    def __init__(self, behavior):
        super().__init__("mac", [])
        self.behavior = behavior
        self.rechecks = []
        self.proposal = dict(proposal="A local observation.", criteria="One firsthand report.", sources=[PlanningSource.url],
                             work_item={"scope":"Local reading","acceptance_conditions":[]})

    def invoke(self, argv, **kwargs):
        if "-c" in argv:
            return super().invoke(argv, **kwargs)
        packet = json.loads(kwargs["input"])
        payload = packet["payload"]
        answer = self.proposal
        captures = []
        if payload.get("revision_reason") == "missing_proposer_captures":
            if "--query-only" not in argv:
                self.rechecks.append(payload)
            if self.behavior == "fetch":
                captures = [{"requested_url":PlanningSource.url,"url":PlanningSource.url,"status":200,
                             "bytes":len(PlanningSource.raw),"sha256":sha256(PlanningSource.raw).hexdigest(),"truncated":False}]
            if self.behavior == "stop":
                answer = {"stop_reason":"I could not verify the claimed need."}
        turn = "native-" + packet["attempt"]
        text = json.dumps(answer)
        return json.dumps(dict(identity(packet), status="completed", hostname="mac",source_sha256="fixed-worker",
                               native_id=turn,final_response=text,captures=captures,turns=[dict(turn_id=turn,response=text)])).encode()

    def capture(self, packet, cap):
        assert packet["payload"]["revision_reason"] == "missing_proposer_captures"
        return PlanningSource.raw


@pytest.mark.parametrize("behavior", ["fetch", "no-fetch", "stop"])
def test_only_proposer_native_reads_can_repair_its_original_citations(tmp_path, behavior):
    run, planner, _, _ = campaign(tmp_path)
    # The original plan and source capture predate the recheck.
    run.config.update(group_goal_research_v1=True, numbered_public_indexes_v1=True, public_request_channels=[])
    peer = ResearchPeer(behavior)
    run.routes = run.closed_routes = {"ubuntu": planner,"mac": peer}
    res = run.run()
    child, = res["projects"]
    assert child["development_starts"] == 0 and len(peer.rechecks) == 1
    replay = Run(tmp_path, run.config)
    replay.routes = replay.closed_routes = run.routes
    assert replay.run() == res and len(peer.rechecks) == 1
    if behavior == "fetch":
        assert child["decision"]["verdict"] == "HOLD"
        assert child["sources"] == [{"url":PlanningSource.url,"sha256":sha256(PlanningSource.raw).hexdigest(),"length":len(PlanningSource.raw)}]
    elif behavior == "stop":
        assert child["archive_reason"].startswith("I could not verify")
    else:
        assert child["release_blocked"] == "unverified_proposer_sources"
    with run.kernel.store.transaction(write=False) as db:
        assert db.execute("SELECT count(*) FROM private_proposal_revisions").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM native_review_revisions").fetchone()[0] == (behavior == "fetch")


def test_unobserved_citation_from_another_round_archives_and_replays(tmp_path):
    run, planner, _, _ = campaign(tmp_path)
    run.config.update(group_goal_research_v1=True, numbered_public_indexes_v1=True, public_request_channels=[])
    peer = ResearchPeer("no-fetch")
    peer.proposal["sources"] = ["https://software.example.org/questions/other"]
    run.routes = run.closed_routes = {"ubuntu": planner, "mac": peer}
    observation = run.run()
    result, = observation["projects"]
    assert result["release_blocked"] == "unverified_proposer_sources"
    assert result["development_starts"] == 0 and not peer.rechecks
    replay = Run(tmp_path, run.config)
    replay.routes = replay.closed_routes = run.routes
    assert replay.run() == observation
    with run.kernel.store.transaction(write=False) as db:
        assert db.execute("SELECT count(*) FROM private_proposal_revisions").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM native_review_revisions").fetchone()[0] == 0
