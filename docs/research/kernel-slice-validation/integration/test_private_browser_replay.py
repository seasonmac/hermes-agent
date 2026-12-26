from hashlib import sha256
import json
from pathlib import Path
import sys
from unittest.mock import patch

import pytest
import private_mission as mission
from test_private_mission import RecordedGateway, failed_browser


def setup_run(root):
    run = mission.Run(
        root,
        {
            "nodes": {"mac": {}, "ubuntu": {}},
            "slots": 8,
            "browser_python": sys.executable,
        },
    )
    run.routes = run.closed_routes = {n: RecordedGateway(n) for n in ("mac", "ubuntu")}
    return run


def test_cold_replay_uses_anchored_bytes_after_driver_upgrade(tmp_path):
    run = setup_run(tmp_path)
    entry = tmp_path / "driver.py"
    entry.write_bytes(b"# earlier controller driver")
    assignment = {"owner": "mac", "objective": "test the original candidate"}
    with (
        patch("private_browser_replay.ACTIVE", entry),
        patch.object(mission.subprocess, "run", side_effect=failed_browser),
    ):
        prior = run.project("anchored", assignment)
    assert prior["smoke"]["source_sha256"] == sha256(entry.read_bytes()).hexdigest()
    before = sum(submit for r in run.routes.values() for _, submit in r.calls)
    entry.write_bytes(b"# upgraded after original run")
    with (
        patch("private_browser_replay.ACTIVE", entry),
        patch.object(
            mission.subprocess, "run", side_effect=AssertionError("unexpected browser")
        ),
    ):
        assert run.project("anchored", assignment) == prior
    assert before == sum(submit for r in run.routes.values() for _, submit in r.calls)
    wrapper = Path(prior["smoke"]["receipt_path"]).parent.parent / "smoke.json"
    native = {
        k: v
        for k, v in prior["smoke"].items()
        if k not in ("receipt_path", "receipt_sha256")
    }
    raw = json.dumps({**native, "error": "forged"}).encode()
    fingerprint = sha256(raw).hexdigest()
    other = wrapper.parent / "browser" / (fingerprint + ".json")
    other.write_bytes(raw)
    wrapper.write_text(
        json.dumps(
            {
                **json.loads(raw),
                "receipt_path": str(other),
                "receipt_sha256": fingerprint,
            }
        )
    )
    with (
        pytest.raises(ValueError, match="browser evidence"),
        patch("private_browser_replay.ACTIVE", entry),
    ):
        run.project("anchored", assignment)


def test_known_repair_and_release_replay_with_archived_driver_only(tmp_path):
    from private_html_smoke import CHROME
    import private_browser_replay as replay
    from test_private_mission_repair import RepairGateway

    if not Path(CHROME).is_file():
        pytest.skip("requires local Chrome")
    entry = tmp_path / "driver.py"
    original = replay.ACTIVE.read_bytes()
    entry.write_bytes(original)
    run = setup_run(tmp_path)
    run.routes = run.closed_routes = {n: RepairGateway(n) for n in ("mac", "ubuntu")}
    task = {"owner": "mac", "objective": "Test a local counter"}
    with patch.object(replay, "ACTIVE", entry):
        prior = run.project("repaired", task)
        assert (
            prior["development_starts"] == 2
            and prior["release_acceptance"]["verdict"] == "PASS"
        )
        counts = [len(r.submitted) for r in run.routes.values()]
        entry.write_bytes(original + b"\n# Simulated new driver\n")
        with patch.object(
            mission.subprocess, "run", side_effect=AssertionError("unexpected browser")
        ):
            assert run.project("repaired", task) == prior
        assert [len(r.submitted) for r in run.routes.values()] == counts
        archived = tmp_path / "browser-drivers" / (sha256(original).hexdigest() + ".py")
        archived.write_bytes(b"modified executable")
        with pytest.raises(ValueError, match="digest mismatch"):
            run.project("repaired", task)


def test_removing_legacy_cache_does_not_turn_orphaned_evidence_into_new_execution(
    tmp_path,
):
    run = setup_run(tmp_path)
    run.kernel.bootstrap("legacy", "pair", ["mac", "ubuntu"], 8)
    aid = "test-build"
    parent = tmp_path / "artifacts" / "demo"
    browser = parent / "browser"
    browser.mkdir(parents=True)
    (browser / ("0" * 64 + ".json")).write_text("{}")
    import private_browser_replay as replay

    with pytest.raises(ValueError, match="legacy/unanchored"):
        replay.prepare(run, "legacy", {"attempt_id": aid}, parent / "index.html")
