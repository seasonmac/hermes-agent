from datetime import UTC, datetime, timedelta
from hashlib import sha256
import io
import json
from pathlib import Path
import plistlib
import runpy
import shlex
import subprocess

import pytest


E3 = Path(__file__).resolve().parents[1] / "project-evidence" / "e3-assigned-next-readiness"
CODES = {"mac": "a" * 40, "ubuntu": "b" * 40}


def _raw(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def _pin(value):
    return sha256(_raw(value)).hexdigest()


@pytest.fixture
def scope(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(E3))
    now = datetime.now(UTC)
    nodes = {}
    for node in CODES:
        roster = _pin([f"app-{node}", "private-group", f"peer-{node}"])
        nodes[node] = {"hostname": f"host-{node}", "roster_sha256": roster}
    plan = {
        "schema": "hermes-o1-observation-plan-v1", "scope": "field", "mission": "o1-fixture",
        "contract_sha256": "a" * 64, "controller_sha256": "c" * 64,
        "node_identities": {node: _pin([node, route["hostname"], route["roster_sha256"]])
                            for node, route in nodes.items()},
        "node_versions": CODES, "frozen_at": (now - timedelta(hours=1)).isoformat(),
        "authorized_until": (now + timedelta(hours=1)).isoformat(), "maximum_gap_seconds": {"72h": 600},
        "node_readback_receipts": "hermes-o1-node-readback-v1",
    }
    path = tmp_path / "plan.json"
    path.write_bytes(_raw(plan))
    path.chmod(0o600)
    return path, _pin(plan), plan, nodes, now


def test_node_seals_process_and_preserves_authoritative_wire_bytes(scope):
    from observability_node_readback import _node_receipt, _validate_wire

    _, pin, plan, routes, now = scope
    payload = {key: plan[key] for key in ("scope", "mission", "contract_sha256", "controller_sha256")}
    payload.update(gate="72h", observation_plan_sha256=pin)
    route = routes["ubuntu"]
    receipt = _node_receipt(
        payload, "ubuntu", route["hostname"], route["roster_sha256"],
        {"code_sha": CODES["ubuntu"], "start_time": 777, "updated_at": now.isoformat()},
        234, now - timedelta(seconds=0.5), now, invocation_sha256="d" * 64,
    )
    wire = b" " + _raw(receipt) + b"\n"
    assert _validate_wire(wire, payload, "ubuntu", plan, now - timedelta(seconds=1), now) is wire
    assert receipt["observed_at"] == now.isoformat()
    assert len(receipt["witness"]["process_incarnation_sha256"]) == 64
    assert "host-ubuntu" not in wire.decode() and "start_time" not in wire.decode()


@pytest.mark.parametrize("drift", ["coordinator-clock-only", "foreign-node", "stale-node-clock", "wrong-loaded-version"])
def test_wire_rejects_missing_native_time_and_identity_drift(scope, drift):
    from observability_node_readback import _node_receipt, _validate_wire

    _, pin, plan, routes, now = scope
    payload = {key: plan[key] for key in ("scope", "mission", "contract_sha256", "controller_sha256")}
    payload.update(gate="72h", observation_plan_sha256=pin)
    route = routes["ubuntu"]
    receipt = _node_receipt(
        payload, "ubuntu", route["hostname"], route["roster_sha256"],
        {"code_sha": CODES["ubuntu"], "start_time": 777, "updated_at": now.isoformat()},
        234, now, now, invocation_sha256="d" * 64,
    )
    if drift == "coordinator-clock-only":
        receipt["checked_at_utc"] = receipt.pop("observed_at")
    elif drift == "foreign-node":
        receipt["node_identity_sha256"] = plan["node_identities"]["mac"]
    elif drift == "stale-node-clock":
        receipt["observed_at"] = (now - timedelta(minutes=1)).isoformat()
    elif drift == "wrong-loaded-version":
        receipt["node_version"] = CODES["mac"]
    with pytest.raises(ValueError, match="O1 node readback"):
        _validate_wire(_raw(receipt), payload, "ubuntu", plan, now - timedelta(seconds=1), now)


def test_missing_loaded_version_cannot_be_replaced_by_disk_pin(scope):
    from observability_node_readback import _node_receipt

    _, _, _, routes, now = scope
    route = routes["mac"]
    with pytest.raises(ValueError, match="O1 node readback"):
        _node_receipt({}, "mac", route["hostname"], route["roster_sha256"],
                      {"code_version": "0.23.1", "start_time": 7, "updated_at": now.isoformat()}, 334, now, now)


def test_ubuntu_execution_requires_exact_sealed_ssh_target_and_bound_payload(scope):
    from field_ubuntu_readback import TARGET
    from observability_node_readback import _read_ubuntu, _ubuntu_program

    _, pin, plan, routes, _ = scope
    route = dict(routes["ubuntu"], node="ubuntu", ssh=TARGET, release=plan["controller_sha256"],
                 python="/fixture/bin/python", repo="/fixture/source", sender=None, models=None,
                 allowed_self_open_id_sha256=["f" * 64], worker_files={
                     role: {"path": f"/fixture/{role}.py", "sha256": "e" * 64}
                     for role in ("public", "closed", "prospective")})
    scope_fields = {key: plan[key] for key in ("scope", "mission", "contract_sha256", "controller_sha256")}
    scope_fields.update(gate="72h", observation_plan_sha256=pin)
    calls = []

    def run(argv, **kwargs):
        calls.append(argv)
        assert TARGET in argv and "StrictHostKeyChecking=yes" in argv and "ForwardAgent=no" in argv
        assert json.loads(kwargs["input"]) == {"route": route, "scope": scope_fields}
        return subprocess.CompletedProcess(argv, 0, stdout=b" exact bytes\n")

    probe = sha256(_ubuntu_program().encode()).hexdigest()
    assert _read_ubuntu(route, scope_fields, probe, run) == b" exact bytes\n"
    with pytest.raises(ValueError):
        _read_ubuntu(dict(route, ssh="unapproved-target"), scope_fields, probe, run)
    with pytest.raises(ValueError, match="authorized source"):
        _read_ubuntu(route, scope_fields, "f" * 64, run)
    assert len(calls) == 1


def _private(path, value):
    path.write_bytes(value if isinstance(value, bytes) else _raw(value))
    path.chmod(0o600)
    return {"path": str(path), "sha256": sha256(path.read_bytes()).hexdigest()}


@pytest.fixture
def controller(scope, tmp_path, monkeypatch):
    from field_ubuntu_readback import TARGET
    from gateway import status
    import observability_node_readback as readback
    from prepare_activation import KIT, SERVICE
    from private_feishu_service import PrivateBridge

    plan_path, _, plan, nodes, _ = scope
    tree = tmp_path / "source"
    tree.mkdir()
    (tree / SERVICE).write_bytes(b"# isolated controller source\n")
    digest = runpy.run_path(str(KIT / "rebuild.py"))["tree_digest"]
    plan["controller_sha256"] = digest({SERVICE: (tree / SERVICE).read_bytes()})
    plan_pin = _private(plan_path, plan)["sha256"]
    accounts = {node: dict(app_id=f"app-{node}", chat_id="private-group", token=node * 24,
                          peer_mention_id=f"peer-{node}", self_ids=[f"self-{node}"],
                          peer_sender_ids=[f"app-{other}"], operator_ids=["fixture-operator"])
                for node, other in (("mac", "ubuntu"), ("ubuntu", "mac"))}
    config = dict(database=str(tmp_path / "ledger.sqlite"), lead="mac", port=18939, nodes=accounts)
    template = _private(tmp_path / "template.json", {"lead": "mac"})
    policy = dict(template=template["path"], state_root=str(tmp_path / "state"), mission_prefix="private-fixture-")
    bridge = PrivateBridge(config, policy)
    database = Path(config["database"])
    database.chmod(0o600)
    config_ref = _private(tmp_path / "roster.json", config)
    policy_ref = _private(tmp_path / "policy.json", policy)
    label = "com.hermes.o1.local-fixture"
    plist = tmp_path / f"{label}.plist"
    args = ["/fixture/bin/python", "-B", str(tree / SERVICE), "--config", config_ref["path"],
            "--private-config", policy_ref["path"], "serve"]
    plist_ref = _private(plist, plistlib.dumps({"Label": label, "ProgramArguments": args,
                                              "EnvironmentVariables": {"PYTHONPATH": str(tree)}}))
    facts = {"http": [], "ssh": 0, "launches": 0}

    def launchd(service):
        assert service.endswith("/" + label)
        facts["launches"] += 1
        raw = f"state = running\npath = {plist}\npid = 312\narguments = {{\n" + "\n".join(args)
        raw += f"\n}}\nenvironment = {{\nPYTHONPATH => {tree}\n}}\n"
        return subprocess.CompletedProcess([], 0, raw, "")

    def outbox(request, *, timeout):
        assert request.full_url == "http://127.0.0.1:18939/v1/outbox" and request.data == b"{}"
        role = bridge.authenticate(request.get_header("Authorization"))
        if not facts["http"] and facts.get("enqueue_during_auth"):
            bridge.prepare_start("private-fixture-live-work", "Synthetic active work")
        facts["http"].append(role)
        reply = io.BytesIO(_raw(bridge.outbox(role, {})))
        reply.status = 200
        return reply

    worker = _private(tmp_path / "worker.py", b"# isolated worker\n")
    profile = tmp_path / "profile"
    profile.mkdir(mode=0o700)
    plugin = profile / "plugins" / "mission-feishu-gateway"
    plugin.mkdir(parents=True)
    account = accounts["mac"]
    _private(plugin / "gateway.json", {key: account[key] for key in ("app_id", "chat_id", "token")} |
             {"peer_open_id": account["peer_mention_id"], "own_open_id": account["self_ids"][0],
              "endpoint": "http://127.0.0.1:18939"})

    def status_at(node):
        return {"code_sha": CODES[node], "start_time": 701, "updated_at": datetime.now(UTC).isoformat(),
                "platforms": {"feishu": {"state": "connected", "writer_pid": 334, "writer_start_time": 701}}}

    monkeypatch.setattr(readback.platform, "node", lambda: nodes["mac"]["hostname"])
    monkeypatch.setattr(status, "read_runtime_status", lambda path: status_at("mac"))
    monkeypatch.setattr(status, "get_runtime_status_running_pid", lambda runtime, expected_home: 334)
    monkeypatch.setattr(status, "runtime_status_is_stale", lambda raw: False)

    route_path = tmp_path / "routes.json"
    route = {"schema": readback.ROUTE_SCHEMA, "observation_plan_sha256": plan_pin,
             "controller": {"plist": plist_ref, "config": config_ref, "policy": policy_ref, "tree": str(tree),
                            "file_count": 1},
             "ubuntu_probe_sha256": sha256(readback._ubuntu_program().encode()).hexdigest(),
             "nodes": {"mac": {"hostname": nodes["mac"]["hostname"], "profile": str(profile),
                               "workers": {"public": worker}},
                       "ubuntu": {"hostname": nodes["ubuntu"]["hostname"], "ssh": TARGET, "python": "/fixture/python",
                                  "repo": "/fixture/repo", "active_worker_role": "public",
                                  "worker_files": {role: {"path": f"/fixture/{role}", "sha256": "a" * 64}
                                                   for role in ("public", "closed", "prospective")}}}}
    route_pin = _private(route_path, route)["sha256"]

    def ssh(argv, **kwargs):
        facts["ssh"] += 1
        request = json.loads(kwargs["input"])
        gateway = {"pid": 334, "invocation_sha256": "d" * 64}
        expected = request["route"]
        namespace = {"__name__": "fixture"}
        exec(compile(shlex.split(argv[-1])[-1], "<isolated-ubuntu-probe>", "exec"), namespace)
        namespace.update(observation=lambda route: {"hostname": expected["hostname"], "gateway": gateway,
                                                    "worker_files": expected["worker_files"]},
                         service=lambda: gateway, _gateway_runtime=lambda service, profile: (status_at("ubuntu"), 334))
        receipt = namespace["o1_observation"](request)
        facts["raw_ubuntu"] = b" " + _raw(receipt) + b"\n"
        return subprocess.CompletedProcess(argv, 0, stdout=facts["raw_ubuntu"])

    options = dict(routes=(route_path, route_pin), query_launchd=launchd, open_http=outbox, run=ssh)
    return readback, plan_path, plan_pin, plan, route, options, facts, database


def test_bound_nodes_authenticate_both_roles_and_preserve_exact_remote_bytes(controller):
    from observability_capture import capture_checkpoint

    readback, plan_path, plan_pin, plan, _, options, facts, database = controller
    before = database.read_bytes()
    read = readback.bind_node_readback(plan_path, plan_pin, "72h", **options)
    started = datetime.now(UTC)
    receipts = {node: read(node) for node in ("mac", "ubuntu")}
    ended = datetime.now(UTC)
    assert receipts["ubuntu"] == facts["raw_ubuntu"] and facts["ssh"] == 1
    mac, ubuntu = map(json.loads, receipts.values())
    assert [row["node"] for row in (mac, ubuntu)] == ["mac", "ubuntu"]
    assert {row["node"]: row["node_version"] for row in (mac, ubuntu)} == CODES
    assert all(row["controller_sha256"] == plan["controller_sha256"] for row in (mac, ubuntu))
    assert facts["http"] == ["mac", "ubuntu"] * 4 and facts["launches"] == 8
    assert database.read_bytes() == before
    root = plan_path.parent
    checkpoint_ref = capture_checkpoint(
        root / "manifest.json", "72h", receipts=receipts, started_at=started, as_of=ended,
        plan_reference={"path": plan_path.name, "sha256": plan_pin}, expected_plan_sha256=plan_pin,
    )
    checkpoint = json.loads((root / checkpoint_ref["path"]).read_bytes())
    assert {(node, (root / ref["path"]).read_bytes()) for node, ref in checkpoint["node_receipts"].items()} == set(
        receipts.items()
    )


def test_new_outbox_work_during_readback_does_not_require_an_idle_snapshot(controller):
    readback, plan_path, plan_pin, _, _, options, facts, _ = controller
    facts["enqueue_during_auth"] = True
    read = readback.bind_node_readback(plan_path, plan_pin, "72h", **options)
    assert json.loads(read("ubuntu"))["service_state"] == "healthy"
    assert facts["ssh"] == 1


@pytest.mark.parametrize("damage", ["bad-approval-pin", "scope-drift", "malformed-route", "roster-auth-denied"])
def test_unapproved_or_unauthenticated_route_cannot_start_ubuntu(controller, damage):
    readback, plan_path, plan_pin, _, route, options, facts, _ = controller
    path, _ = options["routes"]
    if damage == "bad-approval-pin":
        options["routes"] = path, "0" * 64
    elif damage == "scope-drift":
        route["observation_plan_sha256"] = "0" * 64
        options["routes"] = path, _private(path, route)["sha256"]
    elif damage == "malformed-route":
        del route["nodes"]["ubuntu"]["repo"]
        options["routes"] = path, _private(path, route)["sha256"]
    else:
        def denied(*args, **kwargs):
            raise OSError("fake offline authorization refusal")

        options["open_http"] = denied
    with pytest.raises(ValueError, match="O1 node readback") as failed:
        readback.bind_node_readback(plan_path, plan_pin, "72h", **options)("ubuntu")
    assert facts["ssh"] == 0 and failed.value.__cause__ is None
