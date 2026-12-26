"""Verify the local controller switch against the exact retained release plan."""

from hashlib import sha256
from contextlib import contextmanager
from datetime import UTC, datetime
import json
from pathlib import Path
import plistlib
from subprocess import CompletedProcess

import pytest

from test_prepare_activation import activation


def _pin(content):
    return sha256(content).hexdigest()


@pytest.fixture
def staged(activation):
    activation.scratch.mkdir(mode=0o700)
    stage = activation.app.prepare(activation.archive, scratch=activation.scratch)
    raw = (stage / "activation-plan.json").read_bytes()
    plan = json.loads(raw)
    approval = activation.scratch / "activation-approval.json"
    approval.write_text(json.dumps({
        "operation": "activate_e3_mac_controller",
        "approved": True,
        "activation_plan_sha256": _pin(raw),
        "release": plan["candidate_release"],
    }))
    approval.chmod(0o400)
    return stage, plan, _pin(raw), approval


class Supervisor:
    def __init__(self, plan, *, fail_candidate=False):
        self.plan = plan
        self.plist = Path(plan["destinations"]["launch_plist"])
        self.running = plistlib.loads(self.plist.read_bytes())["ProgramArguments"]
        self.events = []
        self.fail_candidate = fail_candidate

    @contextmanager
    def exclusive(self, service):
        assert service == self.plan["launchd"]["service"]
        yield

    def stop(self, service, expected):
        assert service == self.plan["launchd"]["service"]
        assert list(expected) == self.running
        self.events.append(("stop", self.running[2]))
        self.running = None

    def start(self, domain, plist, expected):
        assert domain == self.plan["launchd"]["domain"]
        assert plist == self.plist and self.running is None
        self.running = plistlib.loads(plist.read_bytes())["ProgramArguments"]
        assert list(expected) == self.running
        self.events.append(("start", self.running[2]))

    def wait_stopped(self, service):
        assert service == self.plan["launchd"]["service"]
        assert self.running is None

    def read(self, service):
        assert service == self.plan["launchd"]["service"]
        return self.running

    def read_history(self):
        return {
            "checked_at_utc": datetime.now(UTC).isoformat(),
            "history_sha256": "1" * 64,
            "inflight_controller_jobs": 0,
            "unconsumed_current_human_grants": 0,
            "unacknowledged_projections": 0,
        }

    def read_runtime(self):
        args = self.running
        policy = json.loads(Path(args[6]).read_bytes())
        template = Path(policy["template"])
        release = Path(args[2]).parent.name
        return {
            **self.read_history(),
            "controller_authenticated": not (
                self.fail_candidate and release == self.plan["candidate_release"]
            ),
            "release": release,
            "policy_sha256": _pin(Path(args[6]).read_bytes()),
            "default_template_sha256": _pin(template.read_bytes()),
            "worker_files": {
                node: [
                    item["public_sha256"] if node == "mac" and release != self.plan["candidate_release"]
                    else item["prospective_sha256"],
                    item["closed_sha256"],
                ]
                for node, item in self.plan["worker_readback"].items()
            },
        }


def test_activation_publishes_exact_worker_loads_service_and_preserves_predecessor(staged):
    from activate_controller import activate

    stage, plan, plan_pin, approval = staged
    supervisor = Supervisor(plan)
    proof = activate(stage, plan_pin, approval=(approval, _pin(approval.read_bytes())),
                     supervisor=supervisor, read_runtime=supervisor.read_runtime,
                     read_history=supervisor.read_history)
    assert proof["release"] == plan["candidate_release"]
    assert proof["history_sha256"] == "1" * 64
    assert list(supervisor.running) == plistlib.loads((stage / "activation.plist").read_bytes())["ProgramArguments"]
    mac = plan["worker_readback"]["mac"]
    assert _pin(Path(mac["prospective"]).read_bytes()) == mac["prospective_sha256"]
    assert _pin(Path(mac["public"]).read_bytes()) == mac["public_sha256"]
    assert _pin(Path(plan["baseline"]["policy_path"]).read_bytes()) == plan["baseline"]["policy_sha256"]
    assert len(supervisor.events) == 2


def test_failed_candidate_health_restores_exact_original_plist_and_process(staged):
    from activate_controller import activate

    stage, plan, plan_pin, approval = staged
    supervisor = Supervisor(plan, fail_candidate=True)
    original = supervisor.plist.read_bytes()
    args = list(supervisor.running)
    with pytest.raises(RuntimeError, match="authenticated"):
        activate(stage, plan_pin, approval=(approval, _pin(approval.read_bytes())),
                 supervisor=supervisor, read_runtime=supervisor.read_runtime,
                 read_history=supervisor.read_history)
    assert supervisor.plist.read_bytes() == original and supervisor.running == args
    assert [event for event, _ in supervisor.events] == ["stop", "start", "stop", "start"]


@pytest.mark.parametrize("damage", ["approval", "artifact", "predecessor", "ubuntu-worker", "stale"])
def test_invalid_scope_or_preflight_never_touches_supervisor_or_publishes(staged, damage):
    from activate_controller import activate

    stage, plan, plan_pin, approval = staged
    supervisor = Supervisor(plan)
    proof = supervisor.read_runtime()
    approval_pin = _pin(approval.read_bytes())
    if damage == "approval":
        approval_pin = "0" * 64
    if damage == "artifact":
        path = stage / "activation.plist"
        path.chmod(0o600)
        path.write_bytes(b"altered")
    if damage == "predecessor":
        supervisor.running = ["foreign-service"]
    if damage == "ubuntu-worker":
        proof["worker_files"]["ubuntu"][0] = "0" * 64
    before = supervisor.plist.read_bytes()
    with pytest.raises((RuntimeError, ValueError)):
        activate(stage, plan_pin, approval=(approval, approval_pin),
                 supervisor=supervisor,
                 read_runtime=lambda: dict(proof, checked_at_utc=(
                     proof["checked_at_utc"] if damage == "stale" else datetime.now(UTC).isoformat()
                 )),
                 read_history=supervisor.read_history)
    assert supervisor.plist.read_bytes() == before
    assert not supervisor.events and not Path(plan["destinations"]["controller"]).exists()
    assert not Path(plan["worker_readback"]["mac"]["prospective"]).exists()


def test_unfinished_switch_can_restore_existing_receipt_without_repeating_activation(staged):
    from activate_controller import activate, recover_predecessor

    stage, plan, plan_pin, approval = staged
    supervisor = Supervisor(plan)
    authority = (approval, _pin(approval.read_bytes()))
    original = supervisor.plist.read_bytes()
    original_start = supervisor.start
    original_args = list(supervisor.running)

    def broken_start(*args):
        raise RuntimeError("fixture supervisor temporarily unavailable")

    supervisor.start = broken_start
    with pytest.raises(RuntimeError, match="temporarily unavailable"):
        activate(stage, plan_pin, approval=authority,
                 supervisor=supervisor, read_runtime=supervisor.read_runtime,
                 read_history=supervisor.read_history)
    assert supervisor.running is None
    supervisor.start = original_start
    with pytest.raises(RuntimeError, match="unresolved"):
        activate(stage, plan_pin, approval=authority,
                 supervisor=supervisor, read_runtime=supervisor.read_runtime,
                 read_history=supervisor.read_history)
    with pytest.raises(RuntimeError, match="history or pending work"):
        recover_predecessor(stage, plan_pin, approval=authority, supervisor=supervisor,
                            read_runtime=supervisor.read_runtime,
                            read_history=lambda: dict(supervisor.read_history(), inflight_controller_jobs=1))
    assert supervisor.running is None
    outcome = recover_predecessor(stage, plan_pin, approval=authority, supervisor=supervisor,
                                  read_runtime=supervisor.read_runtime, read_history=supervisor.read_history)
    assert outcome["state"] == "rolled_back"
    assert supervisor.running == original_args and supervisor.plist.read_bytes() == original


def test_new_candidate_work_prevents_automatic_rollback(staged):
    from activate_controller import activate

    stage, plan, plan_pin, approval = staged
    supervisor = Supervisor(plan)

    def current():
        observed = supervisor.read_runtime()
        if observed["release"] == plan["candidate_release"]:
            observed["inflight_controller_jobs"] = 1
        return observed

    with pytest.raises(RuntimeError):
        activate(stage, plan_pin, approval=(approval, _pin(approval.read_bytes())),
                 supervisor=supervisor, read_runtime=current, read_history=current)
    assert [event for event, _ in supervisor.events] == ["stop", "start"]
    assert current()["release"] == plan["candidate_release"]


def test_loaded_environment_cannot_be_replaced_by_inherited_value(staged, monkeypatch):
    from activate_controller import LaunchdController

    _, plan, _, approval = staged
    plist = Path(plan["destinations"]["launch_plist"])
    old = plistlib.loads(plist.read_bytes())
    expected = old["EnvironmentVariables"]["PYTHONPATH"]
    arguments = "\n".join(old["ProgramArguments"])
    probe = LaunchdController(approval.parent, plist)
    snapshot = (
        f"\tpath = {plist}\n\tstate = running\n\targuments = {{\n{arguments}\n\t}}\n"
        f"\tinherited environment = {{\n\t\tPYTHONPATH => {expected}\n\t}}\n"
        "\tenvironment = {\n\t\tPYTHONPATH => /wrong-build\n\t\tSAME => value\n\t}\n"
    )
    monkeypatch.setattr(probe, "_call", lambda *args: CompletedProcess(args, 0, snapshot, ""))
    with pytest.raises(ValueError, match="environment"):
        probe.read(plan["launchd"]["service"])


def test_copying_approval_does_not_reopen_settled_switch(staged):
    from activate_controller import activate

    stage, plan, plan_pin, approval = staged
    supervisor = Supervisor(plan, fail_candidate=True)
    ops = dict(supervisor=supervisor, read_runtime=supervisor.read_runtime, read_history=supervisor.read_history)
    with pytest.raises(RuntimeError, match="authenticated"):
        activate(stage, plan_pin, approval=(approval, _pin(approval.read_bytes())), **ops)
    other = approval.parent / "copy"
    other.mkdir(mode=0o700)
    copy = other / approval.name
    copy.write_bytes(approval.read_bytes())
    copy.chmod(0o400)
    events = list(supervisor.events)
    with pytest.raises(RuntimeError, match="settled"):
        activate(stage, plan_pin, approval=(copy, _pin(copy.read_bytes())), **ops)
    assert supervisor.events == events
