"""Prove the E3 v5 admission schema change on disposable SQLite copies."""

from contextlib import ExitStack, closing
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import runpy
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from field_cutover_store import verify_quiet
from field_legacy_cutover_guard import _ledger_pin
from field_legacy_reconciliation import _snapshot
from field_rollback_compatibility import _FIELD_TABLE, _LEGACY_V5, _original_scope, verify_rollback_compatibility
from prepare_activation import KIT, _pinned, _plain


# Exact sqlite_schema rows for the reviewed current initializer, including the
# five automatic uniqueness indexes. The SQL pins NOT NULL, CHECK and both FKs.
_GATE_SCHEMA_SHA256 = "dfa6ad5bc3411a8a4e7b0fc78c305695012970e0c3d8d4a01a0af510b348e331"
_ISOLATION_FAILURE = 77

_CHILD = """
from contextlib import closing
from pathlib import Path
import json
import runpy
import sqlite3
import sys

replay, release, operation, database, denial_status = sys.argv[1:]
package, work = Path(release), Path(database).parent
inputs = package.parent / 'inputs'
guard = runpy.run_path(replay)['guard']
forbidden = guard(inputs, {'original_state': str(inputs / 'unused-state'),
                          'original_database': str(inputs / 'unused-db')}, package, work)
guarded_connect = sqlite3.connect

def authorize(action, *_):
    # SQLite can open an attached database without a Python file-open event.
    if action in (sqlite3.SQLITE_ATTACH, sqlite3.SQLITE_DETACH):
        forbidden.append('sqlite attachment')
        return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_OK

def connect(name, *args, **kwargs):
    try:
        connection = guarded_connect(name, *args, **kwargs)
    except ValueError as error:
        if str(error) in {'writable fixture database open', 'unmapped database path'}:
            forbidden.append('sqlite connection outside work')
        raise
    connection.set_authorizer(authorize)
    return connection

def exercise():
    if operation == 'initialize':
        from private_field_admission import initialize

        with closing(sqlite3.connect(database)) as db:
            db.execute('PRAGMA trusted_schema=OFF')
            db.execute('PRAGMA foreign_keys=ON')
            db.execute('BEGIN IMMEDIATE')
            statements = []
            db.set_trace_callback(statements.append)
            initialize(db)
            db.set_trace_callback(None)
            db.commit()
        return statements

    from private_feishu_service import PrivateBridge
    config, policy = json.load(sys.stdin)
    config['database'] = database
    policy['state_root'] = str(work / 'state')
    bridge = PrivateBridge(config, policy)
    if operation == 'candidate' and set(bridge.field_windows) != {
        window['mission'] for window in policy['field_admission_v1']['windows'].values()
    }:
        raise ValueError('candidate constructor did not bind the two rehearsal windows')
    return None

sqlite3.connect = connect
sys.path.insert(0, release)
try:
    result = exercise()
    if any(not Path(module.__file__).resolve().is_relative_to(package)
           for name, module in sys.modules.items() if name.startswith(('private_', 'collab_runtime'))):
        raise ValueError('ambient controller import during schema rehearsal')
finally:
    if forbidden:
        sys.exit(int(denial_status))
print(json.dumps(result))
"""


@dataclass(frozen=True)
class SchemaRehearsal:
    status: str
    schema_version: int
    snapshot_before_sha256: str
    snapshot_after_sha256: str
    ledger_before_sha256: str
    ledger_after_sha256: str
    ledger_without_gate_sha256: str
    predecessor_before_sha256: str
    predecessor_after_sha256: str
    candidate_after_sha256: str
    predecessor_release_sha256: str
    candidate_release_sha256: str
    field_scope_sha256: str
    schema_additions: tuple[tuple[str, str, str, str | None], ...]
    executed_sql: tuple[str, ...]
    field_rows: int
    settled_field_jobs: int


def _digest(document):
    return sha256(json.dumps(document, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _rollback_header(raw):
    if raw[:16] != b"SQLite format 3\0" or raw[18:20] != b"\x01\x01":
        raise ValueError("schema rehearsal requires a rollback-journal SQLite snapshot")


def _sealed_bytes(reference):
    path, pin = reference
    path = Path(path)
    _plain(path.parent, directory=True, private=True)
    info = path.lstat()
    if _plain(path, private=True) & 0o222 or info.st_nlink != 1:
        raise ValueError("schema rehearsal requires a sealed read-only file with one link")
    if any(os.path.lexists(str(path) + suffix) for suffix in ("-journal", "-wal", "-shm")):
        raise ValueError("schema rehearsal requires a standalone snapshot without SQLite sidecars")
    return _pinned(path, pin, private=True)


def _sealed_copy(path, raw):
    path.write_bytes(raw)
    path.chmod(0o400)
    return path, sha256(raw).hexdigest()


def _copy_release(reference, destination):
    source, pin = reference
    source = Path(source)
    if _plain(source, directory=True, private=True) & 0o222:
        raise ValueError("schema rehearsal requires a sealed release tree")
    files = {}
    for path in source.rglob("*"):
        directory = path.is_dir()
        if _plain(path, directory=directory, private=True) & 0o222:
            raise ValueError("schema rehearsal requires a sealed release tree")
        if not directory:
            files[path.relative_to(source).as_posix()] = path.read_bytes()
    if runpy.run_path(str(KIT / "rebuild.py"))["tree_digest"](files) != pin:
        raise ValueError("schema rehearsal tree differs from its independent release pin")
    for relative, contents in files.items():
        target = destination / relative
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        _sealed_copy(target, contents)


def _run(package, operation, database, payload=None):
    home = database.parent
    result = subprocess.run([sys.executable, "-I", "-B", "-c", _CHILD, str(KIT / "replay.py"), str(package), operation,
                             str(database), str(_ISOLATION_FAILURE)],
                            input=json.dumps(payload).encode(), capture_output=True, check=False, timeout=20,
                            cwd=home, env={"PATH": "/usr/bin:/bin", "HOME": str(home), "TMPDIR": str(home), "TZ": "UTC"})
    if result.returncode == _ISOLATION_FAILURE:
        raise ValueError(f"frozen v5 {operation} crossed the schema rehearsal isolation boundary")
    if result.returncode:
        raise ValueError(f"frozen v5 {operation} failed during schema rehearsal")
    return result.stdout


def _schema(db):
    return tuple(db.execute("SELECT type,name,tbl_name,sql FROM sqlite_schema ORDER BY type,name"))


def _schema_gate(db):
    gate = tuple(row for row in _schema(db) if row[2] == _FIELD_TABLE)
    if gate:
        if _digest(gate) != _GATE_SCHEMA_SHA256:
            raise ValueError("unexpected field gate schema")
        if db.execute("SELECT 1 FROM private_field_admissions LIMIT 1").fetchone():
            raise ValueError("field gate is not empty")
    return gate


def _open(reference, stack):
    db = _snapshot(reference, stack)
    db.row_factory = None
    if db.execute("PRAGMA user_version").fetchone() != (5,):
        raise ValueError("schema rehearsal requires ledger v5")
    if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise ValueError("schema rehearsal requires an intact v5 ledger")
    return db


def _constructor_inputs(db, root, field_scope, private_prefix):
    scope, = db.execute("SELECT scope FROM feishu_binding WHERE singleton=1").fetchone()
    lead, nodes = json.loads(scope)
    config = {"lead": lead, "nodes": {name: dict(node, token=f"schema-rehearsal-local-token-only-{index}")
                                      for index, (name, node) in enumerate(nodes.items())}}
    template = root / "local-template.json"
    _, template_pin = _sealed_copy(template, json.dumps({"lead": lead}).encode())
    policy = dict(template=str(template), mission_prefix=private_prefix)
    plan, windows = _original_scope(field_scope)
    field_policy = dict(field_plan_sha256=plan, roster_sha256=sha256(scope.encode()).hexdigest(),
                        sender_deployment_sha256=_digest("local schema rehearsal"), budget=15000, reserve=5000,
                        windows={label: dict(mission=mission, goal_sha256=_digest("local rehearsal goal"),
                                             template_sha256=template_pin, approval_scope_sha256=_digest(label))
                                 for mission, label in windows.items()})
    return (config, policy), (config, dict(policy, field_admission_v1=field_policy))


def _work_database(root, label):
    work = root / label
    work.mkdir(mode=0o700)
    return work / "ledger.sqlite"


def _constructor_pin(package, operation, root, label, raw, payload):
    database = _work_database(root, label)
    database.write_bytes(raw)
    _run(package, operation, database, payload)
    result = database.read_bytes()
    _rollback_header(result)
    ref = _sealed_copy(database.with_suffix(".sealed"), result)
    with ExitStack() as stack:
        return _ledger_pin(_open(ref, stack))


def _check_delta(original, staged, original_gate, staged_gate, statements):
    before, after = set(_schema(original)), set(_schema(staged))
    additions = () if original_gate else staged_gate
    if not staged_gate or after != before | set(additions):
        raise ValueError("schema preparation produced an unexpected schema delta")
    allowed = tuple(sql.replace("CREATE TABLE ", "CREATE TABLE IF NOT EXISTS ", 1)
                    for kind, _, _, sql in additions if kind == "table")
    if statements != allowed:
        raise ValueError("schema preparation executed SQL outside the exact schema delta")
    # The whole-ledger proof includes every original table and row, implicit
    # row IDs, SQLite metadata, journal stamps, and the retained reservation.
    baseline_pin = _ledger_pin(original)
    staged_pin = _ledger_pin(staged)
    if original_gate:
        if staged_pin != baseline_pin:
            raise ValueError("schema preparation unexpectedly changed an already prepared ledger")
        return additions, baseline_pin, staged_pin, baseline_pin
    with closing(sqlite3.connect(":memory:")) as check:
        check.deserialize(staged.serialize())
        check.execute("PRAGMA trusted_schema=OFF")
        check.execute("BEGIN")
        check.execute("DROP TABLE private_field_admissions")
        without_gate = _ledger_pin(check)
        check.rollback()
    if without_gate != baseline_pin:
        raise ValueError("schema preparation produced an unexpected ledger delta")
    return additions, baseline_pin, staged_pin, without_gate


def rehearse_resident_schema(*, snapshot, field_scope, predecessor, candidate, private_prefix, legacy_identity=None):
    """Return immutable exact preparation evidence, using disposable local clones only.

    The caller independently authenticates the snapshot and release pins, field
    scope, mission prefix, and any retained legacy attempt identity. Inputs are
    owner-private sealed files or trees. Constructors run with the snapshot's
    token-free roster and synthetic local credentials, template and field policy.
    The proof applies to the supplied snapshot and pinned constructor code. An
    actual operator transaction requires separate approval and a fresh live check.
    """
    if predecessor[1] not in _LEGACY_V5 or predecessor[1] == candidate[1]:
        raise ValueError("schema rehearsal requires a known predecessor and a distinct candidate")
    if not isinstance(private_prefix, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{1,100}", private_prefix):
        raise ValueError("invalid schema rehearsal mission prefix")
    original_bytes = _sealed_bytes(snapshot)
    _rollback_header(original_bytes)
    with TemporaryDirectory(prefix="hermes-e3-schema-rehearsal-") as temporary, ExitStack() as stack:
        root = Path(temporary).resolve()
        inputs = root / "inputs"
        inputs.mkdir(mode=0o700)
        source = _sealed_copy(root / "before.sqlite", original_bytes)
        scope = _sealed_copy(root / "field-scope.json", _sealed_bytes(field_scope))
        original = _open(source, stack)
        original_gate = _schema_gate(original)
        old, new = root / "predecessor", root / "candidate"
        _copy_release(predecessor, old)
        _copy_release(candidate, new)
        old_inputs, new_inputs = _constructor_inputs(original, inputs, scope, private_prefix)
        expected_path = _work_database(root, "fresh-v5")
        _run(old, "predecessor", expected_path, old_inputs)
        expected = _open(_sealed_copy(root / "expected.sqlite", expected_path.read_bytes()), stack)
        if tuple(row for row in _schema(original) if row not in original_gate) != _schema(expected):
            raise ValueError("snapshot differs from the sealed v5 predecessor schema")

        verify_quiet(SimpleNamespace(reference=source), legacy_identity=legacy_identity, private_prefix=private_prefix)
        kwargs = dict(before=source, predecessor_release_sha256=predecessor[1], field_scope=scope)
        verify_rollback_compatibility(current=source, **kwargs)
        stage, statements = source, ()
        if not original_gate:
            path = _work_database(root, "stage")
            path.write_bytes(original_bytes)
            statements = tuple(json.loads(_run(new, "initialize", path)))
            result = path.read_bytes()
            _rollback_header(result)
            stage = _sealed_copy(root / "after.sqlite", result)
        staged = _open(stage, stack)
        additions, before_pin, after_pin, absent_pin = _check_delta(
            original, staged, original_gate, _schema_gate(staged), statements,
        )
        rollback = verify_rollback_compatibility(current=stage, **kwargs)

        after_bytes = stage[0].read_bytes()
        old_before = _constructor_pin(old, "predecessor", root, "old-before", original_bytes, old_inputs)
        old_after = _constructor_pin(old, "predecessor", root, "old-after", after_bytes, old_inputs)
        new_after = _constructor_pin(new, "candidate", root, "new-after", after_bytes, new_inputs)
        if (old_before, old_after, new_after) != (before_pin, after_pin, after_pin):
            raise ValueError("a frozen v5 constructor changed the rehearsed ledger")
        return SchemaRehearsal(
            status="already_prepared_clone" if original_gate else "prepared_clone", schema_version=5,
            snapshot_before_sha256=source[1], snapshot_after_sha256=stage[1], ledger_before_sha256=before_pin,
            ledger_after_sha256=after_pin, ledger_without_gate_sha256=absent_pin, predecessor_before_sha256=old_before,
            predecessor_after_sha256=old_after, candidate_after_sha256=new_after,
            predecessor_release_sha256=predecessor[1], candidate_release_sha256=candidate[1],
            field_scope_sha256=scope[1], schema_additions=additions, executed_sql=statements, field_rows=0,
            settled_field_jobs=rollback["settled_field_jobs"],
        )
