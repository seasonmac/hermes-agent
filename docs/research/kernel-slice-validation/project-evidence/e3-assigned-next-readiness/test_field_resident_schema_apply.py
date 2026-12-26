"""Guard the approved v5 schema operation on a disposable copy of the controller ledger."""

from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3

import pytest

from test_field_resident_cutover import _declare_lock, _json_ref, scenario


@pytest.fixture
def preparation(scenario):
    from field_legacy_cutover_guard import _ledger_pin

    folder = Path(__file__).resolve().parent
    sql = json.loads((folder / "resident-schema-exact-candidate-20261124.json").read_bytes())["proof"]["executed_sql"][0]
    with closing(sqlite3.connect(scenario.db)) as source, closing(sqlite3.connect(":memory:")) as clone:
        before = _ledger_pin(source)
        source.backup(clone)
        clone.execute(sql)
        after = _ledger_pin(clone)
    proof = _json_ref(scenario.folder / "preparation.json", {
        "status": "prepared_clone", "schema_version": 5, "field_rows": 0, "executed_sql": [sql],
        "ledger_before_sha256": before, "ledger_after_sha256": after, "ledger_without_gate_sha256": before,
        "candidate_after_sha256": after, "predecessor_before_sha256": before, "predecessor_after_sha256": after,
        "field_scope_sha256": scenario.scope[1], "candidate_release_sha256": scenario.pins["candidate"]["release"],
        "predecessor_release_sha256": scenario.pins["predecessor"]["release"],
    })
    authorization = _grant(scenario, proof, "schema-approval.json")
    return scenario, proof, authorization


def _grant(case, proof, name):
    return _json_ref(case.folder / name, {"operation": "prepare_e3_resident_schema", "approved": True,
        "cutover_plan_sha256": case.manifest[1], "rehearsal_sha256": proof[1]})


def _apply(case, proof, authorization):
    from field_resident_schema_apply import apply_resident_schema

    return apply_resident_schema(case.manifest, cutover_approval=case.approval, rehearsal=proof,
                                 approval=authorization, supervisor=case.supervisor, read_runtime=case.observe)


def _contains_gate(case):
    with closing(sqlite3.connect(case.db)) as db:
        return db.execute("SELECT count(*) FROM sqlite_schema WHERE name='private_field_admissions'").fetchone()[0] == 1


def test_schema_preparation_cannot_use_a_different_switch_lock(preparation):
    case, proof, _ = preparation
    _declare_lock(case)
    authorization = _grant(case, proof, "pinned-schema-approval.json")
    case.supervisor.lock_directory = case.folder / "wrong"

    with pytest.raises(ValueError, match="switch lock"):
        _apply(case, proof, authorization)
    assert not _contains_gate(case)
    assert not tuple(case.folder.glob("*.schema-*"))


def test_once_only_schema_preparation_keeps_original_inode(preparation):
    case, proof, approval = preparation
    before = case.db.stat()
    result = _apply(case, proof, approval)
    after = case.db.stat()
    assert result["state"] == "prepared" and result == _apply(case, proof, approval)
    assert case.supervisor.events == []
    assert (before.st_dev, before.st_ino) == (after.st_dev, after.st_ino)
    with closing(sqlite3.connect(case.db)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (5,)
        assert db.execute("SELECT count(*) FROM private_field_admissions").fetchone() == (0,)
    marker, = case.folder.glob("*.schema-settled")
    assert json.loads(marker.read_bytes()) == result


@pytest.mark.parametrize("defect", ["approval", "sql", "after", "ledger", "inode"])
def test_refuses_drift_and_rolls_back_unexpected_result(preparation, defect):
    case, proof, approval = preparation
    if defect == "approval":
        approval = approval[0], "f" * 64
    if defect in {"sql", "after"}:
        body = json.loads(Path(proof[0]).read_bytes())
        if defect == "sql":
            body["executed_sql"][0] += ";"
        else:
            for name in ("ledger_after_sha256", "candidate_after_sha256", "predecessor_after_sha256"):
                body[name] = "b" * 64
        proof = _json_ref(case.folder / "altered.json", body)
        approval = _grant(case, proof, "altered-approval.json")
    if defect == "ledger":
        with sqlite3.connect(case.db) as connection:
            connection.execute("INSERT INTO journal VALUES(1,'other','new-result')")
    if defect == "inode":
        original = case.db.with_suffix(".original")
        case.db.rename(original)
        case.db.write_bytes(original.read_bytes())
        case.db.chmod(0o600)
    before = sha256(case.db.read_bytes()).hexdigest()
    with pytest.raises((RuntimeError, ValueError)):
        _apply(case, proof, approval)
    assert sha256(case.db.read_bytes()).hexdigest() == before
    assert not _contains_gate(case) and not list(case.folder.glob("*.schema-settled"))
    assert case.supervisor.events == []


def test_cold_recovery_after_committed_schema_only_records_receipt(preparation, monkeypatch):
    from field_resident_schema_apply import _record

    case, proof, approval = preparation

    def record(path, value):
        if path.name.endswith(".schema-settled"):
            raise KeyboardInterrupt()
        return _record(path, value)

    with monkeypatch.context() as change:
        change.setattr("field_resident_schema_apply._record", record)
        with pytest.raises(KeyboardInterrupt):
            _apply(case, proof, approval)
    assert _contains_gate(case) and not list(case.folder.glob("*.schema-settled"))
    raw = case.db.read_bytes()
    result = _apply(case, proof, approval)
    assert result["state"] == "prepared" and case.db.read_bytes() == raw


@pytest.mark.parametrize("damage", ["different_inode", "missing_gate"])
def test_retained_receipt_does_not_attest_a_different_current_store(preparation, damage):
    case, proof, approval = preparation
    assert _apply(case, proof, approval)["state"] == "prepared"
    if damage == "different_inode":
        original = case.db.with_suffix(".prepared")
        case.db.rename(original)
        case.db.write_bytes(original.read_bytes())
        case.db.chmod(0o600)
    else:
        with sqlite3.connect(case.db) as db:
            db.execute("DROP TABLE private_field_admissions")
    with pytest.raises((ValueError, RuntimeError)):
        _apply(case, proof, approval)


@pytest.mark.platforms("posix")
@pytest.mark.parametrize("rollback,late_result", [(False, False), (True, False), (False, True)])
def test_exact_release_can_prepare_then_switch_or_restore_in_place(tmp_path, monkeypatch, rollback, late_result):
    from dataclasses import asdict
    from datetime import UTC, datetime
    import plistlib
    import runpy
    import socket
    import sys
    from types import SimpleNamespace

    from field_controller_readback import _history_pin
    from field_cutover_history import CutoverHistory
    from field_cutover_store import CutoverStore
    from field_legacy_cutover_guard import runtime_source_pin
    from field_resident_cutover import activate_resident
    from field_resident_schema import rehearse_resident_schema
    from prepare_activation import KIT
    from test_field_resident_cutover import _ref
    from test_field_legacy_reconciliation import _retain_result
    from test_field_resident_cutover_matrix import (
        FIELD_PLAN, PREDECESSOR, WINDOWS, LoopbackSupervisor, _counts, _gateway_archive,
    )

    monkeypatch.syspath_prepend(str(KIT.parent / "integration"))
    from mission_feishu_gateway import BridgeClient
    from private_field_admission import roster_sha256
    from test_private_feishu_service import setup

    root = tmp_path.resolve()
    kit = runpy.run_path(str(KIT / "rebuild.py"))
    config, policy = setup(root)
    config.update(budget=15000, reserve=5000)
    with socket.socket() as reserved:
        reserved.bind(("127.0.0.1", 0))
        config["port"] = reserved.getsockname()[1]
    cfg = _json_ref(root / "controller.json", config)
    live = root / "fixture-controller.plist"
    template = Path(policy["template"])
    template_ref = _ref(template, template.read_bytes())
    target_packages, targets, commands, runtimes = {}, {}, {}, {}
    gate_window = {label: dict(mission=mission, goal_sha256="b" * 64, template_sha256=template_ref[1],
                               approval_scope_sha256=sha256(label.encode()).hexdigest())
                   for label, mission in WINDOWS.items()}
    gate = dict(field_plan_sha256=FIELD_PLAN, roster_sha256=roster_sha256(config),
                sender_deployment_sha256="c" * 64, budget=15000, reserve=5000, windows=gate_window)
    for role, tag in (("predecessor", "c7ffb979"), ("candidate", "e0a0ed92")):
        source = KIT / "releases" / tag
        release = json.loads((source / "source-lock.json").read_bytes())["release_tree_sha256"]
        kit["build"](SimpleNamespace(source=source, release=release, output=root / "packages"))
        package = root / "packages" / release
        for member in package.rglob("*"):
            member.chmod(0o500 if member.is_dir() else 0o400)
        package.chmod(0o500)
        target_packages[role] = package, release
        effective = policy if role == "predecessor" else dict(policy, field_admission_v1=gate, resident_witness_v1=True)
        scope = _json_ref(root / f"{role}-policy.json", effective)
        args = [sys.executable, "-B", str(package / "private_feishu_service.py"), "--config", cfg[0],
                "--private-config", scope[0], "serve"]
        plist = _ref(root / f"{role}.plist", plistlib.dumps({"Label": live.stem, "ProgramArguments": args,
                                                           "EnvironmentVariables": {"PYTHONPATH": str(package)}}))
        targets[role] = dict(release=release, policy=scope, plist=plist, template=template_ref)
        runtime = package / "collab_runtime"
        runtimes[release] = runtime, runtime_source_pin(runtime)
        commands[role] = args
    _ref(live, Path(targets["predecessor"]["plist"][0]).read_bytes())
    field_scope = _json_ref(root / "scope.json", {"schema": "hermes-e3-rollback-field-scope-v1",
        "field_plan_sha256": FIELD_PLAN, "windows": WINDOWS})
    supervisor = LoopbackSupervisor(root, commands, "compatible_schema")

    try:
        retained = supervisor.launch("predecessor", seed=True)
        old_identity = retained["identity"]
        db_file = Path(config["database"])
        db_file.chmod(0o600)
        info = db_file.stat()
        identity = dict(path=str(db_file), device=info.st_dev, inode=info.st_ino)
        initial = _counts(db_file)
        old_snapshot = CutoverStore(identity, root / "rehearsal-input").capture(PREDECESSOR)
        proof = rehearse_resident_schema(snapshot=old_snapshot.reference, field_scope=field_scope,
            predecessor=target_packages["predecessor"], candidate=target_packages["candidate"],
            private_prefix=policy["mission_prefix"], legacy_identity=old_identity)
        migration = _json_ref(root / "rehearsal.json", asdict(proof))
        plan = _json_ref(root / "cutover.json", {"schema": "hermes-e3-resident-cutover-v1", "live_plist": str(live),
            "config": cfg, "store": identity, "targets": targets, "field_scope": field_scope,
            "legacy_identity": old_identity, "recover_original": False})
        cutover_approval = _json_ref(root / "cutover-approval.json", {"operation": "switch_e3_resident_controller",
            "approved": True, "plan_sha256": plan[1]})
        schema_approval = _json_ref(root / "schema-approval.json", {"operation": "prepare_e3_resident_schema",
            "approved": True, "cutover_plan_sha256": plan[1], "rehearsal_sha256": migration[1]})

        def observe(release):
            role, = (key for key, data in targets.items() if data["release"] == release)
            assert supervisor.locked and supervisor.loaded == commands[role]
            for node in config["nodes"].values():
                assert BridgeClient({"endpoint": f"http://127.0.0.1:{config['port']}", "token": node["token"]})(
                    "outbox", {},
                ) == {"projections": []}
            with closing(sqlite3.connect(db_file)) as db:
                pin = _history_pin(db)
            return {"checked_at_utc": datetime.now(UTC).isoformat(), "release": release, "database_identity": identity,
                    "controller_authenticated": not (rollback and role == "candidate"), "history_sha256": pin,
                    "policy_sha256": targets[role]["policy"][1], "default_template_sha256": template_ref[1]}

        from field_resident_schema_apply import _record, apply_resident_schema

        gateway_ref = None
        history = CutoverHistory(contract=config, runtimes=runtimes, identity=old_identity,
                                 read_original_gateway=lambda: gateway_ref)
        options = dict(cutover_approval=cutover_approval, rehearsal=migration, approval=schema_approval,
                       supervisor=supervisor, read_runtime=observe)
        if late_result:
            def interrupt(path, value):
                if path.name.endswith(".schema-settled"):
                    raise KeyboardInterrupt()
                return _record(path, value)

            with monkeypatch.context() as change:
                change.setattr("field_resident_schema_apply._record", interrupt)
                with pytest.raises(KeyboardInterrupt):
                    apply_resident_schema(plan, **options)
            gateway = _gateway_archive(root, retained)
            original = retained["result"]
            _retain_result(gateway, original)
            path, pin = _ref(root / "native.sqlite", gateway.path.read_bytes())
            gateway_ref = Path(path), pin
            lead = config["nodes"][old_identity["node"]]
            assert BridgeClient({"endpoint": f"http://127.0.0.1:{config['port']}", "token": lead["token"]})(
                "result", original,
            ) == {"projection": None}
            with pytest.raises((ValueError, RuntimeError)):
                apply_resident_schema(plan, **options)
            outcome = apply_resident_schema(plan, **options, history=history)
            assert outcome["verified_late_receipt_sha256"]
        else:
            outcome = apply_resident_schema(plan, **options)
        assert outcome["ledger_after_sha256"] == proof.ledger_after_sha256 and supervisor.events == []

        def switch():
            return activate_resident(plan, approval=cutover_approval, supervisor=supervisor, history=history,
                                     read_runtime=observe)

        if rollback:
            with pytest.raises(RuntimeError, match="readback"):
                switch()
            final = "predecessor"
        else:
            assert switch()["state"] == "activated"
            final = "candidate"
        assert supervisor.loaded == commands[final] and _counts(db_file) == initial
        assert (db_file.stat().st_dev, db_file.stat().st_ino) == (info.st_dev, info.st_ino)
        with closing(sqlite3.connect(db_file)) as db:
            assert db.execute("SELECT count(*) FROM private_field_admissions").fetchone() == (0,)
            assert db.execute("SELECT state,reserve FROM attempts WHERE id=?", (old_identity["attempt"],)).fetchone() == (
                "completed" if late_result else "claimed", 5000,
            )
    finally:
        supervisor.close()
