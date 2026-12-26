"""Select a sealed sender observer grant while the exact Ubuntu unit is stopped."""

from contextlib import suppress
import os
from secrets import token_hex
import stat

from field_native_start import SENDER_PLUGIN_SHA256
from field_resident_stage import _document
from field_sender_startup_observer import _approval
from field_sender_startup_package import _absolute, _open_directory, _read as read_member, _verify
from field_ubuntu_activation import OLD_PLUGIN, _digest, _grant, _pin, _read


_OPERATIONS = {
    "candidate": "switch_e3_ubuntu_observer_reference",
    "baseline": "restore_e3_ubuntu_observer_reference",
}


def _selection(seal, source, unit_sha256, observer_sha256):
    path, pin = seal
    path = _absolute(path)
    if not _pin(pin):
        raise ValueError("observer reference requires an independent exact selector digest")
    _, raw = _read(path, mode=0o400, expected=pin)
    selected = _document(raw)
    if (not isinstance(selected, dict) or selected.keys() != {"approval_path", "approval_sha256"}
            or not isinstance(selected["approval_path"], str) or not _pin(selected["approval_sha256"])):
        raise ValueError("sealed observer reference lacks the exact startup approval selector")
    grant = _approval((_absolute(selected["approval_path"]), selected["approval_sha256"]))
    if (grant["source_sha256"] != source or grant["unit_sha256"] != unit_sha256
            or grant["observer_sha256"] != observer_sha256):
        raise ValueError("observer reference selects a different source, unit or packaged observer")
    return raw, selected["approval_sha256"], grant


def _current(path, directory, uid):
    actual = path.parent.lstat()
    if (not os.path.samestat(actual, os.fstat(directory)) or actual.st_uid != uid
            or stat.S_IMODE(actual.st_mode) != 0o700):
        raise ValueError("Ubuntu observer reference directory changed")
    before = os.stat(path.name, dir_fd=directory, follow_symlinks=False)
    raw = read_member(path.name, directory=directory, uid=uid)
    after = os.stat(path.name, dir_fd=directory, follow_symlinks=False)
    if not os.path.samestat(before, after) or before.st_ctime_ns != after.st_ctime_ns:
        raise ValueError("Ubuntu observer reference changed during readback")
    return (after.st_dev, after.st_ino), raw


def _replace(path, directory, uid, previous, raw):
    temporary = f".{path.name}.{token_hex(16)}"
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o400, dir_fd=directory)
    try:
        with os.fdopen(fd, "wb") as stream:
            os.fchmod(stream.fileno(), 0o400)
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
            info = os.fstat(stream.fileno())
        if _current(path, directory, uid) != previous:
            raise ValueError("Ubuntu observer reference changed after the stopped witness")
        os.replace(temporary, path.name, src_dir_fd=directory, dst_dir_fd=directory)
        os.fsync(directory)
    finally:
        with suppress(FileNotFoundError):
            os.unlink(temporary, dir_fd=directory)
    return (info.st_dev, info.st_ino), raw


def transition_ubuntu_observer_reference(*, reference, package_directory, package_sha256, unit_sha256,
                                         transaction_sha256, baseline, candidate, approval, require_stopped,
                                         direction, predecessor_file_identity, reconcile=False):
    """Change one live selector under the caller's fixed-unit transaction lock.

    The trusted callback must prove the bound unit stopped, writers retired and
    the same journal quiescent. The caller must retain the original durable
    intent that binds this transition approval and predecessor file identity.
    After an uncertain reply, reconcile=True confirms current custody only.
    """
    if (direction not in _OPERATIONS or type(reconcile) is not bool
            or not all(_pin(pin) for pin in (package_sha256, unit_sha256, transaction_sha256))
            or not isinstance(predecessor_file_identity, list) or len(predecessor_file_identity) != 2
            or any(type(number) is not int or number < 0 for number in predecessor_file_identity)
            or predecessor_file_identity[1] == 0):
        raise ValueError("observer reference transition requires an exact direction and scope pins")
    predecessor = tuple(predecessor_file_identity)
    path, package = _absolute(reference), _absolute(package_directory)
    uid = os.geteuid()
    try:
        inventory, _, _ = _verify(package, uid, manifest_pin=package_sha256)
        if inventory["runtime_uid"] != uid or inventory["approval_reference"] != str(path):
            raise ValueError("reference differs from the exact packaged owner and selection path")
        observer = inventory["sources"]["field_sender_startup_observer.py"]["sha256"]
        old_raw, old_pin, old_grant = _selection(baseline, OLD_PLUGIN, unit_sha256, observer)
        new_raw, new_pin, new_grant = _selection(candidate, SENDER_PLUGIN_SHA256, unit_sha256, observer)
        if (old_grant["profile"] != new_grant["profile"]
                or old_grant["manifest_sha256"] != new_grant["manifest_sha256"]):
            raise ValueError("observer authorizations differ in the original profile or manifest scope")
        binding = {
            "operation": _OPERATIONS[direction], "unit_sha256": unit_sha256, "package_sha256": package_sha256,
            "transaction_sha256": transaction_sha256, "reference": str(path), "package_directory": str(package),
            "baseline_reference_sha256": baseline[1], "candidate_reference_sha256": candidate[1],
            "baseline_approval_sha256": old_pin, "candidate_approval_sha256": new_pin,
            "predecessor_file_identity": list(predecessor),
        }
        _grant(approval, binding)
        previous, target = (old_raw, new_raw) if direction == "candidate" else (new_raw, old_raw)
        directory = _open_directory(path.parent, uid, 0o700)
        try:
            initial = _current(path, directory, uid)
            if initial[1] != (target if reconcile else previous):
                raise ValueError("Ubuntu observer selected reference differs from the exact expected bytes")
            if reconcile and initial[0] == predecessor:
                raise ValueError("Ubuntu observer selected reference still has the predecessor identity")
            if not reconcile and initial[0] != predecessor:
                raise ValueError("Ubuntu observer reference differs from the authorized predecessor file identity")
            fence = {"unit_sha256": unit_sha256, "transaction_sha256": transaction_sha256}
            if require_stopped(**fence) is not True:
                raise ValueError("Ubuntu observer unit is not proved stopped and quiescent")
            if _current(path, directory, uid) != initial:
                raise ValueError("Ubuntu observer reference changed during the stopped witness")
            settled = initial if reconcile else _replace(path, directory, uid, initial, target)
            if not reconcile and require_stopped(**fence) is not True:
                raise ValueError("Ubuntu observer unit is not proved stopped after selection")
            if _current(path, directory, uid) != settled:
                raise ValueError("Ubuntu observer reference changed during confirmation")
        finally:
            os.close(directory)
    except OSError as error:
        raise ValueError("could not prove the exact Ubuntu observer reference transition") from error
    return {
        **binding, "schema": "hermes-e3-ubuntu-observer-reference-transition-v1",
        "selected_reference_sha256": _digest(target), "selected_file_identity": list(settled[0]),
        "transition_approval_sha256": approval[1],
        "status": "readback" if reconcile else "applied",
    }
