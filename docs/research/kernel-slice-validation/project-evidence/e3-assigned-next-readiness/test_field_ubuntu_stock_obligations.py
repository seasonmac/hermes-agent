"""Exercise the stock restart inventory against private disposable profile files."""

from contextlib import closing
from datetime import UTC, datetime
import json
import sqlite3

import pytest


NOW = datetime(2026, 11, 24, 7, tzinfo=UTC)
OLD = {"pid": 123, "invocation_sha256": "a" * 64, "process_start_sha256": "b" * 64}


@pytest.fixture
def profile(tmp_path):
    home = tmp_path.resolve() / "profile"
    home.mkdir(mode=0o700)
    with sqlite3.connect(home / "state.db") as db:
        db.executescript("""
            CREATE TABLE gateway_routing(scope TEXT, session_key TEXT, entry_json TEXT);
            CREATE TABLE delivery_obligations(
                state TEXT, attempts INT, created_at REAL, platform TEXT, adapter_profile TEXT,
                owner_pid INT, owner_started_at INT);
            CREATE TABLE session_admissions(target_session_id TEXT, status TEXT, outcome TEXT, admission_id TEXT);
            CREATE TABLE async_delegations(
                state TEXT, delivery_state TEXT, event_json TEXT, completed_at REAL, dispatched_at REAL);
            CREATE TABLE resumable_subagents(state TEXT, record_json TEXT, expires_at REAL);
            CREATE TABLE sessions(id TEXT, handoff_state TEXT);
            CREATE TABLE state_meta(key TEXT, value TEXT);
        """)
    scope = {
        "launch_home": str(home), "served_profiles": {"default": str(home)}, "cron_homes": [str(home)],
        "delivery_ledger_enabled": True, "delivery_targets": [["feishu", "default"], ["feishu", None]],
        "home_restart_notice_targets": 0, "unreviewed_startup_hooks": 0, "kanban_boards": [],
        "auto_resume_homes": [], "resume_freshness_seconds": 3600, "horizon_seconds": 240,
        "source_identity_sha256": "c" * 64,
    }
    return home, scope


def _read(scope, phase):
    from field_ubuntu_stock_obligations import stock_scope_sha256

    witness = {
        "active": phase == "running", "pid": OLD["pid"] if phase == "running" else 0,
        "invocation_sha256": OLD["invocation_sha256"],
        "process_start_sha256": OLD["process_start_sha256"] if phase == "running" else None,
        "active_work": 0 if phase == "running" else None,
        "cgroup_empty": phase == "stopped", "retired_process_gone": phase == "stopped",
        "scope_sha256": stock_scope_sha256(scope),
    }
    return witness


def _snapshot(scope, phase="running", read_service=None):
    from field_ubuntu_stock_obligations import snapshot_stock_obligations

    return snapshot_stock_obligations(
        scope, retiring=OLD, read_service=read_service or (lambda: _read(scope, phase)), phase=phase, now=NOW,
    )


def test_counts_stock_restart_work_without_writing_or_double_counting_history(profile):
    home, scope = profile
    db_path = home / "state.db"
    stamp = NOW.timestamp()
    with sqlite3.connect(db_path) as db:
        db.executemany("INSERT INTO delivery_obligations VALUES(?,?,?,?,?,?,?)", [
            ("pending", 0, stamp - 30, "feishu", "default", 123, 42),
            ("failed", 3, stamp - 30, "feishu", "default", 123, 42),
            ("pending", 0, stamp - 30, "feishu", "unavailable", 123, 42),
        ])
        db.executemany("INSERT INTO session_admissions VALUES(?,?,?,?)",
                       [("open", "queued", None, "a"), ("paused", "queued", None, "b"),
                        ("paused", "unknown", None, "c")])
        db.execute("INSERT INTO async_delegations VALUES(?,?,?,?,?)", ("finished", "pending", "{}", stamp, stamp))
        db.execute("INSERT INTO state_meta VALUES(?,?)", ("heartbeat:abc", json.dumps(
            {"status": "active", "prompt": "private example", "created_at": stamp, "interval_seconds": 600})))
    sessions = home / "sessions"
    sessions.mkdir()
    (sessions / "sessions.json").write_text(json.dumps({
        "older": {"resume_pending": True, "resume_reason": "restart_timeout", "updated_at": NOW.isoformat()}
    }))
    before = db_path.stat().st_mtime_ns, db_path.read_bytes()

    report = _snapshot(scope)
    assert report["actionable"]["delivery_replays"] == 1
    assert report["actionable"]["queued_session_admissions"] == 1
    assert report["actionable"]["delegation_completions"] == 1
    assert report["actionable"]["legacy_resumes"] == 1
    assert report["actionable"]["scheduled_heartbeats"] == 0
    assert report["preserved"]["delivery_held_or_expired"] == 2
    assert report["preserved"]["unknown_session_admissions"] == 1
    assert "private example" not in json.dumps(report) and str(home) not in json.dumps(report)
    assert (db_path.stat().st_mtime_ns, db_path.read_bytes()) == before


def test_separately_witnessed_stopped_state_counts_work_created_during_drain(profile):
    home, scope = profile
    assert _snapshot(scope)["zero_actionable"] is True
    (home / ".restart_pending.json").write_text("{}")
    with sqlite3.connect(home / "state.db") as db:
        db.execute("INSERT INTO session_admissions VALUES(?,?,?,?)", ("new", "queued", None, "input"))
    report = _snapshot(scope, "stopped")
    assert report["phase"] == "stopped" and report["zero_actionable"] is False
    assert report["actionable"]["lifecycle_markers"] == report["actionable"]["queued_session_admissions"] == 1


def test_scope_unknown_and_service_or_store_drift_fail_closed(profile):
    home, scope = profile
    anchor = _read(scope, "running")
    with pytest.raises(ValueError, match="scope"):
        _snapshot({**scope, "delivery_ledger_enabled": None})
    with pytest.raises(ValueError, match="service"):
        _snapshot(scope, read_service=lambda: dict(anchor, scope_sha256="0" * 64))
    stopped = _read(scope, "stopped")
    with pytest.raises(ValueError, match="service"):
        _snapshot(scope, "stopped", read_service=lambda: dict(stopped, retired_process_gone=False))
    snapshots = iter((anchor, dict(anchor, active_work=1)))
    with pytest.raises(ValueError, match="service"):
        _snapshot(scope, read_service=lambda: next(snapshots))
    (home / "processes.json").write_text("not JSON")
    with pytest.raises(ValueError, match="stock"):
        _snapshot(scope)


def test_authorized_sessions_directory_override_and_sidecar_free_wal_are_read_only(profile):
    home, scope = profile
    sessions = home / "alternate-sessions"
    sessions.mkdir()
    scope["launch_sessions_dir"] = str(sessions)
    (sessions / "sessions.json").write_text(json.dumps({
        "legacy": {"resume_pending": True, "resume_reason": "restart_interrupted", "updated_at": NOW.isoformat()}
    }))
    path = home / "state.db"
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
    before = sorted(home.iterdir()), path.read_bytes()
    assert _snapshot(scope)["actionable"]["legacy_resumes"] == 1
    assert (sorted(home.iterdir()), path.read_bytes()) == before


def test_wal_contains_committed_work_and_final_service_witness_cannot_hide_updates(profile):
    home, scope = profile
    with closing(sqlite3.connect(home / "state.db")) as writer:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("INSERT INTO session_admissions VALUES(?,?,?,?)", ("lane", "queued", None, "x"))
        writer.commit()
        assert _snapshot(scope)["actionable"]["queued_session_admissions"] == 1

        reads = 0

        def read_service():
            nonlocal reads
            reads += 1
            if reads == 2:
                writer.execute("INSERT INTO session_admissions VALUES(?,?,?,?)", ("other", "queued", None, "y"))
                writer.commit()
            return _read(scope, "running")

        with pytest.raises(ValueError, match="stock"):
            _snapshot(scope, read_service=read_service)
