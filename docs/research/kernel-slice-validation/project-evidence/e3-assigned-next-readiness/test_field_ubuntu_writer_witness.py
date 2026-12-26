from hashlib import sha256
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

import field_ubuntu_writer_witness as witness


APP = "cli_isolated_owner"
PID = 2003
START = 67988
NS = "4026531836"


def _write(path, raw, mode=0o600):
    path.write_bytes(raw)
    path.chmod(mode)


def _write_json(path, value, mode=0o600):
    raw = json.dumps(value, sort_keys=True).encode()
    _write(path, raw, mode)
    return sha256(raw).hexdigest()


def _fdinfo(path, *, pid=PID, lock_type="FLOCK"):
    info = path.stat()
    return (f"pos:\t0\nflags:\t02100002\nlock:\t1: {lock_type} ADVISORY WRITE "
            f"{pid} {os.major(info.st_dev):x}:{os.minor(info.st_dev):x}:{info.st_ino} 0 EOF\n")


@pytest.fixture
def owner(tmp_path):
    home = tmp_path.resolve() / "home"
    secondary = home / "profiles" / "other"
    plugin = home / "plugins" / "mission-feishu-gateway"
    plugin.mkdir(mode=0o700, parents=True)
    secondary.mkdir(mode=0o700, parents=True)
    config = plugin / "gateway.json"
    config_pin = _write_json(config, {"app_id": APP})
    lock_dir = tmp_path.resolve() / "app-lock"
    lock_dir.mkdir(mode=0o700)
    app_hash = sha256(APP.encode()).hexdigest()[:16]
    app_lock = lock_dir / f"feishu-app-id-{app_hash}.lock"
    record = {"kind": "hermes-gateway", "pid": PID, "start_time": START, "pidns": NS,
              "hermes_home": str(home), "scope": "feishu-app-id", "identity_hash": app_hash,
              "metadata": {"platform": "feishu"}}
    app_pin = _write_json(app_lock, record, mode=0o644)
    process = {"pid": PID, "start_time": START, "invocation_sha256": "1" * 64}
    system = {"uid": os.getuid(), "profile": str(home), "profiles": [str(home), str(secondary)],
              "cgroup": "/user.slice/hermes-gateway.service"}
    proc = tmp_path.resolve() / "proc"
    gateway = proc / str(PID)
    for directory in (gateway / "fd", gateway / "fdinfo", gateway / "ns", proc / "self" / "ns"):
        directory.mkdir(parents=True)
    for path in (gateway / "ns" / "pid", proc / "self" / "ns" / "pid"):
        path.symlink_to(f"pid:[{NS}]")
    _write(gateway / "stat", (f"{PID} (hermes) " + "S " + "0 " * 18 + f"{START}\n").encode())
    _write(gateway / "cgroup", f"0::{system['cgroup']}\n".encode())
    fdinfos = []
    for fd, profile in enumerate((home, secondary), 5):
        lock = profile / "gateway.lock"
        _write_json(lock, {key: value for key, value in record.items()
                            if key in {"kind", "pid", "start_time", "pidns"}} | {"hermes_home": str(profile)})
        (gateway / "fd" / str(fd)).symlink_to(lock)
        info = gateway / "fdinfo" / str(fd)
        info.write_text(_fdinfo(lock))
        fdinfos.append((info, lock))
    return SimpleNamespace(home=home, secondary=secondary, system=system, process=process, proc=proc,
                           gateway=gateway, app_lock=app_lock, record=record, app_pin=app_pin,
                           lock_dir=lock_dir, config_pin=config_pin, fdinfos=fdinfos)


def _read(owner):
    return witness.read_feishu_adapter_lock(
        owner.system, owner.process, config_sha256=owner.config_pin, lock_directory=owner.lock_dir,
        proc_root=owner.proc,
    )


def test_authentic_adapter_reservation_and_kernel_profile_locks_do_not_prove_cli_exclusion(owner):
    from field_ubuntu_live_profile import _exclusive_writer

    before = {str(path): (path.stat().st_ino, path.read_bytes()) for path in
              (owner.app_lock, *(lock for _, lock in owner.fdinfos))}
    proof = _read(owner)
    assert proof == {"uid": os.getuid(), "profile": str(owner.home), "process": owner.process,
                     "feishu_app_lock_sha256": owner.app_pin, "sender_cli_absent": False}
    assert _exclusive_writer(lambda _system, _process: proof, owner.system, owner.process) is False
    assert {name: (os.stat(name).st_ino, Path(name).read_bytes()) for name in before} == before


@pytest.mark.parametrize("change", ["kernel-owner", "kernel-kind", "kernel-missing", "wrong-namespace", "app-owner",
                                    "app-link", "foreign-cgroup", "config-pin"])
def test_refuses_disk_status_without_same_kernel_owner(owner, change):
    fdinfo, lock = owner.fdinfos[-1]
    if change == "kernel-owner":
        fdinfo.write_text(_fdinfo(lock, pid=81))
    elif change == "kernel-kind":
        fdinfo.write_text(_fdinfo(lock, lock_type="POSIX"))
    elif change == "kernel-missing":
        fdinfo.write_text("pos:\t0\n")
    elif change == "wrong-namespace":
        ns = owner.gateway / "ns" / "pid"
        ns.unlink()
        ns.symlink_to("pid:[4026531891]")
    elif change == "app-owner":
        _write_json(owner.app_lock, {**owner.record, "pid": 81})
    elif change == "app-link":
        copy = owner.app_lock.with_name("second-link")
        os.link(owner.app_lock, copy)
    elif change == "foreign-cgroup":
        _write(owner.gateway / "cgroup", b"0::/other\n")
    else:
        owner.config_pin = "2" * 64
    with pytest.raises(ValueError):
        _read(owner)


@pytest.mark.platforms("linux")
@pytest.mark.skipif(not os.path.isdir("/proc/self/fdinfo"), reason="requires native Linux fdinfo")
def test_native_kernel_profile_flock_present_only_while_held(tmp_path):
    import fcntl
    path = tmp_path / "gateway.lock"
    path.touch()
    info = path.stat()
    expected = {(info.st_dev, info.st_ino)}
    holder = Path(f"/proc/{os.getpid()}")
    with path.open("rb") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert witness._held_profile_locks(holder, os.getpid(), expected) == expected
        fcntl.flock(stream, fcntl.LOCK_UN)
        assert witness._held_profile_locks(holder, os.getpid(), expected) == set()
