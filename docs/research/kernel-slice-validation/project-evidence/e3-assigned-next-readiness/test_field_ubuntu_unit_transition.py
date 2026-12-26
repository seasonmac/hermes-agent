"""Exercise the fixed stopped-only systemd drop-in transition on isolated fixtures."""

from hashlib import sha256
import json
import os
from pathlib import Path
import socket
from subprocess import CompletedProcess, TimeoutExpired

import pytest

from field_ubuntu_stage import TARGET
from field_ubuntu_systemd import SERVICE, _unit_digest


PIN = "2" * 64
CGROUP = "/user.slice/user@1000.service/app.slice/hermes-gateway.service"
RELOAD = ["/usr/bin/systemctl", "--user", "daemon-reload"]


def seal(path, value):
    raw = json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    path.write_bytes(raw)
    path.chmod(0o400)
    return str(path), sha256(raw).hexdigest()


@pytest.fixture
def setup(tmp_path, request):
    disable_restart = getattr(request, "param", False)
    fragment = tmp_path / SERVICE
    fragment.write_bytes(b"[Service]\nType=simple\n")
    drop = tmp_path / (SERVICE + ".d") / "90-hermes-e3-sender-observer.conf"
    launcher = tmp_path / "package" / "hermes"
    launcher.parent.mkdir(mode=0o700)
    launcher.write_bytes(b"observer launcher\n")
    launcher.chmod(0o400)
    python = "/approved/installed/bin/python"
    replacement = f"{python} -I -B {launcher} gateway run"
    body = f"[Service]\nExecStart=\nExecStart={replacement}\n".encode()
    if disable_restart:
        body += b"Restart=no\n"
    proc = tmp_path / "proc"
    proc.mkdir()
    cgroup = tmp_path / "cgroup"
    cgroup.mkdir()
    (cgroup / "cgroup.controllers").write_text("cpu\n")
    old = {"pid": 42, "invocation_sha256": "a" * 64, "start_time": 1024}
    facts = {
        "ActiveState": "inactive", "SubState": "dead", "MainPID": "0", "InvocationID": "",
        "Job": "", "ControlGroup": "", "NRestarts": "0", "FragmentPath": str(fragment),
        "DropInPaths": "", "ExecStart": "{ path=/old/hermes ; argv[]=/old/hermes gateway run ; ignore_errors=no }",
        "ExecStop": "", "ExecStopPost": "", "Restart": "always", "KillMode": "mixed",
        "TimeoutStopUSec": "3min 30s", "NeedDaemonReload": "no",
    }
    after = dict(facts, DropInPaths=str(drop),
                 ExecStart=f"{{ path={python} ; argv[]={replacement} ; ignore_errors=no }}")
    if disable_restart:
        after["Restart"] = "no"
    drop.parent.mkdir()
    drop.write_bytes(body)
    system = {"target": TARGET, "service": SERVICE, "hostname": socket.gethostname(), "uid": os.geteuid(),
              "unit_sha256": _unit_digest(facts), "installed_version_sha256": PIN,
              "python": python, "profile": "/profile", "profiles": ["/profile"], "cgroup": CGROUP}
    plan = {"schema": "hermes-e3-ubuntu-unit-transition-v1", "system": system,
            "previous_process": old, "activation_plan_sha256": PIN,
            "fragment": [str(fragment), sha256(fragment.read_bytes()).hexdigest()],
            "after_unit_sha256": _unit_digest(after),
            "launcher": [str(launcher), sha256(launcher.read_bytes()).hexdigest()],
            "drop_in_sha256": sha256(body).hexdigest(), "operation_directory": str(tmp_path / "operation")}
    if disable_restart:
        plan["disable_automatic_restart"] = True
    drop.unlink()
    drop.parent.rmdir()
    approvals = tmp_path / "approvals"
    approvals.mkdir(mode=0o700)
    controls = {"facts": facts, "calls": [], "quiet": True, "reload": "ok", "checks": 0}
    reference = seal(approvals / "plan", plan)
    approval = seal(approvals / "approval", {"operation": "apply_e3_ubuntu_observer_unit",
                    "plan_sha256": reference[1], "manager_reload": True, "approved": True})
    rollback = seal(approvals / "rollback", {"operation": "restore_e3_ubuntu_observer_unit",
                    "plan_sha256": reference[1], "manager_reload": True, "approved": True,
                    "retired_candidate": None})

    def run(argv, **kwargs):
        assert kwargs["check"] is True and kwargs["timeout"] <= 15
        if argv == RELOAD:
            controls["calls"].append(argv)
            response = controls["reload"]
            if response != "lost-before":
                controls["facts"] = after if drop.exists() else facts
            if response != "ok":
                raise TimeoutExpired(argv, kwargs["timeout"])
            return CompletedProcess(argv, 0, "", "")
        assert argv[:4] == ["/usr/bin/systemctl", "--user", "show", "--no-pager"]
        assert argv[-1] == SERVICE
        raw = "\n".join(f"{key}={value}" for key, value in controls["facts"].items())
        return CompletedProcess(argv, 0, raw, "")

    def quiet():
        controls["checks"] += 1
        return controls["quiet"]

    def transition(**kwargs):
        from field_ubuntu_unit_transition import transition_ubuntu_unit

        options = dict(approval=approval, activation_plan_sha256=PIN, require_quiet=quiet, run=run,
                       proc_root=proc, cgroup_root=cgroup)
        return transition_ubuntu_unit(reference, **(options | kwargs))

    return transition, drop, body, controls, plan, rollback


@pytest.mark.parametrize("setup", [False, True], indirect=True, ids=["normal-service", "one-shot-maintenance"])
def test_one_stopped_transition_and_separately_granted_undo(setup):
    transition, drop, body, controls, plan, rollback = setup
    original = Path(plan["fragment"][0]).read_bytes()
    result = transition()
    assert result == {"phase": "applied", "unit_sha256": plan["after_unit_sha256"]}
    assert drop.read_bytes() == body and drop.stat().st_mode & 0o777 == 0o600
    assert controls["facts"]["Restart"] == ("no" if plan.get("disable_automatic_restart") else "always")
    assert transition() == result
    assert len(controls["calls"]) == 1 and controls["checks"] >= 3
    restored = transition(rollback_approval=rollback)
    assert restored == {"phase": "restored", "unit_sha256": plan["system"]["unit_sha256"]}
    assert transition(rollback_approval=rollback) == restored
    assert not drop.parent.exists() and Path(plan["fragment"][0]).read_bytes() == original
    assert controls["facts"]["Restart"] == "always"
    assert len(controls["calls"]) == 2


@pytest.mark.parametrize("defect", ["job", "stale", "external", "journal", "approval", "retiring", "parent"])
def test_unproved_fences_deny_drop_in_and_manager_reload(setup, defect):
    transition, drop, _, controls, plan, rollback = setup
    kwargs = {}
    if defect == "job":
        controls["facts"]["Job"] = "5 /org/freedesktop/systemd1/job/5"
    elif defect == "stale":
        controls["facts"]["NeedDaemonReload"] = "yes"
    elif defect == "external":
        drop.parent.mkdir()
        drop.write_bytes(b"external admin edit")
    elif defect == "journal":
        controls["quiet"] = False
    elif defect == "approval":
        kwargs["approval"] = rollback
    elif defect == "retiring":
        process = drop.parents[1] / "proc" / str(plan["previous_process"]["pid"])
        process.mkdir()
        (process / "stat").write_text("42 (hermes) S " + " ".join(["0"] * 18 + ["1024"]))
    elif defect == "parent":
        unrelated = drop.with_name("elsewhere")
        unrelated.mkdir(parents=True)
        unrelated.rename(drop.parents[1] / "unrelated")
        drop.parent.rmdir()
        drop.parent.symlink_to(drop.parents[1] / "unrelated", target_is_directory=True)
    with pytest.raises(ValueError):
        transition(**kwargs)
    assert not controls["calls"]
    if defect == "external":
        assert drop.read_bytes() == b"external admin edit"
    else:
        assert not drop.exists()


def test_reload_ack_loss_uses_exact_cache_and_never_replays_unknown_attempt(setup):
    transition, _, _, controls, _, _ = setup
    controls["reload"] = "lost-after"
    assert transition()["phase"] == "applied"
    assert transition()["phase"] == "applied"
    assert len(controls["calls"]) == 1


def test_no_second_reload_when_first_has_no_observed_effect(setup):
    transition, drop, _, controls, _, _ = setup
    controls["reload"] = "lost-before"
    for _ in range(2):
        with pytest.raises(ValueError, match="reload.*unknown"):
            transition()
    assert drop.is_file()
    assert len(controls["calls"]) == 1


def test_rollback_refuses_to_remove_same_bytes_with_foreign_identity(setup):
    transition, drop, body, controls, _, rollback = setup
    transition()
    replacement = drop.with_name("external.tmp")
    replacement.write_bytes(body)
    replacement.chmod(0o600)
    replacement.replace(drop)
    with pytest.raises(ValueError, match="custody"):
        transition(rollback_approval=rollback)
    assert drop.read_bytes() == body
    assert len(controls["calls"]) == 1


def test_acknowledged_cache_does_not_override_lost_file_custody(setup):
    transition, drop, body, controls, _, _ = setup

    def lose_custody():
        if controls["calls"]:
            replacement = drop.with_name("external.tmp")
            replacement.write_bytes(body)
            replacement.chmod(0o600)
            replacement.replace(drop)
        return True

    with pytest.raises(ValueError, match="custody"):
        transition(require_quiet=lose_custody)
    assert len(controls["calls"]) == 1


def test_rollback_reconciles_removal_lost_ack_without_repeating_reload(setup, monkeypatch):
    import field_ubuntu_unit_transition as subject

    transition, drop, _, controls, _, rollback = setup
    transition()
    sync = subject._sync

    def lost_removal(path, **kwargs):
        if path == drop.parent and not drop.exists():
            raise OSError("simulated loss immediately after unlink")
        return sync(path, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(subject, "_sync", lost_removal)
        with pytest.raises(ValueError):
            transition(rollback_approval=rollback)
    assert not drop.exists() and drop.parent.is_dir()
    assert len(controls["calls"]) == 1
    controls["reload"] = "lost-after"
    assert transition(rollback_approval=rollback)["phase"] == "restored"
    assert not drop.parent.exists() and len(controls["calls"]) == 2


def test_rollback_preserves_preexisting_directory_members(setup):
    transition, drop, _, controls, _, rollback = setup
    drop.parent.mkdir(mode=0o700)
    original = drop.parent / "admin-notes.txt"
    original.write_text("belongs to the operator\n")
    before = drop.parent.stat()
    transition()
    assert transition(rollback_approval=rollback)["phase"] == "restored"
    assert os.path.samestat(before, drop.parent.stat()) and not drop.exists()
    assert original.read_text() == "belongs to the operator\n"
    assert len(controls["calls"]) == 2
