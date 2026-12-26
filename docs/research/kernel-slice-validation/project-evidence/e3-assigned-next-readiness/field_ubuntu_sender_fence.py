"""Use one preprovisioned inode to coordinate enrolled Ubuntu sender operations.

Both entry points must receive the same independently sealed lock identity.
Keep that inode across normal operation and restarts. Rebinding needs a
quiescent handover that also accounts for every inherited descriptor.
"""

from contextlib import ExitStack, contextmanager, suppress
from dataclasses import dataclass
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from secrets import token_hex
import stat

from field_resident_stage import _document, _sealed
from field_ubuntu_activation import _absolute, _file_identity, _pin, _read


SCHEMA = "hermes-e3-ubuntu-sender-fence-v1"
LOCK_NAME = ".e3-sender-maintenance.lock"
_PHASE_NAME = ".e3-sender-maintenance-phase.json"
_PHASE_SCHEMA = "hermes-e3-ubuntu-sender-maintenance-phase-v1"
_MODES = {"maintenance": fcntl.LOCK_EX, "sender": fcntl.LOCK_SH}
_KEYS = {"schema", "uid", "profile", "app_sha256", "config_sha256", "journal_identity", "lock_identity"}
_JOURNAL = "gateway.sqlite"
_CONFIG = "gateway.json"
_SHARED_FLOCK = re.compile(
    r"^lock:\s*[0-9]+:\s+FLOCK\s+ADVISORY\s+READ\s+-?[0-9]+\s+"
    r"([0-9a-fA-F]+):([0-9a-fA-F]+):([0-9]+)\s+0\s+EOF$",
    re.MULTILINE,
)


@dataclass(frozen=True)
class _Scope:
    scope_sha256: str
    uid: int
    profile: Path
    app_sha256: str
    config_sha256: str
    journal_identity: tuple[int, int]
    lock_identity: tuple[int, int]

    @property
    def directory(self):
        return self.profile / "plugins" / "mission-feishu-gateway"


def _scope(reference):
    raw = _document(_sealed(reference))
    uid = os.geteuid()
    if (not isinstance(raw, dict) or raw.keys() != _KEYS or raw["schema"] != SCHEMA
            or type(raw["uid"]) is not int or raw["uid"] != uid or uid != os.getuid()
            or not isinstance(raw["profile"], str) or not _absolute(raw["profile"])
            or not all(_pin(raw[key]) for key in ("app_sha256", "config_sha256"))
            or not all(_file_identity(raw[key]) for key in ("journal_identity", "lock_identity"))
            or raw["journal_identity"] == raw["lock_identity"]):
        raise ValueError("invalid sealed Ubuntu sender fence scope")
    return _Scope(reference[1], uid, Path(raw["profile"]), raw["app_sha256"], raw["config_sha256"],
                  tuple(raw["journal_identity"]), tuple(raw["lock_identity"]))


def _private_inode(info, uid, expected):
    return (stat.S_ISREG(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o600 and info.st_uid == uid
            and info.st_nlink == 1 and (info.st_dev, info.st_ino) == expected)


@dataclass(frozen=True)
class SenderFence:
    """Descriptor to pass explicitly to a child that must retain the advisory lock."""

    fd: int
    _directory_fd: int
    _scope: _Scope
    _mode: str | None

    def _require_entries(self):
        scope = self._scope
        directory = scope.directory
        info = os.fstat(self._directory_fd)
        if (directory.resolve(strict=True) != directory or not os.path.samestat(info, directory.lstat())
                or not stat.S_ISDIR(info.st_mode) or info.st_uid != scope.uid or stat.S_IMODE(info.st_mode) != 0o700):
            raise ValueError("Ubuntu sender fence directory lost private inode custody")
        journal = os.stat(_JOURNAL, dir_fd=self._directory_fd, follow_symlinks=False)
        live = os.stat(LOCK_NAME, dir_fd=self._directory_fd, follow_symlinks=False)
        holder = os.fstat(self.fd)
        if (not _private_inode(journal, scope.uid, scope.journal_identity)
                or not _private_inode(live, scope.uid, scope.lock_identity)
                or not _private_inode(holder, scope.uid, scope.lock_identity)):
            raise ValueError("Ubuntu sender fence lock or journal no longer has its sealed inode")

    def require_current(self):
        """Recheck the opened inode and private app/journal scope without changing the lock."""
        try:
            self._require_entries()
            config = self._scope.directory / _CONFIG
            identity, raw = _read(config, expected=self._scope.config_sha256)
            document = _document(raw)
            app_id = document.get("app_id") if isinstance(document, dict) else None
            if not isinstance(app_id, str) or not app_id or app_id != app_id.strip():
                raise ValueError("Ubuntu sender fence configuration has no exact app identity")
            if sha256(app_id.encode()).hexdigest() != self._scope.app_sha256:
                raise ValueError("Ubuntu sender fence app differs from its sealed scope")
            if _read(config, expected=self._scope.config_sha256)[0] != identity:
                raise ValueError("Ubuntu sender fence app configuration changed during readback")
            self._require_entries()
        except OSError as error:
            raise ValueError("could not prove the exact existing Ubuntu sender fence") from error

    def _read_phase(self):
        dir_fd = self._directory_fd
        try:
            fd = os.open(_PHASE_NAME, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dir_fd)
        except FileNotFoundError:
            return None
        except OSError as error:
            raise ValueError("could not read the exact Ubuntu sender maintenance phase") from error
        with os.fdopen(fd, "rb") as stream:
            before = os.fstat(stream.fileno())
            identity = before.st_dev, before.st_ino
            if not _private_inode(before, self._scope.uid, identity) or before.st_size > 2048:
                raise ValueError("Ubuntu sender maintenance phase is not a private regular file")
            raw = stream.read(2049)
            after = os.stat(_PHASE_NAME, dir_fd=dir_fd, follow_symlinks=False)
            if (not _private_inode(after, self._scope.uid, identity)
                    or before.st_ctime_ns != after.st_ctime_ns or len(raw) != before.st_size):
                raise ValueError("Ubuntu sender maintenance phase changed during readback")
        row = _document(raw)
        if (not isinstance(row, dict) or row.keys() != {
                "schema", "scope_sha256", "operation_sha256", "predecessor_operation_sha256", "receipt_sha256", "status"}
                or row["schema"] != _PHASE_SCHEMA or row["scope_sha256"] != self._scope.scope_sha256
                or not _pin(row["operation_sha256"])
                or not (row["status"] == "paused" and row["receipt_sha256"] is None
                        or row["status"] == "ready" and _pin(row["receipt_sha256"]))):
            raise ValueError("Ubuntu sender maintenance phase differs from the sealed scope")
        predecessor = row["predecessor_operation_sha256"]
        if predecessor is not None and (not _pin(predecessor) or predecessor == row["operation_sha256"]):
            raise ValueError("Ubuntu sender maintenance phase has an invalid predecessor operation")
        return row, identity

    def _write_phase(self, before, *, operation_sha256, receipt_sha256, predecessor_operation_sha256=None):
        row = {
            "schema": _PHASE_SCHEMA, "scope_sha256": self._scope.scope_sha256,
            "operation_sha256": operation_sha256, "receipt_sha256": receipt_sha256,
            "predecessor_operation_sha256": predecessor_operation_sha256,
            "status": "ready" if receipt_sha256 is not None else "paused",
        }
        temporary = f"{_PHASE_NAME}.{token_hex(16)}.tmp"
        dir_fd = self._directory_fd
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=dir_fd)
        try:
            with os.fdopen(fd, "wb") as stream:
                os.fchmod(stream.fileno(), 0o600)
                stream.write(json.dumps(row, sort_keys=True, separators=(",", ":")).encode())
                stream.flush()
                os.fsync(stream.fileno())
                written = os.fstat(stream.fileno())
            self.require_current()
            if self._read_phase() != before:
                raise ValueError("Ubuntu sender maintenance phase changed before publishing")
            os.replace(temporary, _PHASE_NAME, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
            os.fsync(dir_fd)
            self.require_current()
            if self._read_phase() != (row, (written.st_dev, written.st_ino)):
                raise ValueError("Ubuntu sender maintenance phase could not be confirmed")
        finally:
            with suppress(FileNotFoundError):
                os.unlink(temporary, dir_fd=dir_fd)
        return row

    def _maintenance_phase(self, operation_sha256):
        if self._mode != "maintenance" or not _pin(operation_sha256):
            raise ValueError("Ubuntu sender phase requires the exclusive maintenance lock and an exact operation")
        self.require_current()
        return self._read_phase()

    def pause_sender(self, operation_sha256):
        """Persist the pause before any effect. An already settled operation is read back only."""
        before = self._maintenance_phase(operation_sha256)
        if before:
            row = before[0]
            if row["operation_sha256"] == operation_sha256:
                return row
            if row["status"] == "paused":
                raise ValueError("Ubuntu sender is paused for a different operation")
        return self._write_phase(before, operation_sha256=operation_sha256, receipt_sha256=None)

    def handoff_paused_sender(self, predecessor_operation_sha256, operation_sha256):
        """Transfer an uninterrupted pause after verifying the predecessor's settlement."""
        if not _pin(predecessor_operation_sha256) or predecessor_operation_sha256 == operation_sha256:
            raise ValueError("Ubuntu sender pause handoff requires a separate exact predecessor")
        before = self._maintenance_phase(operation_sha256)
        if not before or before[0]["status"] != "paused":
            raise ValueError("Ubuntu sender has no paused predecessor operation")
        row = before[0]
        if (row["operation_sha256"] == operation_sha256
                and row["predecessor_operation_sha256"] == predecessor_operation_sha256):
            return row
        if row["operation_sha256"] != predecessor_operation_sha256:
            raise ValueError("Ubuntu sender pause belongs to a different predecessor operation")
        return self._write_phase(before, operation_sha256=operation_sha256, receipt_sha256=None,
                                 predecessor_operation_sha256=predecessor_operation_sha256)

    def require_sender_handoff(self, predecessor_operation_sha256, operation_sha256):
        """Read the original handoff during recovery without recreating missing phase evidence."""
        before = self._maintenance_phase(operation_sha256)
        if (not _pin(predecessor_operation_sha256) or not before
                or before[0]["operation_sha256"] != operation_sha256
                or before[0]["predecessor_operation_sha256"] != predecessor_operation_sha256):
            raise ValueError("Ubuntu maintenance requires its retained sender fence handoff")
        return before[0]

    def resume_sender(self, operation_sha256, receipt_sha256):
        """Open the exact paused operation after the caller verifies its settlement receipt."""
        if not _pin(receipt_sha256):
            raise ValueError("Ubuntu sender requires an exact settlement receipt")
        before = self._maintenance_phase(operation_sha256)
        if not before or before[0]["operation_sha256"] != operation_sha256:
            raise ValueError("Ubuntu sender has no matching paused operation")
        row = before[0]
        if row["status"] == "ready":
            if row["receipt_sha256"] != receipt_sha256:
                raise ValueError("Ubuntu sender operation already has a different settlement receipt")
            return row
        return self._write_phase(before, operation_sha256=operation_sha256, receipt_sha256=receipt_sha256,
                                 predecessor_operation_sha256=row["predecessor_operation_sha256"])

    def require_sender_ready(self, receipt_sha256):
        """Require the exact approved settlement on the same shared lock before sending."""
        if self._mode != "sender" or not _pin(receipt_sha256):
            raise ValueError("Ubuntu sender readiness requires the shared sender lock and an exact receipt")
        self.require_current()
        before = self._read_phase()
        if not before or before[0]["status"] != "ready":
            raise ValueError("Ubuntu sender is not ready for a new delivery")
        if before[0]["receipt_sha256"] != receipt_sha256:
            raise ValueError("Ubuntu sender is ready under a different settlement receipt")
        self.require_current()
        if self._read_phase() != before:
            raise ValueError("Ubuntu sender readiness changed during readback")
        return before[0]


@contextmanager
def _open(scope, mode=None, *, lock_fd=None):
    with ExitStack() as files:
        try:
            directory_fd = os.open(scope.directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            files.callback(os.close, directory_fd)
            if lock_fd is None:
                lock_fd = os.open(LOCK_NAME, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory_fd)
                files.callback(os.close, lock_fd)
        except OSError as error:
            raise ValueError("Ubuntu sender fence requires its existing private lock and journal directory") from error
        lease = SenderFence(lock_fd, directory_fd, scope, mode)
        lease.require_current()
        yield lease


def read_sender_fence(reference):
    """Read the sealed binding without acquiring, creating or altering the lock."""
    scope = _scope(reference)
    with _open(scope):
        return {"scope_sha256": reference[1], "uid": scope.uid, "profile": str(scope.profile), "app_sha256": scope.app_sha256,
                "config_sha256": scope.config_sha256, "journal_path": str(scope.directory / _JOURNAL),
                "journal_identity": list(scope.journal_identity), "lock_path": str(scope.directory / LOCK_NAME),
                "lock_identity": list(scope.lock_identity)}


@contextmanager
def hold_sender_fence(reference, *, mode):
    """Acquire the one existing inode in nonblocking EX maintenance or SH sender mode.

    Hold this context around the complete operator endpoint, including bounded
    confirmation readback. An explicitly inherited descriptor keeps the same
    lock after this context closes. Custody and participation by other entry
    points remain the caller's responsibility.
    """
    if mode not in _MODES:
        raise ValueError("Ubuntu sender fence mode must be maintenance or sender")
    with _open(_scope(reference), mode) as lease:
        fcntl.flock(lease.fd, _MODES[mode] | fcntl.LOCK_NB)
        lease.require_current()
        # Close only this copy. Unlocking the open file description would
        # also release the lock of a child with an inherited copy.
        yield lease


def _require_shared_flock(fd):
    try:
        if (fcntl.fcntl(fd, fcntl.F_GETFL) & os.O_ACCMODE) != os.O_RDONLY:
            raise ValueError("inherited Ubuntu sender descriptor must be read-only")
        info = os.fstat(fd)
        record = Path(f"/proc/self/fdinfo/{fd}").read_text(encoding="ascii")
    except OSError as error:
        raise ValueError("could not read Linux lock custody for the inherited Ubuntu sender descriptor") from error
    # Linux reports FLOCK ownership on this open file description. The
    # recorded PID can name the original holder after its child inherits it.
    expected = os.major(info.st_dev), os.minor(info.st_dev), info.st_ino
    locks = [(int(major, 16), int(minor, 16), int(inode))
             for major, minor, inode in _SHARED_FLOCK.findall(record)]
    if locks != [expected]:
        raise ValueError("inherited Ubuntu sender descriptor holds no exact shared flock")


@contextmanager
def hold_inherited_sender_fence(reference, *, inherited_fd, journal_directory, receipt_sha256):
    """Validate and retain the same Linux sender lease around a child delivery.

    Supply the journal directory derived from the actual CLI source and an
    independently pinned scope and settlement. The launcher must close its
    copy without unlocking. This guard trusts the sealed local owner.
    """
    if type(inherited_fd) is not int or inherited_fd <= 2:
        raise ValueError("Ubuntu sender requires an inherited lease descriptor")
    try:
        fd = os.dup(inherited_fd)
    except OSError as error:
        raise ValueError("Ubuntu sender lease descriptor is unavailable") from error
    try:
        scope = _scope(reference)
        if Path(journal_directory) != scope.directory:
            raise ValueError("Ubuntu sender lease belongs to a different journal directory")
        with _open(scope, "sender", lock_fd=fd) as lease:
            _require_shared_flock(fd)
            lease.require_sender_ready(receipt_sha256)
            _require_shared_flock(fd)
            yield
            lease.require_sender_ready(receipt_sha256)
            _require_shared_flock(fd)
    finally:
        os.close(fd)
