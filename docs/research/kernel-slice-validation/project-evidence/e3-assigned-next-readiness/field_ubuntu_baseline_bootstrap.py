"""Establish an observed old-byte Ubuntu baseline under a maintenance-only approval."""

from dataclasses import asdict
from hashlib import sha256
import json
import os
from pathlib import Path
import re

from field_loaded_sender import PLUGIN_KEY, RECEIPT_METHOD
from field_resident_stage import _document, _sealed
from field_sender_startup_observer import _SCHEMA as _LOAD_SCHEMA
from field_ubuntu_activation import (
    OLD_PLUGIN, STAGE, UNIT, WORKER, _Operation, _absolute, _check_system, _grant, _lock, _pin, _process, _read, _ready,
)
from field_ubuntu_maintenance_operator import (
    _Drain, _Maintenance, _UnitChange, _fenced_receipt, _maintenance_fence, _pause_maintenance_sender,
)
from field_ubuntu_observer_readback import read_baseline_load
from field_ubuntu_quiet_drain import _control, _plan as _quiet_plan
from field_ubuntu_rollout import snapshot_journal
from field_ubuntu_stock_obligations import stock_scope_sha256
from field_ubuntu_systemd import _unit_digest, observe_unit
from field_ubuntu_unit_transition import (
    _candidate_definition, _digest as _definition_digest, _load_plan as _unit_plan, _loaded_definition, _manager_facts,
)
from prepare_activation import CLOSED, CLOSED_FILE, OLD_PUBLIC


PLAN_SCHEMA = "hermes-e3-ubuntu-observer-baseline-plan-v1"
RECEIPT_SCHEMA = "hermes-e3-ubuntu-observed-baseline-v1"
OPERATION = "bootstrap_e3_ubuntu_observer_baseline"
_PLAN_KEYS = {
    "schema", "system", "previous_process", "operation_directory", "startup_preflight", "stock_scope_sha256",
    "startup_observer", "journal", "config_sha256", "config_identity", "manifest_sha256", "manifest_identity",
    "previous_plugin_identity", "old_public_worker", "closed_worker",
}
_OBSERVER_PINS = {"unit_sha256", "package_sha256", "approval_sha256"}
_LOAD_IDENTITIES = {"load_id", "runtime_instance_id", "authority_epoch"}


def _sha(raw):
    return sha256(raw).hexdigest()


def _plan(reference, approval):
    _grant(approval, {"operation": OPERATION, "plan_sha256": reference[1], "exclusive_service_operator": True})
    plan = _document(_sealed(reference))
    if not isinstance(plan, dict) or plan.keys() - {"sender_fence"} != _PLAN_KEYS or plan["schema"] != PLAN_SCHEMA:
        raise ValueError("unexpected Ubuntu observation baseline plan")
    system, observer = plan["system"], plan["startup_observer"]
    _check_system(system)
    home = Path(STAGE).parent
    journal = Path(system["profile"]) / "plugins" / PLUGIN_KEY / "gateway.sqlite"
    if (not _process(plan["previous_process"]) or plan["operation_directory"] != str(home / ".e3-ubuntu-observer-baseline-20261124")
            or plan["journal"]["path"] != str(journal)
            or plan["old_public_worker"] != str(home / "by-sha256" / OLD_PUBLIC / WORKER)
            or not _absolute(plan["closed_worker"]) or Path(plan["closed_worker"]).name != CLOSED_FILE
            or not all(_pin(plan[key]) for key in ("config_sha256", "manifest_sha256", "stock_scope_sha256"))
            or not isinstance(observer, dict) or observer.keys() != _OBSERVER_PINS | {"python_executable"}
            or not all(_pin(observer[key]) for key in _OBSERVER_PINS)
            or not isinstance(observer["python_executable"], str) or not _absolute(observer["python_executable"])
            or observer["unit_sha256"] == system["unit_sha256"]):
        raise ValueError("Ubuntu observation baseline differs from the sealed service or original bytes")
    preflight = _ready(_document(_sealed(plan["startup_preflight"])), system, fresh=False)
    return plan, preflight


def _stock_scope(plan, reference):
    scope = _document(_sealed(reference))
    system = plan["system"]
    stock_scope_sha256(scope)
    if (reference[1] != plan["stock_scope_sha256"] or scope["launch_home"] != system["profile"]
            or sorted(scope["served_profiles"].values()) != system["profiles"]
            or scope["source_identity_sha256"] != system["installed_version_sha256"]):
        raise ValueError("Ubuntu baseline stock evidence differs from the sealed installed scope")
    return scope


class _Baseline(_Operation):
    """Use the maintenance phase, journal and manager-job fences with the preserved files."""

    def __init__(self, plan, preflight, binding, read_load):
        # The shared transaction uses this path for candidate publication.
        # Baseline code only reads the existing public worker.
        super().__init__(dict(plan, worker_path=plan["old_public_worker"]), preflight, binding, None)
        self.new_pin = OLD_PLUGIN
        self.read_load = read_load

    def files(self):
        super().files()
        self.old_plugin()

    def installed(self, plugin_pin):
        if plugin_pin != OLD_PLUGIN:
            raise ValueError("Ubuntu observation baseline may only reference the original plugin")
        self.files()
        return {"plugin": _read(self.plugin, expected=OLD_PLUGIN)[0],
                "public_worker": _read(self.worker, expected=OLD_PUBLIC)[0],
                "closed_worker": _read(Path(self.plan["closed_worker"]), expected=CLOSED)[0]}

    def require_single_attempt(self):
        facts = _manager_facts(self.service.run)
        if facts["Restart"] != "no":
            raise ValueError("Ubuntu observation baseline requires the exact unit to disable automatic restarts")
        if facts["NeedDaemonReload"] != "no" or _unit_digest(facts) != self.expected_system()["unit_sha256"]:
            raise ValueError("Ubuntu baseline single-attempt policy does not belong to the exact loaded unit")

    def check_unit_projection(self):
        change = self.service.unit_change
        plan, drop_in, _, command = _unit_plan(change.reference, change.approval, self.binding["plan_sha256"])
        facts = _manager_facts(self.service.run)
        before = _loaded_definition(facts, plan, drop_in)
        after = _candidate_definition(before, plan, drop_in, command)
        if (facts["NeedDaemonReload"] != "no" or os.path.lexists(drop_in)
                or _definition_digest(before) != self.system["unit_sha256"]
                or _definition_digest(after) != self.candidate_system["unit_sha256"]):
            raise ValueError("Ubuntu baseline unit projection differs from the exact original and approved observer")

    def _load(self, process):
        proof = self.read_load(system=dict(self.candidate_system), process=dict(process),
                               manifest_sha256=self.plan["manifest_sha256"],
                               approval_sha256=self.observer["approval_sha256"])
        expected = {
            "schema": _LOAD_SCHEMA, "method": RECEIPT_METHOD, "approval_sha256": self.observer["approval_sha256"],
            "profile_sha256": _sha(self.system["profile"].encode()), "plugin_key": PLUGIN_KEY,
            "manifest_sha256": self.plan["manifest_sha256"], "origin_sha256": _sha(str(self.plugin).encode()),
            "loaded_plugin_sha256": OLD_PLUGIN, "source_cache_safe": True, "unit_sha256": self.observer["unit_sha256"],
            "process": process, "uid": self.system["uid"],
        }
        if (not isinstance(proof, dict) or proof.keys() != expected.keys() | _LOAD_IDENTITIES | {"nonce"}
                or any(proof[key] != value for key, value in expected.items()) or proof["source_cache_safe"] is not True
                or not _pin(proof["nonce"]) or proof["nonce"] == "0" * 64
                or not _pin(proof["load_id"]) or proof["load_id"] == "0" * 64
                or not isinstance(proof["runtime_instance_id"], str)
                or re.fullmatch(r"[0-9a-f]{32}", proof["runtime_instance_id"]) is None
                or type(proof["authority_epoch"]) is not int or proof["authority_epoch"] <= 0):
            raise ValueError("Ubuntu baseline load was not proved in the exact observed old-source process")
        return proof

    def settle(self, state, retired):
        witness = self.running(OLD_PLUGIN, retired, ready=False)
        process = witness["process"]
        if witness["heartbeat"] != _heartbeat(process):
            raise ValueError("Ubuntu baseline process has no fresh Feishu heartbeat")
        job, start_pin = self.start_receipt(state, OLD_PLUGIN, process)
        proof = self._load(process)
        observed_journal = snapshot_journal(self.journal)
        if (observed_journal != self.baseline or self.installed(OLD_PLUGIN) != state["installed"]
                or self.observe() != witness):
            raise ValueError("Ubuntu observed baseline process, original files or journal changed")
        load_id = {key: proof[key] for key in _LOAD_IDENTITIES}
        if state["phase"] == "baseline_observed":
            receipt = state["receipt"]
            if process != receipt["process"] or load_id != receipt["load_identity"]:
                raise ValueError("Ubuntu settled baseline is no longer the same observed process or load")
            return receipt
        proof_pin = _sha(json.dumps(proof, sort_keys=True, separators=(",", ":")).encode())
        receipt = {**self.binding, "schema": RECEIPT_SCHEMA, "status": "observed_baseline",
                   "system": self.candidate_system, "process": process, "predecessor_process": self.previous,
                   "predecessor_load": "unknown", "source_sha256": OLD_PLUGIN, "startup_observer": self.observer,
                   "start_job_id": job, "start_receipt_sha256": start_pin, "load_receipt_sha256": proof_pin,
                   "load_identity": load_id, "journal": asdict(observed_journal)}
        self.advance(state, "baseline_observed", receipt=receipt)
        return receipt

    def run(self, drain):
        state = self.state()
        retired = {self.previous["pid"]}
        if "phase" not in state:
            _quiet_plan(drain.reference, drain.approval)
            self.check_unit_projection()
            self.service.require_unit_activation()
            observed = self.observe()
            if (observed["process"] != self.previous or observed["loaded_plugin_sha256"] is not None
                    or observed["heartbeat"] != _heartbeat(self.previous)):
                raise ValueError("Ubuntu stock process, unobserved load or Feishu heartbeat differs from baseline plan")
            self.idle_running(observed)
            state = self.advance(state, "stop_intent", installed=self.installed(OLD_PLUGIN),
                                 stock_observation={"process": self.previous, "load": "unknown",
                                                    "heartbeat": observed["heartbeat"]})
            self.service.stop(UNIT, self.previous)
        if state["phase"] == "stop_intent":
            self.stopped(retired)
            if self.installed(OLD_PLUGIN) != state["installed"]:
                raise ValueError("Ubuntu original installed identities changed during the baseline stop")
            state = self.advance(state, "unit_apply_intent")
        if state["phase"] == "unit_apply_intent":
            if self.service.apply_unit() != self.candidate_system["unit_sha256"]:
                raise ValueError("Ubuntu observed baseline unit has no exact loaded proof")
            state = self.advance(state, "unit_applied", unit_applied=True)
        if state["phase"] == "unit_applied":
            self.check_start(OLD_PLUGIN, retired, state["installed"])
            self.require_single_attempt()
            state = self.start(state, "candidate", OLD_PLUGIN, state["installed"])
        if state["phase"] not in {"candidate_start_intent", "baseline_observed"}:
            raise ValueError("Ubuntu baseline has no remaining authorized transition")
        return self.settle(state, retired)


def _heartbeat(process):
    return {"connected": True, "fresh": True, "pid": process["pid"], "start_time": process["start_time"]}


class _BaselineMaintenance(_Maintenance):
    def verify_stopped(self, unit, plugin_pin, handoff):
        super().verify_stopped(unit, plugin_pin, handoff)
        self.operation.require_single_attempt()


def bootstrap_ubuntu_baseline(reference, *, approval, **options):
    """Run observation maintenance for an existing sealed baseline plan."""
    return _bootstrap_ubuntu_baseline(reference, approval=approval, require_sender_fence=False, **options)


def bootstrap_ubuntu_baseline_controlled(reference, *, approval, **options):
    """Run observation maintenance with a mandatory sealed shared fence."""
    return _bootstrap_ubuntu_baseline(reference, approval=approval, require_sender_fence=True, **options)


def _bootstrap_ubuntu_baseline(reference, *, approval, drain, stock_scope, unit_transition, read_profile,
                              read_stock_scope, run, read_load=read_baseline_load, control=_control,
                              read_unit=observe_unit, bus_factory=None, read_birth=None, proc_root=Path("/proc"),
                              cgroup_root=Path("/sys/fs/cgroup"), require_sender_fence):
    """Run a single separately approved startup to observe the original sender bytes.

    The caller owns the fixed service and marker writers for the duration of
    the operation. Runtime reads have the same authenticated scope as the
    existing maintenance adapter. The separately approved observer unit must
    disable automatic restarts before dispatch. This entry only emits a
    maintenance receipt.
    """
    plan, preflight = _plan(reference, approval)
    with _maintenance_fence(plan, required=require_sender_fence) as fence:
        stock = _stock_scope(plan, stock_scope)
        quiet = _Drain.read(drain, plan["system"], sorted(stock["served_profiles"]))
        if quiet.process != plan["previous_process"]:
            raise ValueError("Ubuntu quiet drain targets a different original stock process")
        binding = {"plan_sha256": reference[1], "approval_sha256": approval[1], "stock_scope_sha256": stock_scope[1],
                   "drain_plan_sha256": quiet.reference[1], "drain_approval_sha256": quiet.approval[1]}
        operation = _Baseline(plan, preflight, binding, read_load)
        if unit_transition is None:
            raise ValueError("Ubuntu observation baseline needs a separate unit transition approval")
        unit_plan = _document(_sealed(unit_transition[0]))
        if unit_plan.get("disable_automatic_restart") is not True:
            raise ValueError("Ubuntu observation baseline plan must explicitly disable automatic restarts")
        change = _UnitChange.read(operation, unit_transition, None)
        binding.update(change.binding())
        if Path(unit_plan["operation_directory"]) == operation.directory:
            raise ValueError("Ubuntu unit and observation baseline require distinct operation directories")
        operation.service = _BaselineMaintenance(operation, stock, {"candidate": quiet}, read_profile=read_profile,
                                                 read_stock_scope=read_stock_scope, run=run, control=control,
                                                 read_unit=read_unit, bus_factory=bus_factory, read_birth=read_birth,
                                                 rollback_pin=None, unit_change=change, proc_root=proc_root,
                                                 cgroup_root=cgroup_root, fence=fence)
        with _lock(operation.directory, create=True):
            _pause_maintenance_sender(fence, reference[1], settled=operation.state().get("phase") == "baseline_observed")
            return _fenced_receipt(plan, operation.run(quiet))
