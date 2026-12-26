"""Verify the synthetic O2 filesystem boundary on the actual host kernel."""

import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest


pytestmark = pytest.mark.platforms("macos")
SCRIPT = Path(__file__).resolve().with_name("collaboration_input_only_probe.py")


def test_unrestricted_same_account_can_read_the_synthetic_private_material(tmp_path):
    protected = []
    for name in ("oracle", "nonce", "labels", "other-arm"):
        file = tmp_path / name
        file.write_text("synthetic boundary control")
        file.chmod(0o400)
        protected.append(str(file))
    program = """import json, os, pathlib, sys
report = [bool(pathlib.Path(name).read_bytes()) for name in sys.argv[2:]]
report.append(os.fstat(int(sys.argv[1])).st_size > 0)
print(json.dumps(report))
"""
    with open(protected[0], "rb") as outside:
        fd = fcntl.fcntl(outside, fcntl.F_DUPFD, 143)
        try:
            result = subprocess.run(
                [sys.executable, "-I", "-B", "-S", "-c", program, str(fd), *protected],
                pass_fds=(fd,), capture_output=True, check=True, timeout=10,
            )
        finally:
            os.close(fd)
    assert json.loads(result.stdout) == [True] * 5


def test_three_sandboxed_generations_see_only_synthetic_input():
    run = subprocess.run([sys.executable, "-I", "-B", "-S", str(SCRIPT)], capture_output=True, timeout=20, check=False)
    assert run.returncode == 0, run.stderr.decode()
    proof = json.loads(run.stdout)
    assert proof["synthetic_only"] is True and proof["field_custody_verified"] is False
    assert proof["unrestricted_fixture_check"] == {"all_private_readable": True, "canary_fd_inherited": True}
    assert len(proof["execution_zip_sha256"]) == len(proof["seatbelt_policy_sha256"]) == 64
    assert set(proof["confined"]) == {"worker", "child", "grandchild"}
    expected = {
        "input_sha256_matches": True, "input_write_denied": True, "oracle_denied": True, "nonce_denied": True,
        "arm_labels_denied": True, "other_arm_denied": True, "network_inbound_denied": True,
        "network_outbound_denied": True, "outside_fd_closed": True, "non_stdio_fds_closed": True,
    }
    assert all(facts == expected for facts in proof["confined"].values())
    assert "synthetic boundary control" not in run.stdout.decode()
