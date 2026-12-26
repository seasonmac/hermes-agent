"""Exercise incremental archival and publication of O1 checkpoints."""

from datetime import UTC, datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
import stat

import pytest

from observability import audit


START = datetime.now(UTC).replace(microsecond=0) - timedelta(days=14)
NODES = {"mac": "1" * 64, "ubuntu": "2" * 64}
VERSIONS = {"mac": "mac-v1", "ubuntu": "ubuntu-v1"}
IDENTITY = {"mission": "o1-field", "contract_sha256": "a" * 64, "controller_sha256": "b" * 64}


@pytest.fixture
def archive(tmp_path):
    plan = dict(IDENTITY, schema="hermes-o1-observation-plan-v1", scope="field", node_versions=VERSIONS,
                node_identities=NODES, node_readback_receipts="hermes-o1-node-readback-v1",
                frozen_at=START.isoformat(), authorized_until=(START + timedelta(days=12)).isoformat(),
                maximum_gap_seconds={"72h": 86400, "7d": 86400})
    plan_path = tmp_path / "authorized-plan.json"
    plan_path.write_text(json.dumps(plan))
    plan_path.chmod(0o400)
    reference = {"path": plan_path.name, "sha256": sha256(plan_path.read_bytes()).hexdigest()}
    return tmp_path / "manifest.json", reference


def samples(archive, hour, gate, *, states=("healthy", "healthy")):
    _, plan = archive
    end = START + timedelta(hours=hour, seconds=2)
    receipts = {}
    for index, (node, state) in enumerate(zip(NODES, states, strict=True)):
        observed = end - timedelta(seconds=1 - index)
        body = dict(IDENTITY, schema="hermes-o1-node-readback-v1", scope="field", node=node, gate=gate,
                    authenticated=True, node_identity_sha256=NODES[node], node_version=VERSIONS[node],
                    observed_at=observed.isoformat(), observation_plan_sha256=plan["sha256"], service_state=state)
        receipts[node] = (json.dumps(body, indent=2) + "\n").encode()
    return {"plan_reference": plan, "expected_plan_sha256": plan["sha256"], "receipts": receipts,
            "started_at": end - timedelta(seconds=2), "as_of": end}


def read_ref(root, reference):
    data = (root / reference["path"]).read_bytes()
    assert sha256(data).hexdigest() == reference["sha256"]
    return data


def capture(archive, hour, gate="72h", *, terminal=None, states=("healthy", "healthy")):
    from observability_capture import capture_checkpoint

    return capture_checkpoint(archive[0], gate, terminal=terminal, **samples(archive, hour, gate, states=states))


def test_retains_exact_raw_pair_and_closes_only_the_ordered_covered_gate(archive):
    from observability_capture import capture_checkpoint

    target, plan = archive
    first = samples(archive, 0, "72h")
    reference = capture_checkpoint(target, "72h", **first)
    checkpoint = json.loads(read_ref(target.parent, reference))
    assert checkpoint["observed_at"] == first["as_of"].isoformat()
    assert checkpoint["capture_started_at"] == first["started_at"].isoformat()
    assert checkpoint["capture_ended_at"] == first["as_of"].isoformat()
    for node, witness in checkpoint["node_receipts"].items():
        assert read_ref(target.parent, witness) == first["receipts"][node]
        assert stat.S_IMODE((target.parent / witness["path"]).stat().st_mode) == 0o400
    assert set(checkpoint["node_receipts"]) == set(NODES)
    assert stat.S_IMODE((target.parent / reference["path"]).stat().st_mode) == 0o400
    before = target.read_bytes()
    assert capture_checkpoint(target, "72h", **first) == reference
    assert target.read_bytes() == before
    with pytest.raises(ValueError, match="previous gate"):
        capture(archive, 1, "7d")
    assert target.read_bytes() == before

    capture(archive, 24, states=("degraded", "healthy"))
    capture(archive, 48)
    terminal = {"gate": "72h", "status": "completed"}
    with pytest.raises(ValueError, match="duration"):
        capture(archive, 71, terminal=terminal)
    with pytest.raises(ValueError, match="healthy"):
        capture(archive, 72, terminal=terminal, states=("healthy", "degraded"))
    capture(archive, 72, terminal=terminal)
    capture(archive, 73, "7d")
    assert capture_checkpoint(target, "72h", **first) == reference
    manifest = json.loads(target.read_bytes())
    assert [row["gate"] for row in manifest["windows"]] == ["72h", "7d"]
    assert [len(row["checkpoints"]) for row in manifest["windows"]] == [4, 1]
    report = audit(manifest, target.parent, as_of=START + timedelta(days=4), expected_plan_sha256=plan["sha256"])
    assert report["field_duration_eligible_gates"] == ["72h"]


@pytest.mark.parametrize("damage", ["missing", "wrong_node", "identity", "version", "unauthenticated", "outside_tick",
                                     "outside_approval", "wrong_gate", "changed_plan", "missing_plan_protocol"])
def test_invalid_pair_or_plan_creates_no_checkpoint_or_manifest(archive, damage):
    from observability_capture import capture_checkpoint

    target, reference = archive
    arguments = samples(archive, 0, "72h")
    receipts = arguments["receipts"]
    ubuntu = json.loads(receipts["ubuntu"])
    if damage == "missing":
        receipts.pop("mac")
    elif damage == "outside_approval":
        arguments = samples(archive, 13 * 24, "72h")
    elif damage in {"changed_plan", "missing_plan_protocol"}:
        path = target.parent / reference["path"]
        plan = json.loads(path.read_bytes())
        plan.pop("node_readback_receipts")
        path.chmod(0o600)
        path.write_text(json.dumps(plan))
        if damage == "missing_plan_protocol":
            reference["sha256"] = sha256(path.read_bytes()).hexdigest()
            arguments = samples(archive, 0, "72h")
    else:
        key, value = {"wrong_node": ("node", "mac"), "identity": ("node_identity_sha256", NODES["mac"]),
                      "version": ("node_version", "other"), "unauthenticated": ("authenticated", False),
                      "outside_tick": ("observed_at", START.isoformat()), "wrong_gate": ("gate", "7d")}[damage]
        if damage == "outside_tick":
            arguments["started_at"] += timedelta(seconds=1)
        ubuntu[key] = value
        receipts["ubuntu"] = json.dumps(ubuntu).encode()
    with pytest.raises(ValueError):
        capture_checkpoint(target, "72h", **arguments)
    assert not target.exists() and not (target.parent / "checkpoints").exists()


def test_gap_and_termination_are_preserved_without_opening_later_gate(archive):
    target, plan = archive
    with pytest.raises(ValueError, match="previous gate"):
        capture(archive, 0, "7d")
    capture(archive, 0)
    capture(archive, 48)
    with pytest.raises(ValueError, match="cadence"):
        capture(archive, 72, terminal={"gate": "72h", "status": "completed"})
    terminal = {"gate": "72h", "status": "terminated", "exit_reason": "checkpoint continuity lost"}
    capture(archive, 50, terminal=terminal, states=("unavailable", "healthy"))
    with pytest.raises(ValueError, match="previous gate"):
        capture(archive, 51, "7d")
    report = audit(json.loads(target.read_bytes()), target.parent, as_of=START + timedelta(days=3),
                   expected_plan_sha256=plan["sha256"])
    assert report["windows"][0]["terminal_status"] == "terminated"
    assert report["windows"][0]["exit_reason"] == terminal["exit_reason"]
    assert report["field_duration_eligible_gates"] == []


def test_publish_failure_preserves_prior_manifest_and_retry_reuses_original_artifacts(archive, monkeypatch):
    import observability_capture as collector

    target, _ = archive
    capture(archive, 0)
    old = target.read_bytes()
    replace = collector.os.replace

    def deny_publish(source, destination):
        assert Path(destination) == target
        raise OSError("test interrupt at manifest publication")

    monkeypatch.setattr(collector.os, "replace", deny_publish)
    with pytest.raises(OSError, match="interrupt"):
        capture(archive, 24)
    assert target.read_bytes() == old
    retained = {path: path.stat().st_ino for path in (target.parent / "checkpoints").glob("*.json")}
    assert len(retained) == 2

    monkeypatch.setattr(collector.os, "replace", replace)
    capture(archive, 24)
    assert all(path.stat().st_ino == inode for path, inode in retained.items())
    assert len(json.loads(target.read_bytes())["windows"][0]["checkpoints"]) == 2


def test_changed_same_timestamp_and_reused_original_receipt_are_refused(archive):
    from observability_capture import capture_checkpoint

    target, _ = archive
    first = samples(archive, 0, "72h")
    capture_checkpoint(target, "72h", **first)
    before = target.read_bytes()
    changed = samples(archive, 0, "72h", states=("degraded", "healthy"))
    with pytest.raises(ValueError):
        capture_checkpoint(target, "72h", **changed)

    next_tick = samples(archive, 1, "72h")
    next_tick["started_at"] = first["started_at"]
    next_tick["receipts"]["mac"] = first["receipts"]["mac"]
    with pytest.raises(ValueError, match="already archived"):
        capture_checkpoint(target, "72h", **next_tick)
    assert target.read_bytes() == before


def test_duplicate_does_not_hide_corruption_elsewhere_in_the_manifest(archive):
    target, _ = archive
    capture(archive, 0)
    unrelated = capture(archive, 24)
    original = target.read_bytes()
    corrupt = target.parent / unrelated["path"]
    corrupt.chmod(0o600)
    corrupt.write_bytes(corrupt.read_bytes() + b" ")
    with pytest.raises(ValueError, match="digest mismatch"):
        capture(archive, 0)
    assert target.read_bytes() == original
