"""Contract coverage for the read-only Ubuntu service/cgroup fence."""

from hashlib import sha256
import os
from subprocess import CompletedProcess

import pytest


SERVICE = "hermes-gateway.service"
CONTROL_GROUP = "/user.slice/user-1000.slice/user@1000.service/app.slice/hermes-gateway.service"
OLD_INVOCATION = "a" * 32


@pytest.fixture
def unit(tmp_path):
    proc = tmp_path / "proc"
    tree = tmp_path / "cgroup"
    directory = tree / CONTROL_GROUP.lstrip("/")
    directory.mkdir(parents=True)
    (tree / "cgroup.controllers").write_text("cpu\n")
    (directory / "cgroup.events").write_text("populated 1\nfrozen 0\n")
    old = proc / "45"
    old.mkdir(parents=True)
    (old / "stat").write_text("45 (hermes worker (old)) S " + " ".join(["0"] * 18 + ["4112"] + ["0"] * 8))
    (old / "cgroup").write_text("0::" + CONTROL_GROUP + "\n")
    fragment = tmp_path / SERVICE
    fragment.write_bytes(b"[Service]\nType=notify\n")
    properties = {"ActiveState":"active", "SubState":"running", "MainPID":"45", "InvocationID":OLD_INVOCATION,
                  "Job":"", "ControlGroup":CONTROL_GROUP, "NRestarts":"0", "FragmentPath":str(fragment),
                  "DropInPaths":"", "ExecStart":"{ path=/verified/hermes ; argv[]=/verified/hermes gateway ; "
                  "ignore_errors=no ; start_time=[2026-11-24] ; stop_time=[n/a] ; pid=45 ; code=(null) ; status=0/0 }",
                  "ExecStop":"",
                  "ExecStopPost":"", "Restart":"always", "KillMode":"mixed", "TimeoutStopUSec":"3min 30s",
                  "NeedDaemonReload":"no"}

    def read(expected=None, *, execute=None):
        from field_ubuntu_systemd import observe_unit

        def run(argv, **options):
            assert argv[:4] == ["/usr/bin/systemctl", "--user", "show", "--no-pager"]
            assert argv[-1] == SERVICE and options["check"] is True
            return CompletedProcess(argv, 0, "\n".join(f"{key}={value}" for key, value in properties.items()), "")

        return observe_unit(retiring=expected, proc_root=proc, cgroup_root=tree, run=execute or run)

    return properties, fragment, old, directory, read


def test_running_identity_binds_exact_proc_cgroup_unit_and_owner(unit):
    properties, fragment, _, _, read = unit
    actual = read()
    assert actual["state"] == "running" and actual["control_group"] == CONTROL_GROUP
    assert actual["process"] == {"pid":45, "invocation_sha256":sha256(OLD_INVOCATION.encode()).hexdigest(),
                                 "start_time":4112}
    assert not actual["job_pending"] and not actual["cgroup_empty"] and actual["retired_pids"] == []
    assert actual["uid"] == os.getuid()
    pin = actual["unit_sha256"]
    properties["ExecStart"] = properties["ExecStart"].replace("pid=45", "pid=76")
    assert read()["unit_sha256"] == pin
    properties["ExecStart"] = properties["ExecStart"].replace("hermes gateway", "hermes gateway --wrong")
    assert read()["unit_sha256"] != pin
    pin = read()["unit_sha256"]
    fragment.write_bytes(b"[Service]\nType=simple\n")
    assert read()["unit_sha256"] != pin


def test_stopped_fence_requires_approved_cgroup_and_old_process_exit(unit):
    properties, _, old, directory, read = unit
    prior = read()
    retiring = dict(prior["process"], control_group=prior["control_group"])
    properties.update(ActiveState="inactive", SubState="dead", MainPID="0", InvocationID="", ControlGroup="")
    with pytest.raises(ValueError, match="retiring"):
        read()
    assert read(retiring)["retired_pids"] == []
    (old / "stat").unlink()
    assert not read(retiring)["cgroup_empty"]
    (directory / "cgroup.events").write_text("populated 0\nfrozen 0\n")
    actual = read(retiring)
    assert actual["state"] == "stopped" and actual["process"] is None
    assert actual["retired_pids"] == [45] and actual["cgroup_empty"]
    assert actual["unit_sha256"] == prior["unit_sha256"]


def test_stopped_fence_accounts_for_both_approved_retiring_invocations(unit):
    properties, _, old, directory, read = unit
    actual = read()
    retiring = dict(actual["process"], control_group=CONTROL_GROUP)
    second = dict(retiring, pid=46, start_time=5090, invocation_sha256="3" * 64)
    properties.update(ActiveState="inactive", SubState="dead", MainPID="0", InvocationID="", ControlGroup="")
    (old / "stat").unlink()
    (directory / "cgroup.events").write_text("populated 0\n")
    assert read([second, retiring])["retired_pids"] == [45, 46]


@pytest.mark.parametrize("defect", ["foreign", "job", "changed", "duplicate", "unbound-drop-in", "non-v2",
                                    "reload-required"])
def test_unknown_or_changing_service_facts_do_not_prove_quiescence(unit, defect):
    properties, fragment, old, directory, read = unit
    if defect == "foreign":
        (old / "cgroup").write_text("0::/elsewhere\n")
    elif defect == "job":
        properties["Job"] = "7/org/freedesktop/systemd1/job/7"
    elif defect == "unbound-drop-in":
        properties["DropInPaths"] = str(fragment.with_name("missing.conf"))
    elif defect == "non-v2":
        (directory.parents[4] / "cgroup.controllers").unlink()
    elif defect == "reload-required":
        properties["NeedDaemonReload"] = "yes"

    calls = 0

    def run(argv, **options):
        nonlocal calls
        calls += 1
        if defect == "changed" and calls > 1:
            properties["InvocationID"] = "b" * 32
        raw = "\n".join(f"{key}={value}" for key, value in properties.items())
        if defect == "duplicate":
            raw += "\nMainPID=44"
        return CompletedProcess(argv, 0, raw, "")

    with pytest.raises(ValueError):
        read(execute=run)
