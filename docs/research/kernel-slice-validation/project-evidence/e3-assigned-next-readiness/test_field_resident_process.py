"""Check authenticated loopback process observations before using bearer roles."""

from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from hashlib import sha256
import hmac
from io import BytesIO
import json
import os
from pathlib import Path
import plistlib
import runpy
from subprocess import CompletedProcess
import sys
from types import SimpleNamespace

import pytest

from field_admission import _canonical
from field_resident_observer import ResidentProcess
from test_field_resident_cutover import _json_ref, _ref, scenario
from test_field_resident_observer import _ports, station


@pytest.fixture
def control(tmp_path):
    tokens = {"mac": "isolated-owner-role-mac" * 2, "ubuntu": "isolated-peer-role-ubuntu" * 2}
    port = 32123
    config = tmp_path / "controller.json"
    config.write_bytes(_canonical({"lead": "mac", "port": port,
        "nodes": {role: {"token": token} for role, token in tokens.items()}}))
    config.chmod(0o400)
    ref = config, sha256(config.read_bytes()).hexdigest()
    past = datetime.now(UTC) - timedelta(minutes=1)
    process = ResidentProcess(checked_at_utc=past, pid=789, boot_id="isolated-boot",
        started_at_utc=past, listener_pid=789, listener_port=port, package="/tmp/isolated-release",
        release="a" * 64, database="/tmp/isolated-ledger", database_device=1, database_inode=222,
        policy_sha256="b" * 64, controller_roster_sha256="c" * 64, default_template_sha256="d" * 64)
    return ref, tokens, process


def _signed(token, domain, content):
    return hmac.digest(token.encode(), domain + _canonical(content), "sha256").hex()


def _http(control, scenario, attempts):
    _, tokens, process = control

    def open_http(request, *, timeout):
        assert timeout > 0
        assert request.get_full_url() == f"http://127.0.0.1:{process.listener_port}/v1/resident-witness"
        assert request.get_header("Authorization") is None
        body = json.loads(request.data)
        role, challenge = body["role"], body["challenge"]
        assert len(challenge) == 64 and challenge not in [entry[1] for entry in attempts]
        attempts.append((role, challenge))
        key = tokens[role]
        assert body["proof"] == _signed(key, b"hermes-resident-witness-request-v1\x00", [role, challenge])
        answer = dict(asdict(process), role=role, challenge=challenge,
                      started_at_utc=process.started_at_utc.isoformat(),
                      checked_at_utc=datetime.now(UTC).isoformat())
        if scenario == "stale":
            answer["checked_at_utc"] = process.started_at_utc.isoformat()
        if scenario == "wrong-pid":
            answer["pid"] = answer["listener_pid"] = 1234
        if scenario == "role-mismatch":
            answer["database_inode"] += role == "ubuntu"
        if scenario == "foreign-field":
            answer["params"] = {}
        if scenario == "replayed-challenge":
            answer["challenge"] = "e" * 64
        answer["proof"] = _signed(key, b"hermes-resident-witness-response-v1\x00", answer)
        if scenario == "unsigned":
            answer["proof"] = "0" * 64
        response = BytesIO(json.dumps(answer).encode())
        response.status = 200
        response.geturl = lambda: request.get_full_url()
        return response
    return open_http


def test_owner_witness_requires_both_roles_and_keeps_credentials_local(control):
    from field_resident_process import bind_owner_process

    ref, _, process = control
    attempts, pids = [], []

    def registered():
        pids.append(True)
        return process.pid

    result = bind_owner_process(ref, registered_pid=registered, open_http=_http(control, None, attempts))()
    assert result.pid == result.listener_pid == process.pid
    assert result.database_inode == process.database_inode
    assert [role for role, _ in attempts] == ["mac", "ubuntu"] and len(pids) == 2


@pytest.mark.parametrize("scenario", [
    "stale", "wrong-pid", "role-mismatch", "foreign-field", "replayed-challenge", "unsigned", "changed-pid",
])
def test_owner_witness_rejects_unbound_process(control, scenario):
    from field_resident_process import bind_owner_process

    ref, _, process = control
    pids = iter((process.pid, 1234 if scenario == "changed-pid" else process.pid))
    observer = bind_owner_process(ref, registered_pid=lambda: next(pids),
                                  open_http=_http(control, scenario, []))
    with pytest.raises(ValueError, match="resident witness"):
        observer()


@pytest.mark.parametrize("altered", [None, "controller_roster_sha256", "policy_sha256", "default_template_sha256"])
def test_registered_owner_also_binds_the_loaded_settings(scenario, control, monkeypatch, altered):
    from field_resident_process import bind_registered_owner_process
    from field_resident_cutover import _plan, _target

    plan, live = _plan(scenario.manifest, scenario.approval)
    target = _target(plan["targets"]["candidate"], plan["config"][0], live)
    _, _, process = control
    facts = dict(asdict(process), package=str(target.package.parent), release=target.release,
                 database=plan["store"]["path"], database_device=plan["store"]["device"],
                 database_inode=plan["store"]["inode"], controller_roster_sha256=plan["config"][1],
                 policy_sha256=sha256(_canonical(target.policy)).hexdigest(),
                 default_template_sha256=target.template_sha256)
    if altered:
        facts[altered] = "e" * 64
    result = ResidentProcess(**facts)
    monkeypatch.setattr("field_resident_process.bind_owner_process", lambda *_args, **_kwargs: lambda: result)
    observe = bind_registered_owner_process(scenario.manifest, approval=scenario.approval)
    if altered:
        with pytest.raises(ValueError, match="loaded settings"):
            observe()
    else:
        assert observe() == result


def test_installed_observer_composes_registration_witness_and_original_ledger(station, tmp_path):
    from field_resident_process import bind_installed_resident_observer

    _, ports, process, outbox_calls = _ports(station)
    cfg = json.loads(station.configuration[0].read_bytes())
    station.template[0].chmod(0o400)
    live = tmp_path / "private-candidate.plist"
    command = [sys.executable, "-B", str(station.package / "private_feishu_service.py"), "--config",
               str(station.configuration[0]), "--private-config", str(station.policy[0]), "serve"]
    plist = _ref(live, plistlib.dumps({"Label": live.stem, "ProgramArguments": command,
                                     "EnvironmentVariables": {"PYTHONPATH": str(station.package)}}))
    scope = _json_ref(tmp_path / "scope.json", {"schema": "hermes-e3-rollback-field-scope-v1",
        "field_plan_sha256": station.plan_sha256, "windows": {"A": "private-field-A", "B": "private-field-B"}})
    identity = {"path": str(station.database), "device": process.database_device, "inode": process.database_inode}
    refs = {"policy": (str(station.policy[0]), station.policy[1]),
            "template": (str(station.template[0]), station.template[1])}
    cutover = _json_ref(tmp_path / "cutover.json", {"schema": "hermes-e3-resident-cutover-v1", "live_plist": str(live),
        "store": identity, "field_scope": scope, "config": (str(station.configuration[0]), station.configuration[1]),
        "recover_original": False, "targets": {"candidate": dict(refs, release=station.release, plist=plist)}})
    approval = _json_ref(tmp_path / "approval.json", {"approved": True, "operation": "switch_e3_resident_controller",
        "plan_sha256": cutover[1]})
    witness_calls = []
    request = _http((None, {role: item["token"] for role, item in cfg["nodes"].items()}, process), None, witness_calls)

    def open_http(http, **kwargs):
        if http.full_url.endswith("/v1/resident-witness"):
            return request(http, **kwargs)
        return ports["open_http"](http, **kwargs)

    def query(service):
        assert service == f"gui/{os.getuid()}/{live.stem}"
        args = "\n".join("    " + argument for argument in command)
        output = (f"state = running\npath = {live}\npid = {process.pid}\narguments = {{\n{args}\n}}\n"
                  f"environment = {{\n    PYTHONPATH => {station.package}\n}}\n")
        return CompletedProcess([], 0, output, "")

    resident, read = bind_installed_resident_observer(cutover, approval=approval, scratch=station.scratch,
                                                     plan_sha256=station.plan_sha256, query_launchd=query,
                                                     open_http=open_http)
    observed = read()
    assert resident == ports["resident"] and observed["database_identity"] == identity
    assert observed["unacknowledged_projections"] == 1 and outbox_calls == ["mac", "ubuntu"]
    assert [role for role, _ in witness_calls] == ["mac", "ubuntu"] * 3


@pytest.mark.platforms("macos", "linux")
def test_owner_client_reads_the_normal_frozen_service_listener(tmp_path, monkeypatch):
    from field_resident_process import bind_owner_process
    from field_resident_release import KIT, RESIDENT_OVERLAY, seal_resident_release

    integration = Path(__file__).resolve().parents[2] / "integration"
    monkeypatch.syspath_prepend(str(integration))
    from test_private_resident_witness import _running

    overlays = {name: (integration / name, sha256((integration / name).read_bytes()).hexdigest())
                for name in RESIDENT_OVERLAY}
    archive = tmp_path / "sealed"
    receipt = seal_resident_release(archive, overlays)
    rebuilt = tmp_path / "rebuilt"
    runpy.run_path(str(KIT / "rebuild.py"))["build"](
        SimpleNamespace(source=archive, release=receipt["release"], output=rebuilt),
    )
    package = rebuilt / receipt["release"]
    folders = [package, *(item for item in package.rglob("*") if item.is_dir())]
    for member in package.rglob("*"):
        member.chmod(0o500 if member.is_dir() else 0o400)
    package.chmod(0o500)
    try:
        with _running(tmp_path, package, opt_in=True) as inputs:
            child, config, _, config_pin = inputs
            observe = bind_owner_process((tmp_path / "bridge.json", config_pin), registered_pid=lambda: child.pid)
            facts = observe()
            database = Path(config["database"])
            assert facts.pid == child.pid and facts.release == receipt["release"] and facts.package == str(package)
            assert facts.database_inode == database.stat().st_ino and facts.database_device == database.stat().st_dev
    finally:
        for folder in folders:
            folder.chmod(0o700)
