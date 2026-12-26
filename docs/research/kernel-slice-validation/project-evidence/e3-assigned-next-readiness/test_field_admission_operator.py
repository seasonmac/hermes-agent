from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import plistlib
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from collab_runtime.feishu_bridge import server
from collab_runtime.store import Rejected


class Route:
    def __init__(self, config, policy, template, label):
        self.config, self.private, self.template, self.label = config, policy, template, label
        self.nodes = config["nodes"]
        self.lead, self.peer = "mac", "ubuntu"
        self.default = self

    def authenticate(self, header):
        for node, settings in self.nodes.items():
            if header == "Bearer " + settings["token"]:
                return node
        raise Rejected("unauthorized")

    def outbox(self, node, data):
        return {"projections": []}

    def inbound(self, node, data):
        return {"route": self.label, "node": node}

    result = fulfill = project = held = outbox


def write(path, raw):
    path.write_bytes(raw)
    path.chmod(0o600)
    return sha256(raw).hexdigest()


def launch_listener(route, port):
    http = server(route, port)
    thread = Thread(target=http.serve_forever, kwargs={"poll_interval": 0.01})
    thread.start()
    return http, thread


class Supervisor:
    def __init__(self, route):
        self.route = route
        self.operations = []
        self.listener = launch_listener(route, 0)

    @contextmanager
    def exclusive(self, service):
        assert service == self.service
        yield

    def read(self, service):
        assert service == self.service
        return self.args if self.listener else None

    def stop(self, service, expected):
        assert self.read(service) == expected
        self.operations.append("stop")
        self.close()

    def wait_stopped(self, service):
        assert self.read(service) is None

    def start(self, domain, plist, expected):
        assert domain == self.service.rpartition("/")[0] and plist == self.plist
        assert expected == self.args and self.listener is None
        self.operations.append("start")
        self.listener = launch_listener(self.route, self.route.config["port"])

    def close(self):
        if self.listener:
            http, thread = self.listener
            http.shutdown()
            http.server_close()
            thread.join(2)
            self.listener = None


@pytest.fixture
def proposed(tmp_path):
    launch_dir = (tmp_path / "launch").resolve()
    launch_dir.mkdir(mode=0o700)
    tree = launch_dir / "candidate"
    tree.mkdir()
    names = ["private_feishu_service.py", *(f"file-{i}" for i in range(95))]
    for name in names:
        (tree / name).touch()
    hasher = sha256()
    for name in sorted(names):
        hasher.update(name.encode() + b"\0" + sha256(b"").digest())
    release = hasher.hexdigest()
    installed = tree.with_name(release)
    tree.rename(installed)

    config = {"nodes": {"mac": {"token": "fixture-mac"}, "ubuntu": {"token": "fixture-ubuntu"}}}
    template = {"lead": "mac"}
    roster_path, policy_path, template_path = [launch_dir / name for name in ("roster.json", "policy.json", "template.json")]
    policy = {"template": str(template_path)}
    original = Route(config, policy, template, "original")
    supervisor = Supervisor(original)
    config["port"] = supervisor.listener[0].server_port
    domain, label = f"gui/{os.getuid()}", "fixture.private-controller"
    supervisor.service = f"{domain}/{label}"
    supervisor.plist = launch_dir / (label + ".plist")
    supervisor.args = ["/usr/bin/python3", "-B", str(installed / "private_feishu_service.py"),
                       "--config", str(roster_path), "--private-config", str(policy_path), "serve"]
    plist = plistlib.dumps({"Label": label, "ProgramArguments": supervisor.args,
                            "EnvironmentVariables": {"PYTHONPATH": str(installed)}})
    pins = {
        "activation.plist": write(supervisor.plist, plist),
        "prospective-policy.json": write(policy_path, json.dumps(policy).encode()),
        "prospective-template.json": write(template_path, json.dumps(template).encode()),
    }
    roster_pin = write(roster_path, json.dumps(config).encode())
    plan = {
        "schema": "hermes-e3-4f21-activation-preparation-v1", "activation_ready": False,
        "candidate_release": release, "controller_files": 96, "label": label,
        "baseline": {"controller_config_path": str(roster_path),
                     "controller_config_sha256": roster_pin,
                     "launch_plist_path": str(supervisor.plist)},
        "launchd": {"service": supervisor.service, "domain": domain, "plist_mode": "0600"},
        "destinations": {"launch_plist": str(supervisor.plist), "controller": str(installed),
                         "template": str(template_path), "policy": str(policy_path)},
        "artifacts": pins,
    }
    plan_file = launch_dir / "activation-plan.json"
    plan_pin = write(plan_file, json.dumps(plan).encode())
    staged = Route(config, policy, template, "staged")
    try:
        yield staged, supervisor, (plan_file, plan_pin), launch_dir / "window-restore.json"
    finally:
        supervisor.close()


def inbound(route, token):
    req = Request(f"http://127.0.0.1:{route.config['port']}/v1/inbound", data=b"{}",
                  headers={"Authorization": "Bearer " + token})
    with urlopen(req, timeout=2) as result:
        return json.load(result)


def test_authenticated_route_restores_the_exact_service_after_body_failure(proposed):
    from field_admission_operator import admission_route

    route, supervisor, plan, recovery = proposed
    original = supervisor.plist.read_bytes()
    with pytest.raises(RuntimeError, match="fixture failure"):
        with admission_route(route, activation_plan=plan, supervisor=supervisor, recovery_receipt=recovery):
            assert supervisor.listener is None and recovery.exists()
            assert inbound(route, "fixture-ubuntu") == {"route": "staged", "node": "ubuntu"}
            with pytest.raises(HTTPError) as failure:
                inbound(route, "invalid")
            assert failure.value.code == 403
            raise RuntimeError("fixture failure")
    assert inbound(route, "fixture-ubuntu") == {"route": "original", "node": "ubuntu"}
    assert supervisor.plist.read_bytes() == original
    assert supervisor.operations == ["stop", "start"]


def test_pinned_operator_rejects_changed_inputs_and_can_recover_an_abandoned_window(proposed, monkeypatch):
    from field_admission_operator import admission_route, restore_original

    route, supervisor, plan, recovery = proposed
    original = supervisor.plist.read_bytes()
    supervisor.plist.write_bytes(original + b"\n")
    with pytest.raises(ValueError, match="pinned"):
        with admission_route(route, activation_plan=plan, supervisor=supervisor, recovery_receipt=recovery):
            pytest.fail("changed plist installed a route")
    assert supervisor.operations == [] and not recovery.exists()
    supervisor.plist.write_bytes(original)

    def fail_to_start(*args):
        raise RuntimeError("fixture bootstrap failed")

    with monkeypatch.context() as patch, pytest.raises(RuntimeError, match="fixture bootstrap failed"):
        patch.setattr(supervisor, "start", fail_to_start)
        with admission_route(route, activation_plan=plan, supervisor=supervisor, recovery_receipt=recovery):
            assert inbound(route, "fixture-mac")["route"] == "staged"
    assert supervisor.listener is None and recovery.exists()
    restore_original(activation_plan=plan, supervisor=supervisor, recovery_receipt=recovery)
    assert inbound(route, "fixture-mac")["route"] == "original"
    restore_original(activation_plan=plan, supervisor=supervisor, recovery_receipt=recovery)
    supervisor.close()
    with pytest.raises(ValueError, match="did not restore"):
        restore_original(activation_plan=plan, supervisor=supervisor, recovery_receipt=recovery)
    assert supervisor.operations == ["stop", "start"]
