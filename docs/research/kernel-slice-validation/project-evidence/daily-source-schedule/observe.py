"""Read launchd and the private Day 1/Day 2 archives without running the collector."""

import argparse
from contextlib import closing
from datetime import UTC, datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import plistlib
import re
import sqlite3
import stat
import subprocess
import sys
import tempfile

from schedule import LABEL, _inputs, _private, render


HERE = Path(__file__).resolve().parent
CALENDAR = "com.apple.launchd.calendarinterval"
FIRST_DUE = datetime.fromisoformat("2026-11-24T01:58:00Z")
DAY2 = FIRST_DUE.date().isoformat()


def _timestamp(value):
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _schedule(state, data):
    cfg = plistlib.loads(data)
    args = cfg["ProgramArguments"]
    if (
        cfg["Label"] != LABEL
        or cfg["StartCalendarInterval"] != {"Hour": 9, "Minute": 58}
        or cfg.get("RunAtLoad")
        or cfg.get("KeepAlive")
        or cfg["StandardOutPath"] != str(state / "scheduler.log")
        or cfg["StandardErrorPath"] != str(state / "scheduler.err")
        or args[1:6] != ["-I", "-B", str(HERE / "schedule.py"), "run", str(state)]
        or len(args) != 8
        or not all(Path(args[index]).is_absolute() for index in (0, 6, 7))
    ):
        raise ValueError("unexpected calendar entry")
    return args


def _launchd(raw, args, *, plist_path=None, pid=None):
    def field(key):
        match = re.search(rf"(?m)^\s*{key} = (.+)$", raw)
        return match[1] if match else None

    event = field("stream")
    if event != CALENDAR:
        raise ValueError("calendar event missing")
    argv = re.search(r"(?ms)^\s*arguments = \{\n(.*?)^\s*\}", raw)
    if not argv or [line.strip() for line in argv[1].splitlines()] != args:
        raise ValueError("loaded launchd arguments differ from calendar entry")
    if plist_path is not None and (
        field("path") != str(plist_path) or field("pid") != str(pid)
    ):
        raise ValueError("launchd is running a different job")
    registration = re.search(rf"(?m)^\s*({re.escape(LABEL)}\.\d+) => \{{$", raw)
    state = field("state")
    exited = field("last exit code")
    return {
        "state": state,
        "runs": int(field("runs")),
        "last_exit": None
        if exited == "(never exited)" or (exited is None and state == "running")
        else int(exited),
        "registration": registration[1] if registration else None,
    }


def _calendar_reason(blame, snapshot, plist, args):
    reason = blame.strip()
    reported = re.findall(r"(?m)^[ \t]*immediate reason = ([^\r\n]+)$", snapshot)
    explicit = (CALENDAR, f"event: {CALENDAR}")
    if reason in explicit:
        return not reported or (len(reported) == 1 and reported[0] in (*explicit, "xpc event"))
    if reason != "xpc event":
        return False
    # This macOS reports the event kind without its stream. Bind it to the sole
    # configured trigger and the same cause in the loaded job.
    return (
        reported == ["xpc event"]
        and re.findall(r"(?m)^[ \t]*stream = ([^\r\n]+)$", snapshot) == [CALENDAR]
        and plistlib.loads(plist).keys()
        == plistlib.loads(render(Path(args[5]), Path(args[0]), Path(args[6]), Path(args[7]))).keys()
    )


def _calendar_path(state, day):
    return state / f"calendar-{day}.json"


def _store_calendar(path, receipt):
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, prefix=".calendar-", delete=False
    ) as target:
        scratch = Path(target.name)
        try:
            json.dump(receipt, target, sort_keys=True)
            target.flush()
            os.fsync(target.fileno())
            os.link(scratch, path)
        finally:
            scratch.unlink()


def _read_calendar(state):
    path = _calendar_path(state, DAY2)
    try:
        _private(path, stat.S_ISREG)
        return json.loads(path.read_bytes())
    except (OSError, ValueError):
        return None


def record_calendar(state, plist_path, argv, now, pid):
    """Persist the current scheduled process' trigger before collecting sources."""
    now = now.astimezone(UTC)
    if now < FIRST_DUE:
        return False
    try:
        _private(state, stat.S_ISDIR)
        _private(plist_path, stat.S_ISREG)
        plist = plist_path.read_bytes()
        args = _schedule(state, plist)
        if args != argv:
            return False
        snapshot = _launchctl("print")
        if snapshot.returncode:
            return False
        job = _launchd(snapshot.stdout, args, plist_path=plist_path, pid=pid)
        if job["state"] != "running" or not job["runs"] or not job["registration"]:
            return False
        blame = _launchctl("blame", str(pid))
        if blame.returncode or not _calendar_reason(blame.stdout, snapshot.stdout, plist, args):
            return False
        _store_calendar(
            _calendar_path(state, now.date().isoformat()),
            {
                "trigger": "calendar_confirmed",
                "observed_at_utc": _timestamp(now),
                "launchd": {key: job[key] for key in ("state", "runs", "registration")},
                "plist_sha256": sha256(plist).hexdigest(),
            },
        )
    except (KeyError, OSError, TypeError, ValueError, subprocess.SubprocessError):
        return False
    return True


def _verify_window(db, directory, manifest, report, observed, channels):
    from incremental_source_history import _captures

    raw = (directory / "window.json").read_bytes()
    window = json.loads(raw)
    requests = json.loads((directory / "requests.json").read_bytes())
    entries = window["captures"]
    if (
        raw != manifest
        or window["observed_utc"] != observed
        or report["observed_utc"] != observed
        or report["manifest_sha256"] != sha256(raw).hexdigest()
        or requests["observed_utc"] != observed
        or requests["channels"] != channels
        or {entry["channel"]: entry["url"] for entry in entries} != channels
        or {entry["channel"]: entry for entry in entries} != requests["captures"]
        or any(
            "path" in entry and entry["path"] != "captures/" + entry["sha256"]
            for entry in entries
        )
    ):
        raise ValueError("recorded window differs")
    coverage, bytes_by_hash, _ = _captures(directory.resolve(), entries)
    if coverage != report["coverage"]:
        raise ValueError("recorded coverage differs")
    for pin, raw_capture in bytes_by_hash.items():
        row = db.execute(
            "SELECT raw FROM discovery_captures WHERE sha256=?", (pin,)
        ).fetchone()
        if row != (raw_capture,):
            raise ValueError("SQLite capture differs from archive")
    new = db.execute(
        "SELECT identity FROM discovery_records WHERE first_seen_utc=? ORDER BY identity",
        (observed,),
    )
    if [identity for (identity,) in new] != report["new_records"]:
        raise ValueError("new record count differs from history")
    return coverage


def _baseline(db, state, archive, channels, baseline):
    raw = (state / "first-day-report.json").read_bytes()
    if sha256(raw).hexdigest() != baseline["report_sha256"]:
        raise ValueError("Day 1 report changed")
    for relative, expected in baseline["artifacts_sha256"].items():
        path = (archive / relative).resolve()
        if (
            not path.is_relative_to(archive)
            or sha256(path.read_bytes()).hexdigest() != expected
        ):
            raise ValueError("Day 1 archive changed")
    observed = baseline["observed_utc"]
    row = db.execute(
        "SELECT manifest,report FROM discovery_windows WHERE observed_utc=?",
        (observed,),
    ).fetchone()
    report = json.loads(raw)
    if row is None or json.loads(row[1]) != report:
        raise ValueError("Day 1 SQLite result changed")
    _verify_window(db, archive / observed[:10], row[0], report, observed, channels)
    return report


def _replay_delta(archive, first, second):
    from incremental_source_history import ingest

    with tempfile.TemporaryDirectory(prefix="hermes-d5-replay-") as scratch:
        history = Path(scratch) / "history.sqlite"
        replayed = [ingest(history, archive / report["observed_utc"][:10] / "window.json")
                    for report in (first, second)]
    if replayed != [first, second]:
        raise ValueError("daily reports differ from independent original capture replay")
    before, after = (set(result["observations"]) for result in replayed)
    new = after - before
    if sorted(new) != replayed[1]["new_records"]:
        raise ValueError("replayed additions differ from original record identities")
    return len(after), len(before & after), len(new)


def _calendar_occurrence(result, earlier, now, *, prior_run=False):
    current = result["launchd"]
    if not isinstance(earlier, dict) or not current["registration"]:
        return None
    try:
        started = datetime.fromisoformat(earlier["observed_at_utc"])
        before = earlier["launchd"]
        registration = before["registration"]
        runs = before["runs"]
        if (type(runs) is not int or runs < 1
                or not re.fullmatch(rf"{re.escape(LABEL)}\.\d+", registration)):
            return None
        same_registration = registration == current["registration"]
        if prior_run:
            if same_registration and runs >= current["runs"]:
                return None
        elif not same_registration or runs != current["runs"]:
            return None
        if (
            earlier["trigger"] == "calendar_confirmed"
            and before["state"] == "running"
            and earlier["plist_sha256"] == result["plist_sha256"]
            and FIRST_DUE <= started <= now
            and started.date().isoformat() == DAY2
        ):
            return started
    except (KeyError, TypeError, ValueError):
        return None
    return None


def _day2(db, state, archive, channels, now, result, earlier, rows, first_report):
    job = result["launchd"]
    from_job = earlier is None
    if from_job:
        earlier = _read_calendar(state)
    retained = _calendar_occurrence(result, earlier, now, prior_run=True) if from_job else None
    retained_exact = retained is not None and len(rows) == 1 and _timestamp(retained) == rows[0][0]
    if not retained_exact:
        if (job["last_exit"] or 0) != 0 and job["state"] != "running":
            return "failed", "launchd_failed"
        if not job["runs"]:
            if rows or now.date().isoformat() > DAY2:
                return "failed", "missing_launchd_run"
            return "pending", "waiting_for_calendar"
        if job["state"] == "running":
            return "pending", "launchd_running"
        if not rows:
            return "failed", "missing_day2_record"
    started = retained if retained_exact else _calendar_occurrence(result, earlier, now)
    try:
        ((observed, manifest, report_text),) = rows
        stamp = datetime.fromisoformat(observed)
        report = json.loads(report_text)
        _private(state / "scheduler.log", stat.S_ISREG)
        logs = [
            json.loads(line)
            for line in (state / "scheduler.log").read_text().splitlines()
            if line
        ]
        matching = [item for item in logs if item.get("observed_utc") == observed]
        if not FIRST_DUE <= stamp <= now or not matching or any(item != report for item in matching):
            raise ValueError("day and launchd output must match")
        if len(matching) != 1 and not (from_job and started == stamp):
            raise ValueError("day and launchd output must match")
        coverage = _verify_window(
            db, archive / DAY2, manifest, report, observed, channels
        )
        observed_count, repeated_count, new_count = _replay_delta(archive, first_report, report)
    except (OSError, KeyError, ValueError, TypeError, sqlite3.Error):
        return "failed", "day2_evidence_invalid"
    trigger = "calendar_consistent"
    if retained_exact:
        result["calendar_receipt_is_prior_run"] = True
    if started is not None:
        result["calendar_observed_utc"] = _timestamp(started)
        if started == stamp:
            trigger = "calendar_confirmed"
        elif from_job and stamp < started:
            # The process used this same UTC instant for its witness and capture call.
            trigger = "calendar_replayed"
    result.update(
        day2_observed_utc=observed,
        day2_manifest_sha256=report["manifest_sha256"],
        coverage=coverage,
        delta_replay_verified=True,
        observed_records=observed_count,
        repeated_records=repeated_count,
        new_records=new_count,
        trigger=trigger,
    )
    statuses = {item["status"] for item in coverage.values()}
    if statuses == {"unavailable"}:
        return "failed", "sources_unavailable"
    if statuses == {"captured"}:
        return "completed", "day2_verified"
    return "partial", "source_coverage_partial"


def audit(state, plist, snapshot, now, baseline, *, blame="", earlier=None):
    now = now.astimezone(UTC)
    result = {
        "observed_at_utc": _timestamp(now),
        "scheduled_utc": _timestamp(FIRST_DUE),
        "trigger": "unobserved",
        "day1_verified": False,
    }
    try:
        args = _schedule(state, plist)
        result["launchd"] = job = _launchd(snapshot, args)
        result["plist_sha256"] = sha256(plist).hexdigest()
        database, archive, channels = _inputs(state)
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
            db.execute("BEGIN")
            first_report = _baseline(db, state, archive, channels, baseline)
            result["day1_verified"] = True
            rows = db.execute(
                "SELECT observed_utc,manifest,report FROM discovery_windows WHERE substr(observed_utc,1,10)=?",
                (DAY2,),
            ).fetchall()
            result["day2_windows"] = len(rows)
            if now < FIRST_DUE:
                status, reason = (
                    ("failed", "day2_record_before_calendar")
                    if rows
                    else ("pending", "before_calendar")
                )
            else:
                if (
                    job["state"] == "running"
                    and job["runs"]
                    and _calendar_reason(blame, snapshot, plist, args)
                    and now.date().isoformat() == DAY2
                ):
                    result["trigger"] = "calendar_confirmed"
                status, reason = _day2(
                    db, state, archive, channels, now, result, earlier, rows, first_report
                )
    except (
        AttributeError,
        KeyError,
        TypeError,
        ValueError,
        OSError,
        sqlite3.Error,
        plistlib.InvalidFileException,
    ):
        status, reason = "failed", "scheduler_or_baseline_invalid"
    return {**result, "state": status, "reason": reason}


def _launchctl(action, target=None):
    return subprocess.run(
        ["/bin/launchctl", action, target or f"gui/{os.getuid()}/{LABEL}"],
        text=True,
        capture_output=True,
        timeout=10,
        check=False,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("state", type=Path)
    parser.add_argument("plist", type=Path)
    parser.add_argument(
        "--calendar-observation",
        type=Path,
        help="previous verifier receipt captured while launchd was running",
    )
    options = parser.parse_args()
    state, plist = options.state.absolute(), options.plist.read_bytes()
    snapshot = _launchctl("print")
    try:
        args = _schedule(state, plist)
        _launchd(snapshot.stdout, args)
    except (KeyError, TypeError, ValueError, plistlib.InvalidFileException) as error:
        parser.error(str(error))
    sys.path[:0] = args[6:8]
    blame = _launchctl("blame") if "\tstate = running\n" in snapshot.stdout else None
    earlier = (
        json.loads(options.calendar_observation.read_bytes())
        if options.calendar_observation
        else None
    )
    baseline = json.loads((HERE.parent / "daily-source-checkpoint.json").read_bytes())
    result = audit(
        state,
        plist,
        snapshot.stdout,
        datetime.now(UTC),
        baseline,
        blame=blame.stdout if blame and not blame.returncode else "",
        earlier=earlier,
    )
    print(json.dumps(result, indent=2, sort_keys=True))
    return 1 if result["state"] == "failed" else 0


if __name__ == "__main__":
    sys.exit(main())
