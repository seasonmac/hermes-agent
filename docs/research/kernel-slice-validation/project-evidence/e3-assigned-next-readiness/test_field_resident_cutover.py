"""Exercise the sealed switch and the checks around each supervisor transition."""

from contextlib import contextmanager
from datetime import UTC, datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import plistlib
import sqlite3
import sys
from types import SimpleNamespace

import pytest


def _ref(path, raw):
    path.write_bytes(raw)
    path.chmod(0o400)
    return str(path), sha256(raw).hexdigest()


def _json_ref(path, value):
    return _ref(path, json.dumps(value).encode())


@pytest.fixture
def scenario(tmp_path):
    from field_controller_readback import _history_pin
    from prepare_activation import SERVICE

    db = tmp_path / "controller.db"
    with sqlite3.connect(db) as connection:
        connection.executescript("""
            PRAGMA user_version=5;
            CREATE TABLE bindings(id TEXT);
            CREATE TABLE journal(seq INTEGER, mission TEXT, event TEXT);
            CREATE TABLE attempts(id TEXT, disposed INTEGER, state TEXT);
            CREATE TABLE feishu_binding(singleton INTEGER, scope TEXT);
            INSERT INTO feishu_binding VALUES(1,'["mac",{}]');
            CREATE TABLE feishu_projections(platform_message TEXT,received TEXT,mission TEXT);
            CREATE TABLE private_human_grants(consumed_at INTEGER, expires_at INTEGER);
            CREATE TABLE private_group_jobs(mission TEXT, attempt TEXT, trigger TEXT, reply_id TEXT, retry_at REAL);
        """)
    db.chmod(0o600)
    config = _json_ref(tmp_path / "runtime.json", {"database": str(db)})
    live = tmp_path / "site-controller.plist"
    store = {"path": str(db), "device": db.stat().st_dev, "inode": db.stat().st_ino}
    pins, targets, roles = {}, {}, {}
    payloads = tmp_path / "payloads"
    payloads.mkdir(mode=0o700)
    for name in ("predecessor", "candidate"):
        tree = payloads / ("payload-" + name)
        tree.mkdir(mode=0o700)
        source = ("class PrivateBridge:\n    def __init__(self, config, policy):\n" +
                  f"        self.scope = {name!r}\n").encode()
        _ref(tree / SERVICE, source)
        tree.chmod(0o500)
        release = sha256(SERVICE.encode() + b"\0" + sha256(source).digest()).hexdigest()
        template = _json_ref(tmp_path / (name + "-template.json"), {"name": name})
        policy = _json_ref(tmp_path / (name + "-policy.json"),
                           {"template": template[0], "mission_prefix": "private-"})
        args = [sys.executable, "-B", str(tree / SERVICE), "--config", config[0],
                "--private-config", policy[0], "serve"]
        payload = plistlib.dumps({"Label": live.stem, "ProgramArguments": args,
                                  "EnvironmentVariables": {"PYTHONPATH": str(tree)}})
        plist = _ref(tmp_path / (name + ".plist"), payload)
        pins[name] = {"release": release, "plist": plist, "policy": policy, "template": template}
        targets[name] = args
        roles[release] = name
    live.write_bytes(Path(pins["predecessor"]["plist"][0]).read_bytes())
    live.chmod(0o600)
    scope = _json_ref(tmp_path / "rollback-scope.json", {"schema": "hermes-e3-rollback-field-scope-v1",
        "field_plan_sha256": "a" * 64, "windows": {"A": "original-A", "B": "original-B"}})
    manifest = _json_ref(tmp_path / "switch.json", {"schema": "hermes-e3-resident-cutover-v1",
        "live_plist": str(live), "config": config, "store": store, "targets": pins, "field_scope": scope,
        "legacy_identity": None, "recover_original": False})
    approval = _json_ref(tmp_path / "switch-approval.json", {"operation": "switch_e3_resident_controller",
        "approved": True, "plan_sha256": manifest[1]})

    class Supervisor:
        loaded = targets["predecessor"]
        events = []
        locked = False
        fail_candidate = False
        commit_on_candidate_stop = False
        crash_after_candidate_start = False

        @contextmanager
        def exclusive(self, service):
            assert service.endswith("/site-controller") and not self.locked
            self.locked = True
            try:
                yield
            finally:
                self.locked = False

        def read(self, _service):
            assert self.locked
            return self.loaded

        def stop(self, service, expected):
            assert self.read(service) == list(expected)
            role = "candidate" if self.loaded == targets["candidate"] else "predecessor"
            self.events.append(("stop", role))
            self.loaded = None
            if role == "candidate" and self.commit_on_candidate_stop:
                with sqlite3.connect(db) as connection:
                    connection.execute("INSERT INTO journal VALUES(1,'foreign','write')")

        def wait_stopped(self, service):
            assert self.read(service) is None

        def start(self, domain, plist, expected):
            assert self.locked and plist == live and self.loaded is None
            args = plistlib.loads(plist.read_bytes())["ProgramArguments"]
            assert args == list(expected)
            self.loaded = args
            role = "candidate" if args == targets["candidate"] else "predecessor"
            self.events.append(("start", role))
            if role == "candidate" and self.crash_after_candidate_start:
                raise KeyboardInterrupt()

    class History:
        identity = None
        def classify(self, before, current):
            def logical(item):
                with sqlite3.connect(item.reference[0]) as connection:
                    return _history_pin(connection)
            if logical(before) != logical(current):
                raise ValueError("unexplained history")
            return SimpleNamespace(status="unchanged", snapshot=current)

    supervisor = Supervisor()
    attestations = []

    def observe(release):
        role = roles[release]
        assert supervisor.loaded == targets[role] and supervisor.locked
        attestations.append(role)
        with sqlite3.connect(db) as connection:
            pin = _history_pin(connection)
        return {"release": release, "controller_authenticated": role != "candidate" or not supervisor.fail_candidate,
                "checked_at_utc": datetime.now(UTC).isoformat(), "database_identity": store,
                "policy_sha256": pins[role]["policy"][1], "default_template_sha256": pins[role]["template"][1],
                "history_sha256": pin}

    return SimpleNamespace(db=db, live=live, pins=pins, manifest=manifest, approval=approval, history=History(),
                           supervisor=supervisor, observe=observe, attestations=attestations, scope=scope,
                           folder=tmp_path)


def _run(case, **kwargs):
    from field_resident_cutover import activate_resident

    return activate_resident(case.manifest, approval=case.approval, supervisor=case.supervisor,
                             history=case.history, read_runtime=case.observe, **kwargs)


def _declare_lock(case, **override):
    manifest = json.loads(Path(case.manifest[0]).read_bytes())
    domain = f"gui/{os.getuid()}"
    launchd = dict(
        domain=domain, service=f"{domain}/{case.live.stem}", plist_mode="0600",
        lock_directory=str(case.folder), lock_file=str(case.folder / (case.live.stem + ".switch.lock")),
    )
    case.manifest = _json_ref(case.folder / "pinned-switch.json", dict(manifest, launchd=launchd | override))
    case.approval = _json_ref(case.folder / "pinned-switch-approval.json", {
        "operation": "switch_e3_resident_controller", "approved": True, "plan_sha256": case.manifest[1],
    })
    case.supervisor.lock_directory = case.folder
    case.supervisor.plist = case.live


@pytest.mark.parametrize("defect", ["directory", "declared-file", "plist", "null"])
def test_declared_switch_lock_cannot_be_substituted(scenario, defect):
    _declare_lock(scenario, **({"lock_file": str(scenario.folder / "wrong.lock")} if defect == "declared-file" else {}))
    if defect == "directory":
        scenario.supervisor.lock_directory = scenario.folder / "wrong"
    elif defect == "plist":
        scenario.supervisor.plist = scenario.folder / "wrong.plist"
    elif defect == "null":
        body = json.loads(Path(scenario.manifest[0]).read_bytes())
        scenario.manifest = _json_ref(scenario.folder / "null-lock.json", dict(body, launchd=None))
        scenario.approval = _json_ref(scenario.folder / "null-approval.json", {
            "operation": "switch_e3_resident_controller", "approved": True, "plan_sha256": scenario.manifest[1],
        })

    with pytest.raises(ValueError, match="switch lock"):
        _run(scenario)
    assert scenario.supervisor.events == [] and scenario.attestations == []


def test_declared_switch_uses_the_exact_filesystem_lock(scenario):
    from activate_controller import LaunchdController

    _declare_lock(scenario)
    lock = LaunchdController(scenario.folder, scenario.live)
    with lock.exclusive("gui/site-controller"), pytest.raises(BlockingIOError):
        _run(scenario)
    assert scenario.supervisor.events == [] and scenario.attestations == []


def test_exact_switch_leaves_durable_result_and_cannot_consume_approval_twice(scenario):
    with sqlite3.connect(scenario.db) as origin:
        before = tuple(origin.iterdump())
    result = _run(scenario)
    assert result["state"] == "activated"
    assert scenario.supervisor.events == [("stop", "predecessor"), ("start", "candidate")]
    assert scenario.attestations == ["predecessor", "candidate"]
    (receipt,) = scenario.folder.glob("*.cutover-settled")
    assert json.loads(receipt.read_bytes()) == result
    assert receipt.stat().st_mode & 0o077 == 0
    with sqlite3.connect(scenario.db) as current:
        assert tuple(current.iterdump()) == before
    with pytest.raises((ValueError, RuntimeError)):
        _run(scenario)
    assert len(scenario.supervisor.events) == 2


def test_wrong_runtime_store_rejected_before_stopping(scenario):
    original = scenario.observe
    scenario.observe = lambda release: dict(original(release), database_identity={"path": "/tmp/unbound"})
    with pytest.raises((ValueError, RuntimeError), match="readback"):
        _run(scenario)
    assert scenario.supervisor.events == []


def test_rollback_checks_history_after_actual_candidate_stop(scenario, monkeypatch):
    from field_resident_cutover import verify_rollback_compatibility

    monkeypatch.setattr("field_resident_cutover.verify_rollback_compatibility",
                        lambda **facts: pytest.fail("unexplained history reached rollback proof"))
    assert callable(verify_rollback_compatibility)
    scenario.supervisor.fail_candidate = True
    scenario.supervisor.commit_on_candidate_stop = True
    with pytest.raises(RuntimeError, match="reconciliation"):
        _run(scenario)
    assert scenario.supervisor.events == [("stop", "predecessor"), ("start", "candidate"), ("stop", "candidate")]
    assert not list(scenario.folder.glob("*.cutover-settled"))


def test_allowed_rollback_uses_verified_snapshot_before_restarting(scenario, monkeypatch):
    checked = []

    def verify(**facts):
        assert scenario.supervisor.loaded is None and scenario.supervisor.locked
        assert facts["field_scope"] == tuple(scenario.scope)
        assert facts["predecessor_release_sha256"] == scenario.pins["predecessor"]["release"]
        assert Path(facts["current"][0]).is_file()
        checked.append(facts)
        return {"schema_version": 5}

    monkeypatch.setattr("field_resident_cutover.verify_rollback_compatibility", verify)
    scenario.supervisor.fail_candidate = True
    with pytest.raises(RuntimeError, match="readback"):
        _run(scenario)
    assert len(checked) == 1
    assert scenario.supervisor.events[-2:] == [("stop", "candidate"), ("start", "predecessor")]
    (receipt,) = scenario.folder.glob("*.cutover-settled")
    assert json.loads(receipt.read_bytes())["state"] == "rolled_back"


def test_unrelated_pending_attempt_prevents_any_switch(scenario):
    with sqlite3.connect(scenario.db) as connection:
        connection.execute("INSERT INTO attempts VALUES('foreign',0,'claimed')")
    with pytest.raises((ValueError, RuntimeError), match="in flight"):
        _run(scenario)
    assert not scenario.supervisor.events


def test_validates_interrupted_start_without_restarting_or_redelivering(scenario):
    from field_resident_cutover import reconcile_resident

    scenario.supervisor.crash_after_candidate_start = True
    with pytest.raises(KeyboardInterrupt):
        _run(scenario)
    assert not list(scenario.folder.glob("*.cutover-settled"))
    assert scenario.supervisor.events == [("stop", "predecessor"), ("start", "candidate")]
    result = reconcile_resident(scenario.manifest, approval=scenario.approval, supervisor=scenario.supervisor,
                                history=scenario.history, read_runtime=scenario.observe)
    assert result["state"] == "activated" and len(scenario.supervisor.events) == 2


def test_writable_candidate_is_never_started(scenario):
    tree = scenario.folder / "payloads" / "payload-candidate"
    tree.chmod(0o700)
    with pytest.raises(ValueError, match="read-only"):
        _run(scenario)
    assert not scenario.supervisor.events


def test_refuses_wal_before_touching_the_supervisor(scenario):
    with sqlite3.connect(scenario.db) as connection:
        connection.execute("PRAGMA journal_mode=WAL")
    with pytest.raises(ValueError, match="rollback-journal"):
        _run(scenario)
    assert not scenario.supervisor.events
