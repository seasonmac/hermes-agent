"""Exercise one complete observation tick with the archive writer and two node producers."""

from hashlib import sha256
import json

import pytest

from observability import audit
from test_observability_capture import archive, capture, samples


@pytest.mark.parametrize("mode", ["complete_pair", "wrong_plan", "wrong_scope", "lost_node"])
def test_tick_observes_both_frozen_nodes_or_leaves_archive_unchanged(archive, mode):
    from observability_tick import capture_tick

    manifest, reference = archive
    root, pin = manifest.parent, reference["sha256"]
    plan = json.loads((root / reference["path"]).read_bytes())
    witness = samples(archive, 1, "72h")
    receipts = witness["receipts"]
    probes = []

    def bind(plan_path, expected, gate):
        assert (plan_path, expected, gate) == (root / reference["path"], pin, "72h")

        def read(node):
            probes.append(node)
            if mode == "lost_node" and node == "ubuntu":
                raise ValueError("node readback unavailable")
            return receipts[node]

        return read

    clock = iter((witness["started_at"], witness["as_of"]))
    kwargs = {"bind": bind, "clock": lambda: next(clock),
              "required_scope": "fixture" if mode == "wrong_scope" else plan["scope"]}
    check_pin = sha256(b"different plan").hexdigest() if mode == "wrong_plan" else pin
    if mode != "complete_pair":
        errors = {"wrong_plan": "artifact digest mismatch", "wrong_scope": "outside the frozen observation plan",
                  "lost_node": "node readback unavailable"}
        with pytest.raises(ValueError, match=errors[mode]):
            capture_tick(manifest, root / reference["path"], check_pin, "72h", **kwargs)
        assert probes == (["mac", "ubuntu"] if mode == "lost_node" else [])
        assert not manifest.exists()
        return

    checkpoint = capture_tick(manifest, root / reference["path"], pin, "72h", **kwargs)
    data = json.loads(manifest.read_bytes())
    assert data["windows"][0]["checkpoints"] == [checkpoint]
    report = audit(data, root, as_of=witness["as_of"], expected_plan_sha256=pin)
    assert report["windows"][0]["checkpoint_count"] == 1
    assert report["field_duration_eligible_gates"] == []
    assert probes == ["mac", "ubuntu"]


@pytest.mark.parametrize("gate", ["72h", "7d"])
def test_closed_gate_and_unqualified_next_gate_do_not_bind_node_routes(archive, gate):
    from observability_tick import capture_tick

    manifest, reference = archive
    capture(archive, 0, terminal={"gate": "72h", "status": "terminated", "exit_reason": "operator stop"})
    before = manifest.read_bytes()
    when = samples(archive, 1, gate)["started_at"]

    def bind(*_):
        pytest.fail("a closed or not-yet-available gate must not access the node routes")

    with pytest.raises(ValueError, match="sealed terminal|previous gate"):
        capture_tick(manifest, manifest.parent / reference["path"], reference["sha256"], gate,
                     bind=bind, clock=lambda: when)
    assert manifest.read_bytes() == before
