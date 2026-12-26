"""Compose the E3 field bindings against the sealed controller and a local peer."""

from functools import partial
from importlib.util import module_from_spec, spec_from_file_location
import json
import os
from pathlib import Path
import plistlib
import shlex
import subprocess
import sys
from urllib.request import ProxyHandler, Request, build_opener

import pytest

from field_admission import _canonical, _sha, load_prepared
from test_field_native_start import _isolated_authority, fixture
from test_field_release_exact_candidate import RELEASE, frozen_candidate
from test_field_sender_operator import _write_private


def _seal_controller(args, config, candidate, supervisor):
    activation_path, _ = args["activation_plan"]
    activation = json.loads(activation_path.read_bytes())
    roster = Path(activation["baseline"]["controller_config_path"])
    roster_pin = _write_private(roster, config)
    domain, label = f"gui/{os.getuid()}", "fixture.e3-bound-controller"
    supervisor.service = f"{domain}/{label}"
    supervisor.plist = activation_path.with_name(label + ".plist")
    supervisor.args = [sys.executable, "-B", str(candidate / "private_feishu_service.py"),
                       "--config", str(roster), "--private-config", activation["destinations"]["policy"], "serve"]
    plist = plistlib.dumps({"Label": label, "ProgramArguments": supervisor.args,
                            "EnvironmentVariables": {"PYTHONPATH": str(candidate)}})
    supervisor.plist.write_bytes(plist)
    supervisor.plist.chmod(0o600)
    activation.update(candidate_release=RELEASE, controller_files=96, label=label,
                      launchd={"service": supervisor.service, "domain": domain, "plist_mode": "0600"})
    activation["baseline"].update(controller_config_sha256=roster_pin, launch_plist_path=str(supervisor.plist))
    activation["destinations"].update(controller=str(candidate), launch_plist=str(supervisor.plist))
    activation["artifacts"]["activation.plist"] = _sha(plist)
    args["activation_plan"] = activation_path, _write_private(activation_path, activation)

    scratch = args["scratch"]
    plan, protocol = load_prepared(scratch, args["plan_sha256"])
    protocol["release"] = RELEASE
    plan.update(release=RELEASE, controller_roster_sha256=roster_pin,
                protocol_sha256=_write_private(scratch / "protocol.json", protocol))
    template_path = scratch / "A" / "template.json"
    template = json.loads(template_path.read_bytes())
    template["nodes"]["ubuntu"].update(ssh="fixture@ubuntu.test", python="/fixture/venv/bin/python",
                                       repo="/fixture/hermes-agent")
    window = plan["windows"][0]
    window["template_sha256"] = _write_private(template_path, template)
    window["approval_scope_sha256"] = _sha(_canonical([RELEASE, window["mission"], window["template_sha256"]]))
    args["plan_sha256"] = _write_private(scratch / "plan.json", plan)
    sender_path, _ = args["sender_deployment"]
    deployment = json.loads(sender_path.read_bytes())
    deployment.update(field_plan_sha256=args["plan_sha256"], activation_plan_sha256=args["activation_plan"][1])
    args["sender_deployment"] = sender_path, _write_private(sender_path, deployment)
    args["read_runtime"]().update(release=RELEASE, controller_roster_sha256=roster_pin)
    return window, protocol["goal"], template, plist


@pytest.mark.parametrize("lose_ack", [False, True], ids=["recorded-ack", "missing-ack"])
def test_bound_start_commits_original_and_restores_route(tmp_path, monkeypatch, frozen_candidate, lose_ack):
    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    spec = spec_from_file_location("private_feishu_service", frozen_candidate / "private_feishu_service.py")
    controller = module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, controller)
    spec.loader.exec_module(controller)
    from private_feishu_service import PrivateBridge
    from test_private_feishu_service import event
    from private_prior_demand import SNAPSHOT
    from field_admission_operator import admission_route
    from field_native_start import start_original_window
    from field_sender_operator import SenderAmbiguity, bind_sender
    from test_field_admission_operator import Supervisor

    assert Path(sys.modules[PrivateBridge.__module__].__file__).resolve().parent == frozen_candidate
    args, _, _, config, policy = fixture(tmp_path, monkeypatch)
    monkeypatch.syspath_prepend(str(frozen_candidate))
    original = PrivateBridge(config, policy)
    supervisor = Supervisor(original)
    try:
        config["port"] = supervisor.listener[0].server_port
        window, goal, template, plist = _seal_controller(args, config, frozen_candidate, supervisor)
        marker = _isolated_authority(args, tmp_path)
        window_dir = args["scratch"] / "A"
        receipt = window_dir / "native-route-recovery.json"
        args["admission_route"] = partial(admission_route, activation_plan=args["activation_plan"],
                                          supervisor=supervisor, recovery_receipt=receipt)
        http = build_opener(ProxyHandler({}))

        def post(node, route, body):
            request = Request(f"http://127.0.0.1:{config['port']}/v1/{route}", data=_canonical(body), headers={
                "Authorization": "Bearer " + config["nodes"][node]["token"], "Content-Type": "application/json",
            })
            with http.open(request, timeout=3) as response:
                return json.load(response)

        # The subprocess-shaped peer delivers the original native event and exact outbox ACK.
        # SSH, process readbacks and the retained authorizations are all confined to this fixture.
        sent = []
        native_id = "om_fixture"

        def run(argv, *, input, capture_output, timeout):
            assert supervisor.operations == ["stop"]
            assert argv[-2] == "fixture@ubuntu.test"
            assert shlex.split(argv[-1])[:3] == ["/fixture/venv/bin/python", "-I", "-B"]
            assert capture_output is True and timeout == 75
            request = json.loads(input)
            assert request["repo"] == "/fixture/hermes-agent" and request["selector"]["node"] == "ubuntu"
            projection = request["projection"]
            assert not sent
            sent.append(projection)
            assert marker.read_bytes() == (window_dir / "launch-started").read_bytes()
            outbox = post("ubuntu", "outbox", {})["projections"]
            assert any(row["projection_id"] == projection["uuid"] for row in outbox)
            incoming = event(projection["text"], sender_type="app", sender_id="cli-ubuntu", message_id=native_id)
            assert post("mac", "inbound", incoming)["action"] == "retry"
            assert post("ubuntu", "project", {"projection_id": projection["uuid"], "chat_id": projection["chat_id"],
                                               "message_id": native_id}) == {"action": "recorded"}
            assert post("mac", "inbound", incoming)["action"] == "private_queued"
            ack = _canonical({"projection_id": projection["uuid"], "native_message": native_id, "recorded": 1})
            return subprocess.CompletedProcess(argv, 0, stdout=b"" if lose_ack else ack)

        def sender():
            return bind_sender(args["scratch"], args["plan_sha256"], "A", activation_plan=args["activation_plan"],
                               sender_deployment=args["sender_deployment"], run=run)

        args["project_prepared"] = sender()
        if lose_ack:
            with pytest.raises(SenderAmbiguity, match="requires native reconciliation"):
                start_original_window(**args)
            assert not (window_dir / "admission.json").exists()
            assert not (window_dir / "restored.json").exists()
            with pytest.raises(ValueError, match="already attempted"):
                start_original_window(**dict(args, project_prepared=sender()))
        else:
            admission = start_original_window(**args)
            assert json.loads((window_dir / "admission.json").read_bytes()) == admission
            assert admission["projection_id"] == sent[0]["uuid"] and admission["trigger_message_id"] == native_id
            assert json.loads((window_dir / "restored.json").read_bytes())["original_release"] == RELEASE

        assert supervisor.operations == ["stop", "start"] and len(sent) == 1
        assert marker.read_text() == window["approval_scope_sha256"] + "\n"
        assert receipt.with_suffix(".json.restored").read_text() == _sha(receipt.read_bytes()) + "\n"
        assert supervisor.plist.read_bytes() == plist
        assert post("mac", "outbox", {}) == {"projections": []}
        assert post("ubuntu", "outbox", {}) == {"projections": []}
        assert original.template == json.loads(Path(policy["template"]).read_bytes())
        cold = PrivateBridge(config, policy)
        with cold.kernel.store.transaction(write=False) as db:
            job, = db.execute("SELECT mission,contract,trigger FROM private_group_jobs").fetchall()
            native, = db.execute("SELECT id,source,target,body,platform_message,received FROM feishu_projections").fetchall()
        mission = window["mission"]
        assert job["mission"] == mission and job["trigger"] == native_id
        contract = json.loads(job["contract"])
        assert contract.pop(SNAPSHOT)["origin"] == mission
        assert contract == dict(template, mission=mission, goal=goal)
        assert tuple(native) == (sent[0]["uuid"], "ubuntu", "mac", goal, native_id, native_id)
        assert not (original.root / mission).exists()
    finally:
        supervisor.close()
