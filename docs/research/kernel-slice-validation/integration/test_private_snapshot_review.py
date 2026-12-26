import json

import pytest

from native_mission_worker import RoundLimits
from private_parent_sources import collector_snapshot
from private_snapshot_review import cited_bytes, prepare
from test_private_collector_input import snapshot


@pytest.fixture
def verified_snapshot_origin(monkeypatch):
    monkeypatch.setattr("private_snapshot_review.verify_snapshot_origin", lambda config, snapshot: None)


def test_snapshot_proposal_cites_admitted_records_and_zero_read_budget(tmp_path, verified_snapshot_origin):
    pointer = snapshot(tmp_path/"sample")
    checked = collector_snapshot(pointer)
    cfg = dict(mission="new", public_sample_snapshot=pointer, snapshot_reassessment_v1={"origin_mission":"previous"})
    payload = prepare(cfg,"proposal",dict(parent_source_evidence={"collector_snapshot":checked},
                                          worker_limits={"final_shapes":[["stop_reason"]]}))
    urls = [s["url"] for s in checked["sources"] if "items" in s]
    with pytest.raises(ValueError, match="allowance"):
        RoundLimits(payload["worker_limits"],False).classify(json.dumps({"action":"read_public","urls":urls[:1]}),0,[])
    raw = cited_bytes(pointer,payload,urls[:1])
    assert json.loads(raw[urls[0]])["items"][0]["body"] == "Question 47."
    for forbidden in (next(iter(checked["index_members"])), urls[0].replace("/47?", "/12345?")):
        with pytest.raises(ValueError, match="exact question or answers"):
            cited_bytes(pointer,payload,[forbidden])


def test_snapshot_closure_cannot_use_partial_or_substituted_material(tmp_path):
    pointer = snapshot(tmp_path/"sample",incomplete=True)
    data = collector_snapshot(pointer)
    cfg = dict(mission="new",public_sample_snapshot=pointer,snapshot_reassessment_v1={"origin_mission":"previous"})
    with pytest.raises(ValueError,match="complete source snapshot"):
        prepare(cfg,"proposal",dict(parent_source_evidence={"collector_snapshot":data}))
    with pytest.raises(ValueError,match="differ"):
        cited_bytes(pointer,{"parent_source_evidence":{"collector_snapshot":{}}},[])


@pytest.mark.parametrize("restart", [False, True])
@pytest.mark.parametrize("owners,reason", [
    (["ubuntu"], "fixed_sample_peer_required"),
    (["ubuntu", "mac"], "one_fixed_sample_candidate_only"),
])
def test_invalid_snapshot_assignment_never_registers_a_child(tmp_path, verified_snapshot_origin,
                                                            restart, owners, reason):
    from collab_runtime.store import Rejected
    from private_mission import Run
    from private_mission_lineage import MissionLineage
    from private_mission_transport import identity
    from private_source_first import fresh_discovery
    from test_private_mission import RecordedGateway

    state = tmp_path/"run"
    state.mkdir()
    prior = {"origin_mission": "previous"}
    config = dict(nodes={"mac": {}, "ubuntu": {}}, mission="review", lead="ubuntu", slots=5,
                  planner_research=True, public_request_channels=[{"url":"https://example.org/index"}],
                  goal="Investigate one request independently", public_sample_snapshot=snapshot(tmp_path/"material"),
                  snapshot_reassessment_v1={**prior, "original_state":str(tmp_path/"previous")})
    def controller():
        run = Run(state,config)
        route = run.routes["ubuntu"] = RecordedGateway("ubuntu")
        def receipt(packet, *, submit):
            native = "native-" + packet["attempt"]
            assert packet["payload"]["reassessment_origin"] == prior
            text = json.dumps({"rationale":"Investigate", "assignments":[{"owner":owner,"objective":"Check evidence"} for owner in owners]})
            return dict(identity(packet), status="completed", hostname="ubuntu", source_sha256="fixed-worker",
                        native_id=native, final_response=text, captures=[], turns=[{"turn_id":native,"response":text}])
        route.receipt = receipt
        run.project = lambda *a,**k:pytest.fail("invalid assignment reached a child")
        return run
    run = controller()
    if restart:
        run.turn("review","plan","ubuntu",fresh_discovery(config,{"goal":config["goal"]}))
        run = controller()
    with pytest.raises(Rejected,match=reason):
        run.run()
    assert MissionLineage(run.kernel).children("review") == []
    with run.kernel.store.transaction(write=False) as db:
        assert db.execute("SELECT count(*) FROM attempts WHERE mission != 'review'").fetchone()[0] == 0


def test_snapshot_zero_read_format_failure_cannot_enter_public_plan_repair(tmp_path, verified_snapshot_origin):
    from private_fresh_plan_repair import repair
    from private_mission import Run
    from private_mission_transport import NativeTurnFailed, identity
    from private_source_first import fresh_discovery
    from test_private_mission import RecordedGateway

    prior = {"origin_mission": "previous"}
    cfg = dict(mission="m", lead="mac", slots=3, nodes={"mac": {}, "ubuntu": {}}, goal="Assess",
               planner_research=True, public_request_channels=[{"url":"https://example.org/index"}],
               public_sample_snapshot=snapshot(tmp_path/"material"),
               snapshot_reassessment_v1={**prior, "original_state":str(tmp_path/"previous")})
    run = Run(tmp_path, cfg)
    route = run.routes["mac"] = RecordedGateway("mac")

    def failed(packet, **kwargs):
        assert packet["payload"]["worker_limits"]["max_reads"] == 0
        text = '{"rationale":"Inspect first"}'
        fault = "final object lacks required fields in the frozen response contract"
        native = "native-" + packet["attempt"]
        raise NativeTurnFailed(dict(identity(packet), status="failed", source_sha256="fixed-worker", hostname="mac",
                                    error="ValueError", detail="native response contract: "+fault,
                                    native_id=native, native_completed=True, captures=[],
                                    final_response=text, turns=[dict(turn_id=native,format_error=fault,response=text)]))

    route.receipt = route.query_terminal = failed
    with pytest.raises(NativeTurnFailed):
        run.turn("m","plan","mac",fresh_discovery(cfg,{"goal":cfg["goal"]}))
    with pytest.raises(ValueError, match="with captured records"):
        repair(run)
    with run.kernel.store.transaction(write=False) as db:
        assert [tuple(r) for r in db.execute("SELECT step,state FROM attempts")] == [("plan","failed")]
