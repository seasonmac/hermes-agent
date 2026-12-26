"""Exercise the two authorized E3 operator entries against a local controller."""

import json
from pathlib import Path
import plistlib
import subprocess
import sys
from urllib.request import ProxyHandler, Request, build_opener

import pytest

from field_admission import _canonical, _sha, load_prepared
from prepare_activation import NEW_PUBLIC, CLOSED, RELEASE
from test_activate_controller import Supervisor as ActivationSupervisor
from test_field_native_start import _isolated_authority, fixture
from test_field_sender_operator import _write_private
from test_prepare_activation import activation


@pytest.fixture
def field(tmp_path, monkeypatch, activation):
    root = tmp_path / "field"
    root.mkdir(mode=0o700)
    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    integration = Path(__file__).resolve().parents[2] / "integration"
    monkeypatch.syspath_prepend(str(integration))
    monkeypatch.syspath_prepend(str(activation.candidate_tree))
    args, _, _, config, policy = fixture(root, monkeypatch)
    frozen, protocol = load_prepared(args["scratch"], args["plan_sha256"])
    default = activation.wanted
    default["lead"] = "mac"
    old_template = Path(activation.base["default_template_path"])
    old = json.loads(old_template.read_bytes())
    old["lead"] = "mac"
    activation.base["default_template_sha256"] = _write_private(old_template, old)
    activation.readback["default_template_sha256"] = activation.base["default_template_sha256"]
    old_policy = Path(activation.base["policy_path"])
    policy["template"] = str(old_template)
    activation.base["policy_sha256"] = _write_private(old_policy, policy)
    activation.scratch.mkdir(mode=0o700)

    def prepare(port):
        config["port"] = port
        roster = Path(activation.base["controller_config_path"])
        activation.base["controller_config_sha256"] = _write_private(roster, config)
        activation.seal()
        stage = activation.app.prepare(activation.archive, scratch=activation.scratch)
        raw = (stage / "activation-plan.json").read_bytes()
        plan, plan_pin = json.loads(raw), _sha(raw)
        approval = root / "mac-activation-approval.json"
        approval_pin = _write_private(approval, {"operation": "activate_e3_mac_controller", "approved": True,
                                                "activation_plan_sha256": plan_pin, "release": RELEASE})
        controller = dict(stage=stage, plan_sha256=plan_pin, approval=(approval, approval_pin))
        return controller, plan

    def prepare_window(controller, active):
        scratch = args["scratch"]
        protocol["release"] = RELEASE
        frozen.update(release=RELEASE, protocol_sha256=_write_private(scratch / "protocol.json", protocol),
                      default_template_sha256=active["artifacts"]["prospective-template.json"],
                      controller_roster_sha256=active["baseline"]["controller_config_sha256"],
                      workers={node: [NEW_PUBLIC, CLOSED] for node in ("mac", "ubuntu")})
        for row in frozen["windows"]:
            path = scratch / row["id"] / "template.json"
            existing = json.loads(path.read_bytes())
            row["template_sha256"] = _write_private(path, dict(existing, **default))
        args["plan_sha256"] = _write_private(scratch / "plan.json", frozen)
        marker = _isolated_authority(args, root)
        deployment_path, _ = args["sender_deployment"]
        deployment = json.loads(deployment_path.read_bytes())
        deployment.update(field_plan_sha256=args["plan_sha256"], activation_plan_sha256=controller["plan_sha256"])
        deployment = deployment_path, _write_private(deployment_path, deployment)
        runtime = args["read_runtime"]()
        runtime.update(release=RELEASE, controller_roster_sha256=frozen["controller_roster_sha256"],
                       default_template_sha256=frozen["default_template_sha256"],
                       active_policy_path=active["destinations"]["policy"],
                       active_policy_sha256=active["artifacts"]["prospective-policy.json"])
        for node in ("mac", "ubuntu"):
            runtime[node]["workers"] = frozen["workers"][node]
        return dict(controller=controller, scratch=scratch, field_plan_sha256=args["plan_sha256"], label="A",
                    original_go=args["original_go"], sender_deployment=deployment,
                    read_runtime=args["read_runtime"]), marker

    return activation, config, prepare, prepare_window


def test_activation_command_checks_the_independent_approval_first(field):
    from field_launch import activate_mac

    _, _, prepare, _ = field
    controller, plan = prepare(6789)
    supervisor = ActivationSupervisor(plan)
    original = supervisor.plist.read_bytes()
    refused = dict(controller, approval=(controller["approval"][0], "0" * 64))
    with pytest.raises(ValueError, match="pinned file differs"):
        activate_mac(**refused, supervisor=supervisor, read_runtime=supervisor.read_runtime,
                     read_history=supervisor.read_history)
    assert not supervisor.events and supervisor.plist.read_bytes() == original
    assert not Path(plan["destinations"]["controller"]).exists()


@pytest.mark.parametrize(("damage", "reason"), [
    (None, None),
    ("service", "exact activated route is unavailable"),
    ("go", "field scoring evidence differs from its seal"),
    ("sender", "missing or invalid Ubuntu sender deployment binding"),
    ("field-route", "approved Mac and Ubuntu routes"),
    ("unsettled", "no completed private receipt"),
    ("controller-source", "does not resolve the sealed controller source"),
])
def test_start_joins_the_settled_activation_and_one_native_send(field, monkeypatch, damage, reason):
    from field_launch import activate_mac, start_window
    from private_feishu_service import PrivateBridge
    from test_field_admission_operator import Supervisor as AdmissionSupervisor, launch_listener
    from test_private_feishu_service import event

    activation, config, prepare, prepare_window = field
    original = PrivateBridge(config, json.loads(Path(activation.base["policy_path"]).read_bytes()))
    isolated = AdmissionSupervisor(original)
    try:
        controller, plan = prepare(isolated.listener[0].server_port)
        supervisor = ActivationSupervisor(plan)
        proof = activate_mac(**controller, supervisor=supervisor, read_runtime=supervisor.read_runtime,
                             read_history=supervisor.read_history)
        assert proof["activation_plan_sha256"] == controller["plan_sha256"]
        assert [name for name, _ in supervisor.events] == ["stop", "start"]
        active = Path(plan["destinations"]["controller"])
        monkeypatch.syspath_prepend(str(active))
        # Exercise the installed source using its normal module names.
        for name in tuple(sys.modules):
            if (name == "collab_runtime" or name.startswith("collab_runtime.")
                    or (active / (name + ".py")).is_file()):
                monkeypatch.delitem(sys.modules, name)
        monkeypatch.delitem(sys.modules, "field_admission_operator", raising=False)
        from private_feishu_service import PrivateBridge as ActiveBridge

        policy = json.loads(Path(plan["destinations"]["policy"]).read_bytes())
        isolated.close()
        isolated.route = ActiveBridge(config, policy)
        isolated.listener = launch_listener(isolated.route, config["port"])
        isolated.service = plan["launchd"]["service"]
        isolated.plist = supervisor.plist
        isolated.args = supervisor.running
        args, marker = prepare_window(controller, plan)
        http = build_opener(ProxyHandler({}))
        calls = []

        def post(node, path, body):
            url = f"http://127.0.0.1:{config['port']}/v1/{path}"
            headers = {"Authorization": "Bearer " + config["nodes"][node]["token"],
                       "Content-Type": "application/json"}
            with http.open(Request(url, data=_canonical(body), headers=headers), timeout=3) as response:
                return json.load(response)

        def send(argv, *, input, capture_output, timeout):
            calls.append(argv)
            assert marker.exists() and argv[-2] == "fixture@ubuntu.test"
            projection = json.loads(input)["projection"]
            native = event(projection["text"], sender_type="app", sender_id="cli-ubuntu", message_id="om_join")
            assert projection["projection_id"] == post("ubuntu", "outbox", {})["projections"][0]["projection_id"]
            assert post("mac", "inbound", native)["action"] == "retry"
            assert post("ubuntu", "project", {"projection_id": projection["uuid"],
                                               "chat_id": projection["chat_id"],
                                               "message_id": "om_join"}) == {"action": "recorded"}
            assert post("mac", "inbound", native)["action"] == "private_queued"
            return subprocess.CompletedProcess(argv, 0, stdout=_canonical({
                "projection_id": projection["uuid"], "native_message": "om_join", "recorded": 1,
            }))

        if damage == "service":
            isolated.args = ["foreign-service"]
        if damage == "go":
            args["original_go"] = args["original_go"][0], "0" * 64
        if damage == "sender":
            args["sender_deployment"] = args["sender_deployment"][0], "0" * 64
        if damage == "unsettled":
            receipt = active.parent.parent / (controller["plan_sha256"] + ".activation-settled")
            receipt.unlink()
        if damage == "controller-source":
            bridge = sys.modules["private_feishu_service"]
            monkeypatch.setattr(bridge.__spec__, "origin", str(activation.candidate_tree / "private_feishu_service.py"))
        if damage == "field-route":
            path = args["scratch"] / "A" / "template.json"
            route = json.loads(path.read_bytes())
            route["nodes"]["ubuntu"]["ssh"] = "fixture@other.test"
            frozen, _ = load_prepared(args["scratch"], args["field_plan_sha256"])
            frozen["windows"][0]["template_sha256"] = _write_private(path, route)
            args["field_plan_sha256"] = _write_private(args["scratch"] / "plan.json", frozen)
            deployment_path, _ = args["sender_deployment"]
            deployment = json.loads(deployment_path.read_bytes())
            deployment["field_plan_sha256"] = args["field_plan_sha256"]
            args["sender_deployment"] = deployment_path, _write_private(deployment_path, deployment)
        if damage is not None:
            with pytest.raises(ValueError, match=reason):
                start_window(**args, supervisor=isolated, run_sender=send)
            assert isolated.operations == [] and calls == [] and not marker.exists()
            return

        result = start_window(**args, supervisor=isolated, run_sender=send)
        assert result["trigger_message_id"] == "om_join" and result["pre_dispatch"] is True
        assert isolated.operations == ["stop", "start"] and len(calls) == 1
        assert post("ubuntu", "outbox", {}) == {"projections": []}
        receipt, = marker.parent.glob("*.admission-route.json.restored")
        assert receipt.is_file() and marker.is_file()
        assert plistlib.loads(isolated.plist.read_bytes())["ProgramArguments"] == isolated.args
        with pytest.raises(ValueError, match="already attempted"):
            start_window(**args, supervisor=isolated, run_sender=send)
        assert isolated.operations == ["stop", "start"] and len(calls) == 1
    finally:
        isolated.close()
