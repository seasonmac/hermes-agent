"""Render a launchd schedule and sample one authorized O1 tick when invoked."""

import argparse
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import fcntl
from functools import partial
from hashlib import sha256
import json
import os
from pathlib import Path
import plistlib
import stat
import sys


HERE = Path(__file__).resolve().parent
VALIDATION = HERE.parents[1]
REPO = VALIDATION.parents[2]
LOCK_NAME = ".o1-schedule.lock"
STDOUT = "o1-scheduler.log"
STDERR = "o1-scheduler.err"
SETTINGS_SCHEMA = "hermes-o1-schedule-v1"


@dataclass(frozen=True)
class Schedule:
    settings: Path
    pin: str
    manifest: Path
    plan: tuple[Path, str]
    routes: tuple[Path, str]
    gate: str
    interval: int
    frozen_at: datetime
    authorized_until: datetime


def _bootstrap():
    for directory in reversed((VALIDATION / "integration", HERE.parent / "e3-assigned-next-readiness",
                               REPO, REPO.parent / "collaboration-runtime" / "src")):
        if str(directory) not in sys.path:
            sys.path.insert(0, str(directory))


def _now():
    return datetime.now(UTC)


def _is_utc(value):
    return isinstance(value, datetime) and value.utcoffset() == timedelta(0)


def _input_path(root, reference):
    from observability_capture import _private

    if not isinstance(reference, dict) or reference.keys() != {"path", "sha256"}:
        raise ValueError("schedule requires a sealed input reference")
    relative = Path(reference["path"])
    path = root / relative
    if relative.is_absolute() or path.resolve() != path or not path.is_relative_to(root):
        raise ValueError("schedule inputs must be canonical paths inside the archive")
    _private(path, stat.S_ISREG)
    return path, reference["sha256"]


def _inputs(settings_path, expected):
    _bootstrap()
    from observability import _artifact, _utc
    from observability_capture import _load_plan, _private

    path = Path(settings_path)
    root = path.parent.resolve(strict=True)
    if not path.is_absolute() or path != root / path.name:
        raise ValueError("schedule requires a canonical absolute settings path")
    _private(root, stat.S_ISDIR)
    _private(path, stat.S_ISREG)
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != expected:
        raise ValueError("scheduler settings differ from the independent pin")
    data = json.loads(raw)
    if (not isinstance(data, dict) or data.keys() != {"schema", "gate", "interval_seconds", "manifest", "plan", "routes"}
            or data["schema"] != SETTINGS_SCHEMA):
        raise ValueError("invalid O1 scheduler settings")
    plan_path = _input_path(root, data["plan"])
    routes = _input_path(root, data["routes"])
    plan, header = _load_plan(root, data["plan"], plan_path[1])
    route = json.loads(_artifact(root, data["routes"]))
    if (not isinstance(route, dict) or route.get("schema") != "hermes-o1-node-route-v1"
            or route.get("observation_plan_sha256") != plan_path[1]):
        raise ValueError("scheduler route does not bind the frozen observation plan")
    gate, interval = data["gate"], data["interval_seconds"]
    if (header["scope"] != "field" or gate not in plan["maximum_gap_seconds"]
            or type(interval) is not int or not 0 < interval < plan["maximum_gap_seconds"][gate]):
        raise ValueError("schedule must use one approved field gate and an interval below its frozen gap")
    frozen, expires = (_utc(plan[key]) for key in ("frozen_at", "authorized_until"))
    if frozen >= expires:
        raise ValueError("scheduler plan has an empty approved interval")
    leaf = Path(data["manifest"])
    manifest = root / leaf
    if (leaf.parts != (leaf.name,) or leaf.suffix != ".json"
            or manifest in (path, plan_path[0], routes[0])):
        raise ValueError("schedule manifest must be a separate filename in the archive")
    if os.path.lexists(manifest):
        _private(manifest, stat.S_ISREG)
    return Schedule(path, expected, manifest, plan_path, routes, gate, interval, frozen, expires)


def render(settings_path, expected_settings_sha256, python):
    """Render a one-gate plist after local checks, without binding either node."""
    schedule = _inputs(settings_path, expected_settings_sha256)
    from observability_capture import _private

    executable = Path(python)
    if not executable.is_absolute() or not executable.is_file() or not os.access(executable, os.X_OK):
        raise ValueError("schedule requires an absolute executable Python path")
    root = schedule.settings.parent
    for name in (STDOUT, STDERR):
        if os.path.lexists(root / name):
            _private(root / name, stat.S_ISREG)
    return plistlib.dumps({
        "Label": "com.hermes.o1-observation." + schedule.pin[:16],
        "ProgramArguments": [str(executable), "-I", "-B", str(HERE / "schedule.py"), "run",
                             str(schedule.settings), "--settings-sha256", schedule.pin],
        "WorkingDirectory": str(root), "StartInterval": schedule.interval, "ThrottleInterval": schedule.interval,
        "Umask": 0o077,
        "StandardOutPath": str(root / STDOUT), "StandardErrorPath": str(root / STDERR),
    })


@contextmanager
def _tick_lock(root):
    fd = os.open(root / LOCK_NAME, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077 or info.st_nlink != 1:
            raise ValueError("expected an owner-private O1 scheduler lock")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        yield True
    finally:
        os.close(fd)


def _failure(schedule, started, clock):
    from observability_capture import _bytes, _private, _reference, _sync_directory, _write

    root = schedule.settings.parent
    folder = root / "scheduler-events"
    folder.mkdir(mode=0o700, exist_ok=True)
    _private(folder, stat.S_ISDIR)
    event = {"schema": "hermes-o1-schedule-event-v1", "gate": schedule.gate, "status": "capture_failed",
             "started_at": started.isoformat(), "settings_sha256": schedule.pin,
             "observation_plan_sha256": schedule.plan[1]}
    try:
        ended = clock()
    except (OSError, StopIteration, ValueError):
        ended = None
    if _is_utc(ended) and ended >= started:
        event["ended_at"] = ended.isoformat()
    body = _bytes(event)
    reference = _reference(folder.name, body)
    _write(root / reference["path"], body, sealed=True)
    _sync_directory(root)
    return {"state": "failed", "event": reference}


def run_tick(settings_path, expected_settings_sha256, *, bind=None, clock=_now):
    """Run one current, nonterminal tick, with no catch-up or automatic retry."""
    schedule = _inputs(settings_path, expected_settings_sha256)
    from observability_tick import capture_tick

    with _tick_lock(schedule.settings.parent) as acquired:
        if not acquired:
            return {"state": "overlap"}
        started = clock()
        if not _is_utc(started):
            raise ValueError("scheduler requires the trusted UTC clock")
        if started < schedule.frozen_at:
            return {"state": "before_start"}
        if started >= schedule.authorized_until:
            return {"state": "expired"}
        try:
            if bind is None:
                from observability_node_readback import bind_node_readback

                bind = partial(bind_node_readback, routes=schedule.routes)
            reference = capture_tick(schedule.manifest, *schedule.plan, schedule.gate, bind=bind, clock=clock)
        except Exception:
            # The producer may surface private route details in an error. Keep only a local receipt.
            return _failure(schedule, started, clock)
        return {"state": "captured", "checkpoint": reference}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    verbs = parser.add_subparsers(dest="verb", required=True)
    for verb in ("render", "run"):
        command = verbs.add_parser(verb)
        command.add_argument("settings", type=Path)
        command.add_argument("--settings-sha256", required=True)
        if verb == "render":
            command.add_argument("--python", type=Path, required=True)
    args = parser.parse_args()
    os.umask(0o077)
    try:
        if args.verb == "render":
            sys.stdout.buffer.write(render(args.settings, args.settings_sha256, args.python))
            return
        result = run_tick(args.settings, args.settings_sha256)
    except (KeyError, OSError, TypeError, ValueError):
        parser.error("invalid or unavailable O1 schedule inputs")
    print(json.dumps(result, sort_keys=True))
    if result["state"] == "failed":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
