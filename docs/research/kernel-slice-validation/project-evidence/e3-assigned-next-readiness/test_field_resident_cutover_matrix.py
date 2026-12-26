"""Exercise receipt custody through v5 controller switches with real local HTTP."""

from contextlib import closing, contextmanager
from datetime import UTC, datetime
from hashlib import sha256
import json
from pathlib import Path
import plistlib
import runpy
import select
import shutil
import socket
import sqlite3
import subprocess
import sys
from types import SimpleNamespace

import pytest

from test_field_legacy_cutover_guard import backup
from test_field_legacy_reconciliation import _retain_result
from test_field_resident_cutover import _json_ref, _ref


ROOT = Path(__file__).resolve().parents[2]
PREDECESSOR = "c7ffb979523c3ce9e30f9bece66ae56b985a89aff9eb89ef06e9b9c1313c5b5f"
WINDOWS = {"A": "fixture-A", "B": "fixture-B"}
FIELD_PLAN = "a" * 64
CHILD = r'''
import json
from pathlib import Path
import socket
import sys

root, config_file, policy_file, seed, lose_ack = sys.argv[1:]
sys.path.insert(0, root)
from private_feishu_service import PrivateBridge
from collab_runtime.feishu_bridge import server
from hashlib import sha256

config = json.loads(Path(config_file).read_bytes())
policy = json.loads(Path(policy_file).read_bytes())
bridge = PrivateBridge(config, policy)
retained = None
if seed == "yes":
    mission, trigger, nonce = "fixture-original-continuation", "om_original", "0123456789abcdef"

    def deliver(source, node, message, projection):
        bridge.project(source, {"projection_id": projection["projection_id"], "message_id": message,
                                "chat_id": projection["chat_id"]})
        receiver = config["nodes"][node]
        packet = dict(message_id=message, text=projection["text"], parent_id=None,
                      chat_id=receiver["chat_id"], receiving_app_id=receiver["app_id"],
                      sender_id=config["nodes"][source]["app_id"], sender_callback_id="callback-bot",
                      sender_type="app", mentions=receiver["self_ids"])
        return bridge.inbound(node, dict(packet, delivery_nonce=nonce)), packet

    def outcome(node, turn, message, action):
        return dict(chat_id=config["nodes"][node]["chat_id"], attempt_id=turn["attempt_id"], kind=action,
                    body="Original fixture receipt.", trigger_message_id=message,
                    native_session_id="session-"+node, native_turn_id="turn-"+message)

    start = bridge.prepare_start(mission, "Fixture continuation", policy="one_round", budget=15000, reserve=5000)
    lead, _ = deliver("ubuntu", "mac", "om_seed", start)
    request = bridge.result("mac", outcome("mac", lead, "om_seed", "request"))["projection"]
    peer, _ = deliver("mac", "ubuntu", "om_request", request)
    reply = bridge.result("ubuntu", outcome("ubuntu", peer, "om_request", "reply"))["projection"]
    old, packet = deliver("ubuntu", "mac", trigger, reply)
    assert old["kind"] == "continue"
    with bridge.kernel.store.transaction(write=False) as db:
        scope = db.execute("SELECT scope FROM feishu_binding").fetchone()[0]
    identity = dict(mission=mission, attempt=old["attempt_id"], trigger=trigger, node="mac",
                    roster_sha256=sha256(scope.encode()).hexdigest())
    retained = dict(identity=identity, packet=packet, nonce=nonce, request_id=old["request_id"],
                    result=outcome("mac", old, trigger, "complete"))

with server(bridge, config["port"]) as http:
    if lose_ack == "yes":
        regular = http.RequestHandlerClass.respond

        def respond(handler, status, body):
            if handler.path == "/v1/result" and status == 200 and body == {"projection": None}:
                handler.connection.shutdown(socket.SHUT_RDWR)
                handler.close_connection = True
            else:
                regular(handler, status, body)

        http.RequestHandlerClass.respond = respond
    print(json.dumps(retained), flush=True)
    http.serve_forever()
'''


def _package_trees(root):
    kit = ROOT / "reproducibility"
    rebuild = runpy.run_path(str(kit / "rebuild.py"))
    output = root / "releases"
    rebuild["build"](SimpleNamespace(source=kit / "releases" / "c7ffb979", release=PREDECESSOR, output=output))
    predecessor = output / PREDECESSOR
    candidate = output / "candidate"
    shutil.copytree(predecessor, candidate)
    for filename in ("private_feishu_service.py", "private_field_admission.py"):
        shutil.copyfile(ROOT / "integration" / filename, candidate / filename)
    pins = {predecessor: PREDECESSOR, candidate: rebuild["tree_digest"](
        {member.relative_to(candidate).as_posix(): member.read_bytes()
         for member in candidate.rglob("*") if member.is_file()}
    )}
    for tree in pins:
        for member in tree.rglob("*"):
            member.chmod(0o500 if member.is_dir() else 0o400)
        tree.chmod(0o500)
    return pins


class LoopbackSupervisor:
    def __init__(self, root, commands, phase):
        self.root = root
        self.commands = commands
        self.phase = phase
        self.loaded = None
        self.process = None
        self.events = []
        self.locked = False
        self.before_stop = lambda *_: None
        self.after_stop = lambda *_: None

    @contextmanager
    def exclusive(self, service):
        assert service.endswith("/fixture-controller") and not self.locked
        self.locked = True
        try:
            yield
        finally:
            self.locked = False

    def read(self, _service):
        assert self.locked
        if self.process is not None:
            assert self.process.poll() is None
        return self.loaded

    def launch(self, role, *, seed=False):
        assert self.process is None
        args = self.commands[role]
        self.process = subprocess.Popen(
            [args[0], "-I", "-B", "-c", CHILD, str(Path(args[2]).parent), args[4], args[6],
             "yes" if seed else "no",
             "yes" if role == "candidate" and self.phase in {"lost_ack", "cold_lost_ack"} else "no"],
            cwd=self.root, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env={"TMPDIR": str(self.root), "PATH": "/usr/bin:/bin"},
        )
        ready, _, _ = select.select([self.process.stdout], [], [], 10)
        line = self.process.stdout.readline() if ready else b""
        if not line:
            if self.process.poll() is None:
                self.process.terminate()
            _, error = self.process.communicate(timeout=10)
            raise AssertionError(f"fixture listener did not start: {error.decode()}")
        self.loaded = args
        return json.loads(line)

    def close(self):
        if self.process is not None:
            if self.process.poll() is None:
                self.process.terminate()
            self.process.communicate(timeout=10)
            self.process = None
        self.loaded = None

    def stop(self, service, expected):
        assert self.read(service) == list(expected)
        role, = (key for key, args in self.commands.items() if args == self.loaded)
        self.events.append(("stop", role))
        self.before_stop(role)
        self.close()
        self.after_stop(role)

    def wait_stopped(self, service):
        assert self.read(service) is None and self.process is None

    def start(self, domain, plist, expected):
        assert self.locked and domain.startswith("gui/") and self.loaded is None
        args = plistlib.loads(plist.read_bytes())["ProgramArguments"]
        assert args == list(expected)
        role, = (key for key, command in self.commands.items() if command == args)
        self.events.append(("start", role))
        self.launch(role)


def _gateway_archive(root, retained):
    from mission_feishu_gateway import GatewayBridge

    def no_external(*args, **kwargs):
        pytest.fail("the isolated fixture must not call Feishu")

    packet = retained["packet"]
    result = retained["result"]
    trigger = result["trigger_message_id"]
    gateway = GatewayBridge(root, {"chat_id": packet["chat_id"]}, api=no_external, send=no_external)
    envelope = dict(
        header={"app_id": packet["receiving_app_id"], "event_type": "im.message.receive_v1"},
        event={"sender": {"sender_type": "app", "sender_id": {"open_id": packet["sender_callback_id"]}},
               "message": {"chat_type": "group", "message_type": "text", "message_id": trigger,
                           "chat_id": packet["chat_id"], "content": json.dumps({"text": "@_user_1 " + packet["text"]}),
                           "mentions": [{"key": "@_user_1", "id": {"open_id": packet["mentions"][0]}}]}},
    )
    with gateway.db() as db:
        db.execute("INSERT INTO observed VALUES(?,?,?,?,1)",
                   (trigger, json.dumps(packet), retained["nonce"], json.dumps(envelope)))
        db.execute("INSERT INTO turns(trigger,attempt,kind,request_id,native_session,native_turn) VALUES(?,?,?,?,?,?)",
                   (trigger, result["attempt_id"], "continue", retained["request_id"],
                    result["native_session_id"], result["native_turn_id"]))
    return gateway


def _counts(database):
    with closing(sqlite3.connect(database)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (5,)
        return tuple(db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                     for table in ("attempts", "messages", "feishu_projections", "usage"))


class SimulatedPowerLoss(BaseException):
    """Interrupt the owner between the HTTP commit and its next snapshot."""


@pytest.mark.platforms("posix")
@pytest.mark.parametrize("phase", [
    "before_stop", "listener_gap", "rollback_stop", "lost_ack", "cold_lost_ack", "missing_candidate_schema",
])
def test_exact_native_result_survives_each_switch_boundary(tmp_path, monkeypatch, phase):
    monkeypatch.syspath_prepend(str(ROOT / "integration"))
    from field_controller_readback import _history_pin
    from field_cutover_history import CutoverHistory
    from field_legacy_cutover_guard import runtime_source_pin
    from field_legacy_delivery import LegacyResultRoute, deliver_original_result
    from field_legacy_reconciliation import _digest, audit_legacy_claim
    from field_resident_cutover import activate_resident, reconcile_resident
    from mission_feishu_gateway import BridgeClient
    from prepare_activation import SERVICE
    from private_field_admission import initialize, roster_sha256
    from test_private_feishu_service import setup

    root = tmp_path.resolve()
    config, base_policy = setup(root)
    config.update(budget=15000, reserve=5000)
    with socket.socket() as available:
        available.bind(("127.0.0.1", 0))
        config["port"] = available.getsockname()[1]
    cfg = _json_ref(root / "controller-config.json", config)
    live = root / "fixture-controller.plist"
    targets, commands, runtimes = {}, {}, {}
    template = Path(base_policy["template"])
    template.chmod(0o400)
    template_pin = sha256(template.read_bytes()).hexdigest()
    window_policy = {label: dict(mission=mission, goal_sha256="b" * 64, template_sha256=template_pin,
                                 approval_scope_sha256=sha256(label.encode()).hexdigest())
                     for label, mission in WINDOWS.items()}
    field_policy = dict(field_plan_sha256=FIELD_PLAN, roster_sha256=roster_sha256(config),
                        sender_deployment_sha256="c" * 64, budget=15000, reserve=5000, windows=window_policy)
    for role, (tree, release) in zip(("predecessor", "candidate"), _package_trees(root).items()):
        policy = _json_ref(root / (role + "-policy.json"),
                           dict(base_policy, field_admission_v1=field_policy) if role == "candidate" else base_policy)
        args = [sys.executable, "-B", str(tree / SERVICE), "--config", cfg[0], "--private-config", policy[0], "serve"]
        plist = _ref(root / (role + ".plist"), plistlib.dumps({
            "Label": live.stem, "ProgramArguments": args, "EnvironmentVariables": {"PYTHONPATH": str(tree)},
        }))
        targets[role] = dict(release=release, plist=plist, policy=policy,
                             template=(str(template), template_pin))
        runtime = tree / "collab_runtime"
        runtimes[release] = runtime, runtime_source_pin(runtime)
        commands[role] = args
    _ref(live, Path(targets["predecessor"]["plist"][0]).read_bytes())

    supervisor = LoopbackSupervisor(root, commands, phase)
    try:
        retained = supervisor.launch("predecessor", seed=True)
        database = Path(config["database"])
        database.chmod(0o600)
        # Provision only this isolated DB before freezing the predecessor boundary.
        # Rollback can reuse an empty table, and preflight must refuse its implicit creation.
        if phase != "missing_candidate_schema":
            with closing(sqlite3.connect(database)) as db, db:
                initialize(db)
        initial_counts = _counts(database)
        store = dict(path=str(database), device=database.stat().st_dev, inode=database.stat().st_ino)
        identity, packet = retained["identity"], retained["result"]
        controller = backup(config, root / "original-controller.sqlite")
        gateway = _gateway_archive(root, retained)
        available_gateway = None
        requests = []

        def client(node):
            return BridgeClient({"endpoint": f"http://127.0.0.1:{config['port']}", "token": config["nodes"][node]["token"]})

        def route_for(release):
            def post(operation, payload):
                assert operation == "result" and payload == packet
                requests.append(release)
                if phase == "cold_lost_ack" and release == targets["candidate"]["release"]:
                    with pytest.raises(OSError):
                        client(identity["node"])(operation, payload)
                    raise SimulatedPowerLoss
                return client(identity["node"])(operation, payload)

            return LegacyResultRoute(identity["node"], identity["roster_sha256"], post)

        def retain_and_send(role, *, available):
            nonlocal available_gateway
            _retain_result(gateway, packet)
            available_gateway = _ref(root / "original-gateway.sqlite", gateway.path.read_bytes())
            arguments = dict(controller=controller, gateway=available_gateway, route=route_for(targets[role]["release"]),
                             **identity)
            if available:
                assert deliver_original_result(**arguments)["receipt_sha256"] == _digest(packet)
            else:
                with pytest.raises(ConnectionError, match="legacy_result_ack_unknown"):
                    deliver_original_result(**arguments)

        def on_stop(role):
            if (phase, role) in {("before_stop", "predecessor"), ("rollback_stop", "candidate")}:
                retain_and_send(role, available=True)

        def after_stop(role):
            if role == "predecessor" and phase in {"listener_gap", "lost_ack", "cold_lost_ack"}:
                retain_and_send(role, available=False)

        supervisor.before_stop = on_stop
        supervisor.after_stop = after_stop
        scope = _json_ref(root / "scope.json", {"schema": "hermes-e3-rollback-field-scope-v1",
                          "field_plan_sha256": FIELD_PLAN, "windows": WINDOWS})
        plan = _json_ref(root / "cutover.json", {"schema": "hermes-e3-resident-cutover-v1", "live_plist": str(live),
                         "config": cfg, "store": store, "targets": targets, "field_scope": scope,
                         "legacy_identity": identity,
                         "recover_original": phase in {"listener_gap", "lost_ack", "cold_lost_ack"}})
        approval = _json_ref(root / "approval.json", {"approved": True, "operation": "switch_e3_resident_controller",
                             "plan_sha256": plan[1]})
        def new_history():
            return CutoverHistory(contract=config, runtimes=runtimes, identity=identity,
                                  read_original_gateway=lambda: available_gateway)

        def observe(release):
            role, = (key for key, target in targets.items() if target["release"] == release)
            assert supervisor.locked and supervisor.loaded == commands[role]
            for node in config["nodes"]:
                assert client(node)("outbox", {}) == {"projections": []}
            with closing(sqlite3.connect(database)) as db:
                pin = _history_pin(db)
            return {"release": release, "controller_authenticated": True, "database_identity": store,
                    "checked_at_utc": datetime.now(UTC).isoformat(), "history_sha256": pin,
                    "policy_sha256": targets[role]["policy"][1],
                    "default_template_sha256": targets[role]["template"][1] if phase != "rollback_stop"
                    or role != "candidate" else "0" * 64}

        switch = dict(approval=approval, supervisor=supervisor, history=new_history(), read_runtime=observe)
        if phase == "missing_candidate_schema":
            original_bytes = database.read_bytes()
            with pytest.raises(ValueError, match="constructor changed the sealed ledger"):
                activate_resident(plan, **switch, route_for=route_for)
            assert supervisor.events == requests == []
            assert not list(root.glob("*.cutover-started"))
            assert database.read_bytes() == original_bytes
            return
        if phase == "rollback_stop":
            with pytest.raises(RuntimeError, match="readback"):
                activate_resident(plan, **switch, route_for=route_for)
        elif phase == "cold_lost_ack":
            with pytest.raises(SimulatedPowerLoss):
                activate_resident(plan, **switch, route_for=route_for)
            assert not list(root.glob("*.cutover-settled"))
            assert reconcile_resident(plan, **dict(switch, history=new_history()))["state"] == "activated"
        else:
            assert activate_resident(plan, **switch, route_for=route_for)["state"] == "activated"

        expected = [("stop", "predecessor"), ("start", "candidate")]
        if phase == "rollback_stop":
            expected.extend([("stop", "candidate"), ("start", "predecessor")])
        assert supervisor.events == expected
        (started,) = root.glob("*.cutover-started")
        (settled,) = root.glob("*.cutover-settled")
        original_boundary, settlement = [json.loads(path.read_bytes()) for path in (started, settled)]
        assert original_boundary["before_sha256"] == settlement["before_sha256"]
        assert settlement["state"] == ("rolled_back" if phase == "rollback_stop" else "activated")
        assert settlement["history"] == "exact_original_completion"
        assert settlement["legacy_receipt_sha256"] == _digest(packet)
        if phase in {"listener_gap", "lost_ack", "cold_lost_ack"}:
            (attempted,) = root.glob("*.cutover-result-attempted")
            assert json.loads(attempted.read_bytes())["gateway_sha256"] == available_gateway[1]
            expected_routes = [PREDECESSOR, targets["candidate"]["release"]]
        else:
            assert not list(root.glob("*.cutover-result-attempted"))
            expected_routes = [PREDECESSOR if phase == "before_stop" else targets["candidate"]["release"]]
        assert requests == expected_routes
        assert (database.stat().st_dev, database.stat().st_ino) == (store["device"], store["inode"])
        assert _counts(database) == initial_counts
        with closing(sqlite3.connect(database)) as db:
            assert db.execute("SELECT count(*) FROM private_field_admissions").fetchone() == (0,)
        final = backup(config, root / "final.sqlite")
        evidence = audit_legacy_claim(controller=final, gateway=available_gateway, **identity)
        assert evidence["status"] == "controller_terminal_verified"
        assert evidence["usage"] == {"reserve_units": 5000, "recorded_units": 0,
                                    "coverage_verified": False, "held_units": 5000}
        with pytest.raises(RuntimeError, match="already attempted"):
            activate_resident(plan, **switch, route_for=route_for)
        assert requests == expected_routes
    finally:
        supervisor.close()
