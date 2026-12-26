"""Capture the approved controller ledger and check actual in-flight work."""

from contextlib import ExitStack, closing
import os
from pathlib import Path
import sqlite3
from tempfile import mkstemp
from time import time_ns

from activate_controller import _sync
from field_controller_readback import _history_pin, _job_states
from field_legacy_cutover_guard import _unchanged_hold
from field_legacy_reconciliation import _controller_claim, _snapshot
from prepare_activation import _pin, _plain


class CutoverStore:
    def __init__(self, identity, snapshots):
        if (set(identity) != {"path", "device", "inode"}
                or any(type(identity[key]) is not int for key in ("device", "inode"))):
            raise ValueError("invalid approved ledger identity")
        self.identity = dict(identity)
        self.path = Path(identity["path"])
        self.snapshots = Path(snapshots)

    def check(self):
        _plain(self.path.parent, directory=True, private=True)
        _plain(self.path, private=True)
        stat = self.path.stat()
        if (stat.st_dev, stat.st_ino) != (self.identity["device"], self.identity["inode"]) or stat.st_nlink != 1:
            raise ValueError("controller ledger differs from its approved file identity")
        with self.path.open("rb") as file:
            header = file.read(20)
        if (header[:16] != b"SQLite format 3\0" or header[18:20] != b"\x01\x01"
                or any(os.path.lexists(str(self.path) + suffix) for suffix in ("-wal", "-shm"))):
            raise ValueError("controller cutover requires a rollback-journal SQLite ledger")

    def capture(self, release):
        from field_cutover_history import LedgerSnapshot

        self.check()
        self.snapshots.mkdir(mode=0o700, exist_ok=True)
        _plain(self.snapshots, directory=True, private=True)
        fd, name = mkstemp(suffix=".sqlite", dir=self.snapshots)
        os.close(fd)
        snapshot = Path(name)
        try:
            with closing(sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True)) as source:
                source.execute("PRAGMA query_only=ON")
                source.execute("BEGIN")
                source.execute("SELECT count(*) FROM sqlite_schema").fetchone()
                observed_at_ns = time_ns()
                with closing(sqlite3.connect(snapshot)) as target:
                    source.backup(target)
                    target.execute("PRAGMA journal_mode=DELETE")
            self.check()
            snapshot.chmod(0o400)
            _sync(snapshot)
            _sync(self.snapshots, directory=True)
            return LedgerSnapshot((snapshot, _pin(snapshot.read_bytes())), self.identity["device"],
                                  self.identity["inode"], release, observed_at_ns)
        except BaseException:
            snapshot.unlink(missing_ok=True)
            raise


def verify_quiet(snapshot, *, legacy_identity, private_prefix):
    """Accept only an exact untouched old continuation alongside otherwise quiet work."""
    with ExitStack() as stack:
        db = _snapshot(snapshot.reference, stack)
        active = [row[0] for row in db.execute(
            "SELECT id FROM attempts WHERE disposed=0 AND state IN ('pending','claimed','running','unknown')",
        )]
        if active:
            if legacy_identity is None or active != [legacy_identity["attempt"]]:
                raise ValueError("unapproved controller work in flight")
            claim, _, _ = _controller_claim(db, **legacy_identity)
            if claim["state"] != "claimed" or claim["native_id"] is not None:
                raise ValueError("original continuation has unexplained work in flight")
            _unchanged_hold(db, claim, False)
        if any(not facts["replied"] and not facts["blocked"] for facts in _job_states(db).values()):
            raise ValueError("private controller work in flight")
        if db.execute("""SELECT 1 FROM private_human_grants
                      WHERE consumed_at IS NULL AND expires_at>unixepoch() LIMIT 1""").fetchone():
            raise ValueError("current human grant prevents controller cutover")
        if db.execute("""SELECT 1 FROM feishu_projections WHERE platform_message IS NULL OR
                      (received IS NULL AND substr(mission,1,length(?))=?) LIMIT 1""",
                      (private_prefix, private_prefix)).fetchone():
            raise ValueError("unacknowledged projection prevents controller cutover")
        if db.execute("SELECT 1 FROM sqlite_schema WHERE name='private_field_admissions'").fetchone() and db.execute(
            """SELECT 1 FROM private_field_admissions f LEFT JOIN private_group_jobs j USING(mission)
               WHERE f.state!='released' OR j.reply_id IS NULL LIMIT 1""",
        ).fetchone():
            raise ValueError("field admission in flight")
        db.row_factory = None
        return _history_pin(db)
