"""Verify the third calendar capture in a disposable history with no network."""

from datetime import datetime
from hashlib import sha256
import json
import plistlib
import sqlite3

import pytest

from observe import _store_calendar
from test_observe import DAY2, launchd, observe, state


DAY3 = "2026-11-25T01:58:04Z"
AFTER = "2026-11-25T02:04:00Z"


def _receipt(root, plist, timestamp, run, *, stamp=None):
    _store_calendar(root / f"calendar-{timestamp[:10]}.json", {
        "trigger": "calendar_confirmed",
        "observed_at_utc": stamp or timestamp,
        "launchd": {
            "state": "running", "runs": run, "registration": "com.hermes.d5-source-capture.42",
        },
        "plist_sha256": sha256(plist).hexdigest(),
    })


@pytest.fixture
def prior(state):
    root, plist, _, collect, log = state
    report = collect(DAY2, "partial", github=(2, 3))
    log.write_text(json.dumps(report) + "\n")
    _receipt(root, plist, DAY2, 1)
    return observe(state, launchd(1), "2026-11-24T02:04:00Z")


def _audit(state, prior, *, when=AFTER, job=None, **boot):
    import observe_next

    root, plist, baseline, _, _ = state
    args = "\n".join(plistlib.loads(plist)["ProgramArguments"])
    snapshot = (job or launchd(2)) + f"\narguments = {{\n{args}\n}}\n"
    return observe_next.audit(root, plist, snapshot, datetime.fromisoformat(when), baseline, prior, **boot)


@pytest.mark.parametrize("state", [(1, 2)], indirect=True)
def test_confirmation_uses_prior_two_day_union_and_preserves_partial_coverage(state, prior):
    root, plist, _, collect, log = state
    third = collect(DAY3, "partial", github=(1, 3, 4))
    with log.open("a") as log_file:
        log_file.write(json.dumps(third) + "\n")
    _receipt(root, plist, DAY3, 2)
    paths = [root / "history.sqlite", log, *[path for path in root.rglob("*.json") if path.is_file()]]
    before = {path: path.read_bytes() for path in paths}

    result = _audit(state, prior)
    assert result["trigger"] == "calendar_confirmed"
    assert result["state"] == "partial"
    assert (result["observed_records"], result["repeated_records"], result["new_records"]) == (3, 2, 1)
    assert result["day2_manifest_sha256"] == prior["day2_manifest_sha256"]
    assert result["day3_manifest_sha256"] == third["manifest_sha256"]
    assert {path: path.read_bytes() for path in paths} == before


@pytest.mark.parametrize("state", [(1, 2)], indirect=True)
def test_pre_calendar_read_only_never_credits_a_future_window(state, prior):
    pending = _audit(state, prior, when="2026-11-24T08:00:00Z", job=launchd(1))
    assert (pending["state"], pending["reason"], pending["day3_windows"]) == ("pending", "before_calendar", 0)

    _, _, _, collect, _ = state
    collect(DAY3, "complete", github=(4,))
    premature = _audit(state, prior, when="2026-11-24T08:00:00Z", job=launchd(1))
    assert (premature["state"], premature["reason"]) == ("failed", "day3_record_before_calendar")


@pytest.mark.parametrize("state", [(1, 2)], indirect=True)
def test_reused_calendar_registration_after_boot_can_wait_and_confirm(state, prior):
    before_due = "2026-11-24T12:24:00Z"
    boot = datetime.fromisoformat("2026-11-24T12:08:00Z")
    waiting = _audit(state, prior, when=before_due, job=launchd(0), booted_minute=boot)
    assert (waiting["state"], waiting["reason"], waiting["day3_windows"]) == ("pending", "before_calendar", 0)

    root, plist, _, collect, log = state
    report = collect(DAY3, "complete", github=(4,))
    with log.open("a") as log_file:
        log_file.write(json.dumps(report) + "\n")
    _receipt(root, plist, DAY3, 1)
    result = _audit(state, prior, job=launchd(1), booted_minute=boot)
    assert (result["state"], result["trigger"], result["new_records"]) == ("completed", "calendar_confirmed", 1)


@pytest.mark.parametrize("state", [(1, 2)], indirect=True)
def test_reused_ordinal_requires_independent_nonoverlapping_boot_evidence(state, prior):
    before_due = "2026-11-24T12:24:00Z"
    for boot in (None, datetime.fromisoformat("2026-11-24T01:00:00Z"), datetime.fromisoformat("2026-11-24T12:25:00Z")):
        result = _audit(state, prior, when=before_due, job=launchd(0), booted_minute=boot)
        assert (result["state"], result["trigger"]) == ("failed", "unobserved")

    root, plist, _, collect, log = state
    report = collect(DAY3, "complete", github=(4,))
    with log.open("a") as log_file:
        log_file.write(json.dumps(report) + "\n")
    _receipt(root, plist, DAY3, 1)
    for boot in (None, datetime.fromisoformat("2026-11-25T01:58:00Z"), datetime.fromisoformat("2026-11-25T02:00:00Z")):
        result = _audit(state, prior, job=launchd(1), booted_minute=boot)
        assert (result["state"], result["trigger"]) == ("failed", "unobserved")


@pytest.mark.parametrize("state", [(1, 2)], indirect=True)
@pytest.mark.parametrize("corruption", [
    "missing_receipt", "later_receipt", "changed_predecessor", "changed_predecessor_run", "conflicting_log",
])
def test_natural_confirmation_requires_exact_retained_evidence(state, prior, corruption):
    root, plist, _, collect, log = state
    report = collect(DAY3, "complete", github=(1, 4))
    with log.open("a") as log_file:
        log_file.write(json.dumps(report) + "\n")
        if corruption == "conflicting_log":
            log_file.write(json.dumps(dict(report, observations=[])) + "\n")
    if corruption != "missing_receipt":
        stamp = "2026-11-25T01:58:14Z" if corruption == "later_receipt" else None
        _receipt(root, plist, DAY3, 2, stamp=stamp)
    if corruption == "changed_predecessor":
        prior = dict(prior, day2_manifest_sha256="0" * 64)
    if corruption == "changed_predecessor_run":
        prior = dict(prior, launchd=dict(prior["launchd"], runs=2))

    result = _audit(state, prior)
    assert result["state"] == "failed"
    assert result["trigger"] == "unobserved"


@pytest.mark.parametrize("state", [(1, 2)], indirect=True)
def test_third_day_matching_log_and_db_cannot_invent_a_source_record(state, prior):
    root, plist, _, collect, log = state
    report = collect(DAY3, "complete", github=(4,))
    absent = "gh:example/notes:999"
    report["new_records"].append(absent)
    report["observations"][absent] = {
        "captures": {"github": report["coverage"]["github"]["sha256"]},
        "text_sha256": [],
        "first_seen_utc": DAY3,
    }
    with sqlite3.connect(root / "history.sqlite") as db:
        db.execute("INSERT INTO discovery_records VALUES (?, ?)", (absent, DAY3))
        db.execute("UPDATE discovery_windows SET report=? WHERE observed_utc=?", (json.dumps(report), DAY3))
    with log.open("a") as log_file:
        log_file.write(json.dumps(report) + "\n")
    _receipt(root, plist, DAY3, 2)

    assert _audit(state, prior)["state"] == "failed"


@pytest.mark.parametrize("state", [(1, 2)], indirect=True)
def test_committed_window_waits_for_own_running_calendar_stdout(state, prior):
    root, plist, _, collect, log = state
    report = collect(DAY3, "complete", github=(4,))
    _receipt(root, plist, DAY3, 2)

    running = _audit(state, prior, job=launchd(2, active=True))
    assert (running["state"], running["reason"], running["trigger"]) == (
        "pending", "launchd_running", "unobserved",
    )
    assert _audit(state, prior)["state"] == "failed"

    with log.open("a") as log_file:
        log_file.write(json.dumps(report) + "\n")
    verified = _audit(state, prior)
    assert (verified["state"], verified["trigger"]) == ("completed", "calendar_confirmed")


@pytest.mark.parametrize("state", [(1, 2)], indirect=True)
def test_retained_receipt_requires_an_identified_loaded_calendar_job(state, prior):
    root, plist, _, collect, log = state
    report = collect(DAY3, "complete", github=(4,))
    with log.open("a") as log_file:
        log_file.write(json.dumps(report) + "\n")
    _receipt(root, plist, DAY3, 2)

    unbound = launchd(2).replace("com.hermes.d5-source-capture.42", "unrelated-job.42")
    report = _audit(state, prior, job=unbound)
    assert (report["state"], report["trigger"]) == ("failed", "unobserved")

    reregistered = launchd(0).replace("com.hermes.d5-source-capture.42", "com.hermes.d5-source-capture.73")
    report = _audit(state, prior, job=reregistered)
    assert (report["state"], report["trigger"]) == ("completed", "calendar_confirmed")


@pytest.mark.parametrize("state", [(1, 2)], indirect=True)
@pytest.mark.parametrize(("tail", "while_running"), [
    ("fragment", "pending"),
    ("valid_without_newline", "pending"),
    ("malformed_complete_then_fragment", "failed"),
])
def test_only_running_job_may_have_an_unterminated_final_line(state, prior, tail, while_running):
    root, plist, _, collect, log = state
    report = collect(DAY3, "complete", github=(4,))
    _receipt(root, plist, DAY3, 2)
    valid = log.read_bytes()
    rendered = json.dumps(report).encode()
    fragments = {
        "fragment": rendered[:15],
        "valid_without_newline": rendered,
        "malformed_complete_then_fragment": b"{broken\n" + rendered[:15],
    }
    log.write_bytes(valid + fragments[tail])

    running = _audit(state, prior, job=launchd(2, active=True))
    assert (running["state"], running["trigger"]) == (while_running, "unobserved")
    terminal = _audit(state, prior)
    assert (terminal["state"], terminal["trigger"]) == ("failed", "unobserved")

    log.write_bytes(valid + rendered + b"\n")
    assert _audit(state, prior)["trigger"] == "calendar_confirmed"
