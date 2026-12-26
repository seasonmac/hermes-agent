"""Read systemd and Linux cgroup evidence for the exact Ubuntu Gateway unit."""

from hashlib import sha256
import json
import os
from pathlib import Path, PurePosixPath
import re
import shlex
import stat
import subprocess


SERVICE = "hermes-gateway.service"
_KEYS = (
    "ActiveState", "SubState", "MainPID", "InvocationID", "Job", "ControlGroup", "NRestarts",
    "FragmentPath", "DropInPaths", "ExecStart", "ExecStop", "ExecStopPost", "Restart", "KillMode",
    "TimeoutStopUSec", "NeedDaemonReload",
)


def _query(run):
    args = ["/usr/bin/systemctl", "--user", "show", "--no-pager", "--property=" + ",".join(_KEYS), SERVICE]
    completed = run(args, capture_output=True, text=True, timeout=8, check=True)
    rows = [row.split("=", 1) for row in completed.stdout.splitlines()]
    facts = dict(rows)
    if len(rows) != len(_KEYS) or facts.keys() != set(_KEYS):
        raise ValueError("unexpected systemd unit properties")
    if facts["Job"] or facts["NeedDaemonReload"] != "no":
        raise ValueError("systemd reports a pending job or stale unit definition")
    return facts


def _file_digest(path):
    path = Path(path)
    if not path.is_absolute() or not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError("unexpected systemd unit source file")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as file:
        before = os.fstat(file.fileno())
        if not stat.S_ISREG(before.st_mode) or before.st_size > 1_000_000:
            raise ValueError("unexpected systemd source size")
        raw = file.read(1_000_001)
        after = os.fstat(file.fileno())
    if (len(raw) != before.st_size or before.st_mtime_ns != after.st_mtime_ns
            or not os.path.samestat(after, path.lstat())):
        raise ValueError("systemd unit source changed during read")
    return str(path), sha256(raw).hexdigest()


def _commands(value):
    commands = []
    remaining = value.strip()
    while remaining:
        match = re.match(
            r"\{ (path=/[^{}]+? ; argv\[\]=[^{}]+? ; ignore_errors=(?:yes|no))"
            r"(?: ; start_time=[^{}]*?)? \}", remaining,
        )
        if not match:
            raise ValueError("cannot bind the effective systemd command")
        commands.append(match[1])
        remaining = remaining[match.end():].strip()
    return commands


def _unit_digest(facts):
    paths = [facts["FragmentPath"], *shlex.split(facts["DropInPaths"])]
    if not facts["ExecStart"] or len(paths) != len(set(paths)):
        raise ValueError("systemd does not report an exact executable unit")
    # ExecStart/Stop also report per-invocation timestamps. Retain their
    # effective commands and the loaded source hashes across replacement.
    stable = {
        "files": [_file_digest(path) for path in paths],
        "policy": [facts[name] for name in ("Restart", "KillMode", "TimeoutStopUSec")],
        "commands": [_commands(facts[name]) for name in ("ExecStart", "ExecStop", "ExecStopPost")],
    }
    return sha256(json.dumps(stable, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _start_time(process, owner):
    with (process / "stat").open(encoding="utf-8") as file:
        principal = os.fstat(file.fileno()).st_uid
        prefix, tail = file.read(65537).rsplit(")", 1)
    if principal != owner or prefix.split(" ", 1)[0] != process.name:
        raise ValueError("gateway process identity or ownership differs")
    stamp = int(tail.split()[19])
    if stamp <= 0:
        raise ValueError("missing gateway process start stamp")
    return stamp


def _cgroup_path(value):
    path = PurePosixPath(value)
    if not path.is_absolute() or str(path) != value or ".." in path.parts or path.name != SERVICE:
        raise ValueError("unexpected Gateway cgroup path")
    return path


def _cgroup_empty(root, group):
    if not (root / "cgroup.controllers").is_file():
        raise ValueError("expected a unified Linux cgroup hierarchy")
    directory = root.joinpath(*group.parts[1:])
    if directory.resolve() != directory:
        raise ValueError("Gateway cgroup does not match its resolved path")
    try:
        fields = dict(line.split() for line in (directory / "cgroup.events").read_text().splitlines())
    except FileNotFoundError:
        if not os.path.lexists(directory):
            return True
        raise
    if fields.get("populated") not in {"0", "1"}:
        raise ValueError("Gateway cgroup membership was not observed")
    return fields["populated"] == "0"


def _process_sample(facts, retiring, proc_root, cgroup_root):
    pid = int(facts["MainPID"])
    invocation = facts["InvocationID"]
    owner = os.getuid()
    states = facts["ActiveState"], facts["SubState"]
    if states == ("active", "running") and pid > 1 and re.fullmatch(r"[0-9a-f]{32}", invocation):
        group = _cgroup_path(facts["ControlGroup"])
        path = proc_root / str(pid)
        start = _start_time(path, owner)
        if (path / "cgroup").read_text().splitlines() != [f"0::{group}"]:
            raise ValueError("active process is outside the unit's cgroup")
        process = {"pid": pid, "invocation_sha256": sha256(invocation.encode()).hexdigest(), "start_time": start}
        state = "running"
    elif states == ("inactive", "dead") and pid == 0:
        if not retiring:
            raise ValueError("stopped observation requires the retiring process and cgroup")
        group = _cgroup_path(retiring[0]["control_group"])
        if facts["ControlGroup"] not in ("", str(group)):
            raise ValueError("stopped unit reports a different cgroup")
        process, state = None, "stopped"
    else:
        raise ValueError("systemd state does not prove a running or stopped unit")
    retired = set()
    for old in retiring:
        if str(group) != old["control_group"]:
            raise ValueError("unit cgroup changed after initial observation")
        old_pid, start = old["pid"], old["start_time"]
        if (type(old_pid) is not int or old_pid <= 1 or type(start) is not int or start <= 0
                or re.fullmatch(r"[0-9a-f]{64}", old["invocation_sha256"]) is None):
            raise ValueError("invalid retiring process")
        try:
            old_start = _start_time(proc_root / str(old_pid), owner)
        except FileNotFoundError:
            old_start = None
        if old_start != start:
            retired.add(old_pid)
    empty = _cgroup_empty(cgroup_root, group)
    if empty and state == "running":
        raise ValueError("running unit has an empty cgroup")
    restart_count = int(facts["NRestarts"])
    if restart_count < 0:
        raise ValueError("invalid systemd restart count")
    return {"state": state, "process": process, "control_group": str(group), "cgroup_empty": empty,
            "retired_pids": sorted(retired), "job_pending": False, "restart_count": restart_count, "uid": owner}


def observe_unit(*, retiring=None, proc_root=Path("/proc"), cgroup_root=Path("/sys/fs/cgroup"), run=subprocess.run):
    """Return a stable systemd identity, process and cgroup observation without mutation."""
    processes = (retiring,) if isinstance(retiring, dict) else tuple(retiring or ())
    try:
        if len({old["pid"] for old in processes}) != len(processes):
            raise ValueError("retiring PID identifiers must be distinct")
        before = _query(run)
        unit = _unit_digest(before)
        observation = _process_sample(before, processes, proc_root, cgroup_root)
        after = _query(run)
        if (before != after or unit != _unit_digest(after)
                or observation != _process_sample(after, processes, proc_root, cgroup_root)):
            raise ValueError("systemd unit changed during evidence collection")
    except (OSError, subprocess.SubprocessError, IndexError, KeyError) as error:
        raise ValueError("could not read exact systemd unit, process or cgroup") from error
    return dict(observation, unit_sha256=unit)
