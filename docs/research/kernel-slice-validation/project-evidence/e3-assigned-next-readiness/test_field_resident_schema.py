"""Rehearse the empty resident admission gate with real v5 constructors."""

from contextlib import closing
from dataclasses import FrozenInstanceError
from hashlib import sha256
import json
import os
from pathlib import Path
import runpy
import shutil
import sqlite3
import subprocess
import sys

import pytest

from test_field_resident_cutover import _json_ref, _ref
from test_field_resident_cutover_matrix import CHILD, FIELD_PLAN, ROOT, WINDOWS, _package_trees


@pytest.fixture
def schema_fixture(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "integration"))
    from test_private_feishu_service import setup

    config, policy = setup(tmp_path)
    predecessor, candidate = _package_trees(tmp_path).items()
    config_ref = _json_ref(tmp_path / "config.json", config)
    policy_ref = _json_ref(tmp_path / "policy.json", policy)
    scope = _json_ref(tmp_path / "scope.json", {"schema": "hermes-e3-rollback-field-scope-v1",
                                              "field_plan_sha256": FIELD_PLAN, "windows": WINDOWS})
    seed = CHILD.split("\nwith server(", 1)[0] + "\nprint(json.dumps(retained))\n"
    child = subprocess.run([sys.executable, "-I", "-B", "-c", seed, str(predecessor[0]), config_ref[0],
                            policy_ref[0], "yes", "no"], capture_output=True, check=True, timeout=20)
    original = Path(config["database"])
    with closing(sqlite3.connect(original)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (5,)
        db.execute("PRAGMA journal_mode=DELETE")
    source = tmp_path / "sealed.sqlite"
    source.write_bytes(original.read_bytes())
    source.chmod(0o400)
    arguments = dict(snapshot=(source, sha256(source.read_bytes()).hexdigest()), field_scope=scope,
                     predecessor=predecessor, candidate=candidate, private_prefix=policy["mission_prefix"],
                     legacy_identity=json.loads(child.stdout)["identity"])
    return original, arguments


def test_proof_records_the_exact_schema_delta_and_preserves_the_old_claim(schema_fixture):
    from field_resident_schema import rehearse_resident_schema

    original, arguments = schema_fixture
    source, pin = arguments["snapshot"]
    original_bytes = original.read_bytes()
    inhabitants = sorted(source.parent.iterdir())
    proof = rehearse_resident_schema(**arguments)

    assert proof.status == "prepared_clone"
    assert proof.schema_version == 5
    assert proof.snapshot_before_sha256 == pin
    assert len(proof.snapshot_after_sha256) == 64 and proof.snapshot_after_sha256 != pin
    assert proof.predecessor_before_sha256 == proof.ledger_before_sha256 == proof.ledger_without_gate_sha256
    assert proof.predecessor_after_sha256 == proof.candidate_after_sha256 == proof.ledger_after_sha256
    assert proof.ledger_before_sha256 != proof.ledger_after_sha256
    assert proof.field_rows == 0 and proof.settled_field_jobs == 0
    assert proof.field_scope_sha256 == arguments["field_scope"][1]
    assert proof.predecessor_release_sha256 == arguments["predecessor"][1]
    assert proof.candidate_release_sha256 == arguments["candidate"][1]
    (kind, table, owner, ddl), = (row for row in proof.schema_additions if row[0] == "table")
    assert (kind, table, owner) == ("table", "private_field_admissions", "private_field_admissions")
    assert proof.executed_sql == (ddl.replace("CREATE TABLE ", "CREATE TABLE IF NOT EXISTS ", 1),)
    assert "approval_scope TEXT UNIQUE NOT NULL" in ddl and "CHECK(state IN ('armed','held','released'))" in ddl
    assert "REFERENCES feishu_projections(id)" in ddl and "REFERENCES attempts(id)" in ddl
    assert sum(kind == "index" and owner == table for kind, _, owner, _ in proof.schema_additions) == 5
    with pytest.raises(FrozenInstanceError):
        proof.field_rows = 1
    assert sorted(source.parent.iterdir()) == inhabitants
    assert original.read_bytes() == source.read_bytes() == original_bytes


def _replace_snapshot(tmp_path, arguments, statements=(), *, exact_gate=False):
    source = tmp_path / "changed.sqlite"
    source.write_bytes(arguments["snapshot"][0].read_bytes())
    with closing(sqlite3.connect(source)) as db, db:
        if exact_gate:
            from private_field_admission import initialize

            initialize(db)
        for statement in statements:
            db.execute(statement)
    return _ref(source, source.read_bytes())


def test_exact_empty_existing_gate_is_a_verified_noop(tmp_path, schema_fixture):
    from field_resident_schema import rehearse_resident_schema

    _, arguments = schema_fixture
    snapshot = _replace_snapshot(tmp_path, arguments, exact_gate=True)
    proof = rehearse_resident_schema(**dict(arguments, snapshot=snapshot))
    assert proof.status == "already_prepared_clone" and proof.schema_additions == proof.executed_sql == ()
    assert proof.snapshot_before_sha256 == proof.snapshot_after_sha256 == snapshot[1]
    assert proof.ledger_before_sha256 == proof.ledger_after_sha256 == proof.candidate_after_sha256


@pytest.mark.parametrize(("change", "message"), [
    ("version", "v5"), ("table", "predecessor schema"), ("extra_index", "predecessor schema"),
    ("drifted_gate", "field gate schema"), ("nonempty_gate", "field gate is not empty"),
    ("field_job", "field_rollback_gate_missing"), ("private_job", "legacy audit cannot inspect the private aggregate"),
    ("unbound_attempt", "unapproved controller work"),
    ("orphan_event", "unknown_field_rollback_schema"),
])
def test_rejects_unreviewed_schema_or_jobs(tmp_path, schema_fixture, change, message):
    from field_resident_schema import rehearse_resident_schema

    _, arguments = schema_fixture
    statements = {
        "version": "PRAGMA user_version=6",
        "table": "ALTER TABLE feishu_binding ADD COLUMN revised TEXT",
        "extra_index": "CREATE INDEX added_index ON attempts(state)",
        "drifted_gate": "CREATE TABLE private_field_admissions(mission TEXT)",
        "nonempty_gate": "INSERT INTO private_field_admissions VALUES('other','{}','scope','{}','p','held',NULL,NULL,NULL)",
        "field_job": "INSERT INTO feishu_contracts VALUES('fixture-A','agent_directed',15000,5000)",
        "private_job": """INSERT INTO private_group_jobs(mission,attempt,trigger,contract)
                         SELECT mission,id,'om_queued','{}' FROM attempts WHERE state='claimed'""",
        "orphan_event": "UPDATE journal SET event='private_field_start_released' WHERE seq=1",
    }
    if change == "unbound_attempt":
        arguments["legacy_identity"] = None
    else:
        arguments["snapshot"] = _replace_snapshot(tmp_path, arguments, (statements[change],),
                                                  exact_gate=change == "nonempty_gate")
    with pytest.raises(ValueError, match=message):
        rehearse_resident_schema(**arguments)


@pytest.mark.parametrize("change", ["pin", "hardlink", "sidecar", "wal_header", "writable"])
def test_refuses_unsealed_or_nonstandalone_inputs(tmp_path, schema_fixture, change):
    from field_resident_schema import rehearse_resident_schema

    _, arguments = schema_fixture
    source, pin = arguments["snapshot"]
    if change == "pin":
        arguments["snapshot"] = source, "0" * 64
    elif change == "hardlink":
        os.link(source, tmp_path / "second-name.sqlite")
    elif change == "sidecar":
        source.with_name(source.name + "-shm").touch()
    elif change == "wal_header":
        raw = bytearray(source.read_bytes())
        raw[18:20] = b"\x02\x02"
        arguments["snapshot"] = _ref(tmp_path / "wal-header.sqlite", raw)
    else:
        source.chmod(0o600)
    with pytest.raises(ValueError, match="sealed|standalone|rollback-journal|pinned file differs"):
        rehearse_resident_schema(**arguments)


def _amend_candidate(tmp_path, package, member, signature, statement):
    modified = tmp_path / "modified-candidate"
    shutil.copytree(package, modified)
    modified.chmod(0o700)
    script = modified / member
    script.chmod(0o600)
    script.write_text(script.read_text().replace(signature, signature + statement, 1))
    script.chmod(0o400)
    modified.chmod(0o500)
    digest_tree = runpy.run_path(str(ROOT / "reproducibility" / "rebuild.py"))["tree_digest"]
    return modified, digest_tree({p.relative_to(modified).as_posix(): p.read_bytes()
                                  for p in modified.rglob("*") if p.is_file()})


@pytest.mark.parametrize("change", ["initializer", "extra_statement", "constructor", "wrong_pin"])
def test_a_sealed_candidate_must_preserve_schema_and_history(tmp_path, schema_fixture, change):
    from field_resident_schema import rehearse_resident_schema

    _, arguments = schema_fixture
    package, _ = arguments["candidate"]
    if change == "wrong_pin":
        arguments["candidate"] = package, "0" * 64
    else:
        member, signature, statement = {
            "initializer": ("private_field_admission.py", "def initialize(db):\n",
                            "    db.execute('CREATE TABLE unwanted(id INTEGER)')\n"),
            "extra_statement": ("private_field_admission.py", "def initialize(db):\n",
                                "    db.execute('CREATE TABLE unwanted(id INTEGER)')\n"
                                "    db.execute('DROP TABLE unwanted')\n"),
            "constructor": ("private_feishu_service.py", "        super().__init__(config)\n",
                            "        with self.kernel.store.transaction() as db:\n"
                            "            db.execute('DELETE FROM usage')\n"
                            "            db.execute('UPDATE journal SET details=\"altered\" WHERE seq=1')\n"),
        }[change]
        arguments["candidate"] = _amend_candidate(tmp_path, package, member, signature, statement)
    with pytest.raises(ValueError, match="delta|constructor|independent release pin"):
        rehearse_resident_schema(**arguments)


@pytest.mark.parametrize(("operation", "prepared"), [
    ("network", False), ("network", True), ("process", False), ("outside_open", False), ("sqlite_attach", False),
])
def test_a_caught_initializer_isolation_denial_invalidates_the_proof(tmp_path, schema_fixture, operation, prepared):
    from field_resident_schema import rehearse_resident_schema

    _, arguments = schema_fixture
    if prepared:
        arguments["snapshot"] = _replace_snapshot(tmp_path, arguments, exact_gate=True)
    package, _ = arguments["candidate"]
    canary = tmp_path / "outside-child-work"
    body = {
        "network": "__import__('socket').socket().close()",
        "process": "__import__('subprocess').run([__import__('sys').executable, '-V'], capture_output=True)",
        "outside_open": f"open({str(canary)!r}, 'w').close()",
        "sqlite_attach": f"db.execute('ATTACH DATABASE ? AS separate_db', ({str(canary)!r},))",
    }[operation]
    statement = f"    try:\n        {body}\n    except Exception:\n        pass\n"
    arguments["candidate"] = _amend_candidate(tmp_path, package, "private_field_admission.py", "def initialize(db):\n",
                                              statement)
    with pytest.raises(ValueError, match="isolation boundary"):
        rehearse_resident_schema(**arguments)
    assert not canary.exists()
