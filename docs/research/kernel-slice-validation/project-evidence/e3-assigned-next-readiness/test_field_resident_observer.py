"""Read an isolated resident ledger and authenticate both loops without dispatch."""

from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta, timezone
import io
import json
from pathlib import Path
import runpy
import sqlite3
from types import SimpleNamespace

import pytest


@pytest.fixture
def station(tmp_path, monkeypatch):
    integration = Path(__file__).resolve().parents[2] / "integration"
    runtime = Path(__file__).resolve().parents[6] / "collaboration-runtime" / "src"
    monkeypatch.syspath_prepend(str(integration))
    monkeypatch.syspath_prepend(str(runtime))
    from field_admission import _canonical, _sha
    from prepare_activation import KIT
    from private_feishu_service import PrivateBridge
    from test_private_feishu_service import setup

    def put(path, value):
        raw = value if isinstance(value, bytes) else _canonical(value)
        path.write_bytes(raw)
        path.chmod(0o400)
        return path, _sha(raw)

    config, policy = setup(tmp_path)
    config["port"] = 19403
    bridge = PrivateBridge(config, policy)
    database = Path(config["database"])
    database.chmod(0o600)
    # An actual pending projection distinguishes the two authenticated roles.
    bridge.prepare_start("private-unrelated", "Find the original evidence.")
    package = tmp_path / "candidate"
    package.mkdir(mode=0o700)
    sources = ("private_feishu_service.py", "private_field_admission.py", "private_group_selector.py")
    frozen = {source: (integration / source).read_bytes() for source in sources}
    for source, raw in frozen.items():
        put(package / source, raw)
    package.chmod(0o500)
    release = runpy.run_path(str(KIT / "rebuild.py"))["tree_digest"](frozen)
    configuration = put(tmp_path / "controller.json", config)
    private_policy = put(tmp_path / "policy.json", json.dumps(policy, indent=2).encode())
    template = Path(policy["template"])
    template = (template, _sha(template.read_bytes()))
    scratch = tmp_path / "prepared"
    scratch.mkdir(mode=0o700)
    indexes = scratch / "sealed-indexes"
    indexes.mkdir(mode=0o700)
    windows, membership = [], {}
    for label in ("A", "B"):
        mission = f"private-field-{label}"
        window = scratch / label
        window.mkdir(mode=0o700)
        _, body_pin = put(window / "template.json", b"{}")
        put(window / "peer-mission", mission.encode())
        put(indexes / f"{label}.json", b"{}")
        put(indexes / f"{label}-source-receipt.json", b"{}")
        windows.append(dict(id=label, mission=mission, template_sha256=body_pin))
        membership[label] = dict(body_sha256=body_pin, http_response_receipt_sha256=body_pin)
    _, sampling_pin = put(scratch / "sampling.json", b"{}")
    _, membership_pin = put(scratch / "membership.json", dict(windows=membership))
    _, protocol_pin = put(scratch / "protocol.json", dict(goal="Find evidence.", release="predecessor",
                                                         sampling_sha256=sampling_pin, membership_sha256=membership_pin))
    _, plan_pin = put(scratch / "plan.json", dict(release="predecessor", protocol_sha256=protocol_pin, windows=windows,
                                                 goal_sha256=_sha(b"Find evidence."),
                                                 default_template_sha256=template[1],
                                                 controller_roster_sha256=configuration[1]))
    return SimpleNamespace(
        bridge=bridge, database=database, package=package, release=release,
        service_sha256=_sha(frozen[sources[0]]), admission_sha256=_sha(frozen[sources[1]]),
        configuration=configuration, policy=private_policy, effective_policy_sha256=_sha(_canonical(policy)),
        template=template, scratch=scratch, plan_sha256=plan_pin,
    )


def _ports(station):
    from field_resident_observer import ResidentProcess, bind_resident_observer, process_instance_sha256
    from field_resident_operator import ResidentController

    info = station.database.stat()
    started = datetime.now(UTC) - timedelta(minutes=1)
    process = ResidentProcess(
        checked_at_utc=datetime.now(UTC), pid=231, boot_id="fixture boot", started_at_utc=started,
        listener_pid=231, listener_port=19403, package=str(station.package), release=station.release,
        database=str(station.database), database_device=info.st_dev, database_inode=info.st_ino,
        policy_sha256=station.effective_policy_sha256, controller_roster_sha256=station.configuration[1],
        default_template_sha256=station.template[1],
    )
    resident = ResidentController(
        release=station.release, package=str(station.package), database=str(station.database),
        owner_instance_sha256=process_instance_sha256(pid=process.pid, boot_id=process.boot_id, started_at_utc=started),
        service_sha256=station.service_sha256, admission_sha256=station.admission_sha256,
        policy_sha256=station.effective_policy_sha256, database_device=info.st_dev, database_inode=info.st_ino,
    )
    effects = []

    def read_process():
        effects.append("process")
        return replace(process, checked_at_utc=datetime.now(UTC))

    def open_http(request, *, timeout):
        assert request.full_url == "http://127.0.0.1:19403/v1/outbox"
        assert request.get_method() == "POST" and request.data == b"{}"
        role = station.bridge.authenticate(request.get_header("Authorization"))
        effects.append(role)
        reply = io.BytesIO(json.dumps(station.bridge.outbox(role, {})).encode())
        reply.status = 200
        return reply

    ports = dict(resident=resident, configuration=station.configuration, policy=station.policy,
                 template=station.template, scratch=station.scratch, plan_sha256=station.plan_sha256,
                 read_process=read_process, open_http=open_http)
    return bind_resident_observer, ports, process, effects


def test_reads_the_same_ledger_via_both_roles_and_preserves_its_bytes(station):
    bind, ports, process, effects = _ports(station)
    before = station.database.read_bytes()
    entries = set(station.database.parent.iterdir())
    start = datetime.now(UTC)
    observed = bind(**ports)()
    assert start <= datetime.fromisoformat(observed["checked_at_utc"]) <= datetime.now(UTC)
    assert effects == ["process", "mac", "ubuntu", "process"]
    assert observed["controller_authenticated"] is True
    assert observed["resident_controller"] == asdict(ports["resident"])
    assert observed["database_identity"] == {"path": str(station.database), "device": process.database_device,
                                             "inode": process.database_inode}
    assert observed["controller_pid"] == process.pid and observed["release"] == station.release
    assert observed["policy_sha256"] == observed["active_policy_sha256"] == station.policy[1]
    assert observed["policy_sha256"] != observed["resident_controller"]["policy_sha256"]
    assert observed["default_template_sha256"] == station.template[1]
    assert observed["controller_roster_sha256"] == station.configuration[1]
    assert observed["windows"] == {label: {"queued": False, "replied": False, "blocked": False} for label in ("A", "B")}
    assert observed["unacknowledged_projections"] == 1 and len(observed["history_sha256"]) == 64
    assert station.database.read_bytes() == before and set(station.database.parent.iterdir()) == entries


@pytest.mark.parametrize("damage", ["stale", "future", "offset", "started", "boot", "listener", "port", "store", "release",
                                      "policy", "template", "roster"])
def test_process_observation_must_be_fresh_and_independently_bound(station, damage):
    bind, ports, process, effects = _ports(station)

    def read_process():
        now = datetime.now(UTC)
        return replace(process, **({"checked_at_utc": now} | {
            "stale": {"checked_at_utc": now - timedelta(seconds=1)},
            "future": {"checked_at_utc": now + timedelta(seconds=1)},
            "offset": {"checked_at_utc": now.astimezone(timezone(timedelta(hours=1)))},
            "started": {"started_at_utc": process.started_at_utc + timedelta(seconds=1)},
            "boot": {"boot_id": "other boot"},
            "listener": {"listener_pid": process.pid + 1},
            "port": {"listener_port": process.listener_port + 1},
            "store": {"database_inode": process.database_inode + 1},
            "release": {"release": "a" * 64},
            "policy": {"policy_sha256": "b" * 64},
            "template": {"default_template_sha256": "c" * 64},
            "roster": {"controller_roster_sha256": "d" * 64},
        }[damage]))

    with pytest.raises(ValueError, match="resident process"):
        bind(**(ports | {"read_process": read_process}))()
    assert effects == []


@pytest.mark.parametrize("damage", ["frozen source", "missing service", "ledger copy", "WAL", "role response",
                                      "process replaced", "ledger replaced", "ledger changed"])
def test_readback_refuses_inconsistent_observation(station, damage):
    from contextlib import closing

    from field_admission import _sha
    from prepare_activation import KIT

    bind, ports, process, effects = _ports(station)
    if damage == "frozen source":
        source = station.package / "private_group_selector.py"
        source.chmod(0o600)
        source.write_bytes(b"same entrypoint, different dependent source")
        source.chmod(0o400)
    if damage == "missing service":
        station.package.chmod(0o700)
        (station.package / "private_feishu_service.py").unlink()
        station.package.chmod(0o500)
        files = {file.name: file.read_bytes() for file in station.package.iterdir()}
        release = runpy.run_path(str(KIT / "rebuild.py"))["tree_digest"](files)
        ports["resident"] = replace(ports["resident"], release=release, service_sha256=_sha(b""))
    if damage == "ledger copy":
        copy = station.database.with_name("copy")
        copy.write_bytes(station.database.read_bytes())
        copy.chmod(0o600)
        copy.replace(station.database)
    if damage == "WAL":
        with closing(sqlite3.connect(station.database)) as db:
            assert db.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
    entries = set(station.database.parent.iterdir())

    def open_http(request, **kwargs):
        if damage == "role response":
            reply = io.BytesIO(b'{"projections":[]}')
            reply.status = 200
            return reply
        if damage == "ledger replaced" and effects == ["process", "mac"]:
            copy = station.database.with_name("copy")
            copy.write_bytes(station.database.read_bytes())
            copy.chmod(0o600)
            copy.replace(station.database)
        if damage == "ledger changed" and effects == ["process", "mac"]:
            station.bridge.prepare_start("private-drift", "Simulate an unrelated concurrent writer.")
        return ports["open_http"](request, **kwargs)

    def read_process():
        observed = ports["read_process"]()
        if damage == "process replaced" and len(effects) == 4:
            return replace(observed, started_at_utc=process.started_at_utc + timedelta(seconds=1))
        return observed

    with pytest.raises(ValueError, match="resident|outbox"):
        bind(**(ports | {"open_http": open_http, "read_process": read_process}))()
    if damage in {"frozen source", "missing service", "ledger copy", "WAL"}:
        assert effects == []
        assert set(station.database.parent.iterdir()) == entries
