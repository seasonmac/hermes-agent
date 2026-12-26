from hashlib import sha256
import json
from pathlib import Path

import pytest

from collab_runtime.store import digest
import private_fixed_sample
import private_snapshot_review as review
from private_parent_sources import collector_snapshot
from test_private_collector_input import snapshot


@pytest.fixture
def origin(tmp_path, monkeypatch):
    pointer = snapshot(tmp_path / "material")
    path = Path(pointer["index_path"])
    index = json.loads(path.read_bytes())
    channels = [{"url":url} for url in index["index_members"]]
    original = []
    for cap in index["captures"]:
        if cap["original_plan"]:
            cap.update(attempt="plan", native_turn="native-plan", receipt_sha256="1" * 64)
            blob = path.parent / cap["artifact"]
            original.append(dict(cap, ok=True, document=json.loads(blob.read_bytes())))
    path.write_text(json.dumps(index))
    pointer["index_sha256"] = sha256(path.read_bytes()).hexdigest()
    ref = dict(origin_mission="previous", contract_sha256=digest({"mission":"previous"}))
    monkeypatch.setattr(review, "previous_stop", lambda _: ref)
    monkeypatch.setattr(private_fixed_sample, "evidence_inputs",
                        lambda _: ({"mission":"previous"}, channels, original))
    cfg = dict(mission="new", public_sample_snapshot=pointer,
               snapshot_reassessment_v1=dict(ref, original_state=str(tmp_path / "previous")))
    return cfg, index, original


@pytest.mark.parametrize("substitution", [
    "none", "index_urls", "response_bytes", "receipt", "supplemental_index", "native_claim",
])
def test_fixed_sample_is_bound_to_original_ledger_indexes(origin, substitution):
    cfg, index, _ = origin
    pointer = cfg["public_sample_snapshot"]
    path = Path(pointer["index_path"])
    if substitution == "index_urls":
        renamed = {url:url.replace("fromdate=1&", "fromdate=2&") for url in index["index_members"]}
        index["index_members"] = {renamed[url]:ids for url,ids in index["index_members"].items()}
        for cap in index["captures"]:
            if cap["url"] in renamed:
                cap["url"] = cap["requested_url"] = renamed[cap["url"]]
    elif substitution == "response_bytes":
        cap = index["captures"][0]
        raw = (path.parent / cap["artifact"]).read_bytes() + b" "
        cap["sha256"] = sha256(raw).hexdigest()
        cap.update(artifact="captures/" + cap["sha256"], bytes=len(raw))
        (path.parent / cap["artifact"]).write_bytes(raw)
    elif substitution == "receipt":
        index["captures"][0]["receipt_sha256"] = "2" * 64
    elif substitution == "supplemental_index":
        index["captures"].append(dict(index["captures"][0], original_plan=False, provenance="deterministic_get"))
    elif substitution == "native_claim":
        index["native_claim_admitted"] = True
    path.write_text(json.dumps(index))
    pointer["index_sha256"] = sha256(path.read_bytes()).hexdigest()
    supplied = collector_snapshot(pointer)
    assert supplied["source_material_complete"]
    inputs = dict(collector_snapshot=supplied, worker_limits={})
    if substitution != "none":
        with pytest.raises(ValueError, match="original"):
            review.prepare(cfg, "plan", inputs)
    else:
        assert review.prepare(cfg, "plan", inputs)["collector_snapshot"] == supplied


def test_original_capture_drift_blocks_cold_resume_before_a_worker_call(tmp_path, origin):
    from private_mission import Run
    from private_mission_transport import identity
    from test_private_mission import RecordedGateway

    cfg, _, reads = origin
    cfg.update(lead="ubuntu", goal="Review this sample", planner_research=True, slots=4,
               nodes={"mac":{}, "ubuntu":{}})
    run = Run(tmp_path, cfg)
    route = run.routes["ubuntu"] = RecordedGateway("ubuntu")

    def stopped(packet, *, submit):
        native = "native-" + packet["attempt"]
        text = json.dumps({"assignments":[], "rationale":"Stop after reading."})
        return dict(identity(packet), status="completed", hostname="ubuntu", source_sha256="fixed-worker",
                    native_id=native, final_response=text, captures=[], turns=[dict(turn_id=native,response=text)])

    route.receipt = stopped
    run.turn("new", "plan", "ubuntu", dict(goal=cfg["goal"], worker_limits={}))
    reads[0]["receipt_sha256"] = "9" * 64
    resumed = Run(tmp_path, cfg)
    resumed.turn = lambda *a, **k: pytest.fail("invalid original evidence reached a worker")
    with pytest.raises(ValueError, match="original native archive"):
        resumed.run()
