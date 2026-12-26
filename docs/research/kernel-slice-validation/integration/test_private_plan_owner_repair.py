import json
from hashlib import sha256

import pytest

from collab_runtime.store import Rejected, digest
from private_mission import Run
from private_mission_lineage import MissionLineage
from private_mission_transport import identity
from test_private_mission_lineage import ParentGateway


ORIGINAL = {"assignments": [{"objective": "Check first"}], "rationale": "Inspect the report."}
CORRECTED = {"assignments": [{"owner": "mac", "objective": "Check first"}], "rationale": "Inspect the report."}


class OwnerRepairGateway(ParentGateway):
    def __init__(self, name, revised):
        super().__init__(name, [])
        self.revised = revised

    def invoke(self, argv, **kwargs):
        if "-c" in argv:
            return super().invoke(argv, **kwargs)
        packet = json.loads(kwargs["input"])
        payload = packet["payload"]
        if "goal" not in payload or "children" in payload:
            return super().invoke(argv, **kwargs)
        repair = payload.get("plan_owner_revision")
        if "--query-only" not in argv:
            self.packets.append(packet)
        key = "native-" + packet["attempt"]
        text = json.dumps(self.revised if repair else getattr(self, "original", ORIGINAL))
        captures = [] if repair else [dict(requested_url=self.url, url=self.url, mime="text/plain", status=200,
                                           bytes=len(self.raw), sha256=sha256(self.raw).hexdigest(), truncated=False)]
        receipt = dict(identity(packet), status="completed", hostname=self.config["hostname"], source_sha256="fixed-worker",
                       native_id=key, captures=captures, final_response=text,
                       turns=[dict(turn_id=key, response=text)], usage={})
        if repair and self.revised == "worker-failed":
            receipt.pop("final_response")
            detail = "final object lacks required fields in the frozen response contract"
            receipt.update(status="failed", error="ValueError", native_completed=True,
                           native_exit_reason="text_response(finish_reason=stop)", detail="native response contract: " + detail,
                           provider_requests=[{"round": 1, "http_status": 200, "finish_reason": "stop"}])
            receipt["turns"][0].update(format_error=detail, native_completed=True, native_exit_reason=receipt["native_exit_reason"])
        return json.dumps(receipt).encode()


def owner_repair_run(path, revised=CORRECTED, slots=5):
    planner = OwnerRepairGateway("ubuntu", revised)
    peer = ParentGateway("mac", [])
    routes = {"ubuntu": planner, "mac": peer}
    cfg = dict(nodes={name: route.config for name, route in routes.items()}, mission="group", goal="Check the evidence",
               lead="ubuntu", slots=slots, public_request_channels=[{"url": planner.url}], planner_research=True,
               group_goal_research_v1=True, group_plan_owner_repair_v1=True, summarize_planning_reads=True,
               parent_source_handoff=True)
    run = Run(path, cfg)
    run.closed_routes = run.routes = routes
    return run


def test_planner_supplies_missing_owner_and_peer_keeps_original_source_on_restart(tmp_path):
    run = owner_repair_run(tmp_path)
    observed = run.run()
    assert observed["plan"] == CORRECTED
    revision, = [p for p in run.routes["ubuntu"].packets if p["payload"].get("plan_owner_revision")]
    child_packet, = run.routes["mac"].packets
    evidence = child_packet["payload"]["parent_source_evidence"]
    assert evidence == revision["payload"]["parent_source_evidence"]
    assert child_packet["payload"]["objective"] == "Check first"
    assert evidence["captures"][0]["sha256"] == sha256(run.routes["ubuntu"].raw).hexdigest()
    assert observed["planning_reads"]["attempt"] == evidence["plan_attempt"] != observed["plan_attempt"]
    restarted = owner_repair_run(tmp_path)
    assert restarted.run() == observed
    assert not any(route.packets for route in restarted.routes.values())


@pytest.mark.parametrize("revised,reason,detail", [
    (ORIGINAL, "plan_owner_revision_invalid", "owner_missing"),
    ({"assignments": [{"owner": "ubuntu", "objective": "Check first"}], "rationale": "Investigate"},
     "plan_owner_revision_invalid", "wrong_peer"),
    ({"assignments": [{"owner": "mac", "objective": "Something else"}], "rationale": "Changed"},
     "plan_owner_revision_invalid", "objective_changed"),
    ({"assignments": [], "rationale": "Stop"}, "plan_owner_revision_invalid", "assignment_count_changed"),
    ("worker-failed", "plan_owner_revision_failed", "native_format_failure"),
])
def test_invalid_native_correction_preserves_two_receipts_and_never_dispatches(tmp_path, revised, reason, detail):
    run = owner_repair_run(tmp_path, revised)
    with pytest.raises(Rejected, match=reason):
        run.run()
    from private_plan_owner_repair import verified_failure
    fact = verified_failure(run)
    assert fact["reason"] == reason and fact["detail"] == detail
    for which in ("original", "revision"):
        assert (tmp_path/"receipts"/(digest(fact[which+"_attempt"])+".json")).is_file()
    restarted = owner_repair_run(tmp_path, revised)
    with pytest.raises(Rejected, match=reason):
        restarted.run()
    assert verified_failure(restarted) == fact
    assert not any(route.packets for route in restarted.routes.values())
    assert not MissionLineage(run.kernel).children("group")


def test_frozen_one_slot_plan_has_verifiable_exhaustion_and_no_revision(tmp_path):
    run = owner_repair_run(tmp_path, slots=1)
    with pytest.raises(Rejected, match="plan_owner_revision_budget_exhausted"):
        run.run()
    from private_plan_owner_repair import verified_failure
    fact = verified_failure(run)
    assert fact["reason"] == "plan_owner_revision_budget_exhausted" and "revision_attempt" not in fact
    assert len(run.routes["ubuntu"].packets) == 1


@pytest.mark.parametrize("revised,valid", [(CORRECTED, True), (ORIGINAL, False)])
def test_readonly_report_preserves_original_and_only_names_admitted_plan(tmp_path, revised, valid):
    from private_mission_observation import report

    run = owner_repair_run(tmp_path, revised)
    (tmp_path/"contract.json").write_text(json.dumps(run.config))
    (tmp_path/"runner.lock").touch()
    if valid:
        run.run()
    else:
        with pytest.raises(Rejected, match="plan_owner_revision_invalid"):
            run.run()
    result = report(tmp_path)
    attempts = {a["role"]: a for a in result["attempts"]}
    if valid:
        assert result["planning"]["revision_of"] == attempts["plan"]["attempt_id"]
        assert result["planning"]["attempt_id"] == attempts["plan-owner-revision"]["attempt_id"]
        assert result["planning"]["public_reads"] == attempts["plan"]["native"]["public_reads"]
    else:
        assert result["planning"] is None
    assert not attempts["plan-owner-revision"]["native"]["public_reads"]


def test_receipt_change_cannot_turn_budget_exhaustion_into_a_verified_stop(tmp_path):
    from private_plan_owner_repair import verified_failure

    run = owner_repair_run(tmp_path, slots=1)
    with pytest.raises(Rejected, match="plan_owner_revision_budget_exhausted"):
        run.run()
    fact = verified_failure(run)
    path = tmp_path/"receipts"/(digest(fact["original_attempt"])+".json")
    receipt = json.loads(path.read_bytes())
    receipt["captures"] = []
    path.write_text(json.dumps(receipt))
    with pytest.raises(Rejected, match="plan_owner_revision_source_mismatch"):
        verified_failure(run)


@pytest.mark.parametrize("missing", [None, "", "  "])
def test_blank_owner_on_resume_allows_same_lead_to_fix_its_original_plan(tmp_path, missing):
    from private_source_first import fresh_discovery

    run = owner_repair_run(tmp_path)
    planner = run.routes["ubuntu"]
    planner.original = {**ORIGINAL, "assignments": [{"owner": missing, "objective": "Check first"}]}
    run.turn("group", "plan", "ubuntu", fresh_discovery(run.config, {"goal": run.config["goal"]}))
    assert run.run()["plan"] == CORRECTED


def test_uncertain_revision_remains_query_only_on_restart(tmp_path):
    import subprocess
    from private_plan_owner_repair import verified_failure

    run = owner_repair_run(tmp_path)
    planner = run.routes["ubuntu"]
    invoke = planner.invoke
    submitted = []
    def disappear(argv, **kwargs):
        if "input" in kwargs:
            pkt = json.loads(kwargs["input"])
            if pkt["payload"].get("plan_owner_revision"):
                if "--query-only" not in argv:
                    submitted.append(pkt["attempt"])
                raise subprocess.CalledProcessError(1, ["receipt_unavailable"])
        return invoke(argv, **kwargs)
    planner.invoke = disappear
    for _ in range(2):
        with pytest.raises(subprocess.CalledProcessError):
            run.run()
        assert verified_failure(run) is None
    assert len(submitted) == 1 and not run.routes["mac"].packets


def test_portfolio_audit_rechecks_original_source_receipt_after_repair(tmp_path):
    from private_mission_portfolio import audit

    run = owner_repair_run(tmp_path)
    (tmp_path/"contract.json").write_text(json.dumps(run.config))
    (tmp_path/"runner.lock").touch()
    observed = run.run()
    assert audit(tmp_path)["children"][0]["objective"] == "Check first"
    path = tmp_path/"receipts"/(digest(observed["planning_reads"]["attempt"])+".json")
    receipt = json.loads(path.read_bytes())
    receipt["captures"] = []
    path.write_text(json.dumps(receipt))
    with pytest.raises(Rejected, match="plan_owner_revision_source_mismatch"):
        audit(tmp_path)
