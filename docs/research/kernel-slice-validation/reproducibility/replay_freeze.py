"""Seal private, offline replay inputs. Run only against quiescent archives."""

import argparse
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3


def sha(data):
    return hashlib.sha256(data).hexdigest()


def content(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError("expected a regular evidence file")
    return path.read_bytes()


def immutable(path):
    if any(Path(str(path) + ext).exists() for ext in ("-wal", "-journal")):
        raise ValueError("use a checkpointed offline snapshot")
    if path.is_symlink() or not path.is_file():
        raise ValueError("database is missing or linked")
    return sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)


def freeze(shared, gateway, state, out):
    # The parent must already exist and be operator-private. Never reuse or overwrite a fixture.
    if not (state.is_dir() and not state.is_symlink()):
        raise ValueError("expected the archived state directory")
    roots = (state.resolve(), shared.parent.resolve(), gateway.parent.resolve())
    if any(out.resolve().is_relative_to(root) for root in roots):
        raise ValueError("fixture must be outside the original evidence directories")
    out.mkdir(mode=0o700)
    pin = {}
    with closing(immutable(shared)) as db:
        roots = db.execute("SELECT mission,directory FROM private_group_storage ORDER BY mission").fetchall()
        jobs = db.execute("SELECT mission,trigger,reply_id,retry_at FROM private_group_jobs ORDER BY mission").fetchall()
        if not roots or len(roots) != len(jobs) or any(not reply and retry >= 0 for _, _, reply, retry in jobs):
            raise ValueError("archive has open work")
    if any(Path(d) != state / mid for mid, d in roots):
        raise ValueError("unexpected archived state root")
    # Include the complete historical directory because snapshot hashes include earlier decisions.
    # Receipt-bound contract paths remain intact. Rebinding them would invalidate the audit.
    inputs = [(shared, Path("shared.sqlite"))]
    for item in sorted(state.rglob("*")):
        if item.is_symlink() or (not item.is_dir() and not item.is_file()):
            raise ValueError("unexpected entry in archived state")
        if item.is_file():
            if item.name.endswith(("-shm", "-wal", "-journal")):
                raise ValueError("use a quiescent, checkpointed private state snapshot")
            inputs.append((item, Path("states") / item.relative_to(state)))
    for source, name in inputs:
        target = out / name
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        data = content(source)
        target.write_bytes(data)
        target.chmod(0o400)
        pin[name.as_posix()] = sha(data)

    # Select only callback rows for the archived Missions. Gateway credentials are unnecessary.
    dest = out / "gateway.sqlite"
    with closing(immutable(gateway)) as origin, closing(sqlite3.connect(dest)) as copy:
        copy.execute("CREATE TABLE observed (trigger TEXT PRIMARY KEY, packet TEXT, envelope TEXT, nonce TEXT, ready INTEGER)")
        for _, trigger, _, _ in jobs:
            row, = origin.execute("SELECT trigger,packet,envelope,nonce,ready FROM observed WHERE trigger=?", (trigger,)).fetchall()
            copy.execute("INSERT INTO observed VALUES(?,?,?,?,?)", row)
        copy.commit()
    dest.chmod(0o400)
    pin[dest.name] = sha(content(dest))
    if any(sha(content(source)) != pin[name.as_posix()] for source, name in inputs):
        raise ValueError("archive changed during export")
    index = out / "fixture.json"
    index.write_text(json.dumps(dict(schema=1, original_state=str(state), original_database=str(shared), files=pin), sort_keys=True))
    index.chmod(0o400)
    return sha(content(index))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for option in ("shared", "gateway", "states", "out"):
        parser.add_argument("--"+option, type=Path, required=True)
    args = parser.parse_args()
    os.umask(0o077)
    print(freeze(args.shared.absolute(), args.gateway.absolute(), args.states.absolute(), args.out.absolute()))
