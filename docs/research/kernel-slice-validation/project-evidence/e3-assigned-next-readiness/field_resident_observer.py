"""Authenticate a resident E3 controller and read its exact original ledger."""

from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime, timedelta
import json
import os
from pathlib import Path
import runpy
import sqlite3
import stat
from urllib.request import ProxyHandler, build_opener

from field_admission import _canonical, _require, _sha, load_prepared
from field_admission_operator import _NoRedirect
from field_controller_readback import _authenticate, _ledger
from field_resident_operator import ResidentController, _sha256
from prepare_activation import KIT, RELEASE as HISTORICAL_RELEASE, SERVICE, _pinned, _plain


@dataclass(frozen=True)
class ResidentProcess:
    """Fresh facts from the trusted owner-side process and listener observer."""

    checked_at_utc: datetime
    pid: int
    boot_id: str
    started_at_utc: datetime
    listener_pid: int
    listener_port: int
    package: str
    release: str
    database: str
    database_device: int
    database_inode: int
    policy_sha256: str
    controller_roster_sha256: str
    default_template_sha256: str


def _utc(value):
    return isinstance(value, datetime) and value.utcoffset() == timedelta(0)


def process_instance_sha256(*, pid, boot_id, started_at_utc):
    _require(type(pid) is int and pid > 0 and isinstance(boot_id, str) and boot_id.strip()
             and _utc(started_at_utc), "invalid resident process incarnation")
    return _sha(_canonical([boot_id, pid, started_at_utc.astimezone(UTC).isoformat()]))


def _read_process(read_process, resident, config, config_pin, template_pin):
    start = datetime.now(UTC)
    process = read_process()
    end = datetime.now(UTC)
    _require(type(process) is ResidentProcess and _utc(process.checked_at_utc)
             and start <= process.checked_at_utc <= end and end - start <= timedelta(seconds=15)
             and _utc(process.started_at_utc) and process.started_at_utc < process.checked_at_utc,
             "missing or stale resident process observation")
    instance = process_instance_sha256(pid=process.pid, boot_id=process.boot_id, started_at_utc=process.started_at_utc)
    _require(instance == resident.owner_instance_sha256 and type(process.listener_pid) is int
             and process.listener_pid == process.pid and type(process.listener_port) is int
             and process.listener_port == config["port"]
             and process.package == resident.package and process.release == resident.release
             and process.database == resident.database
             and type(process.database_device) is int and type(process.database_inode) is int
             and (process.database_device, process.database_inode) == (resident.database_device, resident.database_inode)
             and process.policy_sha256 == resident.policy_sha256 and process.controller_roster_sha256 == config_pin
             and process.default_template_sha256 == template_pin,
             "resident process differs from the sealed listener, source, policy or store binding")
    return process


def _frozen_tree(resident, tree_digest):
    root = Path(resident.package)
    _require(_plain(root, directory=True) & 0o222 == 0, "resident source package is writable")
    files = {}
    for member in root.rglob("*"):
        mode = member.lstat().st_mode
        _require(mode & 0o222 == 0 and (stat.S_ISDIR(mode) or stat.S_ISREG(mode)),
                 "resident source package contains a writable file, link or special file")
        if stat.S_ISREG(mode):
            files[member.relative_to(root).as_posix()] = member.read_bytes()
    service = files.get(SERVICE)
    admission = files.get("private_field_admission.py")
    _require(tree_digest(files) == resident.release
             and service and _sha(service) == resident.service_sha256
             and admission and _sha(admission) == resident.admission_sha256,
             "resident source package differs from the exact controller release")


def _database_identity(resident):
    path = Path(resident.database)
    _plain(path.parent, directory=True, private=True)
    _plain(path, private=True)
    with path.open("rb") as stream:
        info = os.fstat(stream.fileno())
        _require((info.st_dev, info.st_ino) == (resident.database_device, resident.database_inode)
                 and os.path.samestat(info, path.lstat()),
                 "resident ledger differs from the sealed store identity")
        # A rollback-journal ledger needs no writable SQLite WAL shared memory.
        header = stream.read(20)
        _require(header[:16] == b"SQLite format 3\x00" and header[18:20] == b"\x01\x01"
                 and not any(os.path.lexists(str(path) + suffix) for suffix in ("-wal", "-shm")),
                 "resident ledger is not in its read-only rollback-journal mode")
    return {"path": str(path), "device": info.st_dev, "inode": info.st_ino}


def _sealed_inputs(resident, configuration, policy, template, scratch, plan_pin):
    config_pin = configuration[1]
    template_path, template_pin = template
    config, active_policy, default_template = (
        json.loads(_pinned(Path(path), pin, private=True)) for path, pin in (configuration, policy, template)
    )
    plan, _ = load_prepared(scratch, plan_pin)
    nodes = config["nodes"]
    windows = plan["windows"]
    _require(plan["controller_roster_sha256"] == config_pin and plan["default_template_sha256"] == template_pin
             and [window["id"] for window in windows] == ["A", "B"]
             and windows[0]["mission"] != windows[1]["mission"]
             and config["lead"] == "mac" and set(nodes) == {"mac", "ubuntu"}
             and type(config["port"]) is int and 1 <= config["port"] <= 65535
             and all(isinstance(node["token"], str) and node["token"].strip() for node in nodes.values())
             and nodes["mac"]["token"] != nodes["ubuntu"]["token"]
             and config["database"] == resident.database and active_policy["template"] == str(template_path)
             and _sha(_canonical(active_policy)) == resident.policy_sha256
             and default_template.get("lead", "mac") == "mac",
             "resident policy, roster or template differs from the sealed route")
    return config, active_policy, windows


def bind_resident_observer(*, resident, configuration, policy, template, scratch, plan_sha256, read_process,
                           open_http=None):
    """Bind the sealed local resident controller to a zero-argument readback.

    Configuration, policy and template are (path, independent file SHA-256).
    The trusted read_process port must independently identify the live process,
    its boot/start identity, the exact bound loopback socket, loaded code and
    settings, and physical SQLite store used by that process. It runs twice.
    A real installation needs an owner-controlled, platform-specific provider
    for those facts. Preserve the owner-side cutover lock across observation and
    any subsequent switch. This supplies local controller facts only. Worker
    and gateway connectivity, models and deployment require separate evidence.
    """
    _require(type(resident) is ResidentController and resident.release != HISTORICAL_RELEASE
             and all(_sha256(pin) for pin in (resident.release, resident.owner_instance_sha256,
                                             resident.service_sha256, resident.admission_sha256, resident.policy_sha256))
             and type(resident.database_device) is int and resident.database_device >= 0
             and type(resident.database_inode) is int and resident.database_inode > 0
             and callable(read_process), "invalid resident controller observer binding")
    tree_digest = runpy.run_path(str(KIT / "rebuild.py"))["tree_digest"]
    open_http = open_http or build_opener(ProxyHandler({}), _NoRedirect()).open
    config_pin, policy_pin, template_pin = configuration[1], policy[1], template[1]

    def read():
        try:
            _frozen_tree(resident, tree_digest)
            identity = _database_identity(resident)
            config, active_policy, windows = _sealed_inputs(resident, configuration, policy, template, scratch,
                                                            plan_sha256)
            process = _read_process(read_process, resident, config, config_pin, template_pin)
            facts, outboxes = _ledger(config, active_policy, windows)
            _authenticate(config, outboxes, open_http)
            _require(_database_identity(resident) == identity
                     and _ledger(config, active_policy, windows) == (facts, outboxes)
                     and _sealed_inputs(resident, configuration, policy, template, scratch, plan_sha256)
                     == (config, active_policy, windows),
                     "resident ledger or policy changed during readback")
            _frozen_tree(resident, tree_digest)
            after = _read_process(read_process, resident, config, config_pin, template_pin)
            _require(after == replace(process, checked_at_utc=after.checked_at_utc)
                     and process.checked_at_utc <= after.checked_at_utc
                     and _database_identity(resident) == identity, "resident process or store changed during readback")
        except (AttributeError, OSError, KeyError, TypeError, sqlite3.Error) as error:
            raise ValueError("unable to read the exact resident controller") from error
        return dict(facts, checked_at_utc=after.checked_at_utc.isoformat(), controller_authenticated=True,
                    release=resident.release, resident_controller=asdict(resident), controller_pid=after.pid,
                    database_identity=identity, policy_sha256=policy_pin, active_policy_path=str(policy[0]),
                    active_policy_sha256=policy_pin, default_template_sha256=template_pin,
                    controller_roster_sha256=config_pin)

    return read
