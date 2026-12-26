"""Verify the only allowed local ledger delta by replaying an original result."""

from contextlib import ExitStack, closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace


_RESULT_KEYS = {
    "attempt_id", "chat_id", "trigger_message_id", "native_session_id", "native_turn_id", "kind", "body",
}
_EVENTS = ("transport_accepted", "terminal", "feishu_native_result")


def _runtime_files(path):
    root = Path(path)
    if not root.is_absolute() or root.resolve() != root or root.name != "collab_runtime":
        raise ValueError("replay requires a plain frozen collab_runtime package")
    files = {}
    for item in sorted(root.iterdir()):
        if item.name == "__pycache__" and item.is_dir() and not item.is_symlink():
            continue
        if item.is_symlink() or not item.is_file() or item.suffix not in {".py", ".sql", ".json"}:
            raise ValueError("unexpected frozen runtime member")
        files[item.name] = item.read_bytes()
    return files


def _runtime_pin(files):
    manifest = {name: sha256(raw).hexdigest() for name, raw in files.items()}
    return sha256(json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def runtime_source_pin(package):
    """Compute the source pin for the independently selected replay package."""
    return _runtime_pin(_runtime_files(package))


def _ledger_pin(db):
    schema = [tuple(row) for row in db.execute("SELECT type,name,tbl_name,sql FROM sqlite_schema ORDER BY type,name")]
    state = {"schema": schema, "tables": {}, "metadata": [
        db.execute(f"PRAGMA {name}").fetchone()[0] for name in ("application_id", "user_version", "encoding")
    ]}
    for _, name, kind, _, without_rowid, _ in db.execute("PRAGMA main.table_list"):
        if kind != "table" or name == "sqlite_schema":
            continue
        quoted = '"' + name.replace('"', '""') + '"'
        columns = "*" if without_rowid else "rowid,*"
        rows = [tuple((type(value).__name__, repr(value)) for value in row)
                for row in db.execute(f"SELECT {columns} FROM {quoted}")]
        state["tables"][name] = sorted(rows)
    return sha256(json.dumps(state, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _state(path):
    with closing(sqlite3.connect(Path(path).as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("BEGIN")
        return _ledger_pin(db)


def _journal_times(before, after, mission, attempt, accepted_at_ns, interval):
    lower, upper = interval
    if any(type(value) is not int for value in (lower, upper, accepted_at_ns)) or not 0 < lower <= accepted_at_ns <= upper:
        raise ValueError("original completion is outside the independently retained interval")
    last, prior_stamp = before.execute("SELECT coalesce(max(seq),0),coalesce(max(recorded_at_ns),0) FROM journal").fetchone()
    rows = after.execute(
        "SELECT seq,mission,event,subject,recorded_at_ns FROM journal WHERE seq>? ORDER BY seq", (last,),
    ).fetchall()
    if [tuple(row)[:4] for row in rows] != [(last+i, mission, event, attempt) for i, event in enumerate(_EVENTS, 1)]:
        raise ValueError("journal did not append exactly one original continuation completion")
    stamps = [row[4] for row in rows]
    if (any(type(stamp) is not int for stamp in stamps) or stamps != sorted(set(stamps))
            or not (prior_stamp < stamps[0] and accepted_at_ns <= stamps[0] <= stamps[-1] <= upper)):
        raise ValueError("original completion journal timestamps are outside their trusted bounds")
    return stamps


def _replay(root):
    """Subprocess-only clock seam for the unmodified runtime handler."""
    sys.path.insert(0, str(root))
    from collab_runtime import store
    from collab_runtime.feishu_bridge import Bridge

    request = json.load(sys.stdin)
    config = request["config"]
    path = root / "ledger.sqlite"
    config["database"] = str(path)
    stamps = iter(request["journal_times"])
    store.time = SimpleNamespace(time_ns=lambda: next(stamps))
    before = _state(path)
    bridge = Bridge(config)
    bridge.kernel.clock = lambda: request["accepted_at_ns"] // 1_000_000_000
    if _state(path) != before:
        raise ValueError("handler initialization changed the original ledger")
    result = bridge.result(request["node"], request["receipt"])
    first = _state(path)
    if next(stamps, None) is not None or result != {"projection": None}:
        raise ValueError("handler did not append the expected original completion")
    if (bridge.result(request["node"], request["receipt"]) != result or _state(path) != first
            or next(stamps, None) is not None):
        raise ValueError("original duplicate completion changed the ledger")
    print(first)


def _replay_pin(initial, files, config, node, receipt, accepted_at_ns, journal_times):
    with TemporaryDirectory(prefix="hermes-e3-cutover-replay-") as temporary:
        root = Path(temporary).resolve()
        package = root / "collab_runtime"
        package.mkdir(mode=0o700)
        for name, raw in files.items():
            (package / name).write_bytes(raw)
        (root / "ledger.sqlite").write_bytes(initial)
        payload = dict(config=config, node=node, receipt=receipt, accepted_at_ns=accepted_at_ns, journal_times=journal_times)
        outcome = subprocess.run(
            [sys.executable, "-I", "-B", str(Path(__file__).resolve()), str(root)],
            input=json.dumps(payload).encode(), cwd=root, env={"PATH": "/usr/bin:/bin", "HOME": str(root), "TMPDIR": str(root)},
            capture_output=True, timeout=15, check=False,
        )
        if outcome.returncode:
            raise ValueError("the pinned normal handler could not reproduce the original completion")
        return outcome.stdout.decode("ascii").strip()


def _unchanged_hold(db, claim, terminal):
    from field_legacy_reconciliation import _usage

    if _usage(db, claim, terminal) != {
        "reserve_units": 5000, "recorded_units": 0, "coverage_verified": False, "held_units": 5000,
    } or db.execute("SELECT 1 FROM usage WHERE attempt=?", (claim["id"],)).fetchone() is not None:
        raise ValueError("the full original reservation must remain open and unchanged")


def verify_legacy_cutover(*, before, after, contract, runtime, mission, attempt, trigger, node, roster_sha256,
                          accepted_at_ns, accepted_interval_ns, resolve_original):
    """Compare two independently sealed standalone snapshots using a pinned runtime.

    The caller is responsible for the original contract and independent archive
    seals. ``resolve_original`` must independently authenticate the supplied
    identity and return the exact native completion payload from that original
    route. A matching delta validates only that completion and grants no action.
    """
    from field_legacy_reconciliation import _controller_claim, _digest, _snapshot, _terminal_matches

    try:
        runtime_path, expected_runtime_pin = runtime
        files = _runtime_files(runtime_path)
        if _runtime_pin(files) != expected_runtime_pin:
            raise ValueError("runtime source differs from its independent replay pin")
        identity = dict(mission=mission, attempt=attempt, trigger=trigger, node=node, roster_sha256=roster_sha256)
        with ExitStack() as stack:
            original, observed = (_snapshot(reference, stack) for reference in (before, after))
            claim, node_route, _ = _controller_claim(original, **identity)
            if claim["state"] != "claimed" or claim["native_id"] is not None or _terminal_matches(original, claim, None, trigger):
                raise ValueError("expected the unchanged original legacy claim before completion")
            _unchanged_hold(original, claim, False)
            receipt = resolve_original(**identity)
            wanted = dict(attempt_id=attempt, chat_id=node_route["chat_id"], trigger_message_id=trigger, kind="complete")
            if (not isinstance(receipt, dict) or receipt.keys() != _RESULT_KEYS
                    or any(receipt[key] != value for key, value in wanted.items())
                    or any(not isinstance(receipt[key], str) or not receipt[key].strip() or len(receipt[key]) > limit
                           for key, limit in (("body", 65536), ("native_session_id", 512), ("native_turn_id", 512)))):
                raise ValueError("missing or inconsistent trusted original completion")
            final, _, _ = _controller_claim(observed, **identity)
            if not _terminal_matches(observed, final, receipt, trigger):
                raise ValueError("observed ledger has no verified original terminal")
            _unchanged_hold(observed, final, True)
            stamps = _journal_times(original, observed, mission, attempt, accepted_at_ns, accepted_interval_ns)
            wanted_pin = _ledger_pin(observed)
            raw_before = original.serialize()
        # Credentials have already been authenticated by the resolver. Only use
        # synthetic credentials for Bridge's local constructor in the replay.
        local_config = {key: contract[key] for key in ("lead", "budget", "reserve") if key in contract}
        local_config["nodes"] = {
            role: {**data, "token": f"isolated-cutover-replay-credential-{role}"} for role, data in contract["nodes"].items()
        }
        replayed = _replay_pin(raw_before, files, local_config, node, receipt, accepted_at_ns, stamps)
        if replayed != wanted_pin:
            raise ValueError("observed ledger differs from the exact normal-handler replay")
        return {"status": "exact_original_completion", "receipt_sha256": _digest(receipt),
                "observed_ledger_sha256": wanted_pin, "held_units": 5000, "duplicate_idempotent": True}
    except (AttributeError, KeyError, OSError, TypeError, sqlite3.Error, subprocess.SubprocessError, UnicodeError) as error:
        raise ValueError("missing or invalid sealed original cutover evidence") from error


if __name__ == "__main__":
    _replay(Path(sys.argv[1]))
