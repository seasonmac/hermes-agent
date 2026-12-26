"""An accepted fixture bundle must reach the ordinary Gateway model request."""

import json
import os
from pathlib import Path
from shutil import copy2
import subprocess
import sys

import pytest


PROBE = Path(__file__).with_name("receiver_native_probe.py").resolve()
REPO = PROBE.parents[3]


def _clean_checkout(stage):
    tracked = subprocess.check_output(["git", "ls-files", "-z"], cwd=REPO).split(b"\0")
    paths = {Path(os.fsdecode(line)) for line in tracked if line}
    paths.update(Path(name) for name in (
        "gateway/session_admission_lookup.py",
        "docs/research/kernel-slice-validation/integration/hermes_kernel.py",
    ))
    paths.update(path.relative_to(REPO) for path in PROBE.parent.glob("*.py"))
    paths.update(path.relative_to(REPO) for path in (PROBE.parent / "fixture").glob("*.json"))
    for path in sorted(paths):
        source = REPO / path
        if path.name == ".env" or source.is_symlink() or not source.is_file():
            continue
        output = stage / path
        output.parent.mkdir(parents=True, exist_ok=True)
        copy2(source, output)
    return stage / PROBE.relative_to(REPO)


def test_checkout_dotenv_prevents_the_probe_from_starting(tmp_path):
    probe = _clean_checkout(tmp_path)
    dotenv = tmp_path / ".env"
    dotenv.write_text("# inert test marker\n")
    completed = subprocess.run([sys.executable, "-B", str(probe), "--runtime", str(tmp_path / "missing")],
                               capture_output=True, text=True, timeout=20)
    assert completed.returncode == 2 and "checkout .env is present" in completed.stderr, completed.stderr
    dotenv.unlink()
    optimized = subprocess.run([sys.executable, "-O", str(probe), "--runtime", str(tmp_path / "missing")],
                               capture_output=True, text=True, timeout=20)
    assert optimized.returncode == 2 and "requires assertions" in optimized.stderr, optimized.stderr


def test_native_load_keeps_the_accepted_binding_through_withdrawal(tmp_path):
    runtime = Path(os.environ.get("COLLAB_RUNTIME_CHECKOUT", PROBE.parents[4] / "collaboration-runtime"))
    if not (runtime / "src/collab_runtime/kernel.py").is_file():
        pytest.skip("the independent runtime checkout is required")

    completed = subprocess.run(
        [sys.executable, "-B", str(_clean_checkout(tmp_path)), "--runtime", str(runtime)],
        capture_output=True, text=True, timeout=180,
    )
    assert completed.returncode == 0, completed.stderr
    report = json.loads(completed.stdout)
    assert report["scope"] == "isolated_local_gateway_synthetic_receiver"
    assert report["receiver_decisions"] == ["adopted", "withdrawn"]
    assert report["withdrawn_requests"] == {"receiver": "receiver candidate withdrawn", "gateway": "unknown_skill"}
    assert report["exact_create_retry_kept_session"] is True
    assert report["original_finished_after_withdrawal"] is True
    assert report["loopback_requests"] == 3
    assert report["recovery_submissions"] == report["paid_model_calls"] == 0
    assert report["profile_dotenv_verified"] is True
    assert report["old_session_direct_submit_bypasses_managed_binding"] is True
    old, new = (report["bindings"][role] for role in ("in-flight", "new"))
    assert old["version"] == "2.0.0" and new["version"] == "1.0.0"
    assert old["policy_fields"] == {"check_basis": True, "min_sources": 1}
    assert new["policy_fields"] == {"check_basis": False, "min_sources": 1}
    for field in ("bundle_sha256", "skill_sha256", "native_policy_sha256", "rendered_sha256", "native_session_sha256"):
        assert len(old[field]) == len(new[field]) == 64
        assert old[field] != new[field]
    assert old["rendered_sha256"] == report["post_withdrawal_old_session_rendered_sha256"]
    assert old["stable_prompt_sha256"] == new["stable_prompt_sha256"]
    assert old["tool_count"] == new["tool_count"] == 0
    for binding in (old, new):
        assert binding["native_terminal_reread"] is True and binding["measured_tokens"] == 15
        assert binding["billed_cost"] is None
        assert len(binding["native_input_id_sha256"]) == 64
        assert len(binding["native_input_sha256"]) == 64
        assert binding["native_input_sha256"] != binding["logical_input_sha256"]
