import json

import pytest

from collab_runtime.store import Rejected
from private_mission import Run
from private_mission_lineage import MissionLineage
from private_source_first import fresh_discovery
from test_private_mission_lineage import ParentGateway
from private_mission_transport import identity


@pytest.mark.parametrize("owners", [["mac"], ["mac", "ubuntu"]])
def test_group_goal_only_dispatches_a_single_peer(tmp_path, owners):
    cfg = dict(nodes={"mac": {}, "ubuntu": {}}, mission="group", lead="mac", goal="Find public evidence",
               slots=4, planner_research=True, group_goal_research_v1=True,
               public_request_channels=[{"url": "https://example.org/index"}])
    run = Run(tmp_path, cfg)
    route = run.routes["mac"] = ParentGateway("mac", [])
    def receipt(packet, *, submit):
        text = json.dumps({"rationale": "Investigate", "assignments": [
            {"owner": owner, "objective": "Investigate further"} for owner in owners]})
        return dict(identity(packet), status="completed", hostname="mac", source_sha256="fixed-worker",
                    native_id="plan", final_response=text, captures=[], turns=[dict(turn_id="plan", response=text)])
    route.receipt = receipt
    attempt, _, _ = run.turn("group", "plan", "mac", fresh_discovery(cfg, {"goal": cfg["goal"]}))
    lineage = MissionLineage(run.kernel)
    with pytest.raises(Rejected, match="one_independent_peer_required"):
        lineage.assign("group", attempt.attempt_id, "mac", cfg["goal"])
    assert lineage.children("group") == []
