"""Exercise the exactly scoped Mac predecessor permission change in a private fixture."""

from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import plistlib
import stat
from subprocess import CompletedProcess

import pytest

from test_field_resident_stage import _reference, site
from test_prepare_activation import _put, activation


@pytest.fixture
def proposed(site):
    from field_resident_stage import prepare_resident_stage

    original = json.loads(site["activation_plan"][0].read_bytes())
    tree = Path(original["baseline"]["source_controller_dir"])
    for path in tree.rglob("*"):
        path.chmod(0o700 if path.is_dir() else 0o600)
    tree.chmod(0o700)

    output = prepare_resident_stage(**site)
    plan = _reference(output / "cutover-plan.json")
    value = json.loads(plan[0].read_bytes())
    approval = _put(output.parent / "seal-approval.json", {
        "operation": "seal_e3_predecessor_permissions",
        "approved": True,
        "plan_sha256": plan[1],
    }, mode=0o400)
    live = Path(value["live_plist"])

    class Supervisor:
        lock_directory = Path(value["launchd"]["lock_directory"])
        plist = live
        active = False
        command = plistlib.loads(live.read_bytes())["ProgramArguments"]
        pid = 123
        state = "running"

        @contextmanager
        def exclusive(self, service):
            assert service == value["launchd"]["service"] and not self.active
            self.active = True
            try:
                yield
            finally:
                self.active = False

        def query(self, service):
            assert self.active and service == value["launchd"]["service"]
            declared = plistlib.loads(live.read_bytes())["EnvironmentVariables"]
            arguments = "\n".join("\t\t" + arg for arg in self.command)
            environment = "\n".join(f"\t\t{name} => {member}" for name, member in declared.items())
            stdout = (f"\tpath = {live}\n\tstate = {self.state}\n\tpid = {self.pid}\n"
                      f"\targuments = {{\n{arguments}\n\t}}\n"
                      f"\tenvironment = {{\n{environment}\n\t}}\n")
            return CompletedProcess([], 0, stdout, "")

    return plan, _reference(approval), value, tree, Supervisor()


def _apply(proposed):
    from field_resident_permission_seal import seal_predecessor_permissions

    plan, approval, _, _, supervisor = proposed
    return seal_predecessor_permissions(plan, approval=approval, supervisor=supervisor, query_launchd=supervisor.query)


def _snapshot(value, tree):
    settings = (Path(value["config"][0]), *(Path(value["targets"]["predecessor"][key][0])
                                          for key in ("policy", "template")))
    protected = (Path(value["live_plist"]), Path(value["store"]["path"]))
    approved = (tree, *tree.rglob("*"), *settings)
    digests = {path: (path.stat().st_ino, stat.S_IMODE(path.stat().st_mode),
                      sha256(path.read_bytes()).hexdigest() if path.is_file() else None)
               for path in (*approved, *protected)}
    return approved, protected, digests


@pytest.mark.parametrize("site", ["writable-predecessor"], indirect=True)
def test_seals_only_exact_tree_and_settings_and_reuses_verified_receipt(proposed):
    _, _, value, tree, _ = proposed
    approved, protected, before = _snapshot(value, tree)
    receipt = _apply(proposed)
    assert receipt["state"] == "sealed" and receipt["source_files"] == 96
    assert _apply(proposed) == receipt

    _, _, after = _snapshot(value, tree)
    for path in approved:
        inode, mode, digest = before[path]
        assert after[path] == (inode, mode & ~0o200, digest)
    for path in protected:
        assert after[path] == before[path]


@pytest.mark.parametrize("site", ["writable-predecessor"], indirect=True)
@pytest.mark.parametrize("damage", ["approval", "lock", "service", "bytes", "hardlink", "symlink", "db",
                                    "extra-directory", "plist-mode", "stopped"])
def test_rejects_unbound_approval_source_or_service_without_mode_change(proposed, damage):
    plan, approval, value, tree, supervisor = proposed
    path = tree / "private_feishu_service.py"
    if damage == "approval":
        approval = approval[0], "0" * 64
    elif damage == "lock":
        supervisor.lock_directory = supervisor.lock_directory.parent
    elif damage == "service":
        supervisor.command = ["wrong service"]
    elif damage == "stopped":
        supervisor.state = "waiting"
    elif damage == "bytes":
        path.write_bytes(b"not the frozen service")
    elif damage == "hardlink":
        os.link(path, tree.parent / "same-owner-hardlink")
    elif damage == "symlink":
        alternate = tree.parent / "outside-service.py"
        path.rename(alternate)
        path.symlink_to(alternate)
    elif damage == "db":
        database = Path(value["store"]["path"])
        old = database.with_suffix(".original")
        database.rename(old)
        database.write_bytes(old.read_bytes())
        database.chmod(0o600)
    elif damage == "extra-directory":
        (tree / "empty").mkdir(mode=0o700)
    elif damage == "plist-mode":
        Path(value["live_plist"]).chmod(0o400)
    _, _, before = _snapshot(value, tree)
    with pytest.raises((ValueError, RuntimeError)):
        _apply((plan, approval, value, tree, supervisor))
    assert _snapshot(value, tree)[2] == before


@pytest.mark.parametrize("site", ["writable-predecessor"], indirect=True)
def test_failed_seal_restores_modes_and_can_be_retried(proposed, monkeypatch):
    from field_resident_permission_seal import _change_mode

    _, _, value, tree, _ = proposed
    before = _snapshot(value, tree)[2]
    calls = 0

    def interrupt(fd, mode):
        nonlocal calls
        calls += 1
        if calls == 4:
            raise OSError("isolated permission write failed")
        _change_mode(fd, mode)

    with monkeypatch.context() as mocks:
        mocks.setattr("field_resident_permission_seal._change_mode", interrupt)
        with pytest.raises(OSError):
            _apply(proposed)
    assert _snapshot(value, tree)[2] == before
    assert _apply(proposed)["state"] == "sealed"


@pytest.mark.parametrize("site", ["writable-predecessor"], indirect=True)
@pytest.mark.parametrize("drift", ["owner-write", "execute", "replacement"])
def test_receipt_cannot_hide_live_mode_or_identity_drift(proposed, drift):
    _, _, value, _, _ = proposed
    _apply(proposed)
    target = Path(value["config"][0])
    if drift == "replacement":
        copy = target.with_suffix(".replacement")
        copy.write_bytes(target.read_bytes())
        copy.chmod(0o400)
        copy.replace(target)
    else:
        target.chmod(0o600 if drift == "owner-write" else 0o500)
    with pytest.raises(ValueError):
        _apply(proposed)


@pytest.mark.parametrize("site", ["writable-predecessor"], indirect=True)
def test_mid_seal_plist_replacement_restores_source_modes(proposed, monkeypatch):
    from field_resident_permission_seal import _change_mode

    _, _, value, tree, _ = proposed
    live = Path(value["live_plist"])
    modes = {path: stat.S_IMODE(path.stat().st_mode) for path in (tree, *tree.rglob("*"))}
    replaced = False

    def replace_live_plist(fd, mode):
        nonlocal replaced
        if not replaced:
            copy = live.with_suffix(".replacement")
            copy.write_bytes(live.read_bytes())
            copy.chmod(0o600)
            copy.replace(live)
            replaced = True
        _change_mode(fd, mode)

    monkeypatch.setattr("field_resident_permission_seal._change_mode", replace_live_plist)
    with pytest.raises(ValueError, match="running predecessor"):
        _apply(proposed)
    assert all(stat.S_IMODE(path.stat().st_mode) == mode for path, mode in modes.items())
