"""Operate one original E3 window under the settled controller's switch lock."""

from contextlib import contextmanager
from dataclasses import asdict
from datetime import UTC, datetime
import json
from pathlib import Path
import re
import subprocess
from time import time_ns

from activate_controller import _fresh
from field_admission import _canonical, _sha, load_prepared
from field_native_start import _require_current_sender, _sender_inputs
from field_resident_cutover import _Cutover, _plan, _read
from field_resident_operator import (
    ResidentController, _local_owner, _original_go, _sha256, resume_resident_window, start_resident_window,
)
from field_rollback_compatibility import _original_scope
from prepare_activation import SERVICE, _pinned, _plain


def _receipt(path):
    _plain(path, private=True)
    raw = path.read_bytes()
    record = json.loads(raw)
    if not isinstance(record, dict) or raw != json.dumps(record, sort_keys=True).encode():
        raise ValueError("invalid retained controller cutover receipt")
    return record


def _settled(switch, plan_pin, approval_pin):
    started = _receipt(switch.started)
    settled = _receipt(switch.settled)
    observed = started.get("before_observed_at_ns")
    if (started.keys() != {"plan_sha256", "approval_sha256", "before_file", "before_sha256", "before_observed_at_ns"}
            or started["plan_sha256"] != plan_pin or started["approval_sha256"] != approval_pin
            or type(observed) is not int or not 0 < observed < time_ns()
            or _receipt(switch.candidate_started) != started):
        raise ValueError("retained candidate attempt differs from the approved cutover")

    status = settled.get("history")
    legacy_pin = settled.get("legacy_receipt_sha256")
    final_name, final_pin = settled.get("final_file"), settled.get("final_sha256")
    if (settled != dict(started, state="activated", history=status, final_file=final_name,
                        final_sha256=final_pin, legacy_receipt_sha256=legacy_pin)
            or (status, legacy_pin) != ("unchanged", None)
            and (status != "exact_original_completion" or switch.plan["legacy_identity"] is None
                 or not _sha256(legacy_pin))):
        raise ValueError("the approved controller cutover has no activated settlement")

    for name, pin in ((started["before_file"], started["before_sha256"]), (final_name, final_pin)):
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_-]+\.sqlite", name) or not _sha256(pin):
            raise ValueError("invalid retained controller cutover snapshot")
        _read((switch.store.snapshots / name, pin))


def _candidate(switch):
    _read(switch.plan["config"])
    target = switch.target("candidate")
    _plain(switch.live, private=True)
    if (target.release == switch.plan["targets"]["predecessor"]["release"]
            or switch.live.read_bytes() != target.plist
            or switch.supervisor.read(switch.service) != list(target.command)):
        raise ValueError("the installed controller is outside the approved activated candidate")
    switch.store.check()
    return target


def _bound_owner(bridge, resident, target, identity):
    package = target.package.parent
    if (type(resident) is not ResidentController or resident.release != target.release
            or resident.package != str(package) or resident.database != identity["path"]
            or (resident.database_device, resident.database_inode) != (identity["device"], identity["inode"])
            or resident.policy_sha256 != _sha(_canonical(target.policy))):
        raise ValueError("resident owner binding differs from the approved activated candidate")
    _pinned(package / SERVICE, resident.service_sha256, private=True)
    _pinned(package / "private_field_admission.py", resident.admission_sha256, private=True)
    _local_owner(bridge, resident)


@contextmanager
def _active_route(scratch, plan_sha256, label, *, cutover_plan, approval, supervisor, bridge, resident, original_go,
                  read_runtime):
    try:
        plan, live = _plan(cutover_plan, approval)
        switch = _Cutover(plan, live, cutover_plan[1], supervisor, None, None, None)
        if not callable(read_runtime):
            raise ValueError("resident operator requires a fresh authenticated readback")
    except (AttributeError, KeyError, OSError, TypeError) as error:
        raise ValueError("invalid approved resident controller cutover") from error

    with switch.exclusive():
        try:
            if _plan(cutover_plan, approval) != (plan, live):
                raise ValueError("approved controller cutover changed before locking")
            field, _ = load_prepared(Path(scratch), plan_sha256)
            if label not in {"A", "B"}:
                raise ValueError("unknown original resident field window")
            window, = (item for item in field["windows"] if item["id"] == label)
            _original_go(window, original_go)
            if _original_scope(plan["field_scope"]) != (
                plan_sha256, {window["mission"]: window["id"] for window in field["windows"]},
            ):
                raise ValueError("controller cutover was approved for a different original field pair")
            _settled(switch, cutover_plan[1], approval[1])
            target = _candidate(switch)
            identity = switch.store.identity
            _bound_owner(bridge, resident, target, identity)
        except (AttributeError, ImportError, KeyError, OSError, TypeError) as error:
            raise ValueError("the approved resident settlement or candidate admission API is unavailable") from error

        expected = {"controller_authenticated": True, "release": target.release,
                    "resident_controller": asdict(resident), "database_identity": identity,
                    "policy_sha256": target.policy_sha256, "default_template_sha256": target.template_sha256,
                    "controller_roster_sha256": plan["config"][1]}

        def observe():
            if _candidate(switch) != target:
                raise ValueError("activated resident candidate changed during the field operation")
            actual = _fresh(read_runtime)
            if (actual.get("controller_authenticated") is not True
                    or any(actual.get(key) != value for key, value in expected.items())
                    or _candidate(switch) != target):
                raise ValueError("fresh readback differs from the approved activated candidate")
            if label == "B":
                windows = actual.get("windows")
                prior = windows.get("A") if isinstance(windows, dict) else None
                if not isinstance(prior, dict) or prior.get("replied") is not True:
                    raise ValueError("field window B requires the authenticated original reply for window A")
            return actual

        observe()
        yield observe, window


def _bound_sender(scratch, plan_sha256, label, window, bridge, activation_plan, sender_deployment, *, read_only):
    from field_sender_operator import bind_sender

    sender = _sender_inputs(sender_deployment, plan_sha256, activation_plan[1])
    active = bridge.field_windows.get(window["mission"])
    if active is None or active.get("sender_deployment_sha256") != sender["deployment_sha256"]:
        raise ValueError("sealed sender deployment differs from the enrolled resident route")
    options = dict(activation_plan=activation_plan, sender_deployment=sender_deployment,
                   require_sender_fence=not read_only, run=subprocess.run)
    read_original_ack = bind_sender(scratch, plan_sha256, label, read_only=True, **options)
    project_prepared = None if read_only else bind_sender(scratch, plan_sha256, label, **options)
    return sender, project_prepared, read_original_ack


def start_activated_resident_window(scratch, plan_sha256, label, *, cutover_plan, approval, supervisor=None, bridge, resident,
                                    original_go, read_runtime, activation_plan, sender_deployment,
                                    resident_transition=None):
    """Use the original GO with the enrolled, lock-controlled Ubuntu sender.

    The trusted readback combines the authenticated resident observation and
    the independently observed Mac and Ubuntu readiness required by admission.
    """
    with _active_route(scratch, plan_sha256, label, cutover_plan=cutover_plan, approval=approval, supervisor=supervisor,
                       bridge=bridge, resident=resident, original_go=original_go, read_runtime=read_runtime) as route:
        observed, window = route
        sender, project_prepared, read_original_ack = _bound_sender(
            scratch, plan_sha256, label, window, bridge, activation_plan, sender_deployment, read_only=False,
        )

        def read_bound_runtime():
            started = datetime.now(UTC)
            runtime = observed()
            _require_current_sender(runtime.get("ubuntu_sender"), sender, started, datetime.now(UTC))
            return runtime

        return start_resident_window(scratch, plan_sha256, label, bridge=bridge, resident=resident,
                                     original_go=original_go, read_runtime=read_bound_runtime, sender=sender,
                                     project_prepared=project_prepared, read_original_ack=read_original_ack,
                                     resident_transition=resident_transition)


def resume_activated_resident_window(scratch, plan_sha256, label, *, cutover_plan, approval, supervisor=None, bridge, resident,
                                     original_go, read_runtime, activation_plan, sender_deployment, resident_transition=None):
    """Resolve the persisted arm through the original ACK under the same switch lock."""
    with _active_route(scratch, plan_sha256, label, cutover_plan=cutover_plan, approval=approval, supervisor=supervisor,
                       bridge=bridge, resident=resident, original_go=original_go, read_runtime=read_runtime) as route:
        observed, window = route
        _, _, read_original_ack = _bound_sender(
            scratch, plan_sha256, label, window, bridge, activation_plan, sender_deployment, read_only=True,
        )
        return resume_resident_window(scratch, plan_sha256, label, bridge=bridge, resident=resident,
                                      original_go=original_go, read_runtime=observed, read_original_ack=read_original_ack,
                                      resident_transition=resident_transition)
