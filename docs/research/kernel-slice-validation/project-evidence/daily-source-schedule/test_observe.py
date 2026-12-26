"""Check that Day 2 claims require persisted launch and capture evidence."""

from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import plistlib
import sqlite3
import subprocess

import pytest

from schedule import render


HERE = Path(__file__).resolve().parent
INTEGRATION = HERE.parents[1] / "integration"
DAY1 = "2026-11-23T01:58:54Z"
DAY2 = "2026-11-24T01:58:03Z"
CALENDAR = "com.apple.launchd.calendarinterval"


def launchd(runs, *, active=False, exit_code=0):
    return f"""
    state = {"running" if active else "not running"}
    runs = {runs}
    last exit code = {exit_code if runs else "(never exited)"}
    event triggers = {{
        com.hermes.d5-source-capture.42 => {{
            stream = {CALENDAR}
        }}
    }}
    """


@pytest.fixture
def state(tmp_path, monkeypatch, request):
    monkeypatch.syspath_prepend(str(INTEGRATION))
    from daily_source_capture import collect_day
    from test_daily_source_capture import capture

    root = tmp_path / "state"
    root.mkdir(mode=0o700)
    archive = root / "archive"
    archive.mkdir(mode=0o700)
    channels = root / "channels.json"
    channels.write_bytes((HERE.parent / "daily-source-channels.json").read_bytes())
    channels.chmod(0o600)
    approved = json.loads(channels.read_bytes())
    database = root / "history.sqlite"

    def collect(when, disposition, *, github=()):
        def fixture_fetch(url, directory, *, follow_redirects):
            if disposition == "unavailable":
                raise TimeoutError
            if url == approved["github"]:
                issues = [{"url": f"https://api.github.com/repos/example/notes/issues/{number}",
                           "html_url": f"https://github.com/example/notes/issues/{number}",
                           "number": number} for number in github]
                data = {"items": issues, "incomplete_results": False}
            else:
                data = {"items": [], "has_more": disposition == "partial"}
            return capture(url, directory, data)

        return collect_day(database, archive, approved, when, fetch=fixture_fetch)

    prior = root / "first-day-report.json"
    prior.write_text(json.dumps(collect(DAY1, "partial", github=getattr(request, "param", ()))))
    database.chmod(0o600)
    baseline = {
        "observed_utc": DAY1,
        "report_sha256": sha256(prior.read_bytes()).hexdigest(),
        "artifacts_sha256": {
            path.relative_to(archive).as_posix(): sha256(path.read_bytes()).hexdigest()
            for path in archive.rglob("*")
            if path.is_file()
        },
    }
    log = root / "scheduler.log"
    log.touch(mode=0o600)
    plist = render(root, Path("/bin/python"), INTEGRATION, Path("/example/runtime"))
    return root, plist, baseline, collect, log


def observe(state, job, when, *, blame="", earlier=None):
    from observe import audit

    root, plist, baseline, _, _ = state
    arguments = "\n".join(plistlib.loads(plist)["ProgramArguments"])
    job += f"\narguments = {{\n{arguments}\n}}\n"
    return audit(
        root,
        plist,
        job,
        datetime.fromisoformat(when),
        baseline,
        blame=blame,
        earlier=earlier,
    )


def test_before_calendar_preserves_day_one_without_a_day_two_claim(state):
    result = observe(state, launchd(0), "2026-11-23T04:00:00Z")
    assert result["state"] == "pending"
    assert result["reason"] == "before_calendar"
    assert result["day1_verified"] is True
    assert result["trigger"] == "unobserved"
    assert result["day2_windows"] == 0


def test_future_dated_window_before_calendar_fails_validation(state):
    _, _, _, collect, _ = state
    collect(DAY2, "complete")
    result = observe(state, launchd(0), "2026-11-23T04:00:00Z")
    assert result["state"] == "failed"
    assert result["reason"] == "day2_record_before_calendar"


@pytest.mark.parametrize(
    ("coverage", "expected"),
    [
        ("complete", "completed"),
        ("partial", "partial"),
        ("unavailable", "failed"),
    ],
)
def test_matching_launch_stdout_sqlite_and_archive_checks_coverage(
    state, coverage, expected
):
    _, _, _, collect, log = state
    log.write_text(json.dumps(collect(DAY2, coverage)) + "\n")
    verdict = observe(state, launchd(1), "2026-11-24T02:02:00Z")
    assert verdict["state"] == expected
    assert verdict["trigger"] == "calendar_consistent"
    assert verdict["day2_observed_utc"] == DAY2
    assert verdict["day1_verified"] is True


def test_recorded_calendar_reason_must_match_the_same_launch(state):
    started = observe(state, launchd(1, active=True), DAY2, blame=CALENDAR)
    assert started["state"] == "pending"
    assert started["trigger"] == "calendar_confirmed"
    _, _, _, collect, log = state
    log.write_text(json.dumps(collect(DAY2, "complete")) + "\n")
    after = "2026-11-24T02:02:00Z"
    verdict = observe(state, launchd(1), after, earlier=started)
    assert verdict["trigger"] == "calendar_confirmed"
    assert (
        observe(state, launchd(2), after, earlier=started)["trigger"]
        == "calendar_consistent"
    )


def test_scheduled_replay_does_not_confirm_the_earlier_capture_origin(state):
    import observe as verifier

    root, plist, _, collect, log = state
    first_capture = "2026-11-24T02:00:00Z"
    natural_launch = "2026-11-24T02:03:00Z"
    original = collect(first_capture, "complete")
    verifier._store_calendar(
        root / "calendar-2026-11-24.json",
        {
            "trigger": "calendar_confirmed",
            "observed_at_utc": natural_launch,
            "launchd": {
                "state": "running",
                "runs": 1,
                "registration": "com.hermes.d5-source-capture.42",
            },
            "plist_sha256": sha256(plist).hexdigest(),
        },
    )
    replay = collect(natural_launch, "complete")
    assert replay == original
    log.write_text(json.dumps(replay) + "\n")

    verdict = observe(state, launchd(1), "2026-11-24T02:04:00Z")
    assert verdict["state"] == "completed"
    assert verdict["trigger"] == "calendar_replayed"
    assert verdict["day2_observed_utc"] == first_capture
    assert verdict["calendar_observed_utc"] == natural_launch


def test_separate_live_observer_time_does_not_confirm_capture_origin(state):
    _, _, _, collect, log = state
    log.write_text(json.dumps(collect(DAY2, "complete")) + "\n")
    live = observe(
        state, launchd(1, active=True), "2026-11-24T01:58:12Z", blame=CALENDAR
    )
    assert live["trigger"] == "calendar_confirmed"

    verdict = observe(state, launchd(1), "2026-11-24T02:02:00Z", earlier=live)
    assert verdict["state"] == "completed"
    assert verdict["trigger"] == "calendar_consistent"


@pytest.mark.parametrize("latest", [
    launchd(2, active=True),
    launchd(2, exit_code=1),
    launchd(0).replace("capture.42", "capture.73"),
])
@pytest.mark.parametrize("checked_at", ["2026-11-24T02:03:00Z", "2026-11-25T02:03:00Z"])
def test_later_launch_cannot_overwrite_exact_day2_result(state, latest, checked_at):
    from observe import _store_calendar

    root, plist, _, collect, log = state
    report = collect(DAY2, "complete")
    _store_calendar(root / "calendar-2026-11-24.json", {
        "trigger": "calendar_confirmed", "observed_at_utc": DAY2,
        "launchd": {"state": "running", "runs": 1, "registration": "com.hermes.d5-source-capture.42"},
        "plist_sha256": sha256(plist).hexdigest(),
    })
    log.write_text((json.dumps(report) + "\n") * 2)
    audited = observe(state, latest, checked_at)
    assert audited["state"] == "completed"
    assert audited["trigger"] == "calendar_confirmed"
    assert audited["day2_observed_utc"] == DAY2
    assert audited["calendar_receipt_is_prior_run"] is True

    log.write_text(json.dumps(report) + "\n" + json.dumps(dict(report, changed=True)) + "\n")
    assert observe(state, latest, checked_at)["state"] == "failed"


def test_later_launch_cannot_certify_a_different_capture_time(state):
    from observe import _store_calendar

    root, plist, _, collect, log = state
    log.write_text(json.dumps(collect(DAY2, "complete")) + "\n")
    _store_calendar(root / "calendar-2026-11-24.json", {
        "trigger": "calendar_confirmed", "observed_at_utc": "2026-11-24T01:58:07Z",
        "launchd": {"state": "running", "runs": 1, "registration": "com.hermes.d5-source-capture.42"},
        "plist_sha256": sha256(plist).hexdigest(),
    })
    later = observe(state, launchd(2, exit_code=1), "2026-11-25T02:03:00Z")
    assert later["reason"] == "launchd_failed"
    assert later["trigger"] == "unobserved"


@pytest.mark.parametrize(
    "scenario",
    [
        "calendar",
        "native_xpc",
        "other_pid",
        "other_reason",
        "write_failure",
        "xpc_missing_immediate_reason",
        "xpc_other_stream",
        "xpc_other_trigger",
        "unrelated_reason_mentions_calendar",
        "explicit_reason_contradicts_launchd",
    ],
)
def test_scheduled_process_records_its_own_trigger_before_capture(
    state, monkeypatch, scenario
):
    import observe as verifier
    from schedule import run_capture

    root, plist, baseline, collect, log = state
    if scenario == "xpc_other_trigger":
        plist = plistlib.dumps({**plistlib.loads(plist), "WatchPaths": [str(root)]})
        state = (root, plist, baseline, collect, log)
    installed = root / "private-agent.plist"
    installed.write_bytes(plist)
    installed.chmod(0o600)
    arguments = plistlib.loads(plist)["ProgramArguments"]
    pid = 1234
    receipt_available = scenario in {"calendar", "native_xpc"}
    scheduled_pid = pid + 1 if scenario == "other_pid" else pid
    loaded = launchd(1, active=True) + (
        f"\npath = {installed}\npid = {scheduled_pid}\narguments = {{\n"
        + "\n".join(arguments)
        + "\n}\n"
    )
    generic_xpc = scenario == "native_xpc" or scenario.startswith("xpc_")
    if generic_xpc and scenario != "xpc_missing_immediate_reason":
        loaded += "\nimmediate reason = xpc event\n"
    if scenario == "xpc_other_stream":
        loaded += "\nstream = com.apple.fsevents.matching\n"
    if scenario == "explicit_reason_contradicts_launchd":
        loaded += "\nimmediate reason = non-ipc demand\n"
    actual_queries = []

    def query(action, target=None):
        actual_queries.append((action, target))
        if generic_xpc:
            reason = "xpc event"
        elif scenario == "other_reason":
            reason = "non-ipc demand"
        elif scenario == "unrelated_reason_mentions_calendar":
            reason = f"non-ipc demand; configured stream: {CALENDAR}"
        else:
            reason = f"event: {CALENDAR}"
        output = loaded if action == "print" else reason
        return subprocess.CompletedProcess([], 0, stdout=output)

    monkeypatch.setattr(verifier, "_launchctl", query)
    evidence = root / "calendar-2026-11-24.json"
    if scenario == "write_failure":

        def deny_install(*args):
            raise PermissionError

        monkeypatch.setattr(verifier.os, "link", deny_install)

    def record(private_state, now):
        result = verifier.record_calendar(private_state, installed, arguments, now, pid)
        assert result is receipt_available

    def collect_with_receipt(database, archive, channels, when):
        assert evidence.exists() is receipt_available
        if receipt_available:
            assert evidence.stat().st_mode & 0o777 == 0o600
            receipt = json.loads(evidence.read_bytes())
            assert receipt == {
                "trigger": "calendar_confirmed",
                "observed_at_utc": DAY2,
                "launchd": {
                    "state": "running",
                    "registration": "com.hermes.d5-source-capture.42",
                    "runs": 1,
                },
                "plist_sha256": sha256(plist).hexdigest(),
            }
        return collect(when, "complete")

    report = run_capture(
        root,
        datetime.fromisoformat(DAY2),
        collect_with_receipt,
        calendar_observer=record,
    )
    log.write_text(json.dumps(report) + "\n")
    assert actual_queries[0] == ("print", None)
    if scenario != "other_pid":
        assert actual_queries[1:] == [("blame", str(pid))]
    else:
        assert len(actual_queries) == 1
    after = "2026-11-24T02:02:00Z"
    result = observe(state, launchd(1), after)
    assert result["state"] == "completed"
    assert result["trigger"] == (
        "calendar_confirmed" if receipt_available else "calendar_consistent"
    )
    if receipt_available:
        before = evidence.read_bytes()
        assert (
            verifier.record_calendar(
                root, installed, arguments, datetime.fromisoformat(after), pid
            )
            is False
        )
        assert evidence.read_bytes() == before
        evidence.chmod(0o644)
        assert observe(state, launchd(1), after)["trigger"] == "calendar_consistent"
    assert not list(root.glob(".calendar-*"))


def test_manual_archive_and_mismatched_raw_bytes_are_not_calendar_evidence(state):
    root, _, _, collect, log = state
    report = collect(DAY2, "complete")
    after = "2026-11-24T02:02:00Z"
    assert observe(state, launchd(0), after)["reason"] == "missing_launchd_run"
    log.write_text(json.dumps(report) + "\n")
    raw = next((root / "archive" / DAY2[:10] / "captures").iterdir())
    raw.write_bytes(b"tampered")
    verdict = observe(state, launchd(1), after)
    assert verdict["state"] == "failed"
    assert verdict["reason"] == "day2_evidence_invalid"


def test_matching_stdout_and_first_seen_cannot_add_an_identity_absent_from_raw_captures(state):
    root, _, _, collect, log = state
    report = collect(DAY2, "complete")
    absent = "gh:example/notes:999"
    report["new_records"] = [absent]
    report["observations"][absent] = {
        "captures": {"github": report["coverage"]["github"]["sha256"]},
        "text_sha256": [], "first_seen_utc": DAY2,
    }
    with sqlite3.connect(root / "history.sqlite") as db:
        db.execute("INSERT INTO discovery_records VALUES (?, ?)", (absent, DAY2))
        db.execute("UPDATE discovery_windows SET report=? WHERE observed_utc=?", (json.dumps(report), DAY2))
    log.write_text(json.dumps(report) + "\n")
    started = observe(state, launchd(1, active=True), DAY2, blame=CALENDAR)
    verdict = observe(state, launchd(1), "2026-11-24T02:02:00Z", earlier=started)
    assert verdict["state"] == "failed" and verdict["reason"] == "day2_evidence_invalid"


@pytest.mark.parametrize("state", [(42,)], indirect=True)
def test_two_frozen_raw_windows_independently_distinguish_new_and_repeated_records(state):
    root, _, _, collect, log = state
    log.write_text(json.dumps(collect(DAY2, "complete", github=(42, 43))) + "\n")
    archive = root / "archive"
    paths = [root / "history.sqlite", *(path for path in archive.rglob("*") if path.is_file())]
    frozen_bytes = {path: path.read_bytes() for path in paths}
    started = observe(state, launchd(1, active=True), DAY2, blame=CALENDAR)
    cutoff = "2026-11-24T02:02:00Z"
    verdict = observe(state, launchd(1), cutoff, earlier=started)
    assert verdict["state"] == "completed" and verdict["trigger"] == "calendar_confirmed"
    assert verdict["delta_replay_verified"] is True
    assert (verdict["observed_records"], verdict["repeated_records"], verdict["new_records"]) == (2, 1, 1)
    assert {path: path.read_bytes() for path in paths} == frozen_bytes


def test_nonzero_exit_and_missing_completed_output_are_failures(state):
    after = "2026-11-24T02:02:00Z"
    assert observe(state, launchd(1, exit_code=1), after)["reason"] == "launchd_failed"
    assert observe(state, launchd(1), after)["reason"] == "missing_day2_record"
