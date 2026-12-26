"""Exercise the same advisory inode across independent local processes."""

import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
from select import select
import stat
import subprocess
import sys
from time import monotonic, sleep

import pytest


_MODULE_ROOT = Path(__file__).parent
_LOCK_NAME = ".e3-sender-maintenance.lock"
_RUN = """
import sys
sys.path.insert(0, sys.argv[1])
from field_ubuntu_sender_fence import hold_sender_fence
try:
    with hold_sender_fence((sys.argv[2], sys.argv[3]), mode=sys.argv[4]):
        print("acquired", flush=True)
        if sys.argv[5] == "hold":
            sys.stdin.buffer.read(1)
except BlockingIOError:
    raise SystemExit(4)
"""
_LAUNCH_CHILD = """
import os, subprocess, sys
sys.path.insert(0, sys.argv[1])
from field_ubuntu_sender_fence import hold_sender_fence
lifetime = int(sys.argv[4])
with hold_sender_fence((sys.argv[2], sys.argv[3]), mode="sender") as lease:
    child = subprocess.Popen(
        [sys.executable, "-c", "import os,sys; os.fstat(int(sys.argv[1])); os.read(int(sys.argv[2]), 1)",
         str(lease.fd), str(lifetime)],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        pass_fds=(lease.fd, lifetime),
    )
    print(child.pid, flush=True)
    raise SystemExit(7)
"""


def _sha(raw):
    return sha256(raw).hexdigest()


def _identity(path):
    info = path.stat()
    return [info.st_dev, info.st_ino]


def _private(path, raw):
    path.write_bytes(raw)
    path.chmod(0o600)
    return path


@pytest.fixture
def scope(tmp_path):
    profile = tmp_path / "profile"
    directory = profile / "plugins" / "mission-feishu-gateway"
    directory.mkdir(parents=True, mode=0o700)
    journal = _private(directory / "gateway.sqlite", b"fixture journal")
    lock = _private(directory / _LOCK_NAME, b"")
    config = _private(directory / "gateway.json", b'{"app_id":"fixture-app"}')
    data = {"schema": "hermes-e3-ubuntu-sender-fence-v1", "uid": os.geteuid(), "profile": str(profile),
            "app_sha256": _sha(b"fixture-app"), "config_sha256": _sha(config.read_bytes()),
            "journal_identity": _identity(journal), "lock_identity": _identity(lock)}
    approvals = tmp_path / "approved"
    approvals.mkdir(mode=0o700)

    def seal(**changes):
        raw = json.dumps(data | changes, sort_keys=True).encode()
        path = approvals / ("scope-" + _sha(raw)[:12])
        path.write_bytes(raw)
        path.chmod(0o400)
        return str(path), _sha(raw)

    return seal(), seal, journal, lock, config


def _actor(reference, mode, action="check"):
    return [sys.executable, "-c", _RUN, str(_MODULE_ROOT), *reference, mode, action]


def test_unsettled_maintenance_stays_paused_across_lock_release(scope):
    from field_ubuntu_sender_fence import hold_sender_fence

    reference, _, _, _, _ = scope
    operation, next_operation, receipt = (_sha(value) for value in (b"maintenance", b"next", b"settlement"))
    with hold_sender_fence(reference, mode="sender") as sender:
        with pytest.raises(ValueError, match="ready"):
            sender.require_sender_ready(receipt)
        with pytest.raises(ValueError, match="maintenance"):
            sender.pause_sender(operation)

    with hold_sender_fence(reference, mode="maintenance") as maintainer:
        paused = maintainer.pause_sender(operation)
        assert paused["status"] == "paused"
    with hold_sender_fence(reference, mode="sender") as sender:
        with pytest.raises(ValueError, match="ready"):
            sender.require_sender_ready(receipt)

    with hold_sender_fence(reference, mode="maintenance") as maintainer:
        assert maintainer.pause_sender(operation) == paused
        with pytest.raises(ValueError, match="operation"):
            maintainer.pause_sender(next_operation)
        with pytest.raises(ValueError, match="operation"):
            maintainer.resume_sender(next_operation, receipt)
        ready = maintainer.resume_sender(operation, receipt)
        assert ready["status"] == "ready"
        assert maintainer.resume_sender(operation, receipt) == ready
        assert maintainer.pause_sender(operation) == ready

    with hold_sender_fence(reference, mode="sender") as sender:
        assert sender.require_sender_ready(receipt) == ready
        with pytest.raises(ValueError, match="receipt"):
            sender.require_sender_ready(_sha(b"another receipt"))

    with hold_sender_fence(reference, mode="maintenance") as maintainer:
        assert maintainer.pause_sender(next_operation)["status"] == "paused"
    with hold_sender_fence(reference, mode="sender") as sender:
        with pytest.raises(ValueError, match="ready"):
            sender.require_sender_ready(receipt)


def test_pause_confirmation_loss_leaves_original_pause_visible(scope, monkeypatch):
    from field_ubuntu_sender_fence import hold_sender_fence

    reference, _, _, _, _ = scope
    operation, receipt = _sha(b"maintenance operation"), _sha(b"settlement")
    sync = os.fsync

    def lose_directory_confirmation(fd):
        sync(fd)
        if stat.S_ISDIR(os.fstat(fd).st_mode):
            raise OSError("maintenance phase confirmation lost")

    with monkeypatch.context() as patch:
        patch.setattr(os, "fsync", lose_directory_confirmation)
        with hold_sender_fence(reference, mode="maintenance") as maintainer:
            with pytest.raises(OSError, match="confirmation lost"):
                maintainer.pause_sender(operation)
    with hold_sender_fence(reference, mode="sender") as sender:
        with pytest.raises(ValueError, match="ready"):
            sender.require_sender_ready(receipt)
    with hold_sender_fence(reference, mode="maintenance") as maintainer:
        recovered = maintainer.pause_sender(operation)
        assert recovered["status"] == "paused" and recovered["operation_sha256"] == operation
        assert maintainer.resume_sender(operation, receipt)["receipt_sha256"] == receipt


def test_paused_baseline_hands_off_without_opening_sender(scope):
    from field_ubuntu_sender_fence import hold_sender_fence

    reference, _, _, _, _ = scope
    baseline, candidate, other, receipt = (_sha(value) for value in (
        b"baseline operation", b"candidate operation", b"unrelated operation", b"baseline result"))
    with hold_sender_fence(reference, mode="maintenance") as maintainer:
        maintainer.pause_sender(baseline)
        with pytest.raises(ValueError, match="handoff"):
            maintainer.require_sender_handoff(baseline, candidate)
        with pytest.raises(ValueError, match="predecessor"):
            maintainer.handoff_paused_sender(other, candidate)
        target = maintainer.handoff_paused_sender(baseline, candidate)
        assert target["status"] == "paused" and target["operation_sha256"] == candidate
        assert maintainer.require_sender_handoff(baseline, candidate) == target
        with pytest.raises(ValueError, match="handoff"):
            maintainer.require_sender_handoff(other, candidate)
        assert maintainer.handoff_paused_sender(baseline, candidate) == target
        with pytest.raises(ValueError, match="predecessor"):
            maintainer.handoff_paused_sender(other, candidate)
        with pytest.raises(ValueError, match="operation"):
            maintainer.resume_sender(baseline, receipt)
    with hold_sender_fence(reference, mode="sender") as sender:
        with pytest.raises(ValueError, match="ready"):
            sender.require_sender_ready(receipt)


def test_independent_processes_share_sender_lock_and_exclude_maintenance(scope):
    from field_ubuntu_sender_fence import hold_sender_fence

    reference, _, _, _, _ = scope
    with subprocess.Popen(_actor(reference, "sender", "hold"), stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE) as other:
        try:
            assert select([other.stdout], [], [], 5)[0]
            assert other.stdout.readline() == b"acquired\n"
            with hold_sender_fence(reference, mode="sender") as lease:
                assert not os.get_inheritable(lease.fd)
                lease.require_current()
            with pytest.raises(BlockingIOError):
                with hold_sender_fence(reference, mode="maintenance"):
                    pytest.fail("maintenance acquired the sender's inode")
        finally:
            assert other.communicate(input=b"x", timeout=5)[1] == b""
        assert other.returncode == 0
    with hold_sender_fence(reference, mode="maintenance"):
        assert subprocess.run(_actor(reference, "sender"), timeout=5).returncode == 4
    assert subprocess.run(_actor(reference, "sender"), timeout=5).returncode == 0


def test_inherited_descriptor_survives_parent_exit_and_releases_only_after_child(scope):
    from field_ubuntu_sender_fence import hold_sender_fence

    reference, _, _, _, _ = scope
    read_end, write_end = os.pipe()
    try:
        args = [sys.executable, "-c", _LAUNCH_CHILD, str(_MODULE_ROOT), *reference, str(read_end)]
        with subprocess.Popen(args, pass_fds=(read_end,), stdout=subprocess.PIPE, stderr=subprocess.PIPE) as parent:
            os.close(read_end)
            read_end = None
            output, error = parent.communicate(timeout=5)
            assert parent.returncode == 7 and not error and int(output) > 1
        with pytest.raises(BlockingIOError):
            with hold_sender_fence(reference, mode="maintenance"):
                pytest.fail("exited parent unlocked its live child's descriptor")
    finally:
        if read_end is not None:
            os.close(read_end)
        os.close(write_end)
    deadline = monotonic() + 5
    while True:
        try:
            with hold_sender_fence(reference, mode="maintenance"):
                break
        except BlockingIOError:
            if monotonic() >= deadline:
                raise
            sleep(0.02)


@pytest.mark.parametrize("fault", ["absent", "replaced", "symlink", "hardlink", "journal", "app", "mode"])
def test_invalid_scope_refuses_to_create_or_acquire_lock(scope, fault):
    from field_ubuntu_sender_fence import hold_sender_fence, read_sender_fence

    reference, seal, journal, lock, config = scope
    if fault == "absent":
        lock.unlink()
    elif fault in {"replaced", "symlink"}:
        saved = lock.with_name("original")
        lock.rename(saved)
        if fault == "replaced":
            _private(lock, b"")
        else:
            lock.symlink_to(saved)
    elif fault == "hardlink":
        os.link(lock, lock.with_name("other"))
    elif fault == "journal":
        _private(journal.with_suffix(".replacement"), b"fixture journal").replace(journal)
    elif fault == "app":
        reference = seal(app_sha256=_sha(b"different-app"), config_sha256=_sha(config.read_bytes()))
    else:
        lock.chmod(0o644)
    with pytest.raises(ValueError):
        read_sender_fence(reference)
    with pytest.raises(ValueError):
        with hold_sender_fence(reference, mode="maintenance"):
            pytest.fail("invalid scope acquired a lock")
    if fault == "absent":
        assert not os.path.lexists(lock)


def test_readback_does_not_claim_exclusivity_or_change_files_and_detects_path_swap(scope):
    from field_ubuntu_sender_fence import hold_sender_fence, read_sender_fence

    reference, _, journal, lock, config = scope
    originals = {path: (path.read_bytes(), path.stat()) for path in (journal, lock, config)}
    with hold_sender_fence(reference, mode="maintenance") as lease:
        observed = read_sender_fence(reference)
        assert observed["scope_sha256"] == reference[1]
        assert observed["lock_path"] == str(lock) and observed["lock_identity"] == _identity(lock)
        assert observed["journal_path"] == str(journal) and "exclusive_writer" not in observed
        for path, (raw, info) in originals.items():
            assert path.read_bytes() == raw and os.path.samestat(info, path.stat())
            assert path.stat().st_mtime_ns == info.st_mtime_ns
        lock.rename(lock.with_name("detached"))
        _private(lock, b"")
        with pytest.raises(ValueError):
            lease.require_current()
        with pytest.raises(ValueError):
            with hold_sender_fence(reference, mode="sender"):
                pytest.fail("new inode split the original fence")


@pytest.mark.parametrize(("fault", "message"), [
    ("wrong-inode", "sealed inode"), ("wrong-permissions", "sealed inode"),
    ("other-owner", "invalid sealed"), ("other-journal", "different journal"), ("closed", "unavailable"),
])
def test_inherited_sender_rejects_foreign_descriptor_or_route_before_work(scope, fault, message):
    from field_ubuntu_sender_fence import hold_inherited_sender_fence

    reference, seal, journal, lock, _ = scope
    folder = journal.parent
    if fault == "wrong-permissions":
        lock.chmod(0o644)
    elif fault == "other-owner":
        reference = seal(uid=os.geteuid() + 1)
    elif fault == "other-journal":
        folder = folder.parent / "other-sender"
    with (journal if fault == "wrong-inode" else lock).open("rb") as descriptor:
        inherited_fd = descriptor.fileno()
        if fault == "closed":
            descriptor.close()
        with pytest.raises(ValueError, match=message):
            with hold_inherited_sender_fence(reference, inherited_fd=inherited_fd, journal_directory=folder,
                                             receipt_sha256=_sha(b"settlement")):
                pytest.fail("invalid sender descriptor reached the delivery body")


@pytest.mark.platforms("linux")
@pytest.mark.skipif(not Path("/proc/self/fdinfo").is_dir(), reason="requires native Linux fdinfo")
@pytest.mark.parametrize(("fault", "message"), [
    ("unlocked", "no exact shared flock"), ("exclusive", "no exact shared flock"),
    ("write-descriptor", "must be read-only"), ("paused", "not ready"), ("stale-settlement", "different settlement"),
])
def test_inherited_sender_requires_actual_shared_flock_and_current_settlement(scope, fault, message):
    from field_ubuntu_sender_fence import hold_inherited_sender_fence, hold_sender_fence

    reference, _, journal, lock, _ = scope
    operation, receipt = _sha(b"operation"), _sha(b"settlement")
    with hold_sender_fence(reference, mode="maintenance") as lease:
        lease.pause_sender(operation)
        if fault != "paused":
            lease.resume_sender(operation, receipt)
    with hold_sender_fence(reference, mode="maintenance" if fault == "exclusive" else "sender") as holder:
        with lock.open("r+b" if fault == "write-descriptor" else "rb") as unoffered:
            if fault == "write-descriptor":
                fcntl.flock(unoffered, fcntl.LOCK_SH | fcntl.LOCK_NB)
            fd = unoffered.fileno() if fault in {"unlocked", "write-descriptor"} else holder.fd
            requested = _sha(b"old settlement") if fault == "stale-settlement" else receipt
            with pytest.raises(ValueError, match=message):
                with hold_inherited_sender_fence(reference, inherited_fd=fd, journal_directory=journal.parent,
                                                 receipt_sha256=requested):
                    pytest.fail("unverified lease reached the delivery body")


@pytest.mark.platforms("linux")
@pytest.mark.skipif(not Path("/proc/self/fdinfo").is_dir(), reason="requires native Linux fdinfo")
def test_child_validates_and_retains_original_shared_description_after_parent_closes(scope):
    from field_ubuntu_sender_fence import hold_sender_fence

    reference, _, journal, _, _ = scope
    operation, receipt = _sha(b"operation"), _sha(b"settlement")
    with hold_sender_fence(reference, mode="maintenance") as lease:
        lease.pause_sender(operation)
        lease.resume_sender(operation, receipt)

    child = """
import os, sys
sys.path.insert(0, sys.argv[1])
from field_ubuntu_sender_fence import hold_inherited_sender_fence
folder, receipt, fd = sys.argv[4], sys.argv[5], int(sys.argv[6])
with hold_inherited_sender_fence((sys.argv[2], sys.argv[3]), inherited_fd=fd, journal_directory=folder,
                                 receipt_sha256=receipt):
    os.close(fd)
    print("validated", flush=True)
    sys.stdin.buffer.read(1)
"""
    with hold_sender_fence(reference, mode="sender") as lease:
        args = [sys.executable, "-c", child, str(_MODULE_ROOT), *reference, str(journal.parent), receipt, str(lease.fd)]
        other = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                 pass_fds=(lease.fd,))
    with other:
        try:
            assert select([other.stdout], [], [], 5)[0]
            assert other.stdout.readline() == b"validated\n"
            with pytest.raises(BlockingIOError), hold_sender_fence(reference, mode="maintenance"):
                pytest.fail("validated child released the shared fence")
        finally:
            assert other.communicate(input=b"x", timeout=5)[1] == b""
    assert other.returncode == 0
    with hold_sender_fence(reference, mode="maintenance"):
        pass
