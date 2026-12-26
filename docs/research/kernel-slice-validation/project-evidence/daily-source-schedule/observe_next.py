"""Cold-verify the November 25 calendar capture from the existing D5 state."""

import argparse
from contextlib import closing
from datetime import UTC, datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
import plistlib
import re
import sqlite3
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory

from observe import (
    DAY2, FIRST_DUE, HERE, _baseline, _calendar_path, _launchctl,
    _launchd, _schedule, _timestamp, _verify_window,
)
from schedule import LABEL, _inputs, _private


DUE = datetime.fromisoformat("2026-11-25T01:58:00Z")
DAY3 = DUE.date().isoformat()
BASELINE_PINS = {
    HERE.parent / "daily-source-checkpoint.json": "59e76e398325e4b4e79b111580fd4a75787c22219209add91dc60ab60e5ab1bf",
    HERE / "day2-natural-20261124.json": "7bd0d91e749f5777e858ccf45fb13f31f6d85ab074b28e2d60bda0c4acbc7da6",
}


def _timestamp_at(raw, lower, now):
    stamp = datetime.fromisoformat(raw)
    if raw != _timestamp(stamp) or stamp.date() != lower.date() or not lower <= stamp <= now:
        raise ValueError("capture timestamp outside its scheduled UTC date")
    return stamp


def _calendar_receipt(state, lower, stamp, now, plist_pin, job, *, previous=None):
    from incremental_source_history import _json

    path = _calendar_path(state, lower.date().isoformat())
    _private(path, stat.S_ISREG)
    raw = path.read_bytes()
    receipt = _json(raw)
    started = _timestamp_at(receipt["observed_at_utc"], lower, now)
    launch = receipt["launchd"]
    registration, runs = launch["registration"], launch["runs"]
    if (
        receipt.keys() != {"trigger", "observed_at_utc", "launchd", "plist_sha256"}
        or launch.keys() != {"registration", "runs", "state"}
        or not re.fullmatch(rf"{re.escape(LABEL)}\.\d+", registration)
        or type(runs) is not int or runs < 1 or launch["state"] != "running"
        or receipt["trigger"] != "calendar_confirmed" or receipt["plist_sha256"] != plist_pin
        or started != stamp or (registration == job["registration"] and runs > job["runs"])
        or (previous is not None and registration == previous["registration"] and runs <= previous["runs"])
    ):
        raise ValueError("native calendar receipt differs from this capture")
    return launch, sha256(raw).hexdigest()


def _daily_rows(db, day):
    return db.execute(
        "SELECT observed_utc,manifest,report FROM discovery_windows WHERE substr(observed_utc,1,10)=?",
        (day,),
    ).fetchall()


def _read_window(db, archive, channels, row, lower, now, logs):
    from incremental_source_history import _json

    observed, manifest, raw = row
    stamp = _timestamp_at(observed, lower, now)
    report = _json(raw)
    matching = [item for item in logs if item.get("observed_utc") == observed]
    if not matching or any(item != report for item in matching):
        raise ValueError("scheduler output differs from the retained history")
    _verify_window(db, archive / observed[:10], manifest, report, observed, channels)
    return report, stamp


def _replay(archive, reports):
    from incremental_source_history import ingest

    with TemporaryDirectory(prefix="hermes-d5-next-replay-") as scratch:
        history = Path(scratch) / "history.sqlite"
        replayed = [ingest(history, archive / report["observed_utc"][:10] / "window.json") for report in reports]
    if replayed != reports:
        raise ValueError("archive replay differs from the retained reports")
    previous = set().union(*(report["observations"] for report in replayed[:-1]))
    observed = set(replayed[-1]["observations"])
    additions = sorted(observed - previous)
    if additions != replayed[-1]["new_records"]:
        raise ValueError("archive replay differs from the retained additions")
    return {"observed_records": len(observed), "repeated_records": len(observed & previous), "new_records": len(additions)}


def _verify_prior(db, state, archive, channels, baseline, second, now, plist_pin, job, logs):
    first_report = _baseline(db, state, archive, channels, baseline)
    prior_row, = _daily_rows(db, DAY2)
    report, stamp = _read_window(db, archive, channels, prior_row, FIRST_DUE, now, logs)
    receipt, _ = _calendar_receipt(state, FIRST_DUE, stamp, now, plist_pin, job)
    delta = _replay(archive, [first_report, report])
    expected = dict(delta, trigger="calendar_confirmed", delta_replay_verified=True,
                    day2_observed_utc=report["observed_utc"], calendar_observed_utc=report["observed_utc"],
                    day2_manifest_sha256=report["manifest_sha256"], coverage=report["coverage"], plist_sha256=plist_pin)
    prior_launch = second["launchd"]
    if (any(second[key] != value for key, value in expected.items())
            or any(prior_launch[key] != receipt[key] for key in ("registration", "runs"))
            or prior_launch["last_exit"] != 0):
        raise ValueError("November 24 evidence differs from its frozen receipt")
    return [first_report, report], receipt


def _last_boot_minute():
    """Read the latest recorded macOS boot in UTC without changing the job."""
    try:
        native = subprocess.run(
            ["/usr/bin/last", "-y", "-n", "1", "reboot"],
            env={"LC_ALL": "C", "TZ": "UTC0"}, text=True, capture_output=True, timeout=10, check=True,
        )
        match = re.fullmatch(r"reboot time +(.+)\n?", native.stdout)
        if match:
            return datetime.strptime(match[1], "%a %b %d %Y %H:%M").replace(tzinfo=UTC)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return None


def _new_boot_boundary(booted_minute, second, now):
    if booted_minute is None:
        return None
    after_boot = booted_minute + timedelta(minutes=1)
    if datetime.fromisoformat(second["observed_at_utc"]) < booted_minute and after_boot <= now:
        return after_boot
    return None


def _next(db, state, archive, channels, now, result, reports, prior, logs, after_boot):
    job, plist_pin = result["launchd"], result["plist_sha256"]
    rows = _daily_rows(db, DAY3)
    result["day3_windows"] = len(rows)
    if now < DUE:
        if rows or _calendar_path(state, DAY3).exists():
            return "failed", "day3_record_before_calendar"
        return "pending", "before_calendar"
    if not rows:
        if job["state"] == "running" and now.date() == DUE.date():
            return "pending", "launchd_running"
        same_job_ran = job["registration"] == prior["registration"] and job["runs"] > (0 if after_boot else prior["runs"])
        if now.date() > DUE.date() or same_job_ran:
            return "failed", "missing_day3_record"
        return "pending", "waiting_for_calendar"
    (row,) = rows
    stamp = _timestamp_at(row[0], DUE, now)
    receipt, digest = _calendar_receipt(state, DUE, stamp, now, plist_pin, job, previous=None if after_boot else prior)
    if after_boot and (stamp < after_boot or receipt["registration"] != job["registration"]):
        raise ValueError("calendar receipt cannot be attributed to the current boot")
    same_run = (receipt["registration"], receipt["runs"]) == (job["registration"], job["runs"])
    if same_run and job["state"] == "running":
        # The collector commits history before it prints the terminal report.
        return "pending", "launchd_running"
    if same_run and job["last_exit"] != 0:
        return "failed", "launchd_failed"
    report, _ = _read_window(db, archive, channels, row, DUE, now, logs)
    delta = _replay(archive, [*reports, report])
    coverage = report["coverage"]
    status = {item["status"] for item in coverage.values()}
    result.update(delta, day3_observed_utc=report["observed_utc"], day3_manifest_sha256=report["manifest_sha256"],
                  calendar_receipt_sha256=digest, calendar_observed_utc=_timestamp(stamp), coverage=coverage,
                  delta_replay_verified=True, trigger="calendar_confirmed")
    return {
        frozenset({"captured"}): ("completed", "day3_verified"),
        frozenset({"unavailable"}): ("failed", "sources_unavailable"),
    }.get(frozenset(status), ("partial", "source_coverage_partial"))


def audit(state, plist, snapshot, now, baseline, second, *, booted_minute=None):
    """Rebuild the daily deltas without writing to the installed collector's state."""
    from incremental_source_history import _json

    now = now.astimezone(UTC)
    result = {"observed_at_utc": _timestamp(now), "scheduled_utc": _timestamp(DUE), "trigger": "unobserved"}
    try:
        result["plist_sha256"] = sha256(plist).hexdigest()
        result["launchd"] = _launchd(snapshot, _schedule(state, plist))
        if result["launchd"]["registration"] is None:
            raise ValueError("calendar registration is unverified")
        after_boot = _new_boot_boundary(booted_minute, second, now)
        prior_job = result["launchd"]
        if after_boot:
            # A calendar registration identifier can repeat across boots.
            # Verify the old run against its sealed terminal observation.
            prior_job = second["launchd"]
            result["booted_minute_utc"] = _timestamp(booted_minute)
        database, archive, channels = _inputs(state)
        log = state / "scheduler.log"
        _private(log, stat.S_ISREG)
        lines = log.read_bytes().split(b"\n")
        # print can expose its JSON bytes before its newline while the job is live.
        if lines.pop() and result["launchd"]["state"] != "running":
            raise ValueError("terminal scheduler log has an unterminated record")
        logs = [_json(line.decode("utf-8")) for line in lines if line]
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
            db.execute("PRAGMA query_only=ON")
            db.execute("BEGIN")
            reports, prior = _verify_prior(db, state, archive, channels, baseline, second, now,
                                            result["plist_sha256"], prior_job, logs)
            result["day2_manifest_sha256"] = reports[1]["manifest_sha256"]
            status, reason = _next(db, state, archive, channels, now, result, reports, prior, logs, after_boot)
    except (AttributeError, KeyError, OSError, TypeError, ValueError, sqlite3.Error):
        status, reason = "failed", "calendar_or_archive_evidence_invalid"
    return dict(result, state=status, reason=reason)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("state", type=Path)
    parser.add_argument("plist", type=Path)
    options = parser.parse_args()
    state, plist_path = options.state.absolute(), options.plist.absolute()
    try:
        _private(plist_path, stat.S_ISREG)
        plist = plist_path.read_bytes()
        prior = []
        for path, pin in BASELINE_PINS.items():
            raw = path.read_bytes()
            if sha256(raw).hexdigest() != pin:
                raise ValueError("frozen predecessor evidence changed")
            prior.append(json.loads(raw))
        if sha256(plist).hexdigest() != prior[1]["plist_sha256"]:
            raise ValueError("installed plist differs from the November 24 receipt")
        snapshot = _launchctl("print")
        loaded_paths = re.findall(r"(?m)^[ \t]*path = ([^\r\n]+)$", snapshot.stdout)
        if snapshot.returncode or loaded_paths[:1] != [str(plist_path)]:
            raise ValueError("installed calendar job uses a different plist")
        args = _schedule(state, plist)
        sys.path[:0] = args[6:8]
        booted_minute = _last_boot_minute()
        result = audit(state, plist, snapshot.stdout, datetime.now(UTC), *prior, booted_minute=booted_minute)
    except (OSError, KeyError, TypeError, ValueError, plistlib.InvalidFileException, subprocess.SubprocessError) as error:
        parser.error(str(error))
    print(json.dumps(result, indent=2, sort_keys=True))
    return 1 if result["state"] == "failed" else 0


if __name__ == "__main__":
    sys.exit(main())
