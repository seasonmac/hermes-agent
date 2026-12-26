"""Compose the real Ubuntu activation, quiet lease, stock reader and job proof locally."""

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
from test_field_ubuntu_rollout import journal
from test_field_ubuntu_start_job import Manager, IDLE, JOB, UNIT


_STOP = ["/usr/bin/systemctl", "--user", "--job-mode=fail", "stop", UNIT]
_RELOAD = ["/usr/bin/systemctl", "--user", "daemon-reload"]
_SCHEMA = """
    CREATE TABLE gateway_routing(scope TEXT, session_key TEXT, entry_json TEXT);
    CREATE TABLE delivery_obligations(state TEXT, attempts INT, created_at REAL, platform TEXT,
        adapter_profile TEXT, owner_pid INT, owner_started_at INT);
    CREATE TABLE session_admissions(target_session_id TEXT, status TEXT, outcome TEXT, admission_id TEXT);
    CREATE TABLE async_delegations(state TEXT, delivery_state TEXT, event_json TEXT, completed_at REAL, dispatched_at REAL);
    CREATE TABLE sessions(id TEXT, handoff_state TEXT);
    CREATE TABLE state_meta(key TEXT, value TEXT);
"""


def _process(pid, raw, birth):
    return {"pid": pid, "invocation_sha256": sha256(raw.encode()).hexdigest(), "start_time": birth}


def _seal_sender_fence(plan, folder):
    journal = Path(plan["journal"]["path"])
    config = journal.with_name("gateway.json")
    config.write_bytes(b'{"app_id":"fixture-feishu"}')
    lock = journal.with_name(".e3-sender-maintenance.lock")
    lock.write_bytes(b"")
    lock.chmod(0o600)
    info = lock.stat()
    plan["config_sha256"] = sha256(config.read_bytes()).hexdigest()
    seal = _seal(folder / "sender-fence.json", {
        "schema": "hermes-e3-ubuntu-sender-fence-v1", "uid": plan["system"]["uid"],
        "profile": plan["system"]["profile"], "app_sha256": sha256(b"fixture-feishu").hexdigest(),
        "config_sha256": plan["config_sha256"], "journal_identity": [plan["journal"]["device"], plan["journal"]["inode"]],
        "lock_identity": [info.st_dev, info.st_ino],
    })
    plan["sender_fence"] = [str(seal[0]), seal[1]]
    return seal, lock


@pytest.fixture
def maintenance(site, monkeypatch):
    from field_ubuntu_maintenance_operator import maintain_ubuntu

    plan = json.loads(site.reference[0].read_bytes())
    system, original = plan["system"], plan["previous_process"]
    home = Path(system["profile"])
    secondary = Path(system["profiles"][1])
    secondary.mkdir(parents=True, mode=0o700)
    home.chmod(0o700)
    for profile in (home, secondary):
        with closing(sqlite3.connect(profile / "state.db")) as db, db:
            db.executescript(_SCHEMA)
    marker = drain_control.drain_request_path(home)
    monkeypatch.setattr(drain_control, "current_instantiation_epoch", lambda: "fixture:1")
    scope = {"launch_home": str(home), "served_profiles": {"default": str(home), "secondary": str(secondary)},
             "cron_homes": [], "delivery_ledger_enabled": True,
             "delivery_targets": [["feishu", "default"], ["feishu", "secondary"]],
             "home_restart_notice_targets": 0, "unreviewed_startup_hooks": 0, "kanban_boards": [],
             "auto_resume_homes": [], "resume_freshness_seconds": 3600, "horizon_seconds": 240,
             "source_identity_sha256": system["installed_version_sha256"]}
    stock = _seal(site.reference[0].with_name("stock-scope.json"), scope)
    now = datetime.now(UTC)
    current_candidate = _process(102, "b" * 32, 20)
    restored = _process(103, "c" * 32, 30)

    def quiet(name, process, unit_system=system):
        folder = site.reference[0].parent
        ref = _seal(folder / f"{name}-quiet.json", {
            "schema": "hermes-e3-ubuntu-quiet-drain-plan-v1", "system": unit_system,
            "previous_process": process, "restart_count": 0, "control_profile_labels": ["default", "secondary"],
            "issued_utc": (now - timedelta(seconds=1)).isoformat(), "expires_utc": (now + timedelta(seconds=60)).isoformat(),
        })
        return ref, _seal(folder / f"{name}-grant.json", {
            "operation": "quiet_drain_e3_ubuntu", "approved": True, "exclusive_marker_writer": True, "plan_sha256": ref[1],
        })

    activation_drain, rollback_drain = quiet("old", original), quiet("candidate", current_candidate)
    flags = SimpleNamespace(lose_stop=False, lose_start_ack=False, profile_drift=False, late_stock_work=False,
                            unit_facts=None, skip_reload=False, missing_loaded_pid=None, observed_forward=False,
                            fence_probe=None)
    calls = []

    def observe_unit(*, retiring, run):
        observed = site.service.observe()
        return {**{key: observed[key] for key in ("state", "process", "cgroup_empty", "job_pending", "restart_count")},
                "control_group": system["cgroup"], "unit_sha256": flags.unit_pin if flags.unit_facts else system["unit_sha256"],
                "uid": system["uid"],
                "retired_pids": [row["pid"] for row in retiring if row["pid"] in site.service.retired]}

    def profile(expected, unit):
        if flags.fence_probe is not None:
            flags.fence_probe("profile")
        observed = site.service.observe()
        evidence = {key: observed[key] for key in ("system", "process", "exclusive_writer", "source_cache_safe",
                                                  "active_agents", "restart_requested", "heartbeat", "loaded_plugin_sha256")}
        if flags.unit_facts:
            assert expected["unit_sha256"] == unit["unit_sha256"]
            evidence["system"] = expected
        if flags.profile_drift:
            evidence["system"] = dict(system, profile=str(secondary))
        if evidence["process"] is not None and evidence["process"]["pid"] == flags.missing_loaded_pid:
            evidence["loaded_plugin_sha256"] = None
        return evidence

    def control(profile, verb):
        assert profile == home
        process = site.service.current
        calls.append(verb)
        if verb == "status":
            return {"pid": process["pid"], "answering_pid": process["pid"], "start_time": process["start_time"],
                    "hermes_home": str(home), "served_profiles": ["default", "secondary"],
                    "active_agents": 0, "restart_requested": False,
                    "gateway_state": "draining" if marker.exists() else "running"}
        assert verb == "active-work"
        return {"pid": process["pid"], "active_agents": 0, "active_work": []}

    def run(argv, **options):
        if flags.unit_facts and argv == _RELOAD:
            assert not marker.exists() and site.service.current is None
            direction = "applied" if flags.drop_in.is_file() else "restored"
            calls.append(("unit", direction))
            if not flags.skip_reload:
                flags.unit_facts, flags.unit_pin = flags.unit_states[direction]
            return CompletedProcess(argv, 0, "", "")
        if flags.unit_facts and argv[:4] == ["/usr/bin/systemctl", "--user", "show", "--no-pager"]:
            assert argv[-1] == UNIT and (flags.observed_forward or site.service.current is None)
            raw = "\n".join(f"{key}={value}" for key, value in flags.unit_facts.items())
            return CompletedProcess(argv, 0, raw, "")
        assert argv == _STOP and options["check"] is True and 0 < options["timeout"] <= 45
        if flags.fence_probe is not None:
            flags.fence_probe("stop")
        assert calls[-2:] == ["status", "active-work"] and marker.exists()
        assert drain_control.drain_notification_suppressed(home=home)
        calls.append(("stop", site.service.current["pid"]))
        if flags.lose_stop:
            raise TimeoutError("stop acknowledgement unknown")
        site.service.stop(UNIT, site.service.current)
        if flags.late_stock_work:
            (home / ".restart_pending.json").write_text("{}")
        return CompletedProcess(argv, 0, "", "")

    def bus_factory():
        if sha256(site.plugin.read_bytes()).hexdigest() == site.new_pin:
            process, invocation = current_candidate, "b" * 32
        else:
            process, invocation = restored, "c" * 32
        job = JOB if process["pid"] == 102 else "/org/freedesktop/systemd1/job/24"
        running = dict(IDLE, state="active", substate="running", pid=process["pid"], invocation=invocation)
        principal = {"_PID": "400", "_UID": str(system["uid"]), "_BOOT_ID": "f" * 32,
                     "_EXE": "/usr/lib/systemd/systemd", "USER_UNIT": UNIT}
        bookmark = {**principal, "__CURSOR": "retained-stopped", "__MONOTONIC_TIMESTAMP": "10",
                    "JOB_ID": "20", "JOB_TYPE": "stop", "JOB_RESULT": "done"}

        class Bus(Manager):
            service_type = "simple"

            def submit(self, name, mode):
                assert not marker.exists()
                if flags.fence_probe is not None:
                    flags.fence_probe("start")
                if flags.unit_facts:
                    direction = "applied" if process == current_candidate or flags.observed_forward else "restored"
                    assert flags.unit_pin == flags.unit_states[direction][1]
                calls.append(("start", process["pid"]))
                result = super().submit(name, mode)
                site.service.current = process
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
                if flags.lose_start_ack and exc is None:
                    raise TimeoutError("start receipt acknowledgement lost")
                return False

        return Bus(samples=[IDLE, running, running], response=job, signals=[])

    def apply(*, observed_forward=False, observed_rollback=False, controlled=False, **options):
        inputs = dict(approval=site.approval, drain=activation_drain, stock_scope=stock,
                      read_profile=profile, read_stock_scope=lambda expected: scope, run=run,
                      control=control, read_unit=observe_unit, bus_factory=bus_factory,
                      read_birth=lambda pid: {102: 20, 103: 30}[pid])
        if observed_forward:
            from field_ubuntu_maintenance_operator import _maintain_observed_forward

            return _maintain_observed_forward(site.reference, **(inputs | options))
        if observed_rollback:
            from field_ubuntu_maintenance_operator import _maintain_observed_rollback

            return _maintain_observed_rollback(site.reference, **(inputs | options))
        if controlled:
            from field_ubuntu_maintenance_operator import maintain_ubuntu_controlled

            return maintain_ubuntu_controlled(site.reference, **(inputs | options))
        return maintain_ubuntu(site.reference, **(inputs | options))

    def configure_home_notice():
        nonlocal stock
        scope["home_restart_notice_targets"] = 1
        stock[0].chmod(0o600)
        stock = _seal(stock[0], scope)

    def configure_unit_transition(*, observed_forward=False):
        nonlocal activation_drain
        from field_sender_startup_observer import _SCHEMA
        from field_sender_startup_package import SOURCE_MEMBERS, build_startup_package
        from field_ubuntu_systemd import _unit_digest
        from field_ubuntu_unit_transition import DROP_IN, SCHEMA

        folder = site.reference[0].parent
        area = folder.parent
        fragment = area / UNIT
        fragment.write_bytes(b"[Service]\nExecStart=/installed/hermes gateway run\n")
        lexical_python = area / "python3"
        resolved_python = Path(system["python"]).resolve(strict=True)
        lexical_python.symlink_to(resolved_python)
        system["python"] = str(lexical_python)
        drop_in = area / (UNIT + ".d") / DROP_IN
        selection = folder / "observer-selection"
        sources = Path(__file__).parent
        source_pins = {member: sha256((sources / member).read_bytes()).hexdigest() for member in SOURCE_MEMBERS}
        package = build_startup_package(area / "observer", sources=sources, source_pins=source_pins,
                                        runtime_repo=Path.cwd(), python=system["python"],
                                        approval_reference=selection, owner_uid=os.geteuid())
        command = " ".join(package.launch_argv)
        body = f"[Service]\nExecStart=\nExecStart={command}\n".encode()
        if observed_forward:
            body += b"Restart=no\n"
        before = {"ActiveState": "inactive", "SubState": "dead", "MainPID": "0", "InvocationID": "", "Job": "",
                  "ControlGroup": "", "NRestarts": "0", "FragmentPath": str(fragment), "DropInPaths": "",
                  "ExecStart": "{ path=/installed/hermes ; argv[]=/installed/hermes gateway run ; ignore_errors=no }",
                  "ExecStop": "", "ExecStopPost": "", "Restart": "always", "KillMode": "mixed",
                  "TimeoutStopUSec": "3min 30s", "NeedDaemonReload": "no"}
        after = dict(before, DropInPaths=str(drop_in),
                     ExecStart=f"{{ path={system['python']} ; argv[]={command} ; ignore_errors=no }}")
        if observed_forward:
            after["Restart"] = "no"
        drop_in.parent.mkdir()
        drop_in.write_bytes(body)
        old_pin, new_pin = _unit_digest(before), _unit_digest(after)
        drop_in.unlink()
        drop_in.parent.rmdir()
        flags.unit_facts, flags.unit_pin, flags.drop_in = before, old_pin, drop_in
        flags.unit_states = {"applied": (after, new_pin), "restored": (before, old_pin)}
        system.update(unit_sha256=old_pin, hostname=socket.gethostname())
        candidate_system = dict(system, unit_sha256=new_pin)
        grant = _seal(folder / "startup-observer-grant", {
            "schema": _SCHEMA, "approved": True, "operation": "observe_e3_ubuntu_sender_startup", "service": UNIT,
            "uid": system["uid"], "profile": system["profile"], "unit_sha256": new_pin,
            "source_sha256": site.new_pin, "manifest_sha256": plan["manifest_sha256"],
            "observer_sha256": source_pins["field_sender_startup_observer.py"],
        })
        _seal(selection, {"approval_path": str(grant[0]), "approval_sha256": grant[1]})
        plan["startup_observer"] = {"unit_sha256": new_pin, "package_sha256": package.manifest_sha256,
                                    "approval_sha256": grant[1], "python_executable": str(resolved_python)}
        ready_path = Path(plan["startup_preflight"][0])
        ready = json.loads(ready_path.read_bytes())
        ready_path.chmod(0o600)
        ready = _seal(ready_path, dict(ready, system=system))
        plan["startup_preflight"] = [str(ready[0]), ready[1]]
        site.reference[0].chmod(0o600)
        site.reference = _seal(site.reference[0], plan)
        site.approval[0].chmod(0o600)
        site.approval = _seal(site.approval[0], {"operation": "activate_e3_ubuntu_sender",
                                                "approved": True, "plan_sha256": site.reference[1]})
        site.rollback_approval[0].chmod(0o600)
        site.rollback_approval = _seal(site.rollback_approval[0], {"operation": "rollback_e3_ubuntu_sender",
                         "approved": True, "plan_sha256": site.reference[1], "activation_approval_sha256": site.approval[1]})
        activation_drain = quiet("unit-old", original)
        candidate_drain = quiet("unit-candidate", current_candidate, candidate_system)
        unit_ref = _seal(folder / "unit-plan", {"schema": SCHEMA, "system": system,
                         "previous_process": original, "activation_plan_sha256": site.reference[1],
                         "fragment": [str(fragment), sha256(fragment.read_bytes()).hexdigest()],
                         "after_unit_sha256": new_pin, "launcher": [str(package.directory / "hermes"),
                             sha256((package.directory / "hermes").read_bytes()).hexdigest()],
                         "drop_in_sha256": sha256(body).hexdigest(), "operation_directory": str(area / "unit-operation")})
        unit_grant = _seal(folder / "unit-grant", {"operation": "apply_e3_ubuntu_observer_unit",
                           "plan_sha256": unit_ref[1], "manager_reload": True, "approved": True})
        unit_rollback = _seal(folder / "unit-rollback", {"operation": "restore_e3_ubuntu_observer_unit",
                              "plan_sha256": unit_ref[1], "manager_reload": True, "approved": True,
                              "retired_candidate": current_candidate})
        proc_root, cgroup_root = area / "proc", area / "cgroup"
        proc_root.mkdir()
        for pid in (101, 102, 103):
            proc = proc_root / str(pid)
            proc.mkdir()
            (proc / "exe").symlink_to(resolved_python)
        cgroup_root.mkdir()
        (cgroup_root / "cgroup.controllers").write_text("cpu\n")
        options = dict(unit_transition=(unit_ref, unit_grant), proc_root=proc_root, cgroup_root=cgroup_root)
        rollback_options = dict(rollback_approval=site.rollback_approval, rollback_drain=candidate_drain,
                                unit_rollback_approval=unit_rollback)
        return options, rollback_options, selection, new_pin, old_pin

    def configure_observed_forward(*, fenced=False, baseline_fence_sha256=None):
        nonlocal activation_drain
        import field_sender_startup_observer as observer
        import field_ubuntu_observer_reference_transition as selector

        options, _, selection, candidate_unit, _ = configure_unit_transition(observed_forward=True)
        flags.observed_forward = True
        flags.unit_facts, flags.unit_pin = flags.unit_states["applied"]
        options.pop("unit_transition")
        plan = json.loads(site.reference[0].read_bytes())
        startup = plan.pop("startup_observer")
        folder = selection.parent
        new = _seal(folder / "observed-candidate-selector", json.loads(selection.read_bytes()))
        grant = json.loads(Path(json.loads(selection.read_bytes())["approval_path"]).read_bytes())
        monkeypatch.setattr(observer, "OLD_PLUGIN", site.old_pin)
        monkeypatch.setattr(selector, "OLD_PLUGIN", site.old_pin)
        old_grant = _seal(folder / "observed-base-grant", dict(grant, source_sha256=site.old_pin))
        old = _seal(folder / "observed-base-selector", {"approval_path": str(old_grant[0]), "approval_sha256": old_grant[1]})
        selection.chmod(0o600)
        selection.write_bytes(old[0].read_bytes())
        selection.chmod(0o400)
        flags.drop_in.parent.mkdir()
        launcher = folder.parent / "observer" / "hermes"
        flags.drop_in.write_text(f"[Service]\nExecStart=\nExecStart={system['python']} -I -B {launcher} gateway run\nRestart=no\n")
        system["unit_sha256"] = candidate_unit
        plan["system"] = system
        fence_binding = {}
        if fenced:
            from field_ubuntu_sender_fence import hold_sender_fence

            flags.sender_fence, flags.sender_lock = _seal_sender_fence(plan, folder)
            fence_binding["sender_fence_sha256"] = baseline_fence_sha256 or flags.sender_fence[1]
            with hold_sender_fence(flags.sender_fence, mode="maintenance") as lease:
                lease.pause_sender("4" * 64)
        baseline_identity = {"load_id": "a" * 64, "runtime_instance_id": "a" * 32, "authority_epoch": 1}
        baseline = _seal(folder / "observed-baseline-receipt", {
            "schema": "hermes-e3-ubuntu-observed-baseline-v1", "status": "observed_baseline", "system": system,
            "process": original, "predecessor_load": "unknown",
            "predecessor_process": dict(original, pid=100, invocation_sha256="d" * 64, start_time=1),
            "source_sha256": site.old_pin, "journal": plan["journal"], "plan_sha256": "4" * 64,
            "approval_sha256": "5" * 64, "start_receipt_sha256": "6" * 64, "load_receipt_sha256": "7" * 64,
            "start_job_id": "/org/freedesktop/systemd1/job/8", "load_identity": baseline_identity,
            "startup_observer": dict(startup, approval_sha256=old_grant[1]),
            **fence_binding,
        })
        stat = selection.stat()
        identity = [stat.st_dev, stat.st_ino]
        plan["observed_baseline"] = [str(baseline[0]), baseline[1]]
        plan["observer_reference"] = {"reference": str(selection), "package_directory": str(launcher.parent),
                                      "baseline": [str(old[0]), old[1]], "candidate": [str(new[0]), new[1]],
                                      "predecessor_file_identity": identity, "candidate_approval_sha256": startup["approval_sha256"]}
        ready_path = Path(plan["startup_preflight"][0])
        ready = json.loads(ready_path.read_bytes())
        ready_path.chmod(0o600)
        ready = _seal(ready_path, dict(ready, system=system))
        plan["startup_preflight"] = [str(ready[0]), ready[1]]
        site.reference = _seal(folder / "observed-forward-plan", plan)
        site.approval = _seal(folder / "observed-forward-activation", {
            "operation": "activate_e3_ubuntu_sender", "approved": True, "plan_sha256": site.reference[1],
        })
        activation_drain = quiet("observed-old-quiet", original, unit_system=system)
        reference_grant = _seal(folder / "observed-forward-reference-grant", {
            "operation": "switch_e3_ubuntu_observer_reference", "approved": True, "unit_sha256": candidate_unit,
            "package_sha256": startup["package_sha256"], "transaction_sha256": site.reference[1],
            "reference": str(selection), "package_directory": str(launcher.parent), "baseline_reference_sha256": old[1],
            "candidate_reference_sha256": new[1], "baseline_approval_sha256": old_grant[1],
            "candidate_approval_sha256": startup["approval_sha256"], "predecessor_file_identity": identity,
        })

        def report_loader(*, system, process, manifest_sha256, approval_sha256):
            old_source = process in (original, restored)
            load_identity = {
                original["pid"]: baseline_identity,
                current_candidate["pid"]: {"load_id": "b" * 64, "runtime_instance_id": "b" * 32, "authority_epoch": 2},
                restored["pid"]: {"load_id": "c" * 64, "runtime_instance_id": "c" * 32, "authority_epoch": 3},
            }[process["pid"]]
            assert approval_sha256 == (old_grant[1] if old_source else startup["approval_sha256"])
            return {**load_identity, "process": process, "loaded_plugin_sha256": site.old_pin if old_source else site.new_pin,
                    "source_cache_safe": True, "approval_sha256": approval_sha256, "manifest_sha256": manifest_sha256,
                    "unit_sha256": system["unit_sha256"]}

        return options | {"observer_reference_approval": reference_grant, "read_baseline_source": report_loader,
                          "read_candidate_source": report_loader}, old, new, selection

    def configure_sender_fence():
        plan = json.loads(site.reference[0].read_bytes())
        folder = site.reference[0].parent
        fence, lock = _seal_sender_fence(plan, folder)
        site.reference = _seal(folder / "fenced-maintenance-plan", plan)
        site.approval = _seal(folder / "fenced-maintenance-approval", {
            "operation": "activate_e3_ubuntu_sender", "approved": True, "plan_sha256": site.reference[1],
        })
        return fence, lock

    def configure_observed_rollback(forward_options, forward_receipt, **overrides):
        folder = site.reference[0].parent
        switch = json.loads(forward_options["observer_reference_approval"][0].read_bytes())
        restore = _seal(folder / "observed-selector-restore", dict(switch,
                        operation="restore_e3_ubuntu_observer_reference",
                        predecessor_file_identity=forward_receipt["selected_reference_identity"]))
        rollback_scope = {"operation": "rollback_e3_ubuntu_sender", "approved": True,
                          "plan_sha256": site.reference[1], "activation_approval_sha256": site.approval[1],
                          "candidate_process": current_candidate, "candidate_start_job_id": forward_receipt["start_job_id"],
                          "candidate_start_receipt_sha256": forward_receipt["start_receipt_sha256"],
                          "selector_restore_approval_sha256": restore[1]}
        rollback = _seal(folder / "observed-rollback", rollback_scope | overrides)
        return forward_options | {"rollback_approval": rollback, "observer_reference_restore_approval": restore,
                                  "rollback_drain": quiet("observed-candidate-quiet", current_candidate, unit_system=system)}

    def native_inputs(forward_options):
        import field_ubuntu_live_profile as profile_reader
        import field_ubuntu_maintenance_operator as operator

        native_jobs = operator.SystemdStartJob

        def job(directory, *, verify_stopped, bus_factory=None):
            assert bus_factory is None
            return native_jobs(directory, verify_stopped=verify_stopped, bus_factory=fixture_manager,
                               read_birth=lambda pid: {102: 20, 103: 30}[pid])

        def native_unit(*, retiring=(), run=run):
            return observe_unit(retiring=retiring, run=run)

        def peer_read(home, process, uid, verb):
            assert process == site.service.current and uid == os.geteuid()
            identity = {101: ("a" * 32, 1), 102: ("b" * 32, 2), 103: ("c" * 32, 3)}[process["pid"]]
            if verb == "identify":
                return {"supervisor": "systemd", "kind": "hermes-gateway", "runtime_protocol": 1,
                        "state": "draining" if marker.exists() else "ready", "hermes_home": str(home),
                        "pid": process["pid"], "start_time": process["start_time"],
                        "instance_id": identity[0], "authority_epoch": identity[1], "profile": "default",
                        "served_profiles": [{"home": path, "profile_id": path} for path in system["profiles"]]}
            result = control(home, verb)
            if verb == "status":
                pid, birth = process["pid"], process["start_time"]
                result.update(updated_at=datetime.now(UTC).isoformat(),
                              platforms={"feishu": {"state": "connected", "writer_pid": pid,
                                                     "writer_start_time": birth}})
            return result

        def load_source(**scope):
            return dict(forward_options["read_baseline_source"](**scope), uid=os.geteuid())

        def writer(system, process):
            return {"uid": system["uid"], "profile": system["profile"], "process": process,
                    "feishu_app_lock_sha256": "f" * 64, "sender_cli_absent": True}

        def quiescence(scope, retiring):
            assert site.service.current is None
            return dict(scope, retired_pids=sorted(process["pid"] for process in retiring),
                        sender_fence_sha256=flags.sender_fence[1], all_profile_gateways_absent=True,
                        sender_cli_absent=True)

        def startup(scope):
            source = sha256(site.plugin.read_bytes()).hexdigest()
            selector = json.loads((site.reference[0].parent / "observer-selection").read_bytes())
            grant = json.loads(Path(selector["approval_path"]).read_bytes())
            return dict(scope, source_sha256=grant["source_sha256"], manifest_sha256=grant["manifest_sha256"],
                        approval_sha256=selector["approval_sha256"],
                        source_cache_safe=source == grant["source_sha256"])

        fixture_manager = bus_factory
        monkeypatch.setattr(operator, "SystemdStartJob", job)
        monkeypatch.setattr(operator, "observe_unit", native_unit)
        monkeypatch.setattr(operator, "_RUN_SYSTEMCTL", run)
        monkeypatch.setattr(operator, "_PROC_ROOT", forward_options["proc_root"])
        monkeypatch.setattr(operator, "_native_control", peer_read)
        monkeypatch.setattr(profile_reader, "observe_unit", native_unit)
        monkeypatch.setattr(profile_reader, "_control", peer_read)
        for module in (profile_reader, operator):
            monkeypatch.setattr(module, "read_baseline_load", load_source)
            monkeypatch.setattr(module, "read_candidate_load", load_source)
        monkeypatch.setattr(profile_reader, "OLD_PLUGIN", site.old_pin)
        monkeypatch.setattr(operator, "OLD_PLUGIN", site.old_pin)
        return {"approval": site.approval, "drain": activation_drain, "stock_scope": stock,
                "read_stock_scope": lambda expected: scope, "read_writer": writer, "read_quiescence": quiescence,
                "read_startup": startup, "observer_reference_approval": forward_options["observer_reference_approval"]}

    return SimpleNamespace(site=site, marker=marker, scope=scope, flags=flags, calls=calls, apply=apply,
                           rollback_drain=rollback_drain, home=home, drain=activation_drain,
                           configure_home_notice=configure_home_notice, configure_unit_transition=configure_unit_transition,
                           configure_observed_forward=configure_observed_forward,
                           configure_observed_rollback=configure_observed_rollback,
                           configure_sender_fence=configure_sender_fence, native_inputs=native_inputs)


def test_real_operation_stops_quietly_and_starts_once_with_proved_native_job(maintenance):
    operation = maintenance
    actual = operation.apply()
    assert actual["active_process"]["pid"] == 102 and actual["start_job_id"] == JOB
    assert not operation.marker.exists() and operation.site.worker.exists()
    assert operation.apply() == actual
    assert [call for call in operation.calls if isinstance(call, tuple)] == [("stop", 101), ("start", 102)]


def test_controlled_maintenance_requires_fence_and_rejects_sender_before_any_write(maintenance):
    from field_ubuntu_sender_fence import hold_sender_fence

    op = maintenance
    with pytest.raises(ValueError, match="sender fence"):
        op.apply(controlled=True)
    fence, _ = op.configure_sender_fence()
    with hold_sender_fence(fence, mode="sender"):
        with pytest.raises(BlockingIOError):
            op.apply(controlled=True)
        assert not op.calls and not op.marker.exists() and not op.site.operation.exists()
    held = set()

    def verify_exclusive(stage):
        with pytest.raises(BlockingIOError):
            with hold_sender_fence(fence, mode="sender"):
                pytest.fail("native maintenance did not hold the shared fence exclusively")
        held.add(stage)

    op.flags.fence_probe = verify_exclusive
    observed = op.apply(controlled=True)
    assert observed["sender_fence_sha256"] == fence[1] and observed["active_process"]["pid"] == 102
    assert held == {"profile", "stop", "start"}


def test_observed_maintenance_reacquires_same_inode_before_reconciling_start(maintenance):
    from field_ubuntu_sender_fence import _PHASE_NAME, hold_sender_fence

    op = maintenance
    options, old, _, selection = op.configure_observed_forward(fenced=True)
    fence, lock = op.flags.sender_fence, op.flags.sender_lock
    with hold_sender_fence(fence, mode="sender"):
        with pytest.raises(BlockingIOError):
            op.apply(observed_forward=True, **options)
    assert not op.calls and not op.site.operation.exists() and selection.read_bytes() == old[0].read_bytes()
    op.flags.lose_start_ack = True
    with pytest.raises(TimeoutError, match="start receipt"):
        op.apply(observed_forward=True, **options)
    with hold_sender_fence(fence, mode="maintenance") as lease:
        with pytest.raises(ValueError, match="paused for a different operation"):
            lease.pause_sender("f" * 64)
        assert lease.pause_sender(op.site.reference[1])["status"] == "paused"
    calls = op.calls[:]
    lock.rename(lock.with_name("retained-inode"))
    lock.touch(mode=0o600)
    with pytest.raises(ValueError, match="sealed inode"):
        op.apply(observed_forward=True, **options)
    assert op.calls == calls
    lock.unlink()
    lock.with_name("retained-inode").rename(lock)
    phase = lock.with_name(_PHASE_NAME)
    saved = phase.with_name("retained-phase")
    phase.rename(saved)
    with pytest.raises(ValueError, match="retained sender fence handoff"):
        op.apply(observed_forward=True, **options)
    assert not phase.exists() and op.calls == calls
    saved.rename(phase)
    assert op.apply(observed_forward=True, **options)["sender_fence_sha256"] == fence[1]
    with hold_sender_fence(fence, mode="sender") as lease:
        with pytest.raises(ValueError, match="not ready"):
            lease.require_sender_ready("e" * 64)


@pytest.mark.parametrize("fault", ["other-scope", "wrong-live-load"])
def test_observed_custody_requires_exact_baseline_scope_and_live_process(maintenance, fault):
    from field_ubuntu_sender_fence import hold_sender_fence

    op = maintenance
    options, old, _, selection = op.configure_observed_forward(
        fenced=True, baseline_fence_sha256="e" * 64 if fault == "other-scope" else None,
    )
    if fault == "wrong-live-load":
        load = options["read_baseline_source"]
        options["read_baseline_source"] = lambda **kwargs: dict(load(**kwargs), load_id="d" * 64)
    expected = "baseline.*fence" if fault == "other-scope" else "original observed load identity"
    with pytest.raises(ValueError, match=expected):
        op.apply(observed_forward=True, **options)
    assert not [call for call in op.calls if isinstance(call, tuple)] and selection.read_bytes() == old[0].read_bytes()
    with hold_sender_fence(op.flags.sender_fence, mode="maintenance") as lease:
        assert lease.pause_sender("4" * 64)["status"] == "paused"


def test_lost_pause_handoff_ack_reuses_retained_lineage_before_any_stop(maintenance, monkeypatch):
    from field_ubuntu_sender_fence import SenderFence

    op = maintenance
    options, _, _, _ = op.configure_observed_forward(fenced=True)
    handoff = SenderFence.handoff_paused_sender
    attempts = []

    def lose_ack(lease, predecessor, operation):
        result = handoff(lease, predecessor, operation)
        attempts.append((predecessor, operation))
        if len(attempts) == 1:
            raise TimeoutError("lost pause handoff acknowledgement")
        return result

    monkeypatch.setattr(SenderFence, "handoff_paused_sender", lose_ack)
    with pytest.raises(TimeoutError, match="pause handoff acknowledgement"):
        op.apply(observed_forward=True, **options)
    assert not [call for call in op.calls if isinstance(call, tuple)] and not op.marker.exists()
    assert op.apply(observed_forward=True, **options)["status"] == "forward_only"
    assert attempts == [("4" * 64, op.site.reference[1])] * 2
    assert [call for call in op.calls if isinstance(call, tuple)] == [("stop", 101), ("start", 102)]


def test_prospective_home_broadcast_uses_exact_quiet_lease_without_changing_stock_scope(maintenance):
    operation = maintenance
    operation.configure_home_notice()
    assert operation.apply()["active_process"]["pid"] == 102
    assert operation.scope["home_restart_notice_targets"] == 1 and not operation.marker.exists()
    assert [call for call in operation.calls if isinstance(call, tuple)] == [("stop", 101), ("start", 102)]


def test_existing_restart_notice_is_blocking_even_with_a_quiet_grant(maintenance):
    operation = maintenance
    operation.configure_home_notice()
    existing = operation.home / ".restart_pending.json"
    existing.write_text("{}")
    with pytest.raises(ValueError, match="stock startup obligations"):
        operation.apply()
    assert existing.exists() and not operation.marker.exists() and not operation.site.worker.exists()
    assert not [call for call in operation.calls if isinstance(call, tuple)]


def test_ambiguous_stop_holds_owned_lease_until_exact_retirement_then_recovers(maintenance):
    operation = maintenance
    operation.flags.lose_stop = True
    with pytest.raises((TimeoutError, ValueError)):
        operation.apply()
    assert operation.marker.exists() and not operation.site.worker.exists()
    operation.site.service.stop(UNIT, operation.site.service.current)
    assert operation.apply()["active_process"]["pid"] == 102
    assert not operation.marker.exists()
    assert [call for call in operation.calls if isinstance(call, tuple)] == [("stop", 101), ("start", 102)]


def test_lost_start_acknowledgement_reads_durable_native_proof_on_retry(maintenance):
    operation = maintenance
    operation.flags.lose_start_ack = True
    with pytest.raises(TimeoutError, match="start receipt"):
        operation.apply()
    assert not operation.marker.exists()
    assert operation.apply()["start_job_id"] == JOB
    assert [call for call in operation.calls if isinstance(call, tuple)] == [("stop", 101), ("start", 102)]


def test_recovery_preserves_a_foreign_drain_replacement(maintenance):
    operation = maintenance
    operation.flags.lose_stop = True
    with pytest.raises((TimeoutError, ValueError)):
        operation.apply()
    replacement = operation.marker.with_name("replacement")
    replacement.write_bytes(operation.marker.read_bytes())
    replacement.chmod(0o600)
    replacement.replace(operation.marker)
    inode = operation.marker.stat().st_ino
    operation.site.service.stop(UNIT, operation.site.service.current)
    with pytest.raises(ValueError, match="marker changed"):
        operation.apply()
    assert operation.marker.stat().st_ino == inode and not operation.site.worker.exists()


def test_rollback_uses_independent_drain_and_restores_old_plugin(maintenance):
    operation = maintenance
    operation.apply()
    with pytest.raises(ValueError):
        operation.apply(rollback_approval=operation.site.approval, rollback_drain=operation.rollback_drain)
    assert not operation.marker.exists()
    result = operation.apply(rollback_approval=operation.site.rollback_approval, rollback_drain=operation.rollback_drain)
    assert result["status"] == "rolled_back" and result["active_process"]["pid"] == 103
    assert not operation.marker.exists() and operation.site.worker.exists()
    assert [call for call in operation.calls if isinstance(call, tuple)] == [
        ("stop", 101), ("start", 102), ("stop", 102), ("start", 103),
    ]


def test_single_stop_switch_proves_candidate_and_restores_original_after_retirement(maintenance):
    op = maintenance
    options, rollback, _, candidate_pin, original_pin = op.configure_unit_transition()
    started = op.apply(**options)
    assert started["unit_sha256"] == candidate_pin
    assert op.apply(**options) == started
    with pytest.raises(ValueError, match="approval"):
        op.apply(**options, **(rollback | {"unit_rollback_approval": None}))
    assert op.site.service.current["pid"] == 102
    restored = op.apply(**options, **rollback)
    assert restored["status"] == "rolled_back" and restored["unit_sha256"] == original_pin
    assert op.apply(**options, **rollback) == restored
    assert [call for call in op.calls if isinstance(call, tuple)] == [
        ("stop", 101), ("unit", "applied"), ("start", 102),
        ("stop", 102), ("unit", "restored"), ("start", 103),
    ]


def test_unproved_candidate_cache_never_restarts_old_or_candidate(maintenance):
    op = maintenance
    options, _, _, _, _ = op.configure_unit_transition()
    op.flags.skip_reload = True
    for _ in range(2):
        with pytest.raises(ValueError, match="reload outcome unknown"):
            op.apply(**options)
    assert [call for call in op.calls if isinstance(call, tuple)] == [("stop", 101), ("unit", "applied")]


def test_observer_authority_is_verified_before_the_maintenance_stop(maintenance):
    op = maintenance
    options, _, selection, _, _ = op.configure_unit_transition()
    selection.unlink()
    with pytest.raises(ValueError, match="observer|approval"):
        op.apply(**options)
    assert not [call for call in op.calls if isinstance(call, tuple)]


def test_pid_executable_is_checked_separately_from_the_lexical_launcher(maintenance):
    op = maintenance
    options, _, _, _, _ = op.configure_unit_transition()
    exe = options["proc_root"] / "101" / "exe"
    exe.unlink()
    exe.symlink_to("/unverified/python3.14")
    with pytest.raises(ValueError, match="process executable"):
        op.apply(**options)
    assert not [call for call in op.calls if isinstance(call, tuple)]


def test_running_operation_rejects_rebinding_its_unit_transition_state(maintenance):
    op = maintenance
    options, rollback, _, _, _ = op.configure_unit_transition()
    op.apply(**options)
    reference, approval = options["unit_transition"]
    unit_plan = json.loads(reference[0].read_bytes())
    unit_plan["operation_directory"] += "-replacement"
    replacement = _seal(reference[0].with_name("replacement-plan"), unit_plan)
    replacing_grant = _seal(approval[0].with_name("replacement-grant"), {
        "operation": "apply_e3_ubuntu_observer_unit", "plan_sha256": replacement[1],
        "manager_reload": True, "approved": True,
    })
    rollback_file = rollback["unit_rollback_approval"][0]
    restore_grant = json.loads(rollback_file.read_bytes())
    restore_grant["plan_sha256"] = replacement[1]
    rollback["unit_rollback_approval"] = _seal(rollback_file.with_name("replacement-restore"), restore_grant)
    options["unit_transition"] = replacement, replacing_grant
    with pytest.raises(ValueError, match="another exact plan or approval"):
        op.apply(**options, **rollback)
    assert op.site.service.current["pid"] == 102


@pytest.mark.parametrize("pid", [101, 103])
def test_old_disk_digest_cannot_replace_loaded_writer_evidence(maintenance, pid):
    op = maintenance
    options, rollback, _, _, _ = op.configure_unit_transition()
    op.flags.missing_loaded_pid = pid
    if pid == 101:
        with pytest.raises(ValueError, match="authorized predecessor"):
            op.apply(**options)
        assert not [call for call in op.calls if isinstance(call, tuple)]
        return
    op.apply(**options)
    for _ in range(2):
        with pytest.raises(ValueError, match="exact plugin"):
            op.apply(**options, **rollback)
    assert sha256(op.site.plugin.read_bytes()).hexdigest() == op.site.old_pin
    assert op.calls.count(("start", 103)) == 1


def test_observed_forward_uses_real_selector_once_without_opening_production_path(maintenance, monkeypatch):
    import field_ubuntu_maintenance_operator as subject
    from field_native_start import _sender_inputs

    op = maintenance
    options, old, new, selection = op.configure_observed_forward()
    with pytest.raises(ValueError, match="rollback"):
        op.apply(**options)
    assert selection.read_bytes() == old[0].read_bytes() and not op.calls
    original = subject.transition_ubuntu_observer_reference
    attempts = []

    def with_lost_reply(**kwargs):
        attempts.append(kwargs["reconcile"])
        result = original(**kwargs)
        if not kwargs["reconcile"]:
            raise TimeoutError("lost selector confirmation")
        return result

    monkeypatch.setattr(subject, "transition_ubuntu_observer_reference", with_lost_reply)
    with pytest.raises(TimeoutError, match="selector confirmation"):
        op.apply(observed_forward=True, **options)
    assert selection.read_bytes() == new[0].read_bytes()
    result = op.apply(observed_forward=True, **options)
    assert result["status"] == "forward_only" and "authorized" not in result
    assert result["selected_reference_sha256"] == new[1]
    with pytest.raises(ValueError, match="sender deployment"):
        _sender_inputs(_seal(selection.with_name("forward-only-receipt"), result), "4" * 64, "3" * 64)
    assert attempts == [False, True] and result["active_process"]["pid"] == 102
    assert [call for call in op.calls if isinstance(call, tuple)] == [("stop", 101), ("start", 102)]


def test_observed_rollback_reconciles_reference_and_start_without_reactuation(maintenance, monkeypatch):
    import field_ubuntu_maintenance_operator as subject

    op = maintenance
    forward_options, old, _, selection = op.configure_observed_forward(fenced=True)
    forward = op.apply(observed_forward=True, **forward_options)
    options = op.configure_observed_rollback(forward_options, forward)
    original = subject.transition_ubuntu_observer_reference
    attempts = []

    def lose_restore_reply(**kwargs):
        attempts.append((kwargs["direction"], kwargs["reconcile"]))
        result = original(**kwargs)
        if not kwargs["reconcile"]:
            raise TimeoutError("lost restore confirmation")
        return result

    monkeypatch.setattr(subject, "transition_ubuntu_observer_reference", lose_restore_reply)
    with pytest.raises(ValueError, match="rollback integration"):
        op.apply(**options)
    assert op.site.service.current["pid"] == 102
    with pytest.raises(TimeoutError, match="restore confirmation"):
        op.apply(observed_rollback=True, **options)
    assert selection.read_bytes() == old[0].read_bytes() and not op.marker.exists()
    assert sha256(op.site.plugin.read_bytes()).hexdigest() == op.site.new_pin
    approval_path, approval_pin = options["rollback_approval"]
    missing = options | {"rollback_approval": (approval_path.with_name("missing-rollback-approval"), approval_pin)}
    with pytest.raises((ValueError, FileNotFoundError)):
        op.apply(observed_rollback=True, **missing)
    assert sha256(op.site.plugin.read_bytes()).hexdigest() == op.site.new_pin and op.site.service.current is None
    op.flags.lose_start_ack = True
    with pytest.raises(TimeoutError, match="start receipt"):
        op.apply(observed_rollback=True, **options)
    restored = op.apply(observed_rollback=True, **options)
    assert restored["schema"] == "hermes-e3-ubuntu-observed-candidate-rollback-local-v1"
    assert restored["status"] == "rolled_back_local" and "authorized" not in restored
    assert restored["sender_fence_sha256"] == forward["sender_fence_sha256"] == op.flags.sender_fence[1]
    assert restored["active_process"]["pid"] == 103 and restored["unit_sha256"] == forward["unit_sha256"]
    assert restored["candidate_start_job_id"] == forward["start_job_id"] and restored["start_job_id"] != forward["start_job_id"]
    assert restored["selected_reference_sha256"] == old[1]
    assert sha256(op.site.plugin.read_bytes()).hexdigest() == op.site.old_pin and op.site.worker.exists()
    assert op.apply(observed_rollback=True, **options) == restored
    assert attempts == [("baseline", False), ("baseline", True)]
    assert [call for call in op.calls if isinstance(call, tuple)] == [
        ("stop", 101), ("start", 102), ("stop", 102), ("start", 103),
    ]


def test_controlled_same_unit_uses_native_readers_and_preserves_exact_transaction_receipts(maintenance):
    from field_ubuntu_maintenance_operator import maintain_ubuntu_controlled

    op = maintenance
    fixture, old, new, selection = op.configure_observed_forward(fenced=True)
    inputs = op.native_inputs(fixture)
    forward = maintain_ubuntu_controlled(op.site.reference, **inputs)
    assert forward["schema"] == "hermes-e3-ubuntu-observed-candidate-forward-local-v1"
    assert forward["status"] == "forward_only" and "authorized" not in forward
    assert forward["start_job_id"] == JOB and forward["selected_reference_sha256"] == new[1]
    assert selection.read_bytes() == new[0].read_bytes()
    assert maintain_ubuntu_controlled(op.site.reference, **inputs) == forward
    rollback_options = op.configure_observed_rollback(fixture, forward)
    rollback = {key: rollback_options[key] for key in (
        "rollback_approval", "rollback_drain", "observer_reference_restore_approval",
    )}
    restored = maintain_ubuntu_controlled(op.site.reference, **inputs, **rollback)
    assert restored["schema"] == "hermes-e3-ubuntu-observed-candidate-rollback-local-v1"
    assert restored["status"] == "rolled_back_local" and "authorized" not in restored
    assert restored["candidate_start_job_id"] == forward["start_job_id"]
    assert restored["candidate_start_receipt_sha256"] == forward["start_receipt_sha256"]
    assert restored["unit_sha256"] == forward["unit_sha256"]
    assert restored["sender_fence_sha256"] == forward["sender_fence_sha256"] == op.flags.sender_fence[1]
    assert restored["selected_reference_sha256"] == old[1] and selection.read_bytes() == old[0].read_bytes()
    assert maintain_ubuntu_controlled(op.site.reference, **inputs, **rollback) == restored
    assert [call for call in op.calls if isinstance(call, tuple)] == [
        ("stop", 101), ("start", 102), ("stop", 102), ("start", 103),
    ]


def test_controlled_same_unit_rejects_substituted_manager_or_missing_writer_before_stop(maintenance):
    from field_ubuntu_maintenance_operator import maintain_ubuntu_controlled

    op = maintenance
    fixture, old, _, selection = op.configure_observed_forward(fenced=True)
    inputs = op.native_inputs(fixture)
    with pytest.raises(TypeError, match="bus_factory"):
        maintain_ubuntu_controlled(op.site.reference, **inputs, bus_factory=lambda: pytest.fail("substituted manager"))
    without_writer = dict(inputs, read_writer=lambda *_: None)
    with pytest.raises(ValueError, match="profile or writer evidence differs"):
        maintain_ubuntu_controlled(op.site.reference, **without_writer)
    assert not op.marker.exists() and selection.read_bytes() == old[0].read_bytes()
    assert not any(isinstance(call, tuple) for call in op.calls)


def test_ready_fence_allows_settled_readback_but_blocks_rollback_mutation(maintenance):
    from field_ubuntu_sender_fence import hold_sender_fence

    op = maintenance
    forward_options, _, _, _ = op.configure_observed_forward(fenced=True)
    forward = op.apply(observed_forward=True, **forward_options)
    options = op.configure_observed_rollback(forward_options, forward)
    with hold_sender_fence(op.flags.sender_fence, mode="maintenance") as lease:
        lease.resume_sender(op.site.reference[1], "e" * 64)
    assert op.apply(observed_forward=True, **forward_options) == forward
    with pytest.raises(ValueError, match="already ready"):
        op.apply(observed_rollback=True, **options)
    assert [call for call in op.calls if isinstance(call, tuple)] == [("stop", 101), ("start", 102)]


@pytest.mark.parametrize("fault", ["candidate-job", "restore-grant", "journal", "restored-load"])
def test_observed_rollback_fails_closed_on_missing_job_grant_or_runtime_evidence(maintenance, fault):
    op = maintenance
    forward_options, old, new, selection = op.configure_observed_forward()
    forward = op.apply(observed_forward=True, **forward_options)
    overrides = {"candidate_start_job_id": "/org/freedesktop/systemd1/job/999"} if fault == "candidate-job" else {}
    options = op.configure_observed_rollback(forward_options, forward, **overrides)
    if fault == "restore-grant":
        options["observer_reference_restore_approval"] = options["observer_reference_approval"]
    if fault == "journal":
        op.flags.late_stock_work = True
    if fault == "restored-load":
        reader = options["read_baseline_source"]
        options["read_baseline_source"] = lambda **kwargs: dict(reader(**kwargs), loaded_plugin_sha256=op.site.new_pin)
    with pytest.raises(ValueError):
        op.apply(observed_rollback=True, **options)
    prior_calls = [call for call in op.calls if isinstance(call, tuple)]
    if fault in {"candidate-job", "restore-grant"}:
        assert prior_calls[-1] == ("start", 102) and selection.read_bytes() == new[0].read_bytes()
    elif fault == "journal":
        assert prior_calls[-1] == ("stop", 102) and selection.read_bytes() == new[0].read_bytes()
    else:
        assert prior_calls[-1] == ("start", 103) and selection.read_bytes() == old[0].read_bytes()
        with pytest.raises(ValueError, match="source proof"):
            op.apply(observed_rollback=True, **options)
        assert op.calls.count(("start", 103)) == 1


@pytest.mark.parametrize("applied", [True, False])
def test_uncertain_observed_plugin_restore_is_only_reconciled_by_readback(maintenance, monkeypatch, applied):
    op = maintenance
    forward_options, old, _, selection = op.configure_observed_forward()
    forward = op.apply(observed_forward=True, **forward_options)
    options = op.configure_observed_rollback(forward_options, forward)
    atomic_file = op.site.operator._file
    attempts = []

    def lose_restore_ack(path, raw, **kwargs):
        if path != op.site.plugin:
            return atomic_file(path, raw, **kwargs)
        attempts.append(kwargs)
        if applied:
            atomic_file(path, raw, **kwargs)
        raise TimeoutError("lost plugin restore confirmation")

    monkeypatch.setattr(op.site.operator, "_file", lose_restore_ack)
    with pytest.raises(TimeoutError, match="plugin restore confirmation"):
        op.apply(observed_rollback=True, **options)
    assert selection.read_bytes() == old[0].read_bytes() and op.site.service.current is None
    if applied:
        assert op.apply(observed_rollback=True, **options)["status"] == "rolled_back_local"
    else:
        with pytest.raises(ValueError, match="plugin restoration outcome unknown"):
            op.apply(observed_rollback=True, **options)
        assert op.site.service.current is None and sha256(op.site.plugin.read_bytes()).hexdigest() == op.site.new_pin
    assert attempts == [{"replace": True}]


@pytest.mark.parametrize("fault", ["quiet-grant", "profile", "stock-after-stop"])
def test_unbound_authority_or_actionable_stock_never_starts_candidate(maintenance, fault):
    operation = maintenance
    options = {}
    if fault == "quiet-grant":
        options["drain"] = (operation.drain[0], (operation.drain[1][0], "f" * 64))
    elif fault == "profile":
        operation.flags.profile_drift = True
    else:
        operation.configure_home_notice()
        operation.flags.late_stock_work = True
    with pytest.raises(ValueError):
        operation.apply(**options)
    assert not operation.site.worker.exists() and not operation.marker.exists()
    assert [call for call in operation.calls if isinstance(call, tuple)] == ([("stop", 101)] if fault == "stock-after-stop" else [])
