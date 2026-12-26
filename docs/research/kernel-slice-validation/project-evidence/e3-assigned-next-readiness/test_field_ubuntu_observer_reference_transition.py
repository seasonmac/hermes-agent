from hashlib import sha256
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

import field_sender_startup_observer as startup
from field_native_start import SENDER_PLUGIN_SHA256
from field_ubuntu_activation import OLD_PLUGIN
from field_ubuntu_observer_reference_transition import transition_ubuntu_observer_reference
from test_field_sender_startup_package import _build


def _pin(raw):
    return sha256(raw).hexdigest()


def _seal(path, value, *, indent=None):
    raw = (json.dumps(value, sort_keys=True, indent=indent) + "\n").encode()
    path.write_bytes(raw)
    path.chmod(0o400)
    return path, _pin(raw)


def _identity(path):
    info = path.stat()
    return [info.st_dev, info.st_ino]


@pytest.fixture
def transition(tmp_path):
    tmp = tmp_path.resolve()
    package = _build(tmp)
    authority = tmp / "approvals"
    authority.mkdir(mode=0o700)
    selection = authority / "selection.json"
    unit = _pin(b"same loaded observer unit")
    txn = _pin(b"original active transaction")
    observer = _pin(Path(startup.__file__).read_bytes())
    grant = {
        "schema": "hermes-e3-sender-startup-observer-v1", "approved": True,
        "operation": "observe_e3_ubuntu_sender_startup", "service": "hermes-gateway.service",
        "uid": os.getuid(), "profile": str(tmp / "profile"), "unit_sha256": unit,
        "manifest_sha256": _pin(b"original plugin manifest"), "observer_sha256": observer,
    }
    named = {}
    for role, source_pin in (("baseline", OLD_PLUGIN), ("candidate", SENDER_PLUGIN_SHA256)):
        path, pin = _seal(authority / f"{role}-startup.json", dict(grant, source_sha256=source_pin))
        sealed = _seal(authority / f"{role}-reference.json", {"approval_path": str(path), "approval_sha256": pin},
                       indent=2 if role == "baseline" else None)
        named[role] = sealed, pin
    selection.write_bytes(named["baseline"][0][0].read_bytes())
    selection.chmod(0o400)
    binding = {
        "unit_sha256": unit, "package_sha256": package.manifest_sha256, "transaction_sha256": txn,
        "reference": str(selection), "package_directory": str(package.directory),
        "baseline_reference_sha256": named["baseline"][0][1], "candidate_reference_sha256": named["candidate"][0][1],
        "baseline_approval_sha256": named["baseline"][1], "candidate_approval_sha256": named["candidate"][1],
        "predecessor_file_identity": _identity(selection),
    }
    approvals = {
        direction: _seal(authority / f"{direction}-transition.json", dict(binding, approved=True, operation=operation))
        for direction, operation in (
            ("candidate", "switch_e3_ubuntu_observer_reference"), ("baseline", "restore_e3_ubuntu_observer_reference"),
        )
    }
    calls = []
    def quiet(*, unit_sha256, transaction_sha256):
        assert (unit_sha256, transaction_sha256) == (unit, txn)
        calls.append((selection.stat().st_ino, selection.read_bytes()))
        return True

    return SimpleNamespace(
        reference=selection, package_directory=package.directory, package_sha256=package.manifest_sha256,
        unit_sha256=unit, transaction_sha256=txn, baseline=named["baseline"][0], candidate=named["candidate"][0],
        approvals=approvals, require_stopped=quiet, calls=calls, binding=binding,
    )


def _run(case, direction="candidate", reconcile=False, **overrides):
    args = {key: getattr(case, key) for key in ("reference", "package_directory", "package_sha256", "unit_sha256",
                                               "transaction_sha256", "baseline", "candidate", "require_stopped")}
    args.update(approval=case.approvals[direction], direction=direction, reconcile=reconcile,
                predecessor_file_identity=case.binding["predecessor_file_identity"])
    args.update(overrides)
    return transition_ubuntu_observer_reference(**args)


def _inventory(parent):
    return {p.name: (p.stat().st_ino, p.read_bytes()) for p in parent.iterdir() if p.is_file()}


def test_applies_and_restores_exact_reference_with_no_other_file_mutation(transition):
    path = transition.reference
    original = _inventory(path.parent)
    old_bytes, new_bytes = transition.baseline[0].read_bytes(), transition.candidate[0].read_bytes()
    applied = _run(transition)
    after = _inventory(path.parent)
    assert applied["status"] == "applied"
    assert applied["selected_reference_sha256"] == transition.candidate[1]
    assert applied["transition_approval_sha256"] == transition.approvals["candidate"][1]
    assert original[path.name][0] != after[path.name][0]
    assert path.stat().st_mode & 0o777 == 0o400 and path.read_bytes() == new_bytes
    assert set(original) == set(after)
    assert {name: value for name, value in after.items() if name != path.name} == {
        name: value for name, value in original.items() if name != path.name
    }
    assert [raw for _, raw in transition.calls] == [old_bytes, new_bytes]
    assert _run(transition, reconcile=True) == {**applied, "status": "readback"}
    assert _inventory(path.parent) == after
    restore_approval = _seal(
        path.with_name("restore-after-candidate.json"),
        dict(transition.binding, approved=True, operation="restore_e3_ubuntu_observer_reference",
             predecessor_file_identity=applied["selected_file_identity"]),
    )
    restored = _run(transition, "baseline", approval=restore_approval,
                    predecessor_file_identity=applied["selected_file_identity"])
    assert restored["status"] == "applied"
    assert restored["selected_reference_sha256"] == transition.baseline[1]
    assert path.read_bytes() == old_bytes


def test_unknown_confirmation_only_reconciles_exact_target_without_repeating_replace(transition):
    reference = transition.reference
    old = _inventory(reference.parent)
    with pytest.raises(ValueError, match="selected reference"):
        _run(transition, reconcile=True)
    assert _inventory(reference.parent) == old

    def lose_confirmation(**binding):
        transition.require_stopped(**binding)
        return len(transition.calls) == 1

    with pytest.raises(ValueError, match="stopped"):
        _run(transition, require_stopped=lose_confirmation)
    selected = _inventory(reference.parent)
    assert reference.read_bytes() == transition.candidate[0].read_bytes()
    proof = _run(transition, reconcile=True)
    assert proof["status"] == "readback" and proof["selected_reference_sha256"] == transition.candidate[1]
    assert _inventory(reference.parent) == selected


@pytest.mark.parametrize("damage", ["directory", "hardlink", "symlink", "mode", "old-bytes", "old-inode", "grant"])
def test_refuses_unknown_reference_custody_or_authority(transition, damage):
    path = transition.reference
    original = path.read_bytes()
    if damage in {"directory", "symlink", "hardlink"}:
        path.unlink()
        if damage == "directory":
            path.mkdir(mode=0o700)
        elif damage == "symlink":
            path.symlink_to(transition.baseline[0])
        else:
            os.link(transition.baseline[0], path)
    elif damage in {"mode", "old-bytes"}:
        path.chmod(0o600)
        if damage == "old-bytes":
            path.write_bytes(original + b" ")
            path.chmod(0o400)
    elif damage == "old-inode":
        replacement = path.with_name("unexpected")
        replacement.write_bytes(original)
        replacement.chmod(0o400)
        os.replace(replacement, path)
    inputs = {"approval": transition.approvals["baseline"]} if damage == "grant" else {}
    with pytest.raises(ValueError):
        _run(transition, **inputs)
    assert transition.calls == []


def test_refuses_reference_inode_change_during_fence_even_with_same_bytes(transition):
    path = transition.reference
    raw = path.read_bytes()
    replacement = path.with_name("unexpected")
    replacement.write_bytes(raw)
    replacement.chmod(0o400)
    replacement_inode = replacement.stat().st_ino

    def unrelated_write(**_binding):
        os.replace(replacement, path)
        return True

    with pytest.raises(ValueError, match="reference changed"):
        _run(transition, require_stopped=unrelated_write)
    assert path.stat().st_ino == replacement_inode
    assert path.read_bytes() == raw
