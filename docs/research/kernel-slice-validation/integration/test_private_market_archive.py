import json
from hashlib import sha256
from unittest.mock import patch

import pytest

from collab_runtime.store import digest
from private_mission import packet_of, store
from private_mission_transport import Route
from test_private_parent_sources import campaign


def concluded_market(state):
    run, planner, _, attempt = campaign(state)
    run.run()
    run.config["nodes"] = {k: v.config for k, v in run.routes.items()}
    store(state / "contract.json", run.config)
    (state / "runner.lock").touch()
    for p in (state / "receipts").glob("*.json"):
        receipt = json.loads(p.read_bytes())
        admitted = run.kernel.attempt(receipt["attempt"])
        mode = "closed" if admitted.step == "summary" else "public_research"
        receipt.update(mode=mode, fingerprint=digest([packet_of(admitted), mode]))
        for cap in receipt["captures"]:
            if cap.get("sha256"):
                cap["path"] = "/state/" + digest([admitted.mission, admitted.attempt_id]) + "/captures/" + cap["sha256"]
        store(p, receipt)
    return planner, attempt


def test_rearchive_validates_each_local_blob_without_accessing_worker(tmp_path):
    import private_market_lead
    planner, _ = concluded_market(tmp_path)
    with patch.object(Route, "capture", return_value=planner.raw) as reader:
        entries = private_market_lead.archive_observation(tmp_path)
    assert reader.call_count == 1
    assert [row["status"] for row in entries] == [200, 403]
    assert entries[0]["sha256"] == sha256(planner.raw).hexdigest()
    with patch.object(Route, "capture", side_effect=AssertionError("unexpected refetch")):
        assert private_market_lead.archive_observation(tmp_path) == entries
        (tmp_path / entries[0]["local_artifact"]).write_bytes(b"altered archive")
        with pytest.raises(ValueError, match="archived market bytes mismatch"):
            private_market_lead.archive_observation(tmp_path)


def test_wrong_native_input_blocks_archive_before_byte_read(tmp_path):
    import private_market_lead
    _, attempt = concluded_market(tmp_path)
    path = tmp_path / "receipts" / (digest(attempt.attempt_id) + ".json")
    receipt = json.loads(path.read_bytes())
    store(path, dict(receipt, payload_hash="altered"))
    with patch.object(Route, "capture", side_effect=AssertionError("unexpected byte transfer")):
        with pytest.raises(ValueError):
            private_market_lead.archive_observation(tmp_path)
