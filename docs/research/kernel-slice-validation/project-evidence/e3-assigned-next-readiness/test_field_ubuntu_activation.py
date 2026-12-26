"""Exercise exact E3 Ubuntu disk changes with a local systemd observation boundary."""

from contextlib import closing
from dataclasses import asdict
from datetime import UTC, datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
from types import SimpleNamespace

import pytest

from test_field_ubuntu_rollout import journal


def _pin(raw):
    return sha256(raw).hexdigest()


def _file(path, raw, mode=0o600):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.write_bytes(raw)
    path.chmod(mode)
    return path


def _seal(path, value):
    raw = json.dumps(value, sort_keys=True).encode()
    return _file(path, raw, 0o400), _pin(raw)


@pytest.fixture
def site(tmp_path, journal, monkeypatch, sealed_ubuntu_sender):
    import field_ubuntu_activation as operator

    profile = tmp_path / "profile"
    package = profile / "plugins" / journal.parent.name
    package.parent.mkdir(parents=True, mode=0o700)
    journal.parent.rename(package)
    journal = package / journal.name
    plugin = _file(package / "__init__.py", b"previous writer\n")
    settings = _file(package / "gateway.json", b"{}")
    manifest = _file(package / "plugin.yaml", b"name: fixture")
    previous_pin = _pin(plugin.read_bytes())
    old_public, old_closed = b"old public", b"old closed"
    monkeypatch.setattr(operator, "OLD_PLUGIN", previous_pin)
    monkeypatch.setattr(operator, "OLD_PUBLIC", _pin(old_public))
    monkeypatch.setattr(operator, "CLOSED", _pin(old_closed))
    workers = tmp_path / "workers"
    stage = workers / ".e3-assigned-stage-20261124"
    monkeypatch.setattr(operator, "STAGE", str(stage))
    integration = Path(operator.__file__).resolve().parents[2] / "integration"
    _file(stage / operator.WORKER, (integration / "native_mission_worker.py").read_bytes())
    _file(stage / operator.SENDER, sealed_ubuntu_sender["__init__.py"])
    scope = workers / "by-sha256"
    public = _file(scope / _pin(old_public) / operator.WORKER, old_public)
    closed = _file(scope / _pin(old_closed) / "native_generation_worker.py", old_closed)
    worker = scope / operator.ARTIFACTS[operator.WORKER]["sha256"] / operator.WORKER
    operation = workers / ".e3-assigned-activation-20261124"
    previous = {"pid": 101, "invocation_sha256": "a" * 64, "start_time": 10}
    candidate = {"pid": 102, "invocation_sha256": "b" * 64, "start_time": 20}
    rollback = {"pid": 103, "invocation_sha256": "c" * 64, "start_time": 30}
    binding = {
        "target": operator.TARGET, "service": "hermes-gateway.service", "hostname": "isolated-fixture",
        "uid": os.geteuid(), "unit_sha256": "1" * 64, "installed_version_sha256": "2" * 64,
        "python": "/usr/bin/python3", "profile": str(profile),
        "profiles": [str(profile), str(profile / "profiles" / "secondary")],
        "cgroup": "/user.slice/fixture/hermes-gateway.service",
    }
    ready = {name: "clear" for name in (
        "restart_notices", "home_channel_notices", "delivery_obligations", "session_restore", "pending_messages",
        "native_webhook_recovery", "background_work",
    )}
    preflight = {"system": binding, "profiles": {name: ready for name in binding["profiles"]},
                 "checked_at_utc": datetime.now(UTC).isoformat()}
    receipts = tmp_path / "sealed"
    receipts.mkdir(mode=0o700)
    baseline = asdict(operator.snapshot_journal(journal))
    plan = {
        "schema": "hermes-e3-ubuntu-activation-plan-v1", "system": binding,
        "previous_process": previous, "previous_plugin_identity": [plugin.stat().st_dev, plugin.stat().st_ino],
        "journal": baseline, "config_sha256": _pin(settings.read_bytes()), "manifest_sha256": _pin(manifest.read_bytes()),
        "config_identity": [settings.stat().st_dev, settings.stat().st_ino],
        "manifest_identity": [manifest.stat().st_dev, manifest.stat().st_ino],
        "worker_path": str(worker), "old_public_worker": str(public), "closed_worker": str(closed),
        "stage_sha256": operator.VERIFIED_STAGE_SHA256, "operation_directory": str(operation),
        "activation_plan_sha256": "3" * 64, "field_plan_sha256": "4" * 64,
        "startup_preflight": [str(path) if isinstance(path, Path) else path
                              for path in _seal(receipts / "startup.json", preflight)],
    }
    reference = _seal(receipts / "plan.json", plan)
    approval = _seal(receipts / "approval.json", {
        "operation": "activate_e3_ubuntu_sender", "approved": True, "plan_sha256": reference[1],
    })
    rollback_approval = _seal(receipts / "rollback.json", {
        "operation": "rollback_e3_ubuntu_sender", "approved": True, "plan_sha256": reference[1],
        "activation_approval_sha256": approval[1],
    })
    backend = tmp_path / "systemd-handoffs"
    backend.mkdir(mode=0o700)

    class Service:
        current = previous
        retired = []
        events = []
        lost_stop = False
        lost_start = False
        lost_start_before_action = False
        failed_heartbeat = False
        unsafe_candidate_cache = False
        change_on_stop = False
        startup_result = "clear"
        unbound_receipt = None

        def observe(self):
            process = self.current
            return {
                "system": binding, "state": "running" if process else "stopped", "process": process,
                "cgroup_empty": process is None, "retired_pids": list(self.retired),
                "job_pending": False, "restart_count": 0, "active_agents": 0, "restart_requested": False,
                "exclusive_writer": True,
                "source_cache_safe": not self.unsafe_candidate_cache or _pin(plugin.read_bytes()) == previous_pin,
                "heartbeat": None if not process else {"connected": not self.failed_heartbeat, "fresh": True,
                                                           "pid": process["pid"], "start_time": process["start_time"]},
                "loaded_plugin_sha256": _pin(plugin.read_bytes()) if process else None,
            }

        def startup_preflight(self):
            per_profile = {name: dict(ready, pending_messages=self.startup_result) for name in binding["profiles"]}
            if self.startup_result == "missing-profile":
                per_profile.pop(binding["profiles"][1])
                per_profile[str(profile)] = ready
            return {"system": binding, "profiles": per_profile,
                    "checked_at_utc": datetime.now(UTC).isoformat()}

        def stop(self, unit, process):
            assert unit == "hermes-gateway.service" and self.current == process
            self.events.append(("stop", process["pid"]))
            self.retired.append(process["pid"])
            self.current = None
            if self.change_on_stop:
                with closing(sqlite3.connect(journal)) as db, db:
                    db.execute("INSERT INTO outbox VALUES('raced', 0)")
            if self.lost_stop:
                raise OSError("stop acknowledgement lost")

        def start(self, unit, plugin_sha256, *, handoff):
            assert unit == "hermes-gateway.service" and self.current is None
            self.events.append(("start", plugin_sha256))
            if self.lost_start_before_action:
                raise OSError("start outcome unknown")
            self.external_start(plugin_sha256)
            _seal(backend / handoff["nonce"], {
                "handoff": handoff, "process": self.current,
                "job_id": f"/org/freedesktop/systemd1/job/{len(self.events)}",
            })
            if self.lost_start:
                raise OSError("start acknowledgement lost")

        def external_start(self, plugin_sha256):
            self.current = rollback if plugin_sha256 == previous_pin else candidate

        def read_start_receipt(self, handoff):
            path = backend / handoff["nonce"]
            return json.loads(path.read_bytes()) if path.exists() else self.unbound_receipt

    return SimpleNamespace(operator=operator, service=Service(), reference=reference, approval=approval,
                           rollback_approval=rollback_approval, plugin=plugin, worker=worker, stage=stage, operation=operation,
                           backend=backend, journal=journal, old_pin=previous_pin,
                           new_pin=operator.ARTIFACTS[operator.SENDER]["sha256"])


def _activate(site, *, approval=None):
    return site.operator.activate_ubuntu(site.reference, approval=approval or site.approval, service=site.service)


def _rollback(site, *, approval=None):
    return site.operator.rollback_ubuntu(site.reference, approval=site.approval,
                                         rollback_approval=approval or site.rollback_approval, service=site.service)


def test_same_observer_unit_reconciles_selector_and_start_without_replay(site):
    plan = json.loads(site.reference[0].read_bytes())
    folder = site.reference[0].parent
    baseline = _seal(folder / "observed-baseline", {
        "schema": "hermes-e3-ubuntu-observed-baseline-v1", "status": "observed_baseline",
        "system": plan["system"], "process": plan["previous_process"], "predecessor_load": "unknown",
        "predecessor_process": dict(plan["previous_process"], pid=100, invocation_sha256="d" * 64, start_time=1),
        "source_sha256": site.old_pin, "journal": plan["journal"], "plan_sha256": "4" * 64,
        "approval_sha256": "5" * 64, "start_receipt_sha256": "6" * 64, "load_receipt_sha256": "7" * 64,
        "start_job_id": "/org/freedesktop/systemd1/job/8",
        "startup_observer": {"unit_sha256": plan["system"]["unit_sha256"], "package_sha256": "8" * 64,
                             "approval_sha256": "9" * 64, "python_executable": "/usr/bin/python3"},
        "load_identity": {"load_id": "a" * 64, "runtime_instance_id": "1" * 32, "authority_epoch": 1},
    })
    old = _seal(folder / "old-selector", {"source": site.old_pin})
    new = _seal(folder / "new-selector", {"source": site.new_pin})
    plan["observed_baseline"] = [str(baseline[0]), baseline[1]]
    plan["observer_reference"] = {"reference": str(folder / "selector"), "package_directory": str(folder / "package"),
                                  "baseline": [str(old[0]), old[1]], "candidate": [str(new[0]), new[1]],
                                  "predecessor_file_identity": [1, 5], "candidate_approval_sha256": "b" * 64}
    site.reference = _seal(folder / "same-unit-plan", plan)
    site.approval = _seal(folder / "same-unit-approval", {
        "operation": "activate_e3_ubuntu_sender", "approved": True, "plan_sha256": site.reference[1],
    })
    service = site.service
    events = []
    selection = {"transition_approval_sha256": "c" * 64, "selected_reference_sha256": new[1],
                 "selected_file_identity": [1, 6]}
    service.reference_binding = lambda: {"observer_reference_approval_sha256": "c" * 64}
    service.require_reference_activation = lambda: events.append("baseline")

    def switch(*, reconcile):
        assert service.current is None and service.retired == [plan["previous_process"]["pid"]]
        events.append("read-selector" if reconcile else "switch-selector")
        if not reconcile:
            raise OSError("selector confirmation lost")
        return selection

    service.switch_observer_reference = switch
    service.verify_observer_reference = lambda: events.append("verify-selector")
    service.require_observer_load = lambda process: events.append("prove-current-load") or {
        "load_id": "f" * 64, "runtime_instance_id": "2" * 32, "authority_epoch": 2,
    }
    def activate_forward():
        return site.operator._activate_observed_forward(site.reference, approval=site.approval, service=site.service)

    with pytest.raises(OSError, match="selector confirmation"):
        activate_forward()
    service.lost_start = True
    with pytest.raises(OSError, match="start acknowledgement"):
        activate_forward()
    receipt = activate_forward()
    assert receipt["schema"] == "hermes-e3-ubuntu-observed-candidate-forward-local-v1"
    assert receipt["unit_sha256"] == plan["system"]["unit_sha256"] and "authorized" not in receipt
    assert events == ["baseline", "switch-selector", "read-selector", "verify-selector",
                      "verify-selector", "prove-current-load"]
    assert service.events == [("stop", 101), ("start", site.new_pin)]


def test_exact_activation_backs_up_and_settles_without_duplicate_start(site):
    from field_native_start import _sender_inputs

    original_journal = site.journal.read_bytes(), site.journal.stat().st_ino
    result = _activate(site)
    assert result["schema"] == "hermes-e3-ubuntu-sender-deployment-v1"
    assert result["activation_plan_sha256"] == "3" * 64
    assert result["previous_process"]["pid"] == 101 and result["active_process"]["pid"] == 102
    assert result["plugin_sha256"] == _pin(site.plugin.read_bytes()) == site.new_pin
    receipt_ref = _seal(site.operation / "deployment.json", result)
    assert _sender_inputs(receipt_ref, "4" * 64, "3" * 64)["active_process"] == result["active_process"]
    assert site.worker.read_bytes() == (site.stage / site.operator.WORKER).read_bytes()
    assert _pin((site.operation / "previous-plugin.py").read_bytes()) == site.old_pin
    assert site.service.events == [("stop", 101), ("start", site.new_pin)]
    assert _activate(site) == result and len(site.service.events) == 2
    assert (site.journal.read_bytes(), site.journal.stat().st_ino) == original_journal


@pytest.mark.parametrize("when", ["stop", "start"])
def test_lost_systemd_acknowledgement_uses_actual_state_without_repeating(site, when):
    setattr(site.service, "lost_" + when, True)
    with pytest.raises(OSError, match="acknowledgement lost"):
        _activate(site)
    result = _activate(site)
    assert result["active_process"]["pid"] == 102
    state = json.loads((site.operation / "state.json").read_bytes())
    proof = site.service.read_start_receipt(state["start_handoff"])
    assert result["start_job_id"] == "/org/freedesktop/systemd1/job/2"
    assert result["start_receipt_sha256"] == _pin(json.dumps(proof, sort_keys=True, separators=(",", ":")).encode())
    assert site.service.events == [("stop", 101), ("start", site.new_pin)]


def test_unconfirmed_start_is_never_repeated_when_unit_still_stopped(site):
    site.service.lost_start_before_action = True
    with pytest.raises(OSError, match="unknown"):
        _activate(site)
    site.service.lost_start_before_action = False
    with pytest.raises(ValueError, match="start outcome unknown"):
        _activate(site)
    assert site.service.events == [("stop", 101), ("start", site.new_pin)]


@pytest.mark.parametrize("action", ["activation", "rollback"])
def test_matching_external_start_without_operation_receipt_stays_unknown(site, action):
    if action == "rollback":
        _activate(site)
        settle = _rollback
        pin = site.old_pin
    else:
        settle = _activate
        pin = site.new_pin
    site.service.lost_start_before_action = True
    with pytest.raises(OSError, match="unknown"):
        settle(site)
    site.service.external_start(pin)
    events = list(site.service.events)
    with pytest.raises(ValueError, match="handoff"):
        settle(site)
    if action == "activation":
        with pytest.raises(ValueError, match="handoff"):
            _rollback(site)
    assert site.service.events == events


def test_receipt_from_another_handoff_cannot_settle_the_observed_process(site):
    site.service.lost_start_before_action = True
    with pytest.raises(OSError, match="unknown"):
        _activate(site)
    site.service.external_start(site.new_pin)
    state = json.loads((site.operation / "state.json").read_bytes())
    wrong_handoff = dict(state.get("start_handoff", {}), nonce="f" * 64)
    site.service.unbound_receipt = {"handoff": wrong_handoff, "process": site.service.current,
                                     "job_id": "/org/freedesktop/systemd1/job/2"}
    with pytest.raises(ValueError, match="handoff"):
        _activate(site)
    assert site.service.events == [("stop", 101), ("start", site.new_pin)]


def test_rollback_refuses_changed_backend_job_for_a_settled_candidate(site):
    _activate(site)
    state = json.loads((site.operation / "state.json").read_bytes())
    handoff = state["start_handoff"]
    job = site.backend / handoff["nonce"]
    proof = json.loads(job.read_bytes())
    job.chmod(0o600)
    _seal(job, dict(proof, job_id="/org/freedesktop/systemd1/job/999"))
    with pytest.raises(ValueError, match="handoff"):
        _rollback(site)
    assert site.service.events == [("stop", 101), ("start", site.new_pin)]


@pytest.mark.parametrize("damage", ["approval", "notifications", "unknown", "missing-profile", "business-race", "stage-bytes"])
def test_unapproved_or_unquiet_activation_keeps_the_original_plugin(site, damage):
    approval = site.approval
    if damage == "approval":
        approval = site.approval[0], "f" * 64
    elif damage in {"notifications", "unknown", "missing-profile"}:
        site.service.startup_result = damage
    elif damage == "business-race":
        site.service.change_on_stop = True
    else:
        (site.stage / site.operator.WORKER).write_bytes(b"incorrect")
    with pytest.raises(ValueError):
        _activate(site, approval=approval)
    assert _pin(site.plugin.read_bytes()) == site.old_pin and not site.worker.exists()
    assert site.service.events == ([("stop", 101)] if damage == "business-race" else [])
    if damage == "business-race":
        with pytest.raises(ValueError, match="journal changed"):
            _rollback(site)
        assert site.service.current is None and site.service.events == [("stop", 101)]


def test_rollback_requires_separate_approval_and_recovers_lost_ack(site):
    _activate(site)
    worker_inode = site.worker.stat().st_ino
    with pytest.raises(ValueError):
        _rollback(site, approval=site.approval)
    site.service.lost_start = True
    with pytest.raises(OSError, match="acknowledgement lost"):
        _rollback(site)
    result = _rollback(site)
    assert result["status"] == "rolled_back" and result["active_process"]["pid"] == 103
    assert result["start_job_id"] == "/org/freedesktop/systemd1/job/4"
    assert site.service.events == [("stop", 101), ("start", site.new_pin), ("stop", 102), ("start", site.old_pin)]
    assert _pin(site.plugin.read_bytes()) == site.old_pin and site.worker.stat().st_ino == worker_inode


def test_rollback_preserves_new_native_work_and_leaves_candidate_running(site):
    _activate(site)
    with closing(sqlite3.connect(site.journal)) as db, db:
        db.execute("INSERT INTO outbox VALUES('new', 0)")
    with pytest.raises(ValueError):
        _rollback(site)
    assert site.service.current["pid"] == 102 and len(site.service.events) == 2
    assert _pin(site.plugin.read_bytes()) == site.new_pin


def test_rollback_can_restore_a_published_plugin_that_never_started(site):
    site.service.unsafe_candidate_cache = True
    with pytest.raises(ValueError, match="source"):
        _activate(site)
    assert site.service.events == [("stop", 101)] and site.service.current is None
    assert _pin(site.plugin.read_bytes()) == site.new_pin
    assert _rollback(site)["status"] == "rolled_back"
    assert site.service.events == [("stop", 101), ("start", site.old_pin)]
    assert _pin(site.plugin.read_bytes()) == site.old_pin and site.worker.exists()


def test_settlement_waits_for_the_same_candidate_feishu_heartbeat(site):
    site.service.lost_start = True
    with pytest.raises(OSError):
        _activate(site)
    site.service.failed_heartbeat = True
    with pytest.raises(ValueError, match="heartbeat"):
        _activate(site)
    site.service.failed_heartbeat = False
    assert _activate(site)["active_process"]["pid"] == 102
    assert site.service.events == [("stop", 101), ("start", site.new_pin)]
