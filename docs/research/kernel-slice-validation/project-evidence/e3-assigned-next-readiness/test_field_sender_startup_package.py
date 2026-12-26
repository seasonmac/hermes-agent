import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

import field_sender_startup_package as package
from gateway.restart import GATEWAY_FATAL_CONFIG_EXIT_CODE


REPO = Path(__file__).resolve().parents[5]
SOURCES = Path(__file__).resolve().parent
PRIVATE_MEMBERS = {
    "activate_controller.py", "field_admission.py", "field_legacy_cutover_guard.py",
    "field_legacy_reconciliation.py", "field_loaded_sender.py", "field_native_start.py",
    "field_resident_stage.py", "field_score.py", "field_sender_startup_observer.py",
    "field_ubuntu_activation.py", "field_ubuntu_rollout.py", "field_ubuntu_stage.py",
    "field_ubuntu_systemd.py", "prepare_activation.py",
}


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _build(tmp_path, name="package", sources=SOURCES, pins=None, repo=REPO):
    if pins is None:
        pins = {member: _sha((SOURCES / member).read_bytes()) for member in PRIVATE_MEMBERS}
    return package.build_startup_package(
        tmp_path / name, sources=sources, source_pins=pins, runtime_repo=repo,
        python=Path(sys.executable), approval_reference=tmp_path / "approvals" / "selection.json",
        owner_uid=os.getuid(),
    )


def test_deterministic_exact_package_with_independent_verification(tmp_path):
    first = _build(tmp_path, "first")
    second = _build(tmp_path, "second")
    expected_members = PRIVATE_MEMBERS | {"manifest.json", "hermes"}
    for member in expected_members:
        assert (first.directory / member).read_bytes() == (second.directory / member).read_bytes()
        assert (first.directory / member).stat().st_mode & 0o777 == 0o400
    assert {entry.name for entry in first.directory.iterdir()} == expected_members
    assert first.directory.stat().st_mode & 0o777 == 0o500
    assert first.manifest_sha256 == second.manifest_sha256
    assert first.manifest_sha256 == _sha((first.directory / "manifest.json").read_bytes())
    before = {path.name: path.stat().st_mtime_ns for path in first.directory.iterdir()}
    verified = package.verify_startup_package(first.directory, first.manifest_sha256, owner_uid=os.getuid())
    assert verified == first
    assert verified.launch_argv == (sys.executable, "-I", "-B", str(first.directory / "hermes"), "gateway", "run")
    assert before == {path.name: path.stat().st_mtime_ns for path in first.directory.iterdir()}


def test_build_demands_all_independently_pinned_sources_before_writing(tmp_path):
    pins = {member: _sha((SOURCES / member).read_bytes()) for member in PRIVATE_MEMBERS}
    pins["field_ubuntu_systemd.py"] = "0" * 64
    with pytest.raises(ValueError, match="field_ubuntu_systemd.py"):
        _build(tmp_path, pins=pins)
    assert not (tmp_path / "package").exists()
    pins.pop("field_ubuntu_systemd.py")
    with pytest.raises(ValueError, match="source pins"):
        _build(tmp_path, pins=pins)
    assert not (tmp_path / "package").exists()


@pytest.mark.parametrize("member", ["manifest.json", "hermes", "field_ubuntu_systemd.py"])
def test_verify_rejects_same_size_edits(tmp_path, member):
    built = _build(tmp_path)
    path = built.directory / member
    data = path.read_bytes()
    path.chmod(0o600)
    path.write_bytes(bytes([data[0] ^ 1]) + data[1:])
    path.chmod(0o400)
    with pytest.raises(ValueError, match="differs"):
        package.verify_startup_package(built.directory, built.manifest_sha256, owner_uid=os.getuid())


def test_verify_rejects_extra_members_and_same_content_symlinks(tmp_path):
    built = _build(tmp_path)
    directory = built.directory
    directory.chmod(0o700)
    (directory / "extra").touch()
    directory.chmod(0o500)
    with pytest.raises(ValueError, match="members"):
        package.verify_startup_package(directory, built.manifest_sha256, owner_uid=os.getuid())
    directory.chmod(0o700)
    (directory / "extra").unlink()
    member = directory / "field_ubuntu_systemd.py"
    member.unlink()
    member.symlink_to(SOURCES / member.name)
    directory.chmod(0o500)
    with pytest.raises(ValueError, match="private regular file"):
        package.verify_startup_package(directory, built.manifest_sha256, owner_uid=os.getuid())


def test_cli_verify_uses_external_pin_and_deployment_uid_is_separate(tmp_path):
    result = package.build_startup_package(
        tmp_path / "package", sources=SOURCES,
        source_pins={name: _sha((SOURCES / name).read_bytes()) for name in PRIVATE_MEMBERS},
        runtime_repo=REPO, python=Path(sys.executable),
        approval_reference=tmp_path / "approvals" / "selection.json",
        owner_uid=os.getuid() + 1,
    )
    command = [sys.executable, "-I", "-B", package.__file__, "verify", str(result.directory), "--manifest-sha256"]
    verified = subprocess.run([*command, result.manifest_sha256], capture_output=True, text=True, check=True)
    assert json.loads(verified.stdout) == {
        "schema": package.SCHEMA, "manifest_sha256": result.manifest_sha256,
        "launch_argv": list(result.launch_argv), "runtime_uid": os.getuid() + 1,
    }
    refused = subprocess.run([*command, "0" * 64], capture_output=True, text=True)
    assert refused.returncode and "independent pin" in refused.stderr
    refused_launch = subprocess.run(result.launch_argv, capture_output=True, text=True)
    assert refused_launch.returncode == GATEWAY_FATAL_CONFIG_EXIT_CODE
    assert "UID or exact interpreter argv" in refused_launch.stderr


def test_launcher_validates_package_and_allows_only_stock_gateway_run_argv(tmp_path):
    runtime = tmp_path / "installed"
    runtime.mkdir()
    # Load the actual startup guard and stock identity predicate. Stop at CLI service setup.
    (runtime / "hermes_bootstrap.py").write_text(
        "import os, sys\n"
        "from pathlib import Path\n"
        "case = os.environ.get('E3_PACKAGE_FIXTURE')\n"
        "if case == 'bootstrap':\n"
        "    raise SystemExit(1)\n"
        f"sys.path.insert(0, {str(REPO)!r})\n"
        f"os.environ['HERMES_HOME'] = {str(tmp_path)!r}\n"
        "from gateway.status import looks_like_gateway_command_line, _read_process_cmdline\n"
        "from field_sender_startup_observer import approved_sender_startup\n"
        "import field_sender_startup_observer\n"
        "from contextlib import contextmanager\n"
        "@contextmanager\n"
        "def approved_boundary(reference):\n"
        "    assert looks_like_gateway_command_line(_read_process_cmdline(os.getpid()))\n"
        "    assert Path(reference[0]).name == 'real-grant.json'\n"
        "    assert reference[1] == 'a' * 64\n"
        "    if case == 'registration':\n"
        "        raise RuntimeError('static observer registration refused')\n"
        "    yield\n"
        "if case != 'real-approval':\n"
        "    field_sender_startup_observer.approved_sender_startup = approved_boundary\n"
        "import hermes_cli.main\n"
        "def main():\n"
        "    if case == 'result':\n"
        "        return 23\n"
        "    if case == 'exit':\n"
        "        raise SystemExit(27)\n"
        "    if case == 'runtime':\n"
        "        raise ValueError('normal Gateway failure')\n"
        "    print('stock gateway CLI boundary')\n"
        "hermes_cli.main.main = main\n"
    )
    approvals = tmp_path / "approvals"
    approvals.mkdir(mode=0o700)
    pointer = approvals / "selection.json"
    pointer.write_text(json.dumps({"approval_path": str(approvals / "real-grant.json"), "approval_sha256": "a" * 64}))
    pointer.chmod(0o400)
    built = _build(tmp_path, repo=runtime)
    status = subprocess.run([*built.launch_argv[:-1], "stop"], capture_output=True, text=True)
    assert status.returncode == GATEWAY_FATAL_CONFIG_EXIT_CODE and "gateway run" in status.stderr
    allowed = subprocess.run(built.launch_argv, capture_output=True, text=True)
    assert allowed.returncode == 0, allowed.stderr
    assert allowed.stdout == "stock gateway CLI boundary\n"
    for case, code, message in (
        ("bootstrap", GATEWAY_FATAL_CONFIG_EXIT_CODE, "SystemExit"),
        ("real-approval", GATEWAY_FATAL_CONFIG_EXIT_CODE, "approval"),
        ("registration", GATEWAY_FATAL_CONFIG_EXIT_CODE, "static observer registration refused"),
        ("result", 23, ""), ("exit", 27, ""), ("runtime", 1, "Traceback"),
    ):
        outcome = subprocess.run(built.launch_argv, env={**os.environ, "E3_PACKAGE_FIXTURE": case},
                                 capture_output=True, text=True)
        assert outcome.returncode == code and message in outcome.stderr, (case, outcome.stderr)
        assert not outcome.stdout
    pointer.unlink()
    denied = subprocess.run(built.launch_argv, capture_output=True, text=True)
    assert denied.returncode == GATEWAY_FATAL_CONFIG_EXIT_CODE and "approval" in denied.stderr
    assert not denied.stdout

    # Even if a rewritten manifest describes a replacement source, the gateway launcher
    # checks against its own embedded inventory digest before importing any private source.
    source = built.directory / "field_ubuntu_systemd.py"
    manifest = built.directory / "manifest.json"
    raw = source.read_bytes().replace(b"import", b"Import", 1)
    envelope = json.loads(manifest.read_bytes())
    envelope["inventory"]["sources"][source.name]["sha256"] = _sha(raw)
    for path, new in ((source, raw), (manifest, package._canonical(envelope))):
        path.chmod(0o600)
        path.write_bytes(new)
        path.chmod(0o400)
    refused = subprocess.run(built.launch_argv, capture_output=True, text=True)
    assert refused.returncode == GATEWAY_FATAL_CONFIG_EXIT_CODE
    assert "inventory differs from its launcher pin" in refused.stderr
