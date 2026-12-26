"""Observe the real Feishu adapter reservation and Linux Gateway profile locks."""

import os
from pathlib import Path
import re

from field_resident_stage import _document
from field_ubuntu_activation import _absolute, _owner_directory, _pin, _process, _read
from field_ubuntu_systemd import _start_time


_APP_SCOPE = "feishu-app-id"
_FLOCK = re.compile(
    r"^lock:\s*[0-9]+:\s+FLOCK\s+ADVISORY\s+WRITE\s+([0-9]+)\s+"
    r"([0-9a-fA-F]+):([0-9a-fA-F]+):([0-9]+)\s+0\s+EOF$",
    re.MULTILINE,
)


def _context(proc_root, process, uid, cgroup):
    holder = proc_root / str(process["pid"])
    namespace = os.readlink(holder / "ns" / "pid")
    match = re.fullmatch(r"pid:\[([0-9]+)\]", namespace)
    if (match is None or namespace != os.readlink(proc_root / "self" / "ns" / "pid")
            or _start_time(holder, uid) != process["start_time"]
            or (holder / "cgroup").read_text().splitlines() != [f"0::{cgroup}"]):
        raise ValueError("Ubuntu writer PID namespace, start or cgroup differs")
    return holder, match[1]


def _owner_record(record, process, namespace, home):
    return isinstance(record, dict) and all(record.get(key) == value for key, value in {
        "kind": "hermes-gateway", "pid": process["pid"], "start_time": process["start_time"],
        "pidns": namespace, "hermes_home": str(home),
    }.items())


def _held_profile_locks(holder, pid, targets):
    # Per-descriptor fdinfo binds the lock to this process. A changing global
    # /proc/locks listing may skip rows while the kernel paginates it.
    found = set()
    for descriptor in (holder / "fd").iterdir():
        try:
            info = descriptor.stat()
            identity = (info.st_dev, info.st_ino)
            if identity not in targets:
                continue
            raw = (holder / "fdinfo" / descriptor.name).read_text()
            if not os.path.samestat(info, descriptor.stat()):
                continue
        except FileNotFoundError:
            continue  # An unrelated descriptor can close during enumeration.
        for owner, major, minor, inode in _FLOCK.findall(raw):
            actual = (int(owner), int(major, 16), int(minor, 16), int(inode))
            if actual == (pid, os.major(info.st_dev), os.minor(info.st_dev), info.st_ino):
                found.add(identity)
    return found


def _profile_locks(holder, process, namespace, homes):
    files = {}
    for home in homes:
        identity, raw = _read(home / "gateway.lock")
        record = _document(raw)
        if not _owner_record(record, process, namespace, home) or record.get("purpose") is not None:
            raise ValueError("Ubuntu Gateway profile lock record names a different owner")
        files[home] = identity
    targets = {tuple(identity["identity"]) for identity in files.values()}
    if len(targets) != len(files) or _held_profile_locks(holder, process["pid"], targets) != targets:
        raise ValueError("Ubuntu Gateway does not hold every exact profile flock")
    return files


def read_feishu_adapter_lock(system, process, *, config_sha256, lock_directory, proc_root=Path("/proc")):
    """Read adapter ownership under the caller's authenticated live unit bracket.

    The caller independently pins the effective adapter lock directory. The
    app reservation is not a kernel flock. Gateway profile locks are. The
    Mission CLI can send without either reservation, so this evidence does
    not establish its exclusion.
    """
    from gateway.status import _scope_hash

    uid, launch, profiles = system["uid"], system["profile"], system["profiles"]
    if (type(uid) is not int or uid != os.getuid() or uid != os.geteuid() or not _process(process)
            or not isinstance(launch, str) or not isinstance(profiles, list) or launch not in profiles
            or not all(isinstance(home, str) and _absolute(home) for home in profiles)
            or len(set(profiles)) != len(profiles) or not _pin(config_sha256)):
        raise ValueError("Ubuntu Feishu adapter witness needs the exact local owner and configuration pin")
    home, directory = Path(launch), Path(lock_directory)
    config = home / "plugins" / "mission-feishu-gateway" / "gateway.json"
    try:
        _owner_directory(directory)
        initial_directory = directory.lstat()
        holder, namespace = _context(proc_root, process, uid, system["cgroup"])
        config_file, config_bytes = _read(config, expected=config_sha256)
        settings = _document(config_bytes)
        app = settings.get("app_id") if isinstance(settings, dict) else None
        if not isinstance(app, str) or not app or app != app.strip():
            raise ValueError("Ubuntu Feishu adapter configuration has no exact app identity")
        app_hash = _scope_hash(app)
        app_lock = directory / f"{_APP_SCOPE}-{app_hash}.lock"
        app_file, raw = _read(app_lock, mode=None)
        record = _document(raw)
        if (not _owner_record(record, process, namespace, home) or record.get("scope") != _APP_SCOPE
                or record.get("identity_hash") != app_hash or record.get("metadata") != {"platform": "feishu"}):
            raise ValueError("Ubuntu Feishu app reservation differs from the exact Gateway owner")
        homes = [Path(profile) for profile in profiles]
        files = _profile_locks(holder, process, namespace, homes)
        final_directory = directory.lstat()
        if (_read(app_lock, mode=None)[0] != app_file or _read(config, expected=config_sha256)[0] != config_file
                or not os.path.samestat(initial_directory, final_directory)
                or (initial_directory.st_uid, initial_directory.st_mode) != (final_directory.st_uid, final_directory.st_mode)
                or _profile_locks(holder, process, namespace, homes) != files
                or _context(proc_root, process, uid, system["cgroup"]) != (holder, namespace)):
            raise ValueError("Ubuntu Feishu app reservation or profile custody changed during readback")
    except OSError as error:
        raise ValueError("could not read exact Ubuntu Feishu adapter and kernel profile locks") from error
    return {"uid": uid, "profile": launch, "process": dict(process), "feishu_app_lock_sha256": app_file["sha256"],
            "sender_cli_absent": False}
