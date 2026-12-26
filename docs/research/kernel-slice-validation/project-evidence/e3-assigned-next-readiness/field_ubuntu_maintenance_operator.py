"""Compose the sealed E3 Ubuntu maintenance operation on its local owner."""

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from functools import partial
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
from time import monotonic, sleep

from activate_controller import _file, _sync
from field_resident_stage import _document, _sealed
from field_sender_startup_package import _approval_reference, _launcher, _verify
from field_ubuntu_activation import (
    OLD_PLUGIN, UNIT, _Operation, _absolute, _activate_observed_forward, _grant, _load_identity, _lock,
    _observed_predecessor, _pin, _plan, _process, _read, _ready, _rollback_observed_local, activate_ubuntu, rollback_ubuntu,
)
from field_ubuntu_live_profile import _control as _native_control, read_live_profile, read_stopped_profile
from field_ubuntu_observer_readback import read_baseline_load, read_candidate_load
from field_ubuntu_observer_reference_transition import _selection, transition_ubuntu_observer_reference
from field_ubuntu_quiet_drain import _Lease, _control, _plan as _quiet_plan, quiet_drain
from field_ubuntu_rollout import require_stopped_journal, snapshot_journal
from field_ubuntu_sender_fence import hold_sender_fence, read_sender_fence
from field_ubuntu_start_job import SystemdStartJob
from field_ubuntu_stock_obligations import snapshot_stock_obligations, stock_scope_sha256
from field_ubuntu_systemd import _process_sample, _unit_digest, observe_unit
from field_ubuntu_unit_transition import _load_plan as _unit_plan, _manager_facts, transition_ubuntu_unit
from gateway import drain_control
from prepare_activation import _plain


_PROFILE_KEYS = {"system", "process", "exclusive_writer", "source_cache_safe", "active_agents",
                 "restart_requested", "heartbeat", "loaded_plugin_sha256"}
_STOP = ["/usr/bin/systemctl", "--user", "--job-mode=fail", "stop", UNIT]
_STOP_UNKNOWN = "Ubuntu stop outcome unknown; retain the owned quiet drain until exact retirement"
_HOME_SUPPRESSION = "home_channel_shutdown_broadcast"
_PROC_ROOT = Path("/proc")
_RUN_SYSTEMCTL = subprocess.run


@contextmanager
def _maintenance_fence(plan, *, required):
    if "sender_fence" not in plan:
        if required:
            raise ValueError("Ubuntu controlled maintenance requires a sealed sender fence")
        yield None
        return
    reference = plan["sender_fence"]
    if (not isinstance(reference, list) or len(reference) != 2 or not isinstance(reference[0], str)
            or not _absolute(reference[0]) or not _pin(reference[1])):
        raise ValueError("Ubuntu maintenance needs an exact sealed sender fence reference")
    observed = read_sender_fence(reference)
    journal, system = plan["journal"], plan["system"]
    if (observed["uid"] != system["uid"] or observed["profile"] != system["profile"]
            or observed["config_sha256"] != plan["config_sha256"] or observed["journal_path"] != journal["path"]
            or observed["journal_identity"] != [journal["device"], journal["inode"]]):
        raise ValueError("Ubuntu sender fence differs from the sealed maintenance profile, configuration or journal inode")
    with hold_sender_fence(reference, mode="maintenance") as lease:
        yield lease
        lease.require_current()


def _fenced_receipt(plan, receipt):
    if "sender_fence" in plan:
        return dict(receipt, sender_fence_sha256=plan["sender_fence"][1])
    return receipt


def _pause_maintenance_sender(fence, operation_sha256, *, settled, predecessor=None):
    if fence is not None:
        if predecessor is None:
            phase = fence.pause_sender(operation_sha256)
        else:
            phase = fence.require_sender_handoff(predecessor, operation_sha256)
        if phase["status"] != "paused" and not settled:
            raise ValueError("Ubuntu sender is already ready for this operation; unresolved maintenance cannot proceed")


def _retired(unit, process):
    return (unit["state"] == "stopped" and unit["process"] is None and unit["cgroup_empty"] is True
            and unit["job_pending"] is False and process["pid"] in unit["retired_pids"])


@dataclass(frozen=True)
class _Drain:
    reference: tuple
    approval: tuple
    plan: dict

    @classmethod
    def read(cls, grant, system, labels):
        reference, approval = grant
        plan = _document(_sealed(reference))
        _grant(approval, {"operation": "quiet_drain_e3_ubuntu", "plan_sha256": reference[1],
                          "exclusive_marker_writer": True})
        if (plan["schema"] != "hermes-e3-ubuntu-quiet-drain-plan-v1" or plan["system"] != system
                or plan["control_profile_labels"] != labels or not _process(plan["previous_process"])):
            raise ValueError("quiet drain differs from the installed unit or served profiles")
        return cls(reference, approval, plan)

    @property
    def process(self):
        return self.plan["previous_process"]

    def binding(self):
        return {"drain_plan_sha256": self.reference[1], "drain_approval_sha256": self.approval[1],
                "process": self.process}


@dataclass(frozen=True)
class _UnitChange:
    reference: tuple
    approval: tuple
    rollback_approval: tuple | None
    launcher: Path

    @classmethod
    def read(cls, operation, grant, rollback_approval):
        if not operation.observer:
            if grant is not None or rollback_approval is not None:
                raise ValueError("Ubuntu unit change falls outside the sealed activation")
            return None
        if grant is None:
            raise ValueError("Ubuntu startup observer needs a separate unit transition approval")
        reference, approval = grant
        plan, _, _, _ = _unit_plan(reference, approval, operation.binding["plan_sha256"])
        if (plan["system"] != operation.system or plan["previous_process"] != operation.previous
                or plan["after_unit_sha256"] != operation.candidate_system["unit_sha256"]):
            raise ValueError("Ubuntu unit transition differs from the sealed activation predecessor or candidate")
        return cls(reference, approval, rollback_approval, Path(plan["launcher"][0]))

    def binding(self):
        return {"unit_plan_sha256": self.reference[1], "unit_approval_sha256": self.approval[1]}


@dataclass(frozen=True)
class _ReferenceChange:
    baseline: dict
    approval: tuple
    restore_approval: tuple | None
    read_baseline: object
    read_candidate: object

    def binding(self):
        return {"observer_reference_approval_sha256": self.approval[1]}


@dataclass(frozen=True)
class _NativeReadback:
    read_writer: object
    read_quiescence: object
    read_startup: object

    def profile(self, operation, reference, system, unit):
        state = operation.state()
        phase = state.get("phase")
        if unit["state"] == "running":
            baseline = unit["process"] == operation.previous or phase in {"rollback_start_intent", "rolled_back"}
            return read_live_profile(system, unit, **self._source(operation, reference, baseline=baseline),
                                     read_writer=self.read_writer)
        retiring = [operation.previous]
        if state.get("rollback_candidate") is not None:
            retiring.append(state["rollback_candidate"])
        startup = {}
        if phase in {"observer_reference_applied", "candidate_start_intent"}:
            startup = self._source(operation, reference, baseline=False)
        elif phase in {"observer_plugin_restored", "rollback_start_intent"}:
            startup = self._source(operation, reference, baseline=True)
        # Read prospective provenance only after both selector and plugin are installed.
        return read_stopped_profile(system, unit, retiring=retiring,
                                    sender_fence_sha256=operation.plan["sender_fence"][1],
                                    read_quiescence=self.read_quiescence,
                                    read_startup=self.read_startup if startup else None, **startup)

    @staticmethod
    def _source(operation, reference, *, baseline):
        approval = (reference.baseline["startup_observer"]["approval_sha256"] if baseline
                    else operation.reference_change["candidate_approval_sha256"])
        return {"role": "baseline" if baseline else "candidate", "approval_sha256": approval,
                "manifest_sha256": operation.plan["manifest_sha256"]}

    @staticmethod
    def control(system, home, verb):
        unit = observe_unit()
        if (home != Path(system["profile"]) or unit["state"] != "running" or unit["uid"] != system["uid"]
                or unit["unit_sha256"] != system["unit_sha256"] or unit["control_group"] != system["cgroup"]):
            raise ValueError("Ubuntu quiet drain peer differs from the pinned running unit")
        return _native_control(home, unit["process"], system["uid"], verb)


class _Maintenance:
    def __init__(self, transaction, stock, drains, *, read_profile, read_stock_scope, run, control, read_unit,
                 bus_factory, read_birth, rollback_pin, unit_change, proc_root, cgroup_root, reference_change=None,
                 fence=None):
        self.operation = transaction
        self.system = transaction.system
        self.home = Path(self.system["profile"])
        self.marker = drain_control.drain_request_path(self.home)
        self.stock = stock
        self.stock_pin = stock_scope_sha256(stock)
        self.drains = drains
        self.read_profile, self.read_stock_scope = read_profile, read_stock_scope
        self.run, self.control, self.read_unit = run, control, read_unit
        self.rollback_pin = rollback_pin
        self.unit_change = unit_change
        self.reference_change = reference_change
        self.fence = fence
        self.proc_root, self.cgroup_root = proc_root, cgroup_root
        native = {"read_birth": read_birth} if read_birth is not None else {}
        self.jobs = SystemdStartJob(transaction.directory, verify_stopped=self.verify_stopped,
                                    bus_factory=bus_factory, **native)

    def _retiring(self):
        state = self.operation.state()
        processes = [self.operation.previous]
        if state.get("rollback_candidate") is not None:
            processes.append(state["rollback_candidate"])
        return [{**process, "control_group": self.system["cgroup"]} for process in processes]

    def _read_unit(self, system):
        self._require_fence()
        value = self.read_unit(retiring=self._retiring(), run=self.run)
        if (value["unit_sha256"] != system["unit_sha256"] or value["control_group"] != system["cgroup"]
                or value["uid"] != system["uid"] or value["job_pending"] is not False
                or type(value["restart_count"]) is not int or value["restart_count"] < 0):
            raise ValueError("systemd witness differs from the sealed maintenance unit")
        if (self.unit_change is not None or self.reference_change is not None) and value["state"] == "running":
            process = value["process"]
            try:
                executable = os.readlink(self.proc_root / str(process["pid"]) / "exe") if _process(process) else None
            except OSError as error:
                raise ValueError("Ubuntu process executable could not be observed") from error
            if executable != self._observer_scope()["python_executable"]:
                raise ValueError("Ubuntu process executable differs from the sealed resolved Python")
        return value

    def _require_fence(self):
        if self.fence is not None:
            self.fence.require_current()

    def _observe(self, system=None):
        system = self.operation.expected_system() if system is None else system
        unit = self._read_unit(system)
        profile = self.read_profile(system, unit)
        if (set(profile) != _PROFILE_KEYS or profile["system"] != system or profile["process"] != unit["process"]
                or profile["exclusive_writer"] is not True or self._read_unit(system) != unit):
            raise ValueError("Ubuntu profile or writer evidence differs from the installed unit")
        return {**unit, **profile}

    def _binding(self, role, grant):
        result = {**self.operation.binding, **grant.binding(), "purpose": role}
        if role == "rollback":
            result["rollback_approval_sha256"] = self.rollback_pin
        return result

    def _record(self, role):
        return self.operation.directory / f"{role}-quiet-stop.json"

    def _stop_record(self, role, grant):
        if not os.path.lexists(self._record(role)):
            raise ValueError("stopped Ubuntu unit lacks the operation's quiet stop record")
        record = _document(_read(self._record(role))[1])
        if record != {**self._binding(role, grant), "marker": record["marker"], "suppression_scope": _HOME_SUPPRESSION}:
            raise ValueError("Ubuntu quiet stop record has another scope")
        return record

    def _finish_drain(self, role, observed):
        grant = self.drains.get(role)
        if grant is None or not _retired(observed, grant.process):
            raise ValueError("stopped Ubuntu unit differs from the original quiet stop record")
        marker = self._stop_record(role, grant)["marker"]
        if os.path.lexists(self.marker):
            with _lock(self.home / ".e3-quiet-drain", create=False):
                expires = datetime.fromisoformat(grant.plan["expires_utc"])
                lease = _Lease(grant.plan, expires, self._observe, self.control)
                lease.marker = marker
                lease.clear_after_stop()

    def observe(self):
        observed = self._observe()
        if observed["state"] == "stopped":
            phase = self.operation.state().get("phase")
            role = {"stop_intent": "candidate", "rollback_stop_intent": "rollback"}.get(phase)
            if role is not None:
                self._finish_drain(role, observed)
            elif os.path.lexists(self.marker):
                raise ValueError("stopped Ubuntu unit has an unbound drain marker")
        return observed

    def _home_notice_covered(self, phase, process):
        for role, grant in self.drains.items():
            if grant.process != process:
                continue
            if phase == "running":
                _quiet_plan(grant.reference, grant.approval)
            else:
                self._stop_record(role, grant)
            return True
        return False

    def startup_preflight(self):
        return self._startup_preflight(self._observe)

    def _startup_preflight(self, read_unit):
        if self.read_stock_scope(self.system) != self.stock:
            raise ValueError("Ubuntu stock startup scope differs from the installed source or effective profile")
        initial = read_unit()
        phase = initial["state"]
        state = self.operation.state()
        process = initial["process"] or state.get("rollback_candidate") or self.operation.previous
        identity = {"pid": process["pid"], "invocation_sha256": process["invocation_sha256"],
                    "process_start_sha256": sha256(str(process["start_time"]).encode()).hexdigest()}

        def read_service():
            current = read_unit()
            if current != initial:
                raise ValueError("Ubuntu service changed during stock startup readback")
            return {**identity, "pid": process["pid"] if phase == "running" else 0,
                    "process_start_sha256": identity["process_start_sha256"] if phase == "running" else None,
                    "active": phase == "running", "active_work": current["active_agents"] if phase == "running" else None,
                    "cgroup_empty": current["cgroup_empty"], "retired_process_gone": process["pid"] in current["retired_pids"],
                    "scope_sha256": self.stock_pin}

        proof = snapshot_stock_obligations(self.stock, retiring=identity, read_service=read_service, phase=phase)
        other = dict(proof["actionable"])
        prospective = other.pop("home_restart_notice_targets")
        # A native stop under this lease suppresses the prospective home
        # broadcast. Existing delivery/notice debt still blocks either phase.
        if (any(other.values()) or prospective and not self._home_notice_covered(phase, process)
                or self.read_stock_scope(self.system) != self.stock):
            raise ValueError("Ubuntu stock startup obligations are actionable or no longer verified")
        return {"system": self.system, "profiles": self.operation.preflight,
                "checked_at_utc": proof["checked_at_utc"]}

    def require_unit_activation(self):
        self._verify_interpreter()
        operation, change = self.operation, self.unit_change
        observer = operation.observer
        try:
            inventory, sources, _ = _verify(change.launcher.parent, self.system["uid"],
                                             manifest_pin=observer["package_sha256"])
            reference = _approval_reference(inventory["approval_reference"], self.system["uid"])
            _plain(reference[0].parent, directory=True, private=True)
            grant = _document(_read(reference[0], mode=0o400, expected=reference[1])[1])
        except (OSError, ValueError) as error:
            raise ValueError("Ubuntu startup observer package or its launch approval cannot be proved") from error
        launcher_pin = sha256(sources["hermes"]).hexdigest()
        unit_plan = _document(_sealed(change.reference))
        expected = {"schema": "hermes-e3-sender-startup-observer-v1", "approved": True,
                    "operation": "observe_e3_ubuntu_sender_startup", "service": UNIT,
                    "uid": self.system["uid"], "profile": self.system["profile"], "unit_sha256": observer["unit_sha256"],
                    "source_sha256": operation.new_pin, "manifest_sha256": operation.plan["manifest_sha256"],
                    "observer_sha256": sha256(sources["field_sender_startup_observer.py"]).hexdigest()}
        if (inventory["runtime_uid"] != self.system["uid"] or inventory["python"] != self.system["python"]
                or sources["hermes"] != _launcher(inventory) or launcher_pin != unit_plan["launcher"][1]
                or reference[1] != observer["approval_sha256"] or grant != expected or grant["approved"] is not True):
            raise ValueError("Ubuntu startup observer package or launch approval differs from the sealed candidate")

    def _verify_interpreter(self):
        try:
            executable = Path(self.system["python"]).resolve(strict=True)
        except (OSError, RuntimeError) as error:
            raise ValueError("Ubuntu lexical Python launcher cannot be resolved") from error
        if str(executable) != self._observer_scope()["python_executable"]:
            raise ValueError("Ubuntu lexical Python launcher no longer resolves to the sealed executable")

    def _observer_scope(self):
        if self.reference_change is not None:
            return self.reference_change.baseline["startup_observer"]
        return self.operation.observer

    def reference_binding(self):
        return self.reference_change.binding()

    def _reference_arguments(self, *, baseline=False):
        spec = self.operation.reference_change
        predecessor = spec["predecessor_file_identity"]
        if baseline:
            state = self.operation.state()
            predecessor = state.get("rollback_reference_predecessor_identity") or state["selected_reference_identity"]
        return {**{key: spec[key] for key in ("reference", "package_directory", "baseline", "candidate")},
                "predecessor_file_identity": predecessor,
                "package_sha256": self._observer_scope()["package_sha256"], "unit_sha256": self.system["unit_sha256"],
                "transaction_sha256": self.operation.binding["plan_sha256"]}

    def _verify_reference_grant(self, *, baseline=False):
        spec = self.operation.reference_change
        arguments = self._reference_arguments(baseline=baseline)
        package = Path(spec["package_directory"])
        inventory, contents, _ = _verify(package, self.system["uid"], manifest_pin=arguments["package_sha256"])
        if (inventory["runtime_uid"] != self.system["uid"] or inventory["approval_reference"] != arguments["reference"]
                or inventory["python"] != self.system["python"] or contents["hermes"] != _launcher(inventory)):
            raise ValueError("Ubuntu reference package does not bind the exact observer launch")
        observer_pin = inventory["sources"]["field_sender_startup_observer.py"]["sha256"]
        old, old_pin, old_grant = _selection(spec["baseline"], OLD_PLUGIN, arguments["unit_sha256"], observer_pin)
        _, new_pin, new_grant = _selection(spec["candidate"], self.operation.new_pin, arguments["unit_sha256"], observer_pin)
        if (old_pin != self._observer_scope()["approval_sha256"] or new_pin != spec["candidate_approval_sha256"]
                or any(grant["profile"] != self.system["profile"] or grant["manifest_sha256"] != self.operation.plan["manifest_sha256"]
                       for grant in (old_grant, new_grant))):
            raise ValueError("Ubuntu observer selector approvals differ from the sealed release scope")
        operation = "restore_e3_ubuntu_observer_reference" if baseline else "switch_e3_ubuntu_observer_reference"
        binding = dict(arguments, operation=operation,
                       baseline_approval_sha256=old_pin, candidate_approval_sha256=new_pin,
                       baseline_reference_sha256=spec["baseline"][1], candidate_reference_sha256=spec["candidate"][1])
        del binding["baseline"], binding["candidate"]
        approval = self.reference_change.restore_approval if baseline else self.reference_change.approval
        if approval is None:
            raise ValueError("Ubuntu baseline restoration needs a separate exact selector grant")
        _grant(approval, binding)
        return old

    def _require_single_start(self):
        facts = _manager_facts(self.run)
        if (facts["Restart"] != "no" or facts["NeedDaemonReload"] != "no"
                or _unit_digest(facts) != self.system["unit_sha256"]):
            raise ValueError("Ubuntu same-unit observer requires the exact loaded single-attempt unit")

    def _reference_load(self, process, *, baseline):
        scope = self.reference_change
        reader = scope.read_baseline if baseline else scope.read_candidate
        approval = self._observer_scope()["approval_sha256"] if baseline else self.operation.reference_change["candidate_approval_sha256"]
        source = OLD_PLUGIN if baseline else self.operation.new_pin
        manifest = self.operation.plan["manifest_sha256"]
        proof = reader(system=dict(self.system), process=dict(process), manifest_sha256=manifest, approval_sha256=approval)
        exact = {"process": process, "loaded_plugin_sha256": source, "approval_sha256": approval,
                 "manifest_sha256": manifest, "unit_sha256": self.system["unit_sha256"]}
        identity = {key: proof.get(key) for key in ("load_id", "runtime_instance_id", "authority_epoch")}
        if (proof.get("source_cache_safe") is not True or not _load_identity(identity)
                or any(proof.get(key) != value for key, value in exact.items())):
            raise ValueError("Ubuntu same-unit observer has no exact in-process source proof")
        return identity

    def require_reference_activation(self):
        self._verify_interpreter()
        self._require_single_start()
        old = self._verify_reference_grant()
        spec = self.operation.reference_change
        found, raw = _read(Path(spec["reference"]), mode=0o400, expected=spec["baseline"][1])
        if found["identity"] != spec["predecessor_file_identity"] or raw != old:
            raise ValueError("Ubuntu live reference differs from its sealed observed predecessor")
        baseline = self.reference_change.baseline
        previous = self.operation.previous
        if self._reference_load(previous, baseline=True) != baseline["load_identity"]:
            raise ValueError("Ubuntu predecessor no longer has the original observed load identity")
        if self.fence is not None:
            observed = self._observe()
            heartbeat = {"connected": True, "fresh": True, "pid": previous["pid"], "start_time": previous["start_time"]}
            if (observed["state"] != "running" or observed["process"] != previous
                    or observed["loaded_plugin_sha256"] != OLD_PLUGIN or observed["source_cache_safe"] is not True
                    or observed["cgroup_empty"] is not False or observed["heartbeat"] != heartbeat):
                raise ValueError("Ubuntu sender fence handoff needs the exact running observed baseline writer")
            self.fence.handoff_paused_sender(baseline["plan_sha256"], self.operation.binding["plan_sha256"])

    def _reference_stopped(self, *, unit_sha256, transaction_sha256, baseline=False):
        state = self.operation.state()
        observed = self.observe()
        phase = "observer_restore_intent" if baseline else "observer_reference_intent"
        retirees = [self.operation.previous, state["rollback_candidate"]] if baseline else [self.operation.previous]
        if (unit_sha256 != self.system["unit_sha256"] or transaction_sha256 != self.operation.binding["plan_sha256"]
                or state.get("phase") != phase or not all(_retired(observed, process) for process in retirees)
                or observed["restart_requested"] is not False or os.path.lexists(self.marker)):
            return False
        require_stopped_journal(self.operation.baseline, self.operation.journal)
        self.operation.files()
        if (_ready(self.startup_preflight(), self.system, fresh=True) != self.operation.preflight
                or self.operation.installed(self.operation.new_pin) != state["installed"]):
            return False
        return self.observe() == observed and not os.path.lexists(self.marker)

    def switch_observer_reference(self, *, reconcile):
        return transition_ubuntu_observer_reference(**self._reference_arguments(), approval=self.reference_change.approval,
                    require_stopped=self._reference_stopped, direction="candidate", reconcile=reconcile)

    def require_reference_restore(self):
        self._verify_reference_grant(baseline=True)
        return self.reference_change.restore_approval[1]

    def restore_observer_reference(self, *, reconcile):
        def stopped(**binding):
            return self._reference_stopped(**binding, baseline=True)

        return transition_ubuntu_observer_reference(**self._reference_arguments(baseline=True),
                    approval=self.reference_change.restore_approval, require_stopped=stopped,
                    direction="baseline", reconcile=reconcile)

    def verify_observer_reference(self, *, baseline=False):
        self._verify_interpreter()
        self._require_single_start()
        self._verify_reference_grant(baseline=baseline)
        spec = self.operation.reference_change
        direction = "baseline" if baseline else "candidate"
        found, _ = _read(Path(spec["reference"]), mode=0o400, expected=spec[direction][1])
        if found["identity"] != self.operation.state()["selected_reference_identity"]:
            raise ValueError("Ubuntu selected observer reference changed identity")

    def require_observer_load(self, process, *, baseline=False):
        return self._reference_load(process, baseline=baseline)

    def require_unit_rollback(self, process):
        change = self.unit_change
        if change.rollback_approval is None:
            raise ValueError("Ubuntu original unit restoration needs a separate rollback approval")
        _grant(change.rollback_approval, {"operation": "restore_e3_ubuntu_observer_unit",
                                        "plan_sha256": change.reference[1], "manager_reload": True,
                                        "retired_candidate": process})
        return change.rollback_approval[1]

    def unit_binding(self):
        return self.unit_change.binding()

    def _transition_quiet(self):
        self._require_fence()
        processes = self._retiring()

        def sample():
            stopped = _process_sample(_manager_facts(self.run), processes, self.proc_root, self.cgroup_root)
            if (stopped["uid"] != self.system["uid"] or not all(_retired(stopped, p) for p in processes)):
                raise ValueError("Ubuntu unit transition lost the stopped process or cgroup fence")
            return stopped

        if os.path.lexists(self.marker):
            raise ValueError("Ubuntu unit transition still has a drain marker")
        require_stopped_journal(self.operation.baseline, self.operation.journal)
        self.operation.files()
        if (_ready(self._startup_preflight(sample), self.system, fresh=True) != self.operation.preflight
                or os.path.lexists(self.marker)
                or self.operation.installed(self.operation.new_pin) != self.operation.state()["installed"]):
            raise ValueError("Ubuntu stopped unit transition has changed stock startup obligations or installed files")
        return True

    def _transition_unit(self, system, phase, **rollback):
        change = self.unit_change
        result = transition_ubuntu_unit(change.reference, approval=change.approval,
                   activation_plan_sha256=self.operation.binding["plan_sha256"], require_quiet=self._transition_quiet,
                   run=self.run, proc_root=self.proc_root, cgroup_root=self.cgroup_root, **rollback)
        observed = self._observe(system)
        if (result != {"phase": phase, "unit_sha256": system["unit_sha256"]}
                or not all(_retired(observed, process) for process in self._retiring())):
            raise ValueError("Ubuntu unit transition has no stable stopped proof for its sealed definition")
        return result["unit_sha256"]

    def apply_unit(self):
        self.require_unit_activation()
        return self._transition_unit(self.operation.candidate_system, "applied")

    def restore_unit(self, process):
        self.require_unit_rollback(process)
        return self._transition_unit(self.system, "restored", rollback_approval=self.unit_change.rollback_approval,
                                     retired_candidate=process)

    def _check_ready(self, lease):
        deadline = min(monotonic() + 6, lease.deadline)
        while True:
            try:
                return lease.require_ready()
            except ValueError:
                remaining = deadline - monotonic()
                if remaining <= 0:
                    raise
                sleep(min(0.1, remaining))

    def stop(self, unit, process):
        phase = self.operation.state().get("phase")
        role = {"stop_intent": "candidate", "rollback_stop_intent": "rollback"}.get(phase)
        grant = self.drains.get(role)
        if (unit != UNIT or grant is None or grant.process != process or os.path.lexists(self._record(role))):
            raise ValueError("Ubuntu stop requires its own current quiet lease and unused exact intent")
        attempted = False

        def guard():
            observed = self._observe()
            if attempted and not _retired(observed, process):
                raise ValueError(_STOP_UNKNOWN)
            return observed

        with quiet_drain(grant.reference, approval=grant.approval, observe=guard, control=self.control) as lease:
            ready = self._check_ready(lease)
            if (snapshot_journal(self.operation.journal) != self.operation.baseline
                    or _ready(self.startup_preflight(), self.system, fresh=True) != self.operation.preflight):
                raise ValueError("Ubuntu maintenance scope changed while draining")
            record = {**self._binding(role, grant), "marker": lease.marker, "suppression_scope": ready["suppression_scope"]}
            path = self._record(role)
            _file(path, json.dumps(record, sort_keys=True).encode(), accept_matching=False)
            try:
                self._require_fence()
                lease.require_ready()
            except ValueError:
                path.unlink()
                _sync(path.parent, directory=True)
                raise
            attempted = True
            try:
                self.run(_STOP, check=True, capture_output=True, timeout=45, stdin=subprocess.DEVNULL)
            finally:
                lease.clear_after_stop()

    def verify_stopped(self, unit, plugin_pin, handoff):
        state = self.operation.state()
        purpose = handoff["purpose"]
        if (unit != UNIT or state.get("phase") != f"{purpose}_start_intent" or state.get("start_handoff") != handoff
                or os.path.lexists(self.marker) or self.operation.installed(plugin_pin) != state["installed"]):
            raise ValueError("Ubuntu start falls outside the sealed stopped maintenance operation")
        retirees = [self.operation.previous]
        if state.get("rollback_candidate") is not None:
            retirees.append(state["rollback_candidate"])
        observed = self.observe()
        if (observed["source_cache_safe"] is not True or not all(_retired(observed, process) for process in retirees)
                or _ready(self.startup_preflight(), self.system, fresh=True) != self.operation.preflight):
            raise ValueError("Ubuntu startup source, quiet stop or stock startup obligations are unverified")
        require_stopped_journal(self.operation.baseline, self.operation.journal)
        if purpose == "candidate" and self.unit_change is not None:
            self.require_unit_activation()
        elif self.unit_change is not None:
            self._verify_interpreter()
        if self.reference_change is not None:
            self.verify_observer_reference(baseline=purpose == "rollback")
        if (self.observe() != observed or os.path.lexists(self.marker)
                or self.operation.installed(plugin_pin) != state["installed"]):
            raise ValueError("Ubuntu service or drain marker changed before native start")

    def start(self, unit, plugin_sha256, *, handoff):
        self._require_fence()
        self.jobs.start(unit, plugin_sha256, handoff=handoff)

    def read_start_receipt(self, handoff):
        self._require_fence()
        return self.jobs.read_start_receipt(handoff)


def maintain_ubuntu(reference, *, approval, **options):
    """Apply separately approved maintenance to the pinned local Gateway."""
    return _maintain_ubuntu(reference, approval=approval, observed_forward=False, observed_rollback=False,
                           require_sender_fence=False, **options)


def maintain_ubuntu_controlled(reference, *, approval, **options):
    """Run the formal maintenance entry with a mandatory sealed shared fence."""
    plan, _ = _plan(reference, approval)
    if "observed_baseline" in plan:
        return _maintain_observed_native(reference, approval=approval, **options)
    return _maintain_ubuntu(reference, approval=approval, observed_forward=False, observed_rollback=False,
                           require_sender_fence=True, **options)


def _maintain_observed_native(reference, *, approval, drain, stock_scope, read_stock_scope, read_writer,
                              read_quiescence, read_startup, observer_reference_approval, rollback_approval=None,
                              rollback_drain=None, observer_reference_restore_approval=None):
    """Bind site witness readers to native same-unit maintenance and retain its transaction receipts."""
    if not all(map(callable, (read_stock_scope, read_writer, read_quiescence, read_startup))):
        raise ValueError("Ubuntu native same-unit maintenance requires all four live witness readers")
    rollback = rollback_approval is not None
    if rollback != (observer_reference_restore_approval is not None) or not rollback and rollback_drain is not None:
        raise ValueError("Ubuntu same-unit rollback needs separate exact rollback and selector restoration grants")
    return _maintain_ubuntu(
        reference, approval=approval, drain=drain, stock_scope=stock_scope, read_stock_scope=read_stock_scope,
        read_unit=observe_unit, run=_RUN_SYSTEMCTL, proc_root=_PROC_ROOT, require_sender_fence=True,
        native_readback=_NativeReadback(read_writer, read_quiescence, read_startup),
        observed_forward=not rollback, observed_rollback=rollback, rollback_approval=rollback_approval,
        rollback_drain=rollback_drain, observer_reference_approval=observer_reference_approval,
        observer_reference_restore_approval=observer_reference_restore_approval,
        read_baseline_source=read_baseline_load, read_candidate_source=read_candidate_load,
    )


def _maintain_observed_forward(reference, *, approval, run, bus_factory, **options):
    """Exercise the forward-only composition through an injected runtime."""
    if bus_factory is None:
        raise ValueError("Ubuntu forward-only composition requires an isolated manager adapter")
    return _maintain_ubuntu(reference, approval=approval, run=run, bus_factory=bus_factory, observed_forward=True,
                           observed_rollback=False, **options)


def _maintain_observed_rollback(reference, *, approval, rollback_approval, observer_reference_restore_approval,
                               run, bus_factory, **options):
    """Exercise the same-unit rollback through an injected runtime."""
    if bus_factory is None or rollback_approval is None or observer_reference_restore_approval is None:
        raise ValueError("Ubuntu local rollback requires an isolated manager and both exact rollback grants")
    return _maintain_ubuntu(reference, approval=approval, run=run, bus_factory=bus_factory, observed_forward=False,
                           observed_rollback=True, rollback_approval=rollback_approval,
                           observer_reference_restore_approval=observer_reference_restore_approval, **options)


def _maintain_ubuntu(reference, *, approval, drain, stock_scope, read_stock_scope, observed_forward, read_profile=None,
                    rollback_approval=None, rollback_drain=None, run=subprocess.run, control=_control,
                    read_unit=observe_unit, bus_factory=None, read_birth=None,
                    unit_transition=None, unit_rollback_approval=None, proc_root=Path("/proc"),
                    cgroup_root=Path("/sys/fs/cgroup"), observer_reference_approval=None,
                    read_baseline_source=read_baseline_load, read_candidate_source=read_candidate_load,
                    observed_rollback=False, observer_reference_restore_approval=None, require_sender_fence=False,
                    native_readback=None):
    """Apply only separately approved maintenance to the pinned local Gateway.

    Each drain is `(quiet_plan_ref, quiet_approval_ref)`. The authenticated
    installed-version callbacks read the exact profile/process evidence and
    effective stock scope, without issuing writes or sending messages. The
    caller holds exclusive control of the fixed unit and both marker writers.
    An unresolved stop is recovered with the original drain references.
    A sealed startup observer scope also requires a separate unit transition
    `(plan_ref, approval_ref)` and a candidate-bound unit rollback grant.
    """
    plan, preflight = _plan(reference, approval)
    observed_local = observed_forward or observed_rollback
    if ("observed_baseline" in plan) != observed_local or observed_forward and rollback_approval is not None:
        raise ValueError("Ubuntu observed same-unit maintenance requires verified rollback integration")
    with _maintenance_fence(plan, required=require_sender_fence) as fence:
        system = plan["system"]
        stock = _document(_sealed(stock_scope))
        stock_scope_sha256(stock)
        if (stock["launch_home"] != system["profile"] or sorted(stock["served_profiles"].values()) != system["profiles"]
                or stock["source_identity_sha256"] != system["installed_version_sha256"]):
            raise ValueError("Ubuntu stock preflight is outside the exact installed service profiles")
        binding = {"plan_sha256": reference[1], "approval_sha256": approval[1]}
        operation = _Operation(plan, preflight, binding, None)
        unit_change = _UnitChange.read(operation, unit_transition, unit_rollback_approval)
        if unit_change is not None:
            binding.update(unit_change.binding())
        reference_change = None
        if observed_local:
            if observer_reference_approval is None:
                raise ValueError("Ubuntu observer reference needs a separate exact switch approval")
            baseline = _observed_predecessor(plan)
            expected_fence = plan["sender_fence"][1] if fence is not None else None
            if baseline.get("sender_fence_sha256") != expected_fence:
                raise ValueError("Ubuntu observed baseline and maintenance sender fence scopes differ")
            reference_change = _ReferenceChange(baseline, observer_reference_approval,
                                                observer_reference_restore_approval,
                                                read_baseline_source, read_candidate_source)
            binding.update(reference_change.binding())
        elif observer_reference_approval is not None or observer_reference_restore_approval is not None:
            raise ValueError("Ubuntu observer reference approval is outside the sealed activation")
        if native_readback is not None:
            read_profile = partial(native_readback.profile, operation, reference_change)
            control = partial(native_readback.control, system)
        elif not callable(read_profile):
            raise ValueError("Ubuntu maintenance requires an authenticated profile reader")
        labels = sorted(stock["served_profiles"])
        drains = {"candidate": _Drain.read(drain, system, labels)}
        if drains["candidate"].process != plan["previous_process"]:
            raise ValueError("quiet drain targets a different predecessor")
        rollback_pin = None
        if rollback_approval is not None:
            if not observed_rollback:
                _grant(rollback_approval, {"operation": "rollback_e3_ubuntu_sender", "plan_sha256": reference[1],
                                           "activation_approval_sha256": approval[1]})
            rollback_pin = rollback_approval[1]
            if rollback_drain is not None:
                drains["rollback"] = _Drain.read(rollback_drain, operation.candidate_system, labels)
        service = _Maintenance(operation, stock, drains, read_profile=read_profile, read_stock_scope=read_stock_scope,
                               run=run, control=control, read_unit=read_unit, bus_factory=bus_factory, read_birth=read_birth,
                               rollback_pin=rollback_pin, unit_change=unit_change, proc_root=proc_root, cgroup_root=cgroup_root,
                               reference_change=reference_change, fence=fence)
        state = operation.state()
        predecessor = reference_change.baseline["plan_sha256"] if reference_change is not None else None
        if rollback_approval is None:
            if "phase" not in state:
                _quiet_plan(*drain)
            if not observed_forward or "phase" in state:
                _pause_maintenance_sender(fence, reference[1], settled=state.get("phase") == "active", predecessor=predecessor)
            activate = _activate_observed_forward if observed_forward else activate_ubuntu
            return _fenced_receipt(plan, activate(reference, approval=approval, service=service))
        if state.get("phase") in {"candidate_start_intent", "active"} and service._observe()["state"] == "running":
            candidate = drains.get("rollback")
            if candidate is None or candidate.process != service._observe()["process"]:
                raise ValueError("rollback stop requires a separate quiet grant for the candidate")
            _quiet_plan(*rollback_drain)
        _pause_maintenance_sender(fence, reference[1], settled=state.get("phase") == "rolled_back", predecessor=predecessor)
        rollback = _rollback_observed_local if observed_rollback else rollback_ubuntu
        return _fenced_receipt(plan, rollback(reference, approval=approval, rollback_approval=rollback_approval, service=service))
