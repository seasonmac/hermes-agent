"""Exercise the observation-only Ubuntu bootstrap with isolated runtime substitutes."""

from contextlib import closing
from datetime import UTC, datetime, timedelta
from hashlib import sha256
import json
import os
from pathlib import Path
import socket
import sqlite3
from subprocess import CompletedProcess
from time import monotonic_ns
from types import SimpleNamespace

import pytest

from gateway import drain_control
from test_field_ubuntu_activation import _seal, site
from test_field_ubuntu_maintenance_operator import _SCHEMA, _seal_sender_fence
from test_field_ubuntu_rollout import journal
from test_field_ubuntu_start_job import IDLE, JOB, Manager, UNIT


_STOP = ["/usr/bin/systemctl", "--user", "--job-mode=fail", "stop", UNIT]
_RELOAD = ["/usr/bin/systemctl", "--user", "daemon-reload"]


def _sha(raw):
    return sha256(raw).hexdigest()


@pytest.fixture
def bootstrap(site, monkeypatch):
    from field_sender_startup_observer import _SCHEMA as observer_schema
    from field_sender_startup_package import SOURCE_MEMBERS, build_startup_package
    from field_ubuntu_systemd import _unit_digest
    from field_ubuntu_unit_transition import DROP_IN, SCHEMA as unit_schema

    original = json.loads(site.reference[0].read_bytes())
    system, previous = original["system"], original["previous_process"]
    observed_process = {"pid": 102, "invocation_sha256": _sha(b"b" * 32), "start_time": 20}
    candidate_process = {"pid": 103, "invocation_sha256": _sha(b"c" * 32), "start_time": 30}
    folder = site.reference[0].parent
    area = folder.parent
    op_directory = site.operation.parent / ".e3-ubuntu-observer-baseline-20261124"
    home = Path(system["profile"])
    marker = drain_control.drain_request_path(home)
    monkeypatch.setattr(drain_control, "current_instantiation_epoch", lambda: "fixture:1")
    for profile in map(Path, system["profiles"]):
        profile.mkdir(parents=True, exist_ok=True)
        profile.chmod(0o700)
        with closing(sqlite3.connect(profile / "state.db")) as db, db:
            db.executescript(_SCHEMA)

    lexical = area / "python3"
    resolved = Path(system["python"]).resolve(strict=True)
    lexical.symlink_to(resolved)
    system.update(python=str(lexical), hostname=socket.gethostname())
    fragment = area / UNIT
    fragment.write_bytes(b"[Service]\nExecStart=/installed/hermes gateway run\n")
    drop_in = area / (UNIT + ".d") / DROP_IN
    selection = folder / "baseline-selection"
    sources = Path(__file__).parent
    source_pins = {member: _sha((sources / member).read_bytes()) for member in SOURCE_MEMBERS}
    package = build_startup_package(area / "baseline-package", sources=sources, source_pins=source_pins,
                                    runtime_repo=Path.cwd(), python=lexical, approval_reference=selection,
                                    owner_uid=os.geteuid())
    command = " ".join(package.launch_argv)
    body = f"[Service]\nExecStart=\nExecStart={command}\nRestart=no\n".encode()
    before = {"ActiveState": "inactive", "SubState": "dead", "MainPID": "0", "InvocationID": "", "Job": "",
              "ControlGroup": "", "NRestarts": "0", "FragmentPath": str(fragment), "DropInPaths": "",
              "ExecStart": "{ path=/installed/hermes ; argv[]=/installed/hermes gateway run ; ignore_errors=no }",
              "ExecStop": "", "ExecStopPost": "", "Restart": "always", "KillMode": "mixed",
              "TimeoutStopUSec": "3min 30s", "NeedDaemonReload": "no"}
    after = dict(before, DropInPaths=str(drop_in), Restart="no",
                 ExecStart=f"{{ path={lexical} ; argv[]={command} ; ignore_errors=no }}")
    drop_in.parent.mkdir()
    drop_in.write_bytes(body)
    system["unit_sha256"] = _unit_digest(before)
    observer_system = dict(system, unit_sha256=_unit_digest(after))
    drop_in.unlink()
    drop_in.parent.rmdir()
    observe_grant = _seal(folder / "baseline-load-approval", {
        "schema": observer_schema, "approved": True, "operation": "observe_e3_ubuntu_sender_startup", "service": UNIT,
        "uid": system["uid"], "profile": str(home), "unit_sha256": observer_system["unit_sha256"],
        "source_sha256": site.old_pin, "manifest_sha256": original["manifest_sha256"],
        "observer_sha256": source_pins["field_sender_startup_observer.py"],
    })
    _seal(selection, {"approval_path": str(observe_grant[0]), "approval_sha256": observe_grant[1]})
    scope = {"launch_home": str(home), "served_profiles": dict(zip(("default", "secondary"), system["profiles"])),
             "cron_homes": [], "delivery_ledger_enabled": True, "delivery_targets": [["feishu", "default"]],
             "home_restart_notice_targets": 1, "unreviewed_startup_hooks": 0, "kanban_boards": [],
             "auto_resume_homes": [], "resume_freshness_seconds": 3600, "horizon_seconds": 240,
             "source_identity_sha256": system["installed_version_sha256"]}
    stock = _seal(folder / "baseline-stock-scope", scope)
    old_frozen = json.loads(Path(original["startup_preflight"][0]).read_bytes())
    ready = _seal(folder / "baseline-startup-preflight", dict(old_frozen, system=system))
    plan = {key: original[key] for key in ("journal", "config_sha256", "config_identity", "manifest_sha256",
            "manifest_identity", "previous_plugin_identity", "old_public_worker", "closed_worker")}
    plan.update(schema="hermes-e3-ubuntu-observer-baseline-plan-v1", system=system, previous_process=previous,
                operation_directory=str(op_directory), startup_preflight=[str(ready[0]), ready[1]], stock_scope_sha256=stock[1],
                startup_observer={"unit_sha256": observer_system["unit_sha256"], "package_sha256": package.manifest_sha256,
                                  "approval_sha256": observe_grant[1], "python_executable": str(resolved)})
    ref = _seal(folder / "baseline-plan", plan)
    grant = _seal(folder / "baseline-grant", {"operation": "bootstrap_e3_ubuntu_observer_baseline", "plan_sha256": ref[1],
                                              "exclusive_service_operator": True, "approved": True})
    now = datetime.now(UTC)
    drain_ref = _seal(folder / "baseline-drain", {
        "schema": "hermes-e3-ubuntu-quiet-drain-plan-v1", "system": system, "previous_process": previous,
        "restart_count": 0, "control_profile_labels": ["default", "secondary"],
        "issued_utc": (now - timedelta(seconds=1)).isoformat(), "expires_utc": (now + timedelta(seconds=90)).isoformat(),
    })
    drain_grant = _seal(folder / "baseline-drain-grant", {"operation": "quiet_drain_e3_ubuntu", "plan_sha256": drain_ref[1],
                                                        "exclusive_marker_writer": True, "approved": True})
    unit_ref = _seal(folder / "baseline-unit-plan", {
        "schema": unit_schema, "system": system, "previous_process": previous, "activation_plan_sha256": ref[1],
        "fragment": [str(fragment), _sha(fragment.read_bytes())], "after_unit_sha256": observer_system["unit_sha256"],
        "launcher": [str(package.directory / "hermes"), _sha((package.directory / "hermes").read_bytes())],
        "drop_in_sha256": _sha(body), "operation_directory": str(area / "baseline-unit-operation"),
        "disable_automatic_restart": True,
    })
    unit_grant = _seal(folder / "baseline-unit-grant", {"operation": "apply_e3_ubuntu_observer_unit", "plan_sha256": unit_ref[1],
                                                      "manager_reload": True, "approved": True})
    proc_root, cgroup_root = area / "proc", area / "cgroup"
    for process in (previous, observed_process, candidate_process):
        proc = proc_root / str(process["pid"])
        proc.mkdir(parents=True)
        (proc / "exe").symlink_to(resolved)
    cgroup_root.mkdir()
    (cgroup_root / "cgroup.controllers").write_text("cpu\n")
    flags = SimpleNamespace(unit=before, pid=previous, events=[], retirements=[], lose_start=False, lose_stop=False,
                            late_work=False, bad_load=None, lose_start_before_acceptance=False, forward=False)
    preserved = {path: (path.read_bytes(), path.stat()) for path in (
        site.plugin, site.journal, site.plugin.with_name("plugin.yaml"), site.plugin.with_name("gateway.json"),
        Path(plan["old_public_worker"]), Path(plan["closed_worker"]), fragment, selection,
    )}

    def read_unit(*, retiring, run):
        return {"state": "running" if flags.pid else "stopped", "process": flags.pid, "job_pending": False,
                "unit_sha256": system["unit_sha256"] if flags.unit is before else observer_system["unit_sha256"],
                "uid": system["uid"], "control_group": system["cgroup"], "cgroup_empty": flags.pid is None,
                "retired_pids": [item["pid"] for item in retiring if item["pid"] in flags.retirements], "restart_count": 0}

    def read_profile(expected, unit):
        process = unit["process"]
        source = (site.old_pin if process == observed_process else site.new_pin if process == candidate_process else None)
        return {"system": expected, "process": process, "exclusive_writer": True, "source_cache_safe": process != previous,
                "active_agents": 0, "restart_requested": False, "loaded_plugin_sha256": source,
                "heartbeat": {"connected": True, "fresh": True, "pid": process["pid"], "start_time": process["start_time"]}
                             if process else None}

    def control(profile, verb):
        assert profile == home and flags.pid is not None
        process = flags.pid
        if verb == "active-work":
            return {"pid": process["pid"], "active_agents": 0, "active_work": []}
        assert verb == "status"
        return {"pid": process["pid"], "answering_pid": process["pid"], "start_time": process["start_time"],
                "hermes_home": str(home), "served_profiles": ["default", "secondary"],
                "active_agents": 0, "restart_requested": False,
                "gateway_state": "draining" if marker.exists() else "running"}

    def retired():
        flags.retirements.append(flags.pid["pid"])
        flags.pid = None

    def run(argv, **options):
        if argv == _STOP:
            assert drain_control.drain_notification_suppressed(home=home)
            flags.events.append("stop")
            if flags.lose_stop:
                raise TimeoutError("unconfirmed stop")
            retired()
            if flags.late_work:
                with closing(sqlite3.connect(site.journal)) as db, db:
                    db.execute("INSERT INTO outbox VALUES('raced', 0)")
        elif argv == _RELOAD:
            assert flags.pid is None and not marker.exists() and drop_in.read_bytes() == body
            flags.events.append("reload")
            flags.unit = after
        else:
            assert argv[:4] == ["/usr/bin/systemctl", "--user", "show", "--no-pager"] and argv[-1] == UNIT
            return CompletedProcess(argv, 0, "\n".join(f"{key}={value}" for key, value in flags.unit.items()), "")
        return CompletedProcess(argv, 0, "", "")

    def bus_factory():
        target = candidate_process if flags.forward else observed_process
        invocation = ("c" if flags.forward else "b") * 32
        job = "/org/freedesktop/systemd1/job/40" if flags.forward else JOB
        running = dict(IDLE, state="active", substate="running", pid=target["pid"], invocation=invocation)
        principal = {"_PID": "400", "_UID": str(system["uid"]), "_BOOT_ID": "f" * 32,
                     "_EXE": "/usr/lib/systemd/systemd", "USER_UNIT": UNIT}
        bookmark = {**principal, "__CURSOR": "stopped", "__MONOTONIC_TIMESTAMP": "10", "JOB_ID": "20",
                    "JOB_TYPE": "stop", "JOB_RESULT": "done"}

        class Bus(Manager):
            service_type = "simple"

            def submit(self, name, mode):
                assert flags.unit is after and flags.pid is None and not marker.exists()
                flags.events.append("start")
                if flags.lose_start_before_acceptance:
                    raise TimeoutError("unproved systemd acceptance")
                result = super().submit(name, mode)
                flags.pid = target
                self.completion = {**principal, "__CURSOR": "started", "JOB_ID": job.rsplit("/", 1)[1],
                                   "__MONOTONIC_TIMESTAMP": str(monotonic_ns() // 1000), "JOB_TYPE": "start",
                                   "JOB_RESULT": "done", "USER_INVOCATION_ID": invocation,
                                   "MESSAGE_ID": "39f53479d3a045ac8e11786248231fbf"}
                return result

            def journal_anchor(self):
                return bookmark

            def journal_from(self, anchor):
                assert anchor == bookmark
                return [bookmark, self.completion]

            def __exit__(self, exc, *_):
                if flags.lose_start and exc is None:
                    raise TimeoutError("lost start confirmation")
                return False

        return Bus(samples=[IDLE, running, running], response=job, signals=[])

    def read_load(*, system, process, manifest_sha256, approval_sha256):
        from field_loaded_sender import PLUGIN_KEY, RECEIPT_METHOD

        assert system == observer_system and process in (observed_process, candidate_process) and flags.pid == process
        candidate = process == candidate_process
        flags.events.append("load")
        return {"schema": observer_schema, "method": RECEIPT_METHOD, "nonce": "9" * 64,
                "approval_sha256": approval_sha256, "profile_sha256": _sha(str(home).encode()), "plugin_key": PLUGIN_KEY,
                "manifest_sha256": manifest_sha256, "origin_sha256": _sha(str(site.plugin).encode()),
                "loaded_plugin_sha256": flags.bad_load or (site.new_pin if candidate else site.old_pin), "source_cache_safe": True,
                "unit_sha256": system["unit_sha256"], "process": process, "load_id": ("c" if candidate else "b") * 64,
                "runtime_instance_id": ("d" if candidate else "c") * 32, "authority_epoch": 124 if candidate else 123,
                "uid": system["uid"]}

    def execute(*, disable_automatic_restart=True, controlled=False, **overrides):
        import field_ubuntu_baseline_bootstrap as subject

        monkeypatch.setattr(subject, "STAGE", str(site.stage))
        monkeypatch.setattr(subject, "OLD_PLUGIN", site.old_pin)
        monkeypatch.setattr(subject, "OLD_PUBLIC", site.operator.OLD_PUBLIC)
        monkeypatch.setattr(subject, "CLOSED", site.operator.CLOSED)
        inputs = unit_ref, unit_grant
        if not disable_automatic_restart:
            with_restarts = json.loads(unit_ref[0].read_bytes())
            del with_restarts["disable_automatic_restart"]
            with_restarts["drop_in_sha256"] = _sha(body.removesuffix(b"Restart=no\n"))
            alternative = _seal(folder / "unbounded-unit-plan", with_restarts)
            alternative_grant = _seal(folder / "unbounded-unit-grant", {"operation": "apply_e3_ubuntu_observer_unit",
                "plan_sha256": alternative[1], "manager_reload": True, "approved": True})
            inputs = alternative, alternative_grant
        options = dict(approval=grant, drain=(drain_ref, drain_grant), stock_scope=stock,
                       unit_transition=inputs, read_profile=read_profile, read_stock_scope=lambda _: scope,
                       run=run, control=control, read_unit=read_unit, read_load=read_load, bus_factory=bus_factory,
                       read_birth=lambda pid: 20, proc_root=proc_root, cgroup_root=cgroup_root)
        operation = subject.bootstrap_ubuntu_baseline_controlled if controlled else subject.bootstrap_ubuntu_baseline
        return operation(ref, **(options | overrides))

    def configure_sender_fence():
        nonlocal ref, grant, unit_ref, unit_grant
        fence, lock = _seal_sender_fence(plan, folder)
        ref = _seal(folder / "fenced-baseline-plan", plan)
        grant = _seal(folder / "fenced-baseline-approval", dict(json.loads(grant[0].read_bytes()), plan_sha256=ref[1]))
        unit_ref = _seal(folder / "fenced-baseline-unit", dict(json.loads(unit_ref[0].read_bytes()), activation_plan_sha256=ref[1]))
        unit_grant = _seal(folder / "fenced-baseline-unit-approval", dict(json.loads(unit_grant[0].read_bytes()), plan_sha256=unit_ref[1]))
        return fence, lock

    def execute_forward(receipt):
        import field_sender_startup_observer as observer
        import field_ubuntu_observer_reference_transition as selector
        from field_ubuntu_maintenance_operator import _maintain_observed_forward

        monkeypatch.setattr(observer, "OLD_PLUGIN", site.old_pin)
        monkeypatch.setattr(selector, "OLD_PLUGIN", site.old_pin)
        flags.forward = True
        baseline = _seal(folder / "forward-baseline-receipt", receipt)
        old_selection = _seal(folder / "forward-old-reference", json.loads(selection.read_bytes()))
        candidate_grant = _seal(folder / "forward-candidate-loader-grant", dict(json.loads(observe_grant[0].read_bytes()),
                                                                              source_sha256=site.new_pin))
        new_selection = _seal(folder / "forward-candidate-reference", {"approval_path": str(candidate_grant[0]),
                                                                      "approval_sha256": candidate_grant[1]})
        info = selection.stat()
        reference_scope = {"reference": str(selection), "package_directory": str(package.directory),
                           "baseline": [str(old_selection[0]), old_selection[1]], "candidate": [str(new_selection[0]), new_selection[1]],
                           "predecessor_file_identity": [info.st_dev, info.st_ino], "candidate_approval_sha256": candidate_grant[1]}
        preflight = _seal(folder / "forward-startup-preflight", dict(old_frozen, system=observer_system))
        activation = _seal(folder / "forward-plan", dict(original, system=observer_system, previous_process=observed_process,
                           config_sha256=plan["config_sha256"], sender_fence=plan["sender_fence"], observer_reference=reference_scope,
                           observed_baseline=[str(baseline[0]), baseline[1]], startup_preflight=[str(preflight[0]), preflight[1]]))
        approval = _seal(folder / "forward-approval", {"operation": "activate_e3_ubuntu_sender", "plan_sha256": activation[1],
                                                      "approved": True})
        change = _seal(folder / "forward-reference-approval", {
            "operation": "switch_e3_ubuntu_observer_reference", "unit_sha256": observer_system["unit_sha256"],
            "package_sha256": package.manifest_sha256, "transaction_sha256": activation[1], "reference": str(selection),
            "package_directory": str(package.directory), "baseline_reference_sha256": old_selection[1],
            "candidate_reference_sha256": new_selection[1], "baseline_approval_sha256": observe_grant[1],
            "candidate_approval_sha256": candidate_grant[1], "predecessor_file_identity": reference_scope["predecessor_file_identity"],
            "approved": True,
        })
        quiet = _seal(folder / "forward-quiet-plan", dict(json.loads(drain_ref[0].read_bytes()), system=observer_system,
                                                        previous_process=observed_process))
        quiet_grant = _seal(folder / "forward-quiet-grant", dict(json.loads(drain_grant[0].read_bytes()), plan_sha256=quiet[1]))
        return _maintain_observed_forward(activation, approval=approval, drain=(quiet, quiet_grant), stock_scope=stock,
                                         observer_reference_approval=change, read_profile=read_profile, read_stock_scope=lambda _: scope,
                                         run=run, control=control, read_unit=read_unit, bus_factory=bus_factory,
                                         read_birth=lambda pid: 30, proc_root=proc_root, cgroup_root=cgroup_root,
                                         read_baseline_source=read_load, read_candidate_source=read_load)

    return SimpleNamespace(execute=execute, flags=flags, marker=marker, op_directory=op_directory, site=site,
                           preserved=preserved, observed_process=observed_process, previous=previous, retired=retired,
                           selection=selection, drop_in=drop_in, configure_sender_fence=configure_sender_fence,
                           execute_forward=execute_forward)


def test_exact_old_source_boots_once_and_yields_maintenance_only_receipt(bootstrap):
    from field_native_start import _sender_inputs

    op = bootstrap
    receipt = op.execute()
    assert receipt["schema"] == "hermes-e3-ubuntu-observed-baseline-v1"
    assert receipt["predecessor_load"] == "unknown" and receipt["source_sha256"] == op.site.old_pin
    assert receipt["process"] == op.observed_process and receipt["predecessor_process"] == op.previous
    assert op.execute() == receipt
    assert op.flags.events == ["stop", "reload", "start", "load", "load"]
    assert not op.marker.exists() and not op.site.worker.exists() and not op.site.operation.exists()
    for path, (raw, identity) in op.preserved.items():
        assert path.read_bytes() == raw and os.path.samestat(identity, path.stat())
    candidate_binding = _seal(op.site.reference[0].with_name("baseline-receipt"), receipt)
    with pytest.raises(ValueError, match="sender deployment"):
        _sender_inputs(candidate_binding, "4" * 64, "3" * 64)


def test_controlled_baseline_defers_all_operations_while_sender_holds_scope(bootstrap):
    from field_ubuntu_sender_fence import hold_sender_fence

    op = bootstrap
    with pytest.raises(ValueError, match="sender fence"):
        op.execute(controlled=True)
    fence, _ = op.configure_sender_fence()
    with hold_sender_fence(fence, mode="sender"):
        with pytest.raises(BlockingIOError):
            op.execute(controlled=True)
    assert not op.flags.events and not op.marker.exists() and not op.op_directory.exists()
    result = op.execute(controlled=True)
    assert result["sender_fence_sha256"] == fence[1]
    with hold_sender_fence(fence, mode="maintenance") as lease:
        with pytest.raises(ValueError, match="paused for a different operation"):
            lease.pause_sender("f" * 64)
        assert lease.pause_sender(result["plan_sha256"])["status"] == "paused"


def test_baseline_bootstrap_hands_off_its_paused_fence_to_same_unit_forward(bootstrap):
    from field_ubuntu_sender_fence import hold_sender_fence

    op = bootstrap
    fence, _ = op.configure_sender_fence()
    baseline = op.execute(controlled=True)
    forward = op.execute_forward(baseline)
    assert baseline["plan_sha256"] != forward["plan_sha256"]
    assert baseline["sender_fence_sha256"] == forward["sender_fence_sha256"] == fence[1]
    assert baseline["system"]["unit_sha256"] == forward["unit_sha256"]
    assert op.flags.events == ["stop", "reload", "start", "load", "load", "stop", "start", "load"]
    with hold_sender_fence(fence, mode="maintenance") as lease:
        with pytest.raises(ValueError, match="paused for a different operation"):
            lease.pause_sender(baseline["plan_sha256"])
        assert lease.pause_sender(forward["plan_sha256"])["status"] == "paused"


def test_uncertain_stop_waits_for_read_only_retirement_and_never_resubmits(bootstrap):
    op = bootstrap
    op.flags.lose_stop = True
    with pytest.raises((ValueError, TimeoutError)):
        op.execute()
    assert op.marker.exists()
    with pytest.raises(ValueError):
        op.execute()
    assert op.flags.events == ["stop"]
    op.retired()
    assert op.execute()["process"] == op.observed_process
    assert op.flags.events == ["stop", "reload", "start", "load"]


def test_unknown_start_ack_and_invalid_load_never_repeat_native_start(bootstrap):
    op = bootstrap
    op.flags.lose_start = True
    with pytest.raises(TimeoutError, match="start confirmation"):
        op.execute()
    assert op.flags.events == ["stop", "reload", "start"]
    op.flags.bad_load = op.site.new_pin
    with pytest.raises(ValueError, match="load"):
        op.execute()
    assert op.flags.events == ["stop", "reload", "start", "load"]
    op.flags.bad_load = None
    assert op.execute()["source_sha256"] == op.site.old_pin
    assert op.flags.events.count("start") == 1


def test_external_instance_after_lost_manager_acceptance_cannot_be_observed_baseline(bootstrap):
    op = bootstrap
    op.flags.lose_start_before_acceptance = True
    with pytest.raises(TimeoutError, match="systemd acceptance"):
        op.execute()
    op.flags.pid = op.observed_process
    with pytest.raises(ValueError, match="handoff receipt"):
        op.execute()
    assert op.flags.events == ["stop", "reload", "start"]


def test_unapproved_restart_override_blocks_before_any_maintenance_actuation(bootstrap):
    op = bootstrap
    with pytest.raises(ValueError, match="automatic restarts"):
        op.execute(disable_automatic_restart=False)
    assert op.flags.events == [] and not op.marker.exists()


def test_foreign_drop_in_is_detected_before_stopping_stock_writer(bootstrap):
    op = bootstrap
    op.drop_in.parent.mkdir(mode=0o700)
    op.drop_in.write_bytes(b"[Service]\nRestart=always\n")
    with pytest.raises(ValueError, match="baseline unit projection"):
        op.execute()
    assert op.flags.events == [] and op.drop_in.read_bytes() == b"[Service]\nRestart=always\n"


@pytest.mark.parametrize("fault", ["startup-selector", "old-activation-grant", "stopped-journal"])
def test_exact_authority_and_stopped_journal_fence_baseline_start(bootstrap, fault):
    op = bootstrap
    overrides = {}
    if fault == "startup-selector":
        op.selection.unlink()
    elif fault == "old-activation-grant":
        overrides["approval"] = op.site.approval
    else:
        op.flags.late_work = True
    with pytest.raises(ValueError):
        op.execute(**overrides)
    assert op.flags.events == (["stop"] if fault == "stopped-journal" else [])
    assert op.site.plugin.read_bytes() == op.preserved[op.site.plugin][0] and not op.site.worker.exists()
