"""Exercise Ubuntu rollout preflight against a real private journal fixture."""

from contextlib import closing
import json
import sqlite3

import pytest


@pytest.fixture
def journal(tmp_path):
    folder = tmp_path / "mission-feishu-gateway"
    folder.mkdir(mode=0o700)
    path = folder / "gateway.sqlite"
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript("""
            CREATE TABLE observed(trigger TEXT PRIMARY KEY, packet TEXT NOT NULL, ready INTEGER NOT NULL);
            CREATE TABLE accepted_work(trigger TEXT PRIMARY KEY, state TEXT NOT NULL);
            CREATE TABLE turns(trigger TEXT PRIMARY KEY, result TEXT, registered INTEGER NOT NULL);
            CREATE TABLE outbox(id TEXT PRIMARY KEY, recorded INTEGER NOT NULL);
            CREATE TABLE projection_answers(trigger TEXT PRIMARY KEY, answer TEXT NOT NULL);
            INSERT INTO projection_answers VALUES('old', 'historical');
        """)
    path.chmod(0o600)
    return path


def snapshot(path):
    from field_ubuntu_rollout import snapshot_journal

    return snapshot_journal(path)


def test_startup_recovery_can_have_work_when_existing_queue_checks_are_zero(journal):
    with closing(sqlite3.connect(journal)) as db, db:
        for trigger, sender_type, text, ready in (
            ("recovery", "app", "[MissionBridge original]", 1),
            ("settled", "bot", "[MissionBridge settled]", 1),
            ("human", "user", "[MissionBridge human]", 1),
            ("other", "bot", "unrelated bot message", 0),
        ):
            db.execute("INSERT INTO observed VALUES(?,?,?)", (trigger, json.dumps({"sender_type": sender_type,
                                                                                   "text": text}), ready))
        db.execute("INSERT INTO accepted_work VALUES('settled', 'done')")
    observed = snapshot(journal)
    assert observed.counts == {
        "accepted_work_pending": 0, "terminal_results_unregistered": 0, "outbox_unrecorded": 0,
        "turns_unfinished": 0, "unready_callbacks": 1, "startup_recovery_callbacks": 1,
    }


def test_same_quiet_stopped_journal_is_read_only(journal):
    from field_ubuntu_rollout import require_stopped_journal

    initial = (journal.stat(), journal.read_bytes())
    before = snapshot(journal)
    stopped = require_stopped_journal(before, journal)
    after = (journal.stat(), journal.read_bytes())
    assert stopped == before and not any(stopped.counts.values())
    assert (initial[0].st_mtime_ns, initial[0].st_mode, initial[1]) == (after[0].st_mtime_ns, after[0].st_mode, after[1])
    assert list(journal.parent.iterdir()) == [journal]


@pytest.mark.parametrize("change", ["pending", "unfinished", "rows", "same-bytes-different-inode", "symlink", "hardlink"])
def test_changed_identity_or_content_and_pending_work_fail_closed(journal, tmp_path, change):
    from field_ubuntu_rollout import require_stopped_journal

    if change in {"pending", "unfinished"}:
        with closing(sqlite3.connect(journal)) as db, db:
            if change == "pending":
                db.execute("INSERT INTO outbox VALUES('existing',0)")
            else:
                db.execute("INSERT INTO turns VALUES('existing',NULL,0)")
    before = snapshot(journal)
    if change == "rows":
        with closing(sqlite3.connect(journal)) as db, db:
            db.execute("UPDATE projection_answers SET answer='changed outside the pending tables'")
    elif change == "same-bytes-different-inode":
        replacement = journal.with_suffix(".replacement")
        replacement.write_bytes(journal.read_bytes())
        replacement.chmod(0o600)
        replacement.replace(journal)
    elif change == "symlink":
        target = tmp_path / "original.sqlite"
        journal.rename(target)
        journal.symlink_to(target)
    elif change == "hardlink":
        (tmp_path / "linked.sqlite").hardlink_to(journal)
    with pytest.raises(ValueError):
        require_stopped_journal(before, journal)


def test_preflight_rejects_wal_mode_without_creating_sidecars(journal):
    with closing(sqlite3.connect(journal)) as db:
        assert db.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
    before = set(journal.parent.iterdir())
    with pytest.raises(ValueError, match="rollback-journal"):
        snapshot(journal)
    assert set(journal.parent.iterdir()) == before
