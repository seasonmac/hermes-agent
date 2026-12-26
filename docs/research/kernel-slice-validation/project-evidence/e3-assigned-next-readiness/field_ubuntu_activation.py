"""Activate only the sealed E3 Ubuntu sender and worker under an authenticated service boundary."""

from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path, PurePosixPath
import re
from secrets import token_hex
import stat

from activate_controller import _file, _sync
from field_resident_stage import _document, _sealed
from field_ubuntu_rollout import JournalSnapshot, require_stopped_journal, snapshot_journal
from field_ubuntu_stage import ARTIFACTS, SENDER, STAGE, TARGET, WORKER
from prepare_activation import CLOSED, CLOSED_FILE, OLD_PUBLIC, _plain


UNIT = "hermes-gateway.service"
OLD_PLUGIN = "af7a9224dbf694e575f454a787aab75b6d1155dae46a159694d1be5b2d3a8c33"
VERIFIED_STAGE_SHA256 = "e0908681de23467be573e34f356844928fec458ea548a9bda993c99fd17ebda3"
_CHECKS = {"restart_notices", "home_channel_notices", "delivery_obligations", "session_restore",
           "pending_messages", "native_webhook_recovery", "background_work"}
_SERVICE_KEYS = {"target", "service", "hostname", "uid", "unit_sha256", "installed_version_sha256",
                 "python", "profile", "profiles", "cgroup"}
_OBSERVER_PINS = {"unit_sha256", "package_sha256", "approval_sha256"}
_SELECTION_KEYS = {"reference", "package_directory", "baseline", "candidate", "predecessor_file_identity",
                   "candidate_approval_sha256"}


def _digest(raw):
    return sha256(raw).hexdigest()


def _pin(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def _absolute(value):
    path = PurePosixPath(value)
    return path.anchor == "/" and str(path) == value and ".." not in path.parts


def _process(value):
    return (isinstance(value, dict) and set(value) == {"pid", "invocation_sha256", "start_time"}
            and type(value["pid"]) is int and value["pid"] > 1 and _pin(value["invocation_sha256"])
            and value["invocation_sha256"] != "0" * 64
            and type(value["start_time"]) is int and value["start_time"] > 0)


def _grant(reference, expected):
    value = _document(_sealed(reference))
    if value != {**expected, "approved": True} or value["approved"] is not True:
        raise ValueError("requires independent approval for this exact Ubuntu operation")


def _ready(value, system, *, fresh):
    then = datetime.fromisoformat(value["checked_at_utc"])
    now = datetime.now(UTC)
    if (set(value) != {"system", "profiles", "checked_at_utc"} or value["system"] != system
            or then.tzinfo is None or then > now or fresh and now - then > timedelta(minutes=2)
            or set(value["profiles"]) != set(system["profiles"])
            or any(set(report) != _CHECKS or any(item not in {"clear", "disabled"} for item in report.values())
                   for report in value["profiles"].values())):
        raise ValueError("Ubuntu stock startup obligations are present, unknown or stale")
    return value["profiles"]


def _check_system(system):
    profiles = system["profiles"]
    if (set(system) != _SERVICE_KEYS or system["target"] != TARGET or system["service"] != UNIT
            or not system["hostname"] or type(system["uid"]) is not int or system["uid"] != os.geteuid()
            or not all(_pin(system[key]) for key in ("unit_sha256", "installed_version_sha256"))
            or profiles != sorted(set(profiles)) or system["profile"] not in profiles
            or not all(map(_absolute, (*profiles, system["python"], system["cgroup"])))
            or Path(system["cgroup"]).name != UNIT):
        raise ValueError("Ubuntu activation plan differs from the sealed service")


def _file_identity(value):
    return (isinstance(value, list) and len(value) == 2 and all(type(n) is int and n >= 0 for n in value)
            and value[1] > 0)


def _load_identity(value):
    return (isinstance(value, dict) and value.keys() == {"load_id", "runtime_instance_id", "authority_epoch"}
            and _pin(value["load_id"]) and value["load_id"] != "0" * 64
            and isinstance(value["runtime_instance_id"], str)
            and re.fullmatch(r"[0-9a-f]{32}", value["runtime_instance_id"]) is not None
            and type(value["authority_epoch"]) is int and value["authority_epoch"] > 0)


def _observed_predecessor(plan):
    selection = plan["observer_reference"]
    if ("startup_observer" in plan or not isinstance(selection, dict) or selection.keys() != _SELECTION_KEYS
            or not all(isinstance(selection[key], str) and _absolute(selection[key])
                       for key in ("reference", "package_directory"))
            or not _file_identity(selection["predecessor_file_identity"])
            or not _pin(selection["candidate_approval_sha256"])):
        raise ValueError("Ubuntu observed predecessor needs its exact same-unit reference scope")
    for key in ("baseline", "candidate"):
        _sealed(selection[key])
    value = _document(_sealed(plan["observed_baseline"]))
    if (not isinstance(value, dict) or value.get("schema") != "hermes-e3-ubuntu-observed-baseline-v1"
            or value.get("status") != "observed_baseline"
            or "authorized" in value or value.get("predecessor_load") != "unknown"
            or value.get("source_sha256") != OLD_PLUGIN or value.get("system") != plan["system"]
            or not _load_identity(value.get("load_identity")) or not _baseline_binding(value, plan)):
        raise ValueError("Ubuntu baseline receipt differs from the authorized observed predecessor")
    return value


def _baseline_binding(value, plan):
    observer, journal = value.get("startup_observer"), value.get("journal")
    predecessor, process = value.get("predecessor_process"), plan["previous_process"]
    return (value.get("process") == process and _process(predecessor) and predecessor["pid"] != process["pid"]
            and predecessor["invocation_sha256"] != process["invocation_sha256"] and predecessor["start_time"] < process["start_time"]
            and isinstance(journal, dict) and all(journal.get(key) == plan["journal"][key] for key in ("path", "device", "inode"))
            and all(_pin(value.get(key)) for key in ("plan_sha256", "approval_sha256", "start_receipt_sha256",
                                                       "load_receipt_sha256"))
            and isinstance(value.get("start_job_id"), str)
            and re.fullmatch(r"/org/freedesktop/systemd1/job/[1-9][0-9]*", value["start_job_id"]) is not None
            and isinstance(observer, dict) and observer.get("unit_sha256") == plan["system"]["unit_sha256"]
            and all(_pin(observer.get(key)) for key in _OBSERVER_PINS)
            and isinstance(observer.get("python_executable"), str) and _absolute(observer["python_executable"]))


def _plan(reference, approval):
    plan = _document(_sealed(reference))
    _grant(approval, {"operation": "activate_e3_ubuntu_sender", "plan_sha256": reference[1]})
    system = plan["system"]
    _check_system(system)
    home = Path(STAGE).parent
    workers = home / "by-sha256"
    expected_worker = workers / ARTIFACTS[WORKER]["sha256"] / WORKER
    journal = Path(system["profile"]) / "plugins" / Path(SENDER).parent / "gateway.sqlite"
    pins = ("config_sha256", "manifest_sha256", "stage_sha256", "activation_plan_sha256", "field_plan_sha256")
    if (plan["schema"] != "hermes-e3-ubuntu-activation-plan-v1" or not _absolute(plan["closed_worker"])
            or Path(plan["closed_worker"]).name != CLOSED_FILE
            or not _process(plan["previous_process"]) or not all(_pin(plan[key]) for key in pins)
            or plan["stage_sha256"] != VERIFIED_STAGE_SHA256 or plan["journal"]["path"] != str(journal)
            or plan["worker_path"] != str(expected_worker) or plan["old_public_worker"] != str(workers / OLD_PUBLIC / WORKER)
            or plan["operation_directory"] != str(home / ".e3-assigned-activation-20261124")):
        raise ValueError("Ubuntu activation plan differs from the sealed service or file scope")
    if "startup_observer" in plan:
        observer = plan["startup_observer"]
        if (not isinstance(observer, dict) or observer.keys() != _OBSERVER_PINS | {"python_executable"}
                or not all(_pin(observer[key]) for key in _OBSERVER_PINS)
                or not isinstance(observer["python_executable"], str) or not _absolute(observer["python_executable"])
                or observer["unit_sha256"] == system["unit_sha256"]):
            raise ValueError("Ubuntu startup observer lacks exact unit, package, launcher or approval identities")
    if "observed_baseline" in plan or "observer_reference" in plan:
        if not {"observed_baseline", "observer_reference"} <= plan.keys():
            raise ValueError("Ubuntu same-unit activation needs a baseline receipt and observer reference scopes")
        _observed_predecessor(plan)
    preflight = _ready(_document(_sealed(plan["startup_preflight"])), system, fresh=False)
    return plan, preflight


def _read(path, *, mode=0o600, expected=None):
    observed_mode = _plain(path, private=mode is not None)
    if mode is not None and observed_mode != mode:
        raise ValueError("unexpected Ubuntu activation file permissions")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as source:
        info = os.fstat(source.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_nlink != 1
                or info.st_mode & 0o022 or stat.S_IMODE(info.st_mode) != observed_mode
                or not os.path.samestat(info, path.lstat()) or info.st_size > 1_048_576):
            raise ValueError("unexpected Ubuntu activation file identity")
        raw = source.read(1_048_577)
    if len(raw) != info.st_size or expected is not None and _digest(raw) != expected:
        raise ValueError("Ubuntu activation file differs from its sealed bytes")
    return {"identity": [info.st_dev, info.st_ino], "sha256": _digest(raw)}, raw


def _owner_directory(path):
    mode = _plain(path, directory=True)
    if mode & 0o022 or path.lstat().st_uid != os.geteuid():
        raise ValueError("Ubuntu activation requires an owner-controlled directory")


@contextmanager
def _lock(directory, *, create):
    _owner_directory(directory.parent)
    if create and not os.path.lexists(directory):
        directory.mkdir(mode=0o700)
        _sync(directory.parent, directory=True)
    if _plain(directory, directory=True, private=True) != 0o700:
        raise ValueError("Ubuntu activation operation directory must be owner-only")
    fd = os.open(directory / ".lock", os.O_CREAT | os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) != 0o600):
            raise ValueError("unexpected Ubuntu activation lock")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def _staged():
    stage = Path(STAGE)
    if any(_plain(path, directory=True, private=True) != 0o700 for path in (stage, stage / Path(SENDER).parent)):
        raise ValueError("expected the owner-only E3 Ubuntu quarantine")
    if {path.relative_to(stage).as_posix() for path in stage.rglob("*")} != {*ARTIFACTS, str(Path(SENDER).parent)}:
        raise ValueError("Ubuntu quarantine has unexpected members")
    result = {key: _read(stage / key, expected=item["sha256"])[1] for key, item in ARTIFACTS.items()}
    if any(len(raw) != ARTIFACTS[key]["size_bytes"] for key, raw in result.items()):
        raise ValueError("Ubuntu quarantine file sizes differ")
    return result


def _retirements(previous, state):
    return {previous["pid"]} | ({state["rollback_candidate"]["pid"]} if state.get("rollback_candidate") else set())


def _transaction_binding(reference, approval, plan, service):
    binding = {"plan_sha256": reference[1], "approval_sha256": approval[1]}
    if "startup_observer" in plan:
        unit_binding = getattr(service, "unit_binding", None)
        if not callable(unit_binding):
            raise ValueError("Ubuntu startup observer requires a separately approved unit adapter")
        scope = unit_binding()
        if set(scope) != {"unit_plan_sha256", "unit_approval_sha256"} or not all(map(_pin, scope.values())):
            raise ValueError("Ubuntu startup observer unit adapter has no exact plan and approval")
        binding.update(scope)
    if "observed_baseline" in plan:
        reference_binding = getattr(service, "reference_binding", None)
        if not callable(reference_binding):
            raise ValueError("Ubuntu observed baseline requires a separately approved scoped reference adapter")
        scope = reference_binding()
        if set(scope) != {"observer_reference_approval_sha256"} or not _pin(scope["observer_reference_approval_sha256"]):
            raise ValueError("Ubuntu observed baseline reference adapter has no exact approval")
        binding.update(scope)
    return binding


class _Operation:
    def __init__(self, plan, preflight, binding, service):
        self.plan, self.preflight, self.binding, self.service = plan, preflight, binding, service
        self.system = plan["system"]
        self.observer = plan.get("startup_observer")
        self.reference_change = plan.get("observer_reference")
        self.candidate_system = dict(self.system, unit_sha256=self.observer["unit_sha256"]) if self.observer else self.system
        self.previous = plan["previous_process"]
        self.directory = Path(plan["operation_directory"])
        self.state_path = self.directory / "state.json"
        self.backup = self.directory / "previous-plugin.py"
        self.journal = Path(plan["journal"]["path"])
        self.plugin = self.journal.with_name("__init__.py")
        self.worker = Path(plan["worker_path"])
        self.new_pin = ARTIFACTS[SENDER]["sha256"]
        self.baseline = JournalSnapshot(**plan["journal"])

    def state(self):
        if not os.path.lexists(self.state_path):
            return self.binding
        value = _document(_read(self.state_path)[1])
        if any(value.get(key) != pin for key, pin in self.binding.items()):
            raise ValueError("Ubuntu operation belongs to another exact plan or approval")
        return value

    def advance(self, state, phase, **fields):
        value = {**state, **fields, "phase": phase}
        _file(self.state_path, json.dumps(value, sort_keys=True).encode(),
              replace="phase" in state, accept_matching=False)
        return value

    def select_observer_reference(self, state, *, reconcile, baseline=False):
        if baseline:
            proof = self.service.restore_observer_reference(reconcile=reconcile)
            approval = state["selector_restore_approval_sha256"]
            predecessor = state["rollback_reference_predecessor_identity"]
        else:
            proof = self.service.switch_observer_reference(reconcile=reconcile)
            approval = self.binding["observer_reference_approval_sha256"]
            predecessor = self.reference_change["predecessor_file_identity"]
        direction = "baseline" if baseline else "candidate"
        selected = proof.get("selected_file_identity")
        if (proof.get("transition_approval_sha256") != approval
                or proof.get("selected_reference_sha256") != self.reference_change[direction][1]
                or not _file_identity(selected) or selected == predecessor):
            raise ValueError("Ubuntu stopped observer reference has no exact transition proof")
        phase = "observer_reference_restored" if baseline else "observer_reference_applied"
        return self.advance(state, phase, selected_reference_identity=selected)

    def observe(self):
        value = self.service.observe()
        if (value["system"] != self.expected_system() or value["job_pending"] is not False
                or value["exclusive_writer"] is not True or type(value["restart_count"]) is not int
                or value["restart_count"] < 0):
            raise ValueError("Ubuntu service observation is ambiguous or has another writer")
        return value

    def expected_system(self):
        return self.candidate_system if self.observer and self.state().get("unit_applied") is True else self.system

    def quiet_startup(self):
        if _ready(self.service.startup_preflight(), self.system, fresh=True) != self.preflight:
            raise ValueError("Ubuntu installed-version startup preflight changed")

    def files(self):
        config, _ = _read(self.journal.with_name("gateway.json"), expected=self.plan["config_sha256"])
        manifest, _ = _read(self.journal.with_name("plugin.yaml"), mode=None, expected=self.plan["manifest_sha256"])
        if config["identity"] != self.plan["config_identity"] or manifest["identity"] != self.plan["manifest_identity"]:
            raise ValueError("Ubuntu config or plugin manifest changed identity")
        _read(Path(self.plan["old_public_worker"]), expected=OLD_PUBLIC)
        _read(Path(self.plan["closed_worker"]), expected=CLOSED)

    def old_plugin(self):
        identity, raw = _read(self.plugin, expected=OLD_PLUGIN)
        if identity["identity"] != self.plan["previous_plugin_identity"]:
            raise ValueError("original Ubuntu plugin file identity changed")
        return raw

    def stopped(self, retired):
        first = self.observe()
        if (first["state"] != "stopped" or first["process"] is not None or first["cgroup_empty"] is not True
                or first["restart_requested"] is not False
                or not retired <= set(first["retired_pids"])):
            raise ValueError("Ubuntu stop outcome unknown: original writers must be retired and cgroup empty")
        require_stopped_journal(self.baseline, self.journal)
        self.quiet_startup()
        self.files()
        if self.observe() != first:
            raise ValueError("Ubuntu service changed during stopped journal checks")
        return first

    def idle_running(self, observed):
        if (observed["state"] != "running" or observed["cgroup_empty"] is not False
                or type(observed["active_agents"]) is not int
                or observed["active_agents"] != 0 or observed["restart_requested"] is not False
                or any(self.baseline.counts.values()) or snapshot_journal(self.journal) != self.baseline):
            raise ValueError("Ubuntu active state or original journal has new or pending work")
        self.quiet_startup()
        self.files()
        if self.observe() != observed:
            raise ValueError("Ubuntu service changed during quiescence checks")

    def installed(self, plugin_pin):
        worker = None
        if plugin_pin == self.new_pin or os.path.lexists(self.worker):
            worker = _read(self.worker, expected=ARTIFACTS[WORKER]["sha256"])[0]
        return {"plugin": _read(self.plugin, expected=plugin_pin)[0], "worker": worker}

    def publish(self, staged, retired):
        observed, _ = _read(self.plugin)
        if observed["sha256"] == OLD_PLUGIN:
            self.old_plugin()
        elif observed["sha256"] != self.new_pin:
            raise ValueError("unrecognized Ubuntu plugin during publication")
        _owner_directory(self.worker.parent.parent)
        if not os.path.lexists(self.worker.parent):
            self.worker.parent.mkdir(mode=0o700)
            _sync(self.worker.parent.parent, directory=True)
        _plain(self.worker.parent, directory=True, private=True)
        if not os.path.lexists(self.worker):
            _file(self.worker, staged[WORKER], accept_matching=False)
        _read(self.worker, expected=ARTIFACTS[WORKER]["sha256"])
        self.stopped(retired)
        if observed["sha256"] == OLD_PLUGIN:
            self.old_plugin()
            _file(self.plugin, staged[SENDER], replace=True)
        return self.installed(self.new_pin)

    def check_start(self, plugin_pin, retired, installed):
        if self.stopped(retired)["source_cache_safe"] is not True or self.installed(plugin_pin) != installed:
            raise ValueError("Ubuntu plugin load source or published files are not exact")

    def handoff(self, state, purpose, plugin_pin, nonce):
        grant = self.binding["approval_sha256"] if purpose == "candidate" else state["rollback_approval_sha256"]
        return {"nonce": nonce, "purpose": purpose, "service": UNIT, "plugin_sha256": plugin_pin,
                "plan_sha256": self.binding["plan_sha256"], "approval_sha256": grant}

    def start(self, state, purpose, plugin_pin, installed):
        handoff = self.handoff(state, purpose, plugin_pin, token_hex(32))
        state = self.advance(state, f"{purpose}_start_intent", installed=installed, start_handoff=handoff)
        self.service.start(UNIT, plugin_pin, handoff=dict(handoff))
        return state

    def start_receipt(self, state, plugin_pin, process):
        purpose = "candidate" if plugin_pin == self.new_pin else "rollback"
        handoff = state.get("start_handoff")
        message = "Ubuntu start outcome unknown: no exact backend handoff receipt"
        if (not isinstance(handoff, dict) or not _pin(handoff.get("nonce"))
                or handoff != self.handoff(state, purpose, plugin_pin, handoff["nonce"])):
            raise ValueError(message)
        receipt = self.service.read_start_receipt(dict(handoff))
        if (not isinstance(receipt, dict) or set(receipt) != {"handoff", "process", "job_id"}
                or receipt["handoff"] != handoff or receipt["process"] != process
                or not isinstance(receipt["job_id"], str)
                or re.fullmatch(r"/org/freedesktop/systemd1/job/[1-9][0-9]*", receipt["job_id"]) is None):
            raise ValueError(message)
        proof_pin = _digest(json.dumps(receipt, sort_keys=True, separators=(",", ":")).encode())
        retained = state.get("receipt")
        if retained is not None and retained.get("start_receipt_sha256") != proof_pin:
            raise ValueError("Ubuntu backend handoff differs from the settled start receipt")
        return receipt["job_id"], proof_pin

    def running(self, expected_pin, retired, *, ready=True):
        witness = self.observe()
        process = witness["process"]
        if (witness["state"] != "running" or witness["cgroup_empty"] is not False
                or not _process(process) or process["pid"] in retired
                or not retired <= set(witness["retired_pids"]) or witness["restart_count"] != 0
                or process["invocation_sha256"] == self.previous["invocation_sha256"]
                or process["start_time"] <= self.previous["start_time"]):
            raise ValueError("Ubuntu start outcome unknown: no exact new running instance")
        if ready and (witness["source_cache_safe"] is not True or witness["loaded_plugin_sha256"] != expected_pin
                      or witness["heartbeat"] != {"connected": True, "fresh": True,
                                                  "pid": process["pid"], "start_time": process["start_time"]}):
            raise ValueError("Ubuntu running writer has no exact plugin and fresh Feishu heartbeat")
        return witness

    def finish(self, state, plugin_pin, retired):
        witness = self.running(plugin_pin, retired)
        job, proof_pin = self.start_receipt(state, plugin_pin, witness["process"])
        original = plugin_pin != self.new_pin
        if self.reference_change:
            if original:
                self.service.verify_observer_reference(baseline=True)
                load_identity = self.service.require_observer_load(witness["process"], baseline=True)
            else:
                self.service.verify_observer_reference()
                load_identity = self.service.require_observer_load(witness["process"])
            if not _load_identity(load_identity):
                raise ValueError("Ubuntu observed writer has no exact in-process load receipt")
        candidate = state.get("rollback_candidate")
        if candidate is not None and (witness["process"]["invocation_sha256"] == candidate["invocation_sha256"]
                                      or witness["process"]["start_time"] <= candidate["start_time"]):
            raise ValueError("Ubuntu rollback has no distinct restored service invocation")
        if self.installed(plugin_pin) != state["installed"]:
            raise ValueError("Ubuntu published file identity changed")
        self.files()
        observed = snapshot_journal(self.journal)
        if ((observed.path, observed.device, observed.inode) != (self.baseline.path, self.baseline.device, self.baseline.inode)
                or self.observe() != witness):
            raise ValueError("Ubuntu writer or private journal changed during settlement")
        if state.get("receipt") is not None:
            if (witness["process"] != state["settled_process"]
                    or self.reference_change and load_identity != state["receipt"].get("load_identity")):
                raise ValueError("Ubuntu original start is settled but that writer is no longer active")
            return state["receipt"]
        instance = {key: witness["process"][key] for key in ("pid", "invocation_sha256")}
        receipt = {**self.binding, "active_process": instance, "plugin_sha256": plugin_pin,
                   "start_receipt_sha256": proof_pin, "start_job_id": job,
                   "journal_after_sha256": observed.contents_sha256, "journal_pending": observed.counts}
        if self.observer:
            receipt["unit_sha256"] = witness["system"]["unit_sha256"]
        if self.reference_change:
            direction = "baseline" if original else "candidate"
            startup_grant = (_observed_predecessor(self.plan)["startup_observer"]["approval_sha256"]
                             if original else self.reference_change["candidate_approval_sha256"])
            receipt.update(unit_sha256=self.system["unit_sha256"], load_identity=load_identity,
                           observed_baseline_sha256=self.plan["observed_baseline"][1],
                           selected_reference_sha256=self.reference_change[direction][1],
                           selected_reference_identity=state["selected_reference_identity"],
                           startup_approval_sha256=startup_grant)
            if original:
                receipt.update(schema="hermes-e3-ubuntu-observed-candidate-rollback-local-v1", status="rolled_back_local",
                               rollback_approval_sha256=state["rollback_approval_sha256"],
                               selector_restore_approval_sha256=state["selector_restore_approval_sha256"],
                               candidate_process=state["rollback_candidate"], **state["rollback_candidate_start"])
            else:
                receipt.update(schema="hermes-e3-ubuntu-observed-candidate-forward-local-v1", status="forward_only")
        elif plugin_pin == self.new_pin:
            receipt.update(schema="hermes-e3-ubuntu-sender-deployment-v1", authorized=True, node="ubuntu", service=UNIT,
                           journal_directory=str(self.journal.parent),
                           previous_process={key: self.previous[key] for key in instance},
                           field_plan_sha256=self.plan["field_plan_sha256"],
                           activation_plan_sha256=self.plan["activation_plan_sha256"])
        else:
            receipt.update(status="rolled_back", rollback_approval_sha256=state["rollback_approval_sha256"])
        self.advance(state, "active" if plugin_pin == self.new_pin else "rolled_back",
                     receipt=receipt, settled_process=witness["process"])
        return receipt

    def begin_reference_rollback(self, state, rollback_approval):
        observed = self.running(self.new_pin, {self.previous["pid"]})
        process = observed["process"]
        job, proof_pin = self.start_receipt(state, self.new_pin, process)
        self.service.verify_observer_reference()
        identity = self.service.require_observer_load(process)
        if (process != state["settled_process"] or identity != state["receipt"]["load_identity"]
                or self.installed(self.new_pin) != state["installed"]):
            raise ValueError("Ubuntu rollback target differs from the observed candidate installation")
        selector_pin = self.service.require_reference_restore()
        start = {"candidate_start_job_id": job, "candidate_start_receipt_sha256": proof_pin}
        self.require_reference_rollback_approval(rollback_approval, process, start, selector_pin)
        self.idle_running(observed)
        state = self.advance(state, "rollback_stop_intent", rollback_approval_sha256=rollback_approval[1],
                             rollback_candidate=process, rollback_candidate_start=start,
                             rollback_target=state["installed"]["plugin"], receipt=None,
                             activation_receipt=state["receipt"], selector_restore_approval_sha256=selector_pin,
                             rollback_reference_predecessor_identity=state["selected_reference_identity"])
        self.service.stop(UNIT, process)
        return state

    def require_reference_rollback_approval(self, approval, process, start, selector_pin):
        _grant(approval, {"operation": "rollback_e3_ubuntu_sender", "plan_sha256": self.binding["plan_sha256"],
                          "activation_approval_sha256": self.binding["approval_sha256"], "candidate_process": process,
                          "selector_restore_approval_sha256": selector_pin, **start})

    def restore_plugin(self, state, backup, retired):
        self.stopped(retired)
        observed, _ = _read(self.plugin)
        if observed == state["rollback_target"] and observed["sha256"] != OLD_PLUGIN:
            _file(self.plugin, backup, replace=True)
        elif observed["sha256"] != OLD_PLUGIN:
            raise ValueError("unrecognized Ubuntu plugin during rollback")
        return self.installed(OLD_PLUGIN)

    def reconcile_reference_rollback_plugin(self, state, retired):
        self.stopped(retired)
        try:
            installed = self.installed(OLD_PLUGIN)
        except (OSError, ValueError) as error:
            raise ValueError("Ubuntu plugin restoration outcome unknown; refusing to repeat replacement") from error
        if (installed["plugin"]["identity"] == state["rollback_target"]["identity"]
                or installed["worker"] != state["installed"]["worker"]):
            raise ValueError("Ubuntu restored plugin or preserved worker identity differs from the rollback scope")
        return self.advance(state, "observer_plugin_restored", installed=installed)

    def begin_rollback(self, state, approval_pin):
        phase = state["phase"]
        retired = {self.previous["pid"]}
        if phase in {"stop_intent", "publish_intent"}:
            self.stopped(retired)
            plugin, _ = _read(self.plugin)
            if plugin["sha256"] == OLD_PLUGIN:
                self.old_plugin()
            elif phase != "publish_intent" or plugin["sha256"] != self.new_pin:
                raise ValueError("Ubuntu rollback has no recognized published plugin")
            return self.advance(state, "rollback_restore_intent", rollback_target=plugin,
                                rollback_approval_sha256=approval_pin)

        installed = self.installed(self.new_pin)
        if installed != state["installed"]:
            raise ValueError("Ubuntu rollback target differs from the original installed files")
        fields = {"receipt": None, "activation_receipt": state.get("receipt"),
                  "rollback_approval_sha256": approval_pin, "rollback_target": installed["plugin"]}
        observed = self.observe()
        if observed["state"] == "stopped":
            candidate = state.get("settled_process")
            if self.observer and phase == "candidate_start_intent" and candidate is None:
                raise ValueError("Ubuntu candidate start outcome must be proved before restoring the original unit")
            if candidate is not None:
                retired.add(candidate["pid"])
            if observed["restart_count"] != 0:
                raise ValueError("Ubuntu rollback cannot reconcile an automatic restart")
            self.stopped(retired)
            restore_phase = "unit_restore_intent" if state.get("unit_applied") else "rollback_restore_intent"
            if state.get("unit_applied"):
                fields["unit_rollback_approval_sha256"] = self.service.require_unit_rollback(candidate)
            return self.advance(state, restore_phase, rollback_candidate=candidate, **fields)

        candidate = self.running(self.new_pin, retired, ready=False)
        process = candidate["process"]
        self.start_receipt(state, self.new_pin, process)
        if phase == "active" and process != state["settled_process"]:
            raise ValueError("Ubuntu rollback refuses a different candidate instance")
        if state.get("unit_applied"):
            fields["unit_rollback_approval_sha256"] = self.service.require_unit_rollback(process)
        self.idle_running(candidate)
        state = self.advance(state, "rollback_stop_intent", rollback_candidate=process, **fields)
        self.service.stop(UNIT, process)
        return state


def activate_ubuntu(reference, *, approval, service):
    """Apply one activated-plan transaction using the bound authenticated service adapter.

    `observe` checks the unit and writer, `startup_preflight` reads all served
    profiles, and `stop`/`start` recheck the scoped unit and supplied process or
    on-disk plugin before calling the service manager. The trusted adapter must
    durably retain the exact `start(..., handoff=...)` manager job and the
    process it caused. `read_start_receipt(handoff)` only reads that proof. An
    independently observed running process cannot establish job ownership.
    """
    return _activate_ubuntu(reference, approval, service, observed_forward=False)


def _activate_observed_forward(reference, *, approval, service):
    return _activate_ubuntu(reference, approval, service, observed_forward=True)


def _activate_ubuntu(reference, approval, service, *, observed_forward):
    plan, preflight = _plan(reference, approval)
    if ("observed_baseline" in plan) != observed_forward:
        raise ValueError("Ubuntu same-unit observed activation requires verified rollback integration")
    staged = _staged()
    binding = _transaction_binding(reference, approval, plan, service)
    operation = _Operation(plan, preflight, binding, service)
    retired = {operation.previous["pid"]}
    with _lock(operation.directory, create=True):
        state = operation.state()
        if operation.observer:
            service.require_unit_activation()
        if "phase" not in state:
            if operation.reference_change:
                service.require_reference_activation()
            observed = operation.observe()
            if (observed["process"] != operation.previous or observed["loaded_plugin_sha256"] != OLD_PLUGIN
                    or observed["heartbeat"] != {"connected": True, "fresh": True, "pid": operation.previous["pid"],
                                               "start_time": operation.previous["start_time"]}):
                raise ValueError("current Ubuntu writer differs from the authorized predecessor")
            operation.idle_running(observed)
            original = operation.old_plugin()
            if os.path.lexists(operation.worker):
                _read(operation.worker, expected=ARTIFACTS[WORKER]["sha256"])
            if not os.path.lexists(operation.backup):
                _file(operation.backup, original, accept_matching=False)
            _read(operation.backup, expected=OLD_PLUGIN)
            state = operation.advance(state, "stop_intent")
            service.stop(UNIT, operation.previous)
        if state["phase"] == "stop_intent":
            operation.stopped(retired)
            state = operation.advance(state, "publish_intent")
        if state["phase"] == "publish_intent":
            operation.stopped(retired)
            _read(operation.backup, expected=OLD_PLUGIN)
            installed = operation.publish(staged, retired)
            if operation.observer:
                state = operation.advance(state, "unit_apply_intent", installed=installed)
            elif operation.reference_change:
                state = operation.advance(state, "observer_reference_intent", installed=installed)
                state = operation.select_observer_reference(state, reconcile=False)
        if state["phase"] == "observer_reference_intent":
            state = operation.select_observer_reference(state, reconcile=True)
        if state["phase"] == "unit_apply_intent":
            if operation.installed(operation.new_pin) != state["installed"]:
                raise ValueError("Ubuntu published files changed before the observer unit transition")
            if service.apply_unit() != operation.candidate_system["unit_sha256"]:
                raise ValueError("Ubuntu candidate unit change has no exact loaded proof")
            state = operation.advance(state, "unit_applied", unit_applied=True)
        if state["phase"] in {"publish_intent", "unit_applied", "observer_reference_applied"}:
            installed = state["installed"] if operation.observer or operation.reference_change else installed
            if operation.reference_change:
                service.verify_observer_reference()
            operation.check_start(operation.new_pin, retired, installed)
            state = operation.start(state, "candidate", operation.new_pin, installed)
        if state["phase"] not in {"candidate_start_intent", "active"}:
            raise ValueError("Ubuntu activation has no remaining authorized start")
        return operation.finish(state, operation.new_pin, retired)


def rollback_ubuntu(reference, *, approval, rollback_approval, service):
    """Restore only the archived predecessor plugin, with separate rollback approval."""
    plan, preflight = _plan(reference, approval)
    if "observed_baseline" in plan:
        raise ValueError("Ubuntu same-unit observed rollback integration is unavailable")
    binding = _transaction_binding(reference, approval, plan, service)
    _grant(rollback_approval, {"operation": "rollback_e3_ubuntu_sender", "plan_sha256": reference[1],
                               "activation_approval_sha256": approval[1]})
    operation = _Operation(plan, preflight, binding, service)
    with _lock(operation.directory, create=False):
        state = operation.state()
        _, backup = _read(operation.backup, expected=OLD_PLUGIN)
        rollback_pin = rollback_approval[1]
        if state.get("phase") == "unit_apply_intent":
            raise ValueError("Ubuntu observer unit application must be reconciled before rollback")
        if state.get("phase") in {"stop_intent", "publish_intent", "unit_applied", "candidate_start_intent", "active"}:
            state = operation.begin_rollback(state, rollback_pin)
        if state.get("rollback_approval_sha256") != rollback_pin:
            raise ValueError("Ubuntu rollback does not match its retained separate approval")
        if state.get("unit_applied") and service.require_unit_rollback(state.get("rollback_candidate")) != state.get(
                "unit_rollback_approval_sha256"):
            raise ValueError("Ubuntu unit restoration does not match its retained separate approval")
        retired = _retirements(operation.previous, state)
        if state["phase"] == "rollback_stop_intent":
            operation.stopped(retired)
            restore_phase = "unit_restore_intent" if state.get("unit_applied") else "rollback_restore_intent"
            state = operation.advance(state, restore_phase)
        if state["phase"] == "unit_restore_intent":
            if service.restore_unit(state.get("rollback_candidate")) != operation.system["unit_sha256"]:
                raise ValueError("Ubuntu original unit restoration has no exact loaded proof")
            state = operation.advance(state, "rollback_restore_intent", unit_applied=False)
        if state["phase"] == "rollback_restore_intent":
            installed = operation.restore_plugin(state, backup, retired)
            operation.check_start(OLD_PLUGIN, retired, installed)
            state = operation.start(state, "rollback", OLD_PLUGIN, installed)
        if state["phase"] not in {"rollback_start_intent", "rolled_back"}:
            raise ValueError("Ubuntu rollback has no remaining authorized start")
        return operation.finish(state, OLD_PLUGIN, retired)


def _rollback_observed_local(reference, *, approval, rollback_approval, service):
    plan, preflight = _plan(reference, approval)
    if "observed_baseline" not in plan:
        raise ValueError("Ubuntu local same-unit rollback requires an observed baseline plan")
    binding = _transaction_binding(reference, approval, plan, service)
    operation = _Operation(plan, preflight, binding, service)
    with _lock(operation.directory, create=False):
        state = operation.state()
        _, backup = _read(operation.backup, expected=OLD_PLUGIN)
        if state.get("phase") == "active":
            state = operation.begin_reference_rollback(state, rollback_approval)
        if state.get("phase") not in {"rollback_stop_intent", "observer_restore_intent", "observer_reference_restored",
                                      "observer_plugin_restore_intent", "observer_plugin_restored", "rollback_start_intent",
                                      "rolled_back"}:
            raise ValueError("Ubuntu same-unit rollback requires a settled candidate and exact start proof")
        selector_pin = service.require_reference_restore()
        if (state.get("rollback_approval_sha256") != rollback_approval[1]
                or state.get("selector_restore_approval_sha256") != selector_pin):
            raise ValueError("Ubuntu rollback and selector restoration need their original exact approvals")
        operation.require_reference_rollback_approval(rollback_approval, state["rollback_candidate"],
                                                      state["rollback_candidate_start"], selector_pin)
        retired = _retirements(operation.previous, state)
        if state["phase"] == "rollback_stop_intent":
            operation.stopped(retired)
            if operation.installed(operation.new_pin) != state["installed"]:
                raise ValueError("Ubuntu candidate files changed before the stopped reference restoration")
            state = operation.advance(state, "observer_restore_intent")
            state = operation.select_observer_reference(state, reconcile=False, baseline=True)
        if state["phase"] == "observer_restore_intent":
            state = operation.select_observer_reference(state, reconcile=True, baseline=True)
        if state["phase"] == "observer_reference_restored":
            operation.stopped(retired)
            service.verify_observer_reference(baseline=True)
            if operation.installed(operation.new_pin) != state["installed"]:
                raise ValueError("Ubuntu original plugin restoration target differs from the candidate installation")
            state = operation.advance(state, "observer_plugin_restore_intent")
            _file(operation.plugin, backup, replace=True)
        if state["phase"] == "observer_plugin_restore_intent":
            service.verify_observer_reference(baseline=True)
            state = operation.reconcile_reference_rollback_plugin(state, retired)
        if state["phase"] == "observer_plugin_restored":
            service.verify_observer_reference(baseline=True)
            installed = state["installed"]
            operation.check_start(OLD_PLUGIN, retired, installed)
            state = operation.start(state, "rollback", OLD_PLUGIN, installed)
        return operation.finish(state, OLD_PLUGIN, retired)
