"""Exercise the same service lock at cutover, start, and original ACK recovery."""

from dataclasses import asdict, replace
from datetime import UTC, datetime
from hashlib import sha256
import importlib
import json
import os
from pathlib import Path
import plistlib
import shutil
import sqlite3
import subprocess
import sys
from time import time_ns
from types import SimpleNamespace

import pytest

from test_field_resident_operator import resident  # noqa: F401


def _seal(path, raw):
    path.write_bytes(raw)
    path.chmod(0o400)
    return str(path), sha256(raw).hexdigest()


@pytest.fixture
def activated(resident, tmp_path, monkeypatch, request):
    from activate_controller import LaunchdController, _record
    from field_admission import _canonical
    from prepare_activation import SERVICE
    from test_private_feishu_service import event

    def json_ref(name, data):
        return _seal(tmp_path / name, _canonical(data))

    from field_native_start import SENDER_PLUGIN_SHA256, _sender_inputs

    sender_mode = getattr(request, "param", None)
    setup_plan = json.loads((resident.scratch / "plan.json").read_bytes())
    config = json_ref("runtime.json", resident.config)
    template = _seal(Path(resident.policy["template"]), Path(resident.policy["template"]).read_bytes())
    route = {"ssh": "fixture@ubuntu.test", "python": "/fixture/venv/bin/python", "repo": "/fixture/hermes-agent"}
    enrollment = resident.policy["field_admission_v1"]
    if sender_mode:
        for window in setup_plan["windows"]:
            label = window["id"]
            path = resident.scratch / label / "template.json"
            scoped = json.loads(path.read_bytes())
            scoped["nodes"] = {"ubuntu": route}
            path.chmod(0o600)
            window["template_sha256"] = _seal(path, _canonical(scoped))[1]
            enrollment["windows"][label]["template_sha256"] = window["template_sha256"]
        field_pin = _seal(resident.scratch / "plan.json", _canonical(setup_plan))[1]
        activation = json_ref("original-activation.json", {
            "schema": "hermes-e3-4f21-activation-preparation-v1", "activation_ready": False,
            "candidate_release": setup_plan["release"], "baseline": {
                "controller_config_path": config[0], "controller_config_sha256": config[1],
            },
            "destinations": {"policy": str(tmp_path / "field-policy.json"), "template": template[0]},
            "artifacts": {"prospective-policy.json": "1" * 64, "prospective-template.json": template[1]},
        })
        journal = tmp_path / "ubuntu" / "plugins" / "mission-feishu-gateway"
        deployment = {
            "schema": "hermes-e3-ubuntu-sender-deployment-v1", "authorized": True, "node": "ubuntu",
            "field_plan_sha256": field_pin, "activation_plan_sha256": activation[1],
            "service": "hermes-gateway.service", "journal_directory": str(journal), "plugin_sha256": SENDER_PLUGIN_SHA256,
            "previous_process": {"pid": 109, "invocation_sha256": "1" * 64},
            "active_process": {"pid": 203, "invocation_sha256": "2" * 64},
        }
        if sender_mode == "controlled":
            deployment.update(sender_fence_sha256="a" * 64, sender_fence={
                "scope_path": "/fixture/operator/scope.json", "scope_sha256": "a" * 64, "ready_sha256": "c" * 64,
                "helper_path": "/fixture/operator/field_ubuntu_sender_fence.py", "helper_sha256": "b" * 64,
            })
        sender_deployment = json_ref("sender-deployment.json", deployment)
        enrollment.update(field_plan_sha256=field_pin, sender_deployment_sha256=sender_deployment[1])
        selector = _sender_inputs(sender_deployment, field_pin, activation[1])
    else:
        field_pin = sha256((resident.scratch / "plan.json").read_bytes()).hexdigest()
        activation = sender_deployment = selector = None
    policy = json_ref("field-policy.json", resident.policy)
    live = tmp_path / "site-controller.plist"
    service = f"gui/{os.getuid()}/{live.stem}"

    targets = {}
    commands = {}
    payloads = tmp_path / "payloads"
    payloads.mkdir(mode=0o700)
    for role in ("predecessor", "candidate"):
        tree = payloads / role
        tree.mkdir(mode=0o700)
        source = Path(resident.instance.package)
        members = (SERVICE, "private_field_admission.py") if role == "candidate" else (SERVICE,)
        files = {member: (source / member).read_bytes() for member in members}
        for member, raw in files.items():
            _seal(tree / member, raw)
        tree.chmod(0o500)
        tree_pin = sha256(b"".join(key.encode() + b"\0" + sha256(files[key]).digest()
                                   for key in sorted(files))).hexdigest()
        args = [sys.executable, "-B", str(tree / SERVICE), "--config", config[0], "--private-config", policy[0], "serve"]
        raw = plistlib.dumps({"Label": live.stem, "ProgramArguments": args,
                              "EnvironmentVariables": {"PYTHONPATH": str(tree)}})
        targets[role] = dict(release=tree_pin, policy=policy, template=template,
                             plist=_seal(tmp_path / (role + ".plist"), raw))
        commands[role] = args
        if role == "candidate":
            live.write_bytes(raw)
    live.chmod(0o600)
    database = Path(resident.instance.database)
    database_identity = {"path": str(database), "device": database.stat().st_dev, "inode": database.stat().st_ino}
    scope = json_ref("rollback-scope.json", {"schema": "hermes-e3-rollback-field-scope-v1",
                     "field_plan_sha256": field_pin,
                     "windows": {row["id"]: row["mission"] for row in setup_plan["windows"]}})
    plan = json_ref("switch.json", {"schema": "hermes-e3-resident-cutover-v1", "live_plist": str(live),
                    "config": config, "store": database_identity, "targets": targets, "field_scope": scope,
                    "legacy_identity": None, "recover_original": False,
                    "launchd": {"domain": f"gui/{os.getuid()}", "service": service, "plist_mode": "0600",
                                "lock_directory": str(tmp_path),
                                "lock_file": str(tmp_path / (live.stem + ".switch.lock"))}})
    approval = json_ref("approval.json", {"operation": "switch_e3_resident_controller",
                       "approved": True, "plan_sha256": plan[1]})
    snapshot_dir = tmp_path / (plan[1] + ".cutover-snapshots")
    snapshot_dir.mkdir(mode=0o700)
    with sqlite3.connect(database) as src, sqlite3.connect(snapshot_dir / "before.sqlite") as dst:
        src.backup(dst)
    before = snapshot_dir / "before.sqlite"
    final = snapshot_dir / "final.sqlite"
    before.chmod(0o400)
    final_pin = _seal(final, before.read_bytes())[1]
    started = {"plan_sha256": plan[1], "approval_sha256": approval[1], "before_file": before.name,
               "before_sha256": sha256(before.read_bytes()).hexdigest(), "before_observed_at_ns": time_ns()}
    settled = tmp_path / (plan[1] + ".cutover-settled")
    _record(tmp_path / (plan[1] + ".cutover-started"), started)
    _record(tmp_path / (plan[1] + ".cutover-candidate-started"), started)
    _record(settled, dict(started, state="activated", history="unchanged", final_sha256=final_pin,
                         legacy_receipt_sha256=None, final_file=final.name))

    class Supervisor(LaunchdController):
        loaded = commands["candidate"]

        def read(self, key):
            assert key == service
            assert_locked()
            return self.loaded

    supervisor = Supervisor(tmp_path, live)

    def assert_locked():
        with pytest.raises(BlockingIOError), LaunchdController(tmp_path, live).exclusive(service):
            pytest.fail("no switch lock during admission")

    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    monkeypatch.syspath_prepend(str(payloads / "candidate"))
    for module in ("private_field_admission", "private_feishu_service"):
        monkeypatch.delitem(sys.modules, module, raising=False)
    admission = importlib.import_module("private_field_admission")
    bridge = importlib.import_module("private_feishu_service").PrivateBridge(resident.config, resident.policy)
    instance = replace(resident.instance, release=targets["candidate"]["release"], package=str(payloads / "candidate"),
                       policy_sha256=policy[1])
    transition = resident.transition(
        resident_controller=asdict(instance), original_plan_sha256=field_pin,
        sender_deployment_sha256=enrollment["sender_deployment_sha256"],
    )
    observation = dict(resident.observation, release=instance.release, resident_controller=asdict(instance),
                       policy_sha256=policy[1], active_policy_path=policy[0], active_policy_sha256=policy[1],
                       database_identity=database_identity)
    sent, reads = [], []
    sender = {"node": "ubuntu", "service": "hermes-gateway.service",
              "deployment_sha256": enrollment["sender_deployment_sha256"]}

    def read_runtime():
        assert_locked()
        observed = dict(observation, checked_at_utc=datetime.now(UTC).isoformat())
        if selector is not None:
            writer = selector["active_process"]
            observed["ubuntu_sender"] = {
                "checked_at_utc": observed["checked_at_utc"], "authenticated": True, "node": "ubuntu",
                "service": selector["service"], "retired_process": selector["previous_process"],
                "active_writers": [dict(selector["cli"], process=writer)], "cli": selector["cli"],
                "feishu": {"state": "connected", "writer_pid": writer["pid"], "heartbeat_current": True},
            }
        return observed

    def post(projection, *, sender):
        assert_locked()
        assert sender["node"] == "ubuntu" and sender["service"] == "hermes-gateway.service"
        assert sender["deployment_sha256"] == enrollment["sender_deployment_sha256"]
        assert not sent
        native = "om_A123"
        packet = event(projection["text"], sender_type="app", sender_id="cli-ubuntu", message_id=native)
        assert bridge.inbound("mac", packet) == {"action": "retry"}
        assert bridge.project("ubuntu", dict(projection_id=projection["uuid"], chat_id="oc-ubuntu",
                                             message_id=native)) == {"action": "recorded"}
        pins = {key: enrollment[key] for key in ("field_plan_sha256", "roster_sha256", "sender_deployment_sha256")}
        sent.append(admission.OriginalSenderAck(projection, native, 1, **pins))
        return {"projection_id": projection["uuid"], "native_message": native, "recorded": 1}

    def read_ack(**scope):
        assert_locked()
        (receipt,) = sent
        assert scope == {key: value for key, value in asdict(receipt).items() if key != "recorded"}
        reads.append(receipt)
        return receipt

    common = dict(cutover_plan=plan, approval=approval, supervisor=supervisor, bridge=bridge, resident=instance,
                  original_go=(resident.approval, sha256(resident.approval.read_bytes()).hexdigest()),
                  read_runtime=read_runtime, read_original_ack=read_ack, resident_transition=transition)
    go_b = resident.approval.with_name("GO-B")
    return SimpleNamespace(common=common, args=(resident.scratch, field_pin, "A"), sender=sender, post=post, sent=sent,
                           reads=reads, live=live, database=database, settled=settled, final=final, supervisor=supervisor,
                           predecessor=commands["predecessor"], observation=observation,
                           go_b=(go_b, sha256(go_b.read_bytes()).hexdigest()), activation=activation, route=route,
                           selector=selector, sender_deployment=sender_deployment)


def _public_options(case):
    options = {key: value for key, value in case.common.items() if key != "read_original_ack"}
    return dict(options, activation_plan=case.activation, sender_deployment=case.sender_deployment)


@pytest.mark.parametrize("activated", ["controlled"], indirect=True)
def test_public_start_binds_the_sealed_peer_and_ack_transport(activated, monkeypatch):
    import field_resident_launch as entry

    case = activated
    calls = []

    def run(argv, *, input, capture_output, timeout):
        request = json.loads(input)
        assert argv[-2] == case.route["ssh"] and capture_output and request["selector"] == case.selector
        calls.append(request["mode"])
        if request["mode"] == "send-with-fence":
            assert timeout == 75 and request["sender_fence"]["scope_sha256"] == "a" * 64
            ack = case.post(request["projection"], sender=case.selector)
        else:
            assert timeout == 30 and request["mode"] == "read-original-ack" and "sender_fence" not in request
            ack = {"projection_id": request["projection"]["uuid"], "native_message": case.sent[0].native_message,
                   "recorded": 1}
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(ack).encode())

    monkeypatch.setattr(entry.subprocess, "run", run)
    options = _public_options(case)
    proof = entry.start_activated_resident_window(*case.args, **options)
    assert proof["trigger_message_id"] == "om_A123" and proof["pre_dispatch"] is True
    assert calls == ["send-with-fence", "read-original-ack"]
    with pytest.raises(ValueError, match="already attempted"):
        entry.start_activated_resident_window(*case.args, **options)
    assert len(calls) == 2


@pytest.mark.parametrize("activated", ["legacy"], indirect=True)
def test_public_start_rejects_legacy_deployment_before_consuming_original_go(activated, monkeypatch):
    import field_resident_launch as entry

    case = activated
    monkeypatch.setattr(entry.subprocess, "run", lambda *a, **kw: pytest.fail("unexpected peer connection"))
    with pytest.raises(ValueError, match="sender fence"):
        entry.start_activated_resident_window(*case.args, **_public_options(case))
    assert not (case.args[0] / "A" / "launch-started").exists()
    assert not case.sent


@pytest.mark.parametrize("activated", ["controlled"], indirect=True)
def test_public_start_requires_independent_go_and_matching_cutover_grant(activated, monkeypatch):
    import field_resident_launch as entry

    case = activated
    monkeypatch.setattr(entry.subprocess, "run", lambda *a, **kw: pytest.fail("unexpected peer connection"))
    options = _public_options(case)
    options["read_runtime"] = lambda: pytest.fail("authority rejection attempted runtime observation")
    for key, wrong in (("original_go", case.go_b),
                       ("original_go", (case.live.with_suffix(".absent"), "1" * 64)),
                       ("approval", (options["approval"][0], "0" * 64))):
        with pytest.raises(ValueError):
            entry.start_activated_resident_window(*case.args, **(options | {key: wrong}))
    assert not (case.args[0] / "A" / "launch-started").exists()
    assert not case.sent


@pytest.mark.parametrize("activated", ["controlled"], indirect=True)
def test_public_start_binds_enrollment_and_fresh_writer_before_arming(activated, monkeypatch):
    import field_resident_launch as entry

    case = activated
    monkeypatch.setattr(entry.subprocess, "run", lambda *a, **kw: pytest.fail("unexpected peer connection"))
    options = _public_options(case)
    raw = Path(case.sender_deployment[0]).read_bytes()
    unbound = _seal(case.live.with_suffix(".other-deployment"), raw + b" ")
    with pytest.raises(ValueError, match="enrolled resident route"):
        entry.start_activated_resident_window(*case.args, **(options | {"sender_deployment": unbound}))

    def other_writer():
        observed = options["read_runtime"]()
        observed["ubuntu_sender"]["retired_process"] = {"pid": 524, "invocation_sha256": "5" * 64}
        return observed

    with pytest.raises(ValueError, match="authenticated Ubuntu sender readback"):
        entry.start_activated_resident_window(*case.args, **(options | {"read_runtime": other_writer}))
    with pytest.raises(TypeError, match="project_prepared"):
        entry.start_activated_resident_window(*case.args, **options, project_prepared=case.post)
    assert not (case.args[0] / "A" / "launch-started").exists()
    assert not case.sent


def _start(case, **overrides):
    from field_resident_launch import _active_route, start_resident_window

    args = case.common | dict(sender=case.sender, project_prepared=case.post) | overrides
    cutover = {key: args.pop(key) for key in ("cutover_plan", "approval", "supervisor")}
    bound = {key: args[key] for key in ("bridge", "resident", "original_go", "read_runtime")}
    with _active_route(*case.args, **cutover, **bound) as (observe, _):
        return start_resident_window(*case.args, **(args | {"read_runtime": observe}))


@pytest.mark.parametrize("entry", ["start", "resume"])
def test_resident_window_cannot_use_a_different_switch_lock(activated, entry):
    from field_resident_launch import resume_activated_resident_window

    case = activated
    wrong = case.live.parent / "wrong-lock"
    wrong.mkdir(mode=0o700)
    case.supervisor.lock_directory = wrong
    with pytest.raises(ValueError, match="switch lock"):
        if entry == "start":
            _start(case)
        else:
            resume_activated_resident_window(*case.args, **_public_options(case))
    assert not case.sent and not case.reads
    assert not (case.args[0] / "A" / "launch-started").exists()


@pytest.mark.parametrize("activated", ["legacy", "controlled"], indirect=True)
def test_lost_send_ack_only_recovers_through_same_switch_lock(activated, monkeypatch):
    import field_resident_launch as entry

    def lost_response(*args, **kwargs):
        activated.post(*args, **kwargs)
        raise TimeoutError("lost original response")

    with pytest.raises(TimeoutError):
        _start(activated, project_prepared=lost_response)
    with pytest.raises(ValueError, match="already attempted"):
        _start(activated)
    assert not activated.reads
    del activated.observation["mac"], activated.observation["ubuntu"]

    def run(argv, *, input, capture_output, timeout):
        request = json.loads(input)
        assert argv[-2] == activated.route["ssh"] and capture_output and timeout == 30
        assert request["mode"] == "read-original-ack" and "sender_fence" not in request
        assert request["selector"] == activated.selector
        receipt, = activated.sent
        assert request["projection"] == receipt.projection
        activated.reads.append(receipt)
        ack = {"projection_id": receipt.projection["uuid"], "native_message": receipt.native_message, "recorded": 1}
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(ack).encode())

    monkeypatch.setattr(entry.subprocess, "run", run)
    proof = entry.resume_activated_resident_window(*activated.args, **_public_options(activated))
    assert proof["trigger_message_id"] == "om_A123" and proof["pre_dispatch"] is True
    assert len(activated.sent) == len(activated.reads) == 1


@pytest.mark.parametrize("defect", [
    "unsettled", "rolled-back", "no-attempt", "unverified", "wrong-approval", "predecessor", "changed-plist",
    "replaced-ledger", "changed-files", "no-api", "wrong-owner", "stale", "changed-during-readback", "wrong-sender",
    "wrong-worker", "missing-route",
])
def test_unverified_candidate_cannot_consume_original_go(activated, defect, monkeypatch):
    case = activated
    overrides = {}
    if defect == "unsettled":
        case.settled.unlink()
    elif defect == "rolled-back":
        proof = json.loads(case.settled.read_bytes())
        case.settled.write_text(json.dumps(dict(proof, state="rolled_back"), sort_keys=True))
    elif defect == "no-attempt":
        case.settled.with_suffix(".cutover-candidate-started").unlink()
    elif defect == "unverified":
        case.final.unlink()
    elif defect == "wrong-approval":
        overrides["approval"] = (case.common["approval"][0], "0" * 64)
    elif defect == "predecessor":
        case.supervisor.loaded = case.predecessor
    elif defect == "changed-plist":
        case.live.write_bytes(case.live.read_bytes() + b" ")
    elif defect == "replaced-ledger":
        replacement = case.database.with_suffix(".replaced")
        shutil.copyfile(case.database, replacement)
        replacement.chmod(0o600)
        replacement.replace(case.database)
    elif defect == "changed-files":
        tree = Path(case.common["resident"].package)
        tree.chmod(0o700)
        path = tree / "private_field_admission.py"
        path.chmod(0o600)
        path.write_bytes(b"different")
        path.chmod(0o400)
        tree.chmod(0o500)
    elif defect == "no-api":
        monkeypatch.delattr(sys.modules["private_field_admission"], "arm_field_window")
    elif defect == "wrong-owner":
        case.observation["resident_controller"]["owner_instance_sha256"] = "a" * 64
    elif defect == "stale":
        overrides["read_runtime"] = lambda: dict(case.observation, checked_at_utc="2026-11-01T00:00:00+00:00")
    elif defect == "wrong-sender":
        overrides["sender"] = dict(case.sender, deployment_sha256="a" * 64)
    elif defect == "wrong-worker":
        case.observation["ubuntu"]["workers"] = ["a" * 64]
    elif defect == "missing-route":
        del case.observation["mac"]
    elif defect == "changed-during-readback":
        def changed():
            observed = case.common["read_runtime"]()
            case.live.write_bytes(case.live.read_bytes() + b" ")
            return observed

        overrides["read_runtime"] = changed
    with pytest.raises((ValueError, RuntimeError)):
        _start(case, **overrides)
    assert not case.sent and not case.reads
    assert not (case.args[0] / "A" / "launch-started").exists()


def test_window_b_requires_a_original_reply_before_consuming_go(activated):
    from collab_runtime.store import Rejected

    activated.observation["windows"]["A"] = {"queued": True, "replied": False, "blocked": True}
    activated.args = (*activated.args[:2], "B")
    with pytest.raises((ValueError, Rejected)):
        _start(activated, original_go=activated.go_b)
    assert not activated.sent and not activated.reads
    assert not (activated.args[0] / "B" / "launch-started").exists()
