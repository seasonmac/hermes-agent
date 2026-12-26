"""Render and run the D5 launchd calendar entry for two frozen public indexes."""

import argparse
from datetime import UTC, date, datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import plistlib
import stat
import sys


LABEL = "com.hermes.d5-source-capture"
FIRST_UTC_DAY = date(2026, 11, 24)
CHANNELS_SHA256 = "ccaa9a40377ea9a57777362348ab61a2d04db495478795ba0e429fa7db832e5c"


def render(state, python, integration, runtime_src):
    return plistlib.dumps(
        {
            "Label": LABEL,
            "ProgramArguments": [
                str(python),
                "-I",
                "-B",
                str(Path(__file__).resolve()),
                "run",
                str(state),
                str(integration),
                str(runtime_src),
            ],
            "WorkingDirectory": str(state),
            "StartCalendarInterval": {"Hour": 9, "Minute": 58},
            "Umask": 0o077,
            "StandardOutPath": str(state / "scheduler.log"),
            "StandardErrorPath": str(state / "scheduler.err"),
        }
    )


def _private(path, required_type):
    info = path.lstat()
    if (
        not required_type(info.st_mode)
        or info.st_uid != os.getuid()
        or info.st_mode & 0o077
    ):
        raise ValueError(f"expected an owner-only {path.name}")


def _inputs(state):
    _private(state, stat.S_ISDIR)
    archive, database = state / "archive", state / "history.sqlite"
    channels_file = state / "channels.json"
    _private(archive, stat.S_ISDIR)
    _private(database, stat.S_ISREG)
    _private(channels_file, stat.S_ISREG)
    channels = channels_file.read_bytes()
    if sha256(channels).hexdigest() != CHANNELS_SHA256:
        raise ValueError("approved channel digest has changed")
    return database, archive, json.loads(channels)


def run_capture(state, now, collect_day, *, calendar_observer=None):
    now = now.astimezone(UTC)
    if now.date() < FIRST_UTC_DAY:
        return {"state": "awaiting_first_day"}
    inputs = _inputs(state)
    if calendar_observer is not None:
        calendar_observer(state, now)
    return collect_day(*inputs, now.strftime("%Y-%m-%dT%H:%M:%SZ"))


def _observe_own_launch(state, now):
    from observe import record_calendar

    plist = Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"
    if not record_calendar(state, plist, sys.orig_argv, now, os.getpid()):
        print("D5 calendar launch reason unavailable", file=sys.stderr)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    verbs = parser.add_subparsers(dest="verb", required=True)
    render_cmd = verbs.add_parser("render", help="write a launchd plist to stdout")
    render_cmd.add_argument("state", type=Path)
    render_cmd.add_argument("python", type=Path)
    run_cmd = verbs.add_parser(
        "run", help="run the UTC capture if its first day has arrived"
    )
    run_cmd.add_argument("state", type=Path)
    run_cmd.add_argument(
        "--check",
        action="store_true",
        help="verify imports and inputs without fetching",
    )
    for cmd in (render_cmd, run_cmd):
        cmd.add_argument("integration", type=Path)
        cmd.add_argument("runtime_src", type=Path)
    args = parser.parse_args()
    for path in (args.state, args.integration, args.runtime_src):
        if not path.is_absolute():
            parser.error("state and code directories must be absolute")
    if args.verb == "render":
        if not args.python.is_absolute() or not os.access(args.python, os.X_OK):
            parser.error("an absolute path to a working Python interpreter is required")
        sys.stdout.buffer.write(
            render(args.state, args.python, args.integration, args.runtime_src)
        )
        return
    os.umask(0o077)
    sys.path[:0] = [
        str(Path(__file__).resolve().parent),
        str(args.integration),
        str(args.runtime_src),
    ]
    from daily_source_capture import collect_day

    if args.check:
        _inputs(args.state)
        report = {"state": "prepared", "first_utc_day": FIRST_UTC_DAY.isoformat()}
    else:
        report = run_capture(
            args.state,
            datetime.now(UTC),
            collect_day,
            calendar_observer=_observe_own_launch,
        )
    print(json.dumps(report, sort_keys=True))


if __name__ == "__main__":
    main()
