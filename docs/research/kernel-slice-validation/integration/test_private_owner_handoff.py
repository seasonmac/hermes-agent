"""Exercise human ingress, original-planner correction, independent source recheck and group reply."""
import json
from pathlib import Path

import pytest

from private_feishu_service import PrivateBridge, run_private
from test_private_feishu_service import event, setup
from test_private_group_source_supplement import ResearchStation, setup_routes


def test_owner_fix_preserves_evidence_for_peer_supplement_and_replies_once(tmp_path, monkeypatch):
    routes, template = setup_routes(monkeypatch, "index")
    config, policy = setup(tmp_path)
    template.update(group_plan_owner_repair_v1=True)
    Path(policy["template"]).write_text(json.dumps(template))
    bridge = PrivateBridge(config, policy)
    lead = routes["mac"]
    original_receipt = lead.receipt
    original_read_turns = []
    corrected_turns = []

    def ownerless_then_repaired(packet, *, submit):
        result = original_receipt(packet, submit=submit)
        inputs = packet["payload"]
        if inputs.get("plan_owner_revision"):
            corrected_turns.append(result["native_id"])
            result["captures"] = []
            plan = json.loads(json.dumps(inputs["original_plan"]))
            plan["assignments"][0]["owner"] = "ubuntu"
        elif "public_request_channels" in inputs:
            original_read_turns.append(result["native_id"])
            plan = json.loads(result["final_response"])
            del plan["assignments"][0]["owner"]
        else:
            return result
        result["final_response"] = json.dumps(plan)
        result["turns"][0]["response"] = result["final_response"]
        return result

    monkeypatch.setattr(lead, "receipt", ownerless_then_repaired)
    mission = "private-owner-recovery"
    message = event(f"[Mission {mission}] Investigate one public need.")
    assert bridge.inbound("mac", message)["action"] == "private_queued"
    replies = []

    def send(reply):
        replies.append(reply)
        return "om_ownerresult"

    bridge.process(mission, run_private, send)
    assert len(original_read_turns) == len(corrected_turns) == len(replies) == 1
    assert replies[0]["trigger"] == message["message_id"]
    research, recheck = routes["ubuntu"].sent
    assert research["payload"]["parent_source_evidence"]["native_id"] == original_read_turns[0]
    assert recheck["payload"]["numbered_index_urls"] == [ResearchStation.source]
    state = Path(policy["state_root"]) / mission
    project, = json.loads((state / "observation.json").read_bytes())["projects"]
    assert project["decision"]["verdict"] == "HOLD" and project["development_starts"] == 0
    for route in routes.values():
        monkeypatch.setattr(route, "receipt", lambda *a, **kw: pytest.fail("cold replay invoked a worker"))
    assert bridge.inbound("mac", message)["action"] == "ignore"
    bridge.process(mission, run_private, send)
    assert len(replies) == 1
