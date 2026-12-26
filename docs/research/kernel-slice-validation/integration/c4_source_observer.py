"""Apply one authorized original local worker capture without starting the worker.

The controller profile provisions c4-source-observer/policy.json, which pins
manifest.json, the local native route and the existing ordinary v6 ledger's
absolute database path. Both policy files are owner-private. The command
argument only selects an event from the pinned manifest.
"""

import argparse
from contextlib import closing, contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import stat
import time
from types import SimpleNamespace

from collab_runtime import wire
from collab_runtime.feishu_bridge import _BoundStore
from collab_runtime.store import Rejected, canonical, digest
from hermes_constants import get_hermes_home

from c4_authorized_commands import _PRIVATE_MISSIONS
from c4_sealed_source_connector import (
    CaptureGrant,
    CaptureScope,
    _authorize,
    _capture,
    apply_sealed_capture,
)
from private_evidence_handoff import exact_capture
from private_mission_transport import Route, validate_receipt
from private_primary_evidence_identity import _unique_fields


MAX_CONTROL_BYTES = 64 * 1024
MAX_RECEIPT_BYTES = 2 * 1024 * 1024
MAX_CAPTURE_BYTES = 256 * 1024
MODE = "public_research"


def _private(path, info, kind):
    if not kind(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise ValueError(f"{path.name} is not an owner-private path")


def _directory(path):
    if not path.is_absolute() or path.resolve() != path:
        raise ValueError(f"{path.name} is not an owner-private canonical directory")
    _private(path, path.lstat(), stat.S_ISDIR)
    return path


def _read(directory, name, limit):
    if Path(name).name != name:
        raise ValueError("invalid archive member")
    parent = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        _private(directory, os.fstat(parent), stat.S_ISDIR)
        descriptor = os.open(
            name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=parent
        )
        with os.fdopen(descriptor, "rb") as source:
            info = os.fstat(source.fileno())
            _private(Path(name), info, stat.S_ISREG)
            if info.st_size > limit:
                raise ValueError("archive member exceeds permitted byte count")
            data = source.read(limit + 1)
    except OSError as error:
        raise ValueError("expected an owner-private archive member") from error
    finally:
        os.close(parent)
    if len(data) != info.st_size or len(data) > limit:
        raise ValueError("archive member byte count changed")
    return data


def _invalid_constant(_):
    raise ValueError("invalid JSON constant")


def _object(raw):
    value = json.loads(
        raw.decode("utf-8"),
        object_pairs_hook=_unique_fields,
        parse_constant=_invalid_constant,
    )
    if not isinstance(value, dict):
        raise ValueError("expected a JSON object")
    return value


def _fields(value, expected, message):
    if not isinstance(value, dict) or set(value) != set(expected.split()):
        raise ValueError(message)


def _approval(root, event):
    policy = _object(_read(root, "policy.json", MAX_CONTROL_BYTES))
    _fields(policy, "schema database route manifest_sha256", "invalid local policy")
    route = policy["route"]
    _fields(route, "state hostname sha256", "expected a local native route")
    raw = _read(root, "manifest.json", MAX_CONTROL_BYTES)
    if sha256(raw).hexdigest() != policy["manifest_sha256"]:
        raise ValueError("source manifest differs from controller policy")
    manifest = _object(raw)
    _fields(manifest, "schema grants", "invalid source manifest")
    if type(policy["schema"]) is not int or policy["schema"] != 1:
        raise ValueError("invalid local policy version")
    if type(manifest["schema"]) is not int or manifest["schema"] != 1:
        raise ValueError("invalid source manifest version")
    if not isinstance(manifest["grants"], dict) or event not in manifest["grants"]:
        raise ValueError("unknown source event")
    entry = manifest["grants"][event]
    _fields(
        entry,
        "principal scope valid_from expires_at original_mission original_attempt native_id "
        "packet_sha256 receipt_sha256",
        "incomplete source grant",
    )
    scope = CaptureScope(**entry["scope"])
    if scope.event_id != event:
        raise ValueError("source grant differs from selected event")
    wire.ids(event, entry["principal"], entry["original_mission"], entry["original_attempt"], entry["native_id"])
    return Path(policy["database"]), route, entry, scope


def _clock(entry):
    def current():
        now = time.time()
        start, expires = entry["valid_from"], entry["expires_at"]
        if type(start) is not int or type(expires) is not int or not 0 <= start <= now < expires:
            raise ValueError("source grant expired or not yet valid")
        return now

    return current


def _original(route, entry, url):
    archive = _directory(Path(route["state"]))
    original = (entry["original_mission"], entry["original_attempt"])
    folder = _directory(archive / digest(original))
    packet_raw = _read(folder, "packet.json", MAX_CONTROL_BYTES)
    packet = _object(packet_raw)
    if (
        sha256(packet_raw).hexdigest() != entry["packet_sha256"]
        or (packet.get("mission"), packet.get("attempt")) != original
    ):
        raise ValueError("original packet differs from source grant")
    receipt_raw = _read(folder, "progress.json", MAX_RECEIPT_BYTES)
    receipt = _object(receipt_raw)
    if (
        sha256(receipt_raw).hexdigest() != entry["receipt_sha256"]
        or receipt.get("mode") != MODE
        or receipt.get("fingerprint") != digest([packet, MODE])
        or receipt.get("status") != "completed"
        or receipt.get("native_id") != entry["native_id"]
    ):
        raise ValueError("original terminal receipt differs from source grant")
    validate_receipt(route, packet, receipt)
    matching = [cap for cap in receipt["captures"] if cap["requested_url"] == url]
    if len(matching) != 1:
        raise ValueError("receipt must contain one exact original source")
    source = matching[0]
    if not exact_capture(source) or source["bytes"] > MAX_CAPTURE_BYTES:
        raise ValueError("original source capture is incomplete or exceeds its bound")
    raw_path = Route(route).capture_path(packet, source)
    raw = _read(_directory(folder / "captures"), raw_path.name, source["bytes"])
    if len(raw) != source["bytes"] or sha256(raw).hexdigest() != source["sha256"]:
        raise ValueError("capture bytes differ from original receipt")
    return receipt_raw, raw


def _file_identity(path):
    info = path.lstat()
    _private(path, info, stat.S_ISREG)
    if info.st_nlink != 1:
        raise ValueError("expected a single owner-private controller ledger")
    return info.st_dev, info.st_ino


def _active_wal_identity(path, db):
    if db.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
        return ()
    return tuple(
        _file_identity(path.with_name(path.name + suffix)) for suffix in ("-wal", "-shm")
    )


def _require_v6(db):
    if db.execute("PRAGMA user_version").fetchone()[0] != 6:
        raise ValueError("expected an existing v6 controller ledger")


def _require_ordinary(db, mission):
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    for table in tables.intersection(_PRIVATE_MISSIONS):
        if db.execute(
            f"SELECT 1 FROM {table} WHERE {_PRIVATE_MISSIONS[table]}", (mission,)
        ).fetchone():
            raise ValueError("source observer requires an ordinary collaboration")


@contextmanager
def _ledger(path):
    _directory(path.parent)
    original = _file_identity(path)
    uri = path.as_uri()
    with closing(sqlite3.connect(uri + "?mode=ro", uri=True)) as db:
        db.execute("PRAGMA query_only = ON")
        _require_v6(db)
    if _file_identity(path) != original:
        raise ValueError("controller ledger changed during preflight")
    with closing(sqlite3.connect(uri + "?mode=rw", uri=True)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("BEGIN IMMEDIATE")
        if _file_identity(path) != original:
            raise ValueError("controller ledger changed during preflight")
        _require_v6(db)
        sidecars = _active_wal_identity(path, db)
        yield db
        if _file_identity(path) != original or _active_wal_identity(path, db) != sidecars:
            raise ValueError("controller ledger changed before commit")


def observe_event(event):
    root = _directory(get_hermes_home() / "c4-source-observer")
    approval = _approval(root, event)
    database, route, entry, scope = approval
    clock = _clock(entry)
    clock()
    receipt, raw = _original(route, entry, scope.source_url)
    principal = entry["principal"]
    grant = CaptureGrant(principal, scope, entry["receipt_sha256"])
    _authorize(scope, principal, grant, receipt)
    _, observed, _ = _capture(scope, receipt, raw, grant.native_receipt_sha256)
    if observed.timestamp() > clock():
        raise ValueError("native source capture is in the future")

    def require_current_grant():
        if _approval(root, event) != approval:
            raise ValueError("source grant changed during preflight")
        clock()

    with _ledger(database) as db:
        require_current_grant()
        _require_ordinary(db, scope.mission)
        kernel = SimpleNamespace(store=_BoundStore(db), clock=clock)
        result = apply_sealed_capture(
            kernel, principal=principal, scope=scope, grant=grant,
            native_receipt=receipt, captured_bytes=raw,
        )
        require_current_grant()
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("event")
    args = parser.parse_args()
    try:
        result = observe_event(args.event)
    except (KeyError, OSError, Rejected, sqlite3.Error, TypeError, ValueError) as error:
        parser.error(str(error))
    print(canonical(result))


if __name__ == "__main__":
    main()
