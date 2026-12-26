"""Read the exact Mission journal before and after a separately authorized Ubuntu stop."""

from contextlib import closing
from dataclasses import dataclass
import os
from pathlib import Path
import sqlite3

from field_legacy_cutover_guard import _ledger_pin
from prepare_activation import _plain


_COUNTS = {
    "accepted_work_pending": "SELECT count(*) FROM accepted_work WHERE state='pending'",
    "terminal_results_unregistered": "SELECT count(*) FROM turns WHERE result IS NOT NULL AND registered=0",
    "outbox_unrecorded": "SELECT count(*) FROM outbox WHERE recorded=0",
    "turns_unfinished": "SELECT count(*) FROM turns WHERE result IS NULL",
    "unready_callbacks": "SELECT count(*) FROM observed WHERE ready=0",
    # Same saved callback selection as the sealed sender's GatewayBridge.recover.
    "startup_recovery_callbacks": """
        SELECT count(*) FROM observed o
        LEFT JOIN turns t ON t.trigger=o.trigger LEFT JOIN accepted_work w ON w.trigger=o.trigger
        WHERE t.trigger IS NULL AND coalesce(w.state,'')!='done'
          AND json_extract(o.packet,'$.sender_type') IN ('app','bot')
          AND json_extract(o.packet,'$.text') LIKE '[MissionBridge %'
    """,
}


@dataclass(frozen=True)
class JournalSnapshot:
    path: str
    device: int
    inode: int
    contents_sha256: str
    counts: dict[str, int]


def _journal_file(path):
    if (path.name != "gateway.sqlite" or path.parent.name != "mission-feishu-gateway"
            or _plain(path.parent, directory=True, private=True) != 0o700
            or _plain(path, private=True) != 0o600):
        raise ValueError("unexpected Mission gateway journal path or permissions")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as db_file:
        info, header = os.fstat(db_file.fileno()), db_file.read(20)
    if (info.st_nlink != 1 or not os.path.samestat(info, path.lstat())
            or header[:16] != b"SQLite format 3\0" or header[18:20] != b"\x01\x01"
            or any(os.path.lexists(str(path) + suffix) for suffix in ("-journal", "-wal", "-shm"))):
        raise ValueError("expected a unique rollback-journal SQLite file without sidecars")
    return info


def snapshot_journal(path):
    """Read the journal identity, content digest and six counts in one SQLite snapshot."""
    path = Path(path)
    try:
        before = _journal_file(path)
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=3)) as db:
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("PRAGMA query_only=ON")
            db.execute("BEGIN")
            counts = {key: db.execute(query).fetchone()[0] for key, query in _COUNTS.items()}
            contents_sha256 = _ledger_pin(db)
        after = _journal_file(path)
    except (OSError, sqlite3.Error) as error:
        raise ValueError("could not safely read the Mission gateway journal") from error
    if (not os.path.samestat(before, after) or before.st_size != after.st_size
            or before.st_mtime_ns != after.st_mtime_ns):
        raise ValueError("Mission gateway journal changed during readback")
    return JournalSnapshot(str(path), after.st_dev, after.st_ino, contents_sha256, counts)


def require_stopped_journal(before, path):
    """Verify journal equality after the caller independently witnesses writer retirement.

    Call between observations of the same stopped systemd unit and empty
    cgroup. This check covers only the Mission plugin journal. Admission,
    generic gateway startup replay and restart authorization are separate.
    """
    stopped = snapshot_journal(path)
    if stopped != before or any(stopped.counts.values()):
        raise ValueError("stopped Mission journal changed or has pending work")
    return stopped
