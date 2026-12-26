"""Track one E3 start on a single local systemd user-bus connection."""

from contextlib import contextmanager
import ctypes as c
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
import subprocess
from time import monotonic, monotonic_ns

from activate_controller import _file
from field_ubuntu_systemd import SERVICE, _start_time
from prepare_activation import _plain


_MANAGER_PATH = "/org/freedesktop/systemd1"
_MANAGER = "org.freedesktop.systemd1.Manager"
_UNIT = "org.freedesktop.systemd1.Unit"
_SERVICE = "org.freedesktop.systemd1.Service"
_PROPERTIES = "org.freedesktop.DBus.Properties"
_DBUS = "org.freedesktop.DBus"
_JOB = re.compile(r"/org/freedesktop/systemd1/job/([1-9][0-9]*)")
_UNKNOWN = "systemd start outcome unknown: no exact completed job and invocation"
_STARTING = "7d4958e842da4a758f6c1cdc7b36dcc5"
_STARTED = "39f53479d3a045ac8e11786248231fbf"
_JOURNAL_IDENTITY = ("_BOOT_ID", "_PID", "_UID", "_EXE", "USER_UNIT")
_JOURNAL_FIELDS = (*_JOURNAL_IDENTITY, "__CURSOR", "__MONOTONIC_TIMESTAMP", "MESSAGE_ID", "JOB_ID",
                   "JOB_TYPE", "JOB_RESULT", "USER_INVOCATION_ID")


def _birth(pid):
    return _start_time(Path("/proc") / str(pid), os.getuid())


def _handoff(unit, plugin_sha256, handoff):
    pins = {"nonce", "plugin_sha256", "plan_sha256", "approval_sha256"}
    if (unit != SERVICE or set(handoff) != pins | {"service", "purpose"} or handoff["service"] != SERVICE
            or handoff["purpose"] not in {"candidate", "rollback"} or handoff["plugin_sha256"] != plugin_sha256
            or any(not isinstance(handoff[key], str) or not re.fullmatch(r"[0-9a-f]{64}", handoff[key]) for key in pins)):
        raise ValueError("invalid systemd start handoff")
    return handoff["purpose"]


def _process(sample, read_birth):
    pid, invocation = sample["pid"], sample["invocation"]
    if (type(pid) is not int or pid <= 1 or sample["restarts"] != 0
            or not re.fullmatch(r"[0-9a-f]{32}", invocation) or invocation == "0" * 32):
        raise ValueError(_UNKNOWN)
    birth = read_birth(pid)
    if type(birth) is not int or birth <= 0:
        raise ValueError(_UNKNOWN)
    return {"pid": pid, "invocation_sha256": sha256(invocation.encode()).hexdigest(), "start_time": birth}


def _job_events(bus, job):
    found = set()
    for kind, path, unit, result in bus.events():
        if unit != SERVICE:
            continue
        if path != job or (kind, result) not in {("new", None), ("removed", "done")} or kind in found:
            raise ValueError(_UNKNOWN)
        found.add(kind)
    return found


def _running(bus, pending, read_birth):
    sample = bus.snapshot()
    if ((sample["state"], sample["substate"], sample["job"]) != ("active", "running", "/")
            or _process(sample, read_birth) != pending or bus.snapshot() != sample):
        raise ValueError(_UNKNOWN)
    return pending


def _wait_for_job(bus, job, previous_invocation, read_birth):
    pending, events = None, set()
    deadline = monotonic() + 25
    while monotonic() < deadline:
        before = bus.snapshot()
        if before["job"] not in {"/", job}:
            raise ValueError(_UNKNOWN)
        if (before["job"] == job and before["state"] == "activating" and before["pid"] > 1
                and before["invocation"] != previous_invocation):
            process = _process(before, read_birth)
            if bus.snapshot() == before:
                if pending is not None and process != pending:
                    raise ValueError(_UNKNOWN)
                pending = process
        observed = _job_events(bus, job)
        if events & observed:
            raise ValueError(_UNKNOWN)
        events |= observed
        if "removed" in events:
            if pending is None or "new" not in events:
                raise ValueError(_UNKNOWN)
            process = _running(bus, pending, read_birth)
            if _job_events(bus, job):
                raise ValueError(_UNKNOWN)
            return process
        remaining = deadline - monotonic()
        if remaining > 0:
            bus.wait(min(remaining, 0.05))
    raise ValueError(_UNKNOWN)


def _journal_anchor(value):
    if (not isinstance(value, dict) or value.get("USER_UNIT") != SERVICE
            or any(not isinstance(value.get(key), str) or not value[key] for key in (*_JOURNAL_IDENTITY, "__CURSOR"))
            or not re.fullmatch(r"[0-9a-f]{32}", value["_BOOT_ID"])
            or not re.fullmatch(r"[0-9]+", value.get("__MONOTONIC_TIMESTAMP", ""))):
        raise ValueError("systemd manager journal identity or retained cursor is unavailable")
    return value


def _journal_completion(rows, anchor, job, submitted):
    if not rows or rows[0] != anchor or len(rows) > 64:
        raise ValueError(_UNKNOWN)
    identity = tuple(anchor[key] for key in _JOURNAL_IDENTITY)
    previous = max(int(anchor["__MONOTONIC_TIMESTAMP"]), submitted)
    cursors = {anchor["__CURSOR"]}
    completion = None
    for row in rows[1:]:
        row = _journal_anchor(row)
        timestamp = int(row["__MONOTONIC_TIMESTAMP"])
        if (tuple(row[key] for key in _JOURNAL_IDENTITY) != identity or timestamp < previous
                or row["__CURSOR"] in cursors or row.get("JOB_ID") != _JOB.fullmatch(job)[1]
                or row.get("JOB_TYPE") != "start"):
            raise ValueError(_UNKNOWN)
        previous = timestamp
        cursors.add(row["__CURSOR"])
        if row.get("MESSAGE_ID") == _STARTING and "JOB_RESULT" not in row and completion is None:
            continue
        if (row.get("MESSAGE_ID") != _STARTED or row.get("JOB_RESULT") != "done" or completion is not None
                or not re.fullmatch(r"[0-9a-f]{32}", row.get("USER_INVOCATION_ID", ""))):
            raise ValueError(_UNKNOWN)
        completion = row
    return completion


def _wait_for_journal(bus, job, previous, anchor, submitted, read_birth):
    deadline = monotonic() + 25
    seen = set()
    while monotonic() < deadline:
        events = _job_events(bus, job)
        if seen & events:
            raise ValueError(_UNKNOWN)
        seen |= events
        row = _journal_completion(bus.journal_from(anchor), anchor, job, submitted)
        if row is not None:
            sample = bus.snapshot()
            invocation = row["USER_INVOCATION_ID"]
            if (invocation == previous or sample["invocation"] != invocation
                    or (sample["state"], sample["substate"], sample["job"]) != ("active", "running", "/")):
                raise ValueError(_UNKNOWN)
            process = _process(sample, read_birth)
            if (bus.snapshot() != sample or seen & _job_events(bus, job)
                    or _journal_completion(bus.journal_from(anchor), anchor, job, submitted) != row):
                raise ValueError(_UNKNOWN)
            return process, row
        remaining = deadline - monotonic()
        if remaining > 0:
            bus.wait(min(remaining, 0.05))
    raise ValueError(_UNKNOWN)


class SystemdStartJob:
    """Start/read-start-receipt part of the sealed Ubuntu activation backend.

    The operator supplies `verify_stopped(unit, plugin_sha256, handoff)`, which
    must raise unless it confirms the exact approval, exclusive control of the
    stopped unit and on-disk artifacts. The private directory is reserved for
    one activation plan. StartUnit in mode `fail` can merge compatible jobs.
    """

    def __init__(self, directory, *, verify_stopped, bus_factory=None, read_birth=_birth):
        self.directory = Path(directory)
        self.verify_stopped = verify_stopped
        self.bus_factory = _ManagerBus if bus_factory is None else bus_factory
        self.read_birth = read_birth

    def _path(self, purpose, kind):
        if _plain(self.directory, directory=True, private=True) != 0o700:
            raise ValueError("systemd handoff directory must be owner-only")
        return self.directory / f"start-{purpose}.{kind}.json"

    def _read(self, path):
        if _plain(path, private=True) != 0o600 or path.lstat().st_nlink != 1:
            raise ValueError("systemd handoff record must be unique and private")
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as source:
            return json.loads(source.read(4097))

    def start(self, unit, plugin_sha256, *, handoff):
        purpose = _handoff(unit, plugin_sha256, handoff)
        intent = self._path(purpose, "intent")
        if os.path.lexists(intent):
            raise ValueError("systemd start already attempted for this purpose")
        self.verify_stopped(unit, plugin_sha256, dict(handoff))
        with self.bus_factory() as bus:
            bus.subscribe()
            anchor = _journal_anchor(bus.journal_anchor()) if bus.service_type == "simple" else None
            before = bus.snapshot()
            if (before["state"], before["substate"], before["pid"], before["job"]) != ("inactive", "dead", 0, "/"):
                raise ValueError("the exact systemd unit is not stopped and job-free")
            _job_events(bus, None)
            try:
                _file(intent, json.dumps(handoff, sort_keys=True).encode(), accept_matching=False)
            except FileExistsError:
                raise ValueError("systemd start already attempted for this purpose") from None
            submitted = monotonic_ns() // 1000
            job = bus.submit(unit, "fail")
            if _JOB.fullmatch(job) is None:
                raise ValueError(_UNKNOWN)
            acceptance = {"handoff": handoff, "job_id": job, "method": "pending-job" if anchor is None else "manager-journal"}
            _file(self._path(purpose, "accepted"), json.dumps(acceptance, sort_keys=True).encode(), accept_matching=False)
            if anchor is None:
                process = _wait_for_job(bus, job, before["invocation"], self.read_birth)
            else:
                process, completion = _wait_for_journal(bus, job, before["invocation"], anchor, submitted, self.read_birth)
                trail = {"anchor": anchor, "completion": completion, "submitted": submitted}
                _file(self._path(purpose, "journal"), json.dumps(trail, sort_keys=True).encode(), accept_matching=False)
            receipt = {"handoff": handoff, "job_id": job, "process": process}
            _file(self._path(purpose, "receipt"), json.dumps(receipt, sort_keys=True).encode(), accept_matching=False)

    def read_start_receipt(self, handoff):
        purpose = _handoff(handoff["service"], handoff["plugin_sha256"], handoff)
        path = self._path(purpose, "receipt")
        if not os.path.lexists(path):
            return None
        receipt = self._read(path)
        acceptance = self._read(self._path(purpose, "accepted"))
        expected = {"handoff": handoff, "job_id": receipt["job_id"], "method": acceptance.get("method")}
        if (set(receipt) != {"handoff", "job_id", "process"} or receipt["handoff"] != handoff
                or _JOB.fullmatch(receipt["job_id"]) is None
                or self._read(self._path(purpose, "intent")) != handoff
                or acceptance != expected or acceptance["method"] not in {"pending-job", "manager-journal"}):
            raise ValueError("retained systemd start receipt differs from its handoff or job")
        if acceptance["method"] == "manager-journal":
            trail = self._read(self._path(purpose, "journal"))
            anchor = _journal_anchor(trail["anchor"])
            row = _journal_completion([anchor, trail["completion"]], anchor, receipt["job_id"], trail["submitted"])
            if row is None or sha256(row["USER_INVOCATION_ID"].encode()).hexdigest() != receipt["process"]["invocation_sha256"]:
                raise ValueError("retained systemd journal differs from the attributed invocation")
        return receipt


_PTR, _STR, _INT, _UINT, _U64 = c.c_void_p, c.c_char_p, c.c_int, c.c_uint32, c.c_uint64
_CALLBACK = c.CFUNCTYPE(_INT, _PTR, _PTR, _PTR)


def _library():
    lib = c.CDLL("libsystemd.so.0")
    signatures = {
        "sd_bus_new": (_INT, c.POINTER(_PTR)), "sd_bus_set_address": (_INT, _PTR, _STR),
        "sd_bus_set_bus_client": (_INT, _PTR, _INT), "sd_bus_start": (_INT, _PTR),
        "sd_bus_unref": (_PTR, _PTR), "sd_bus_message_unref": (_PTR, _PTR),
        "sd_bus_set_method_call_timeout": (_INT, _PTR, _U64),
        "sd_bus_call_method": (_INT, _PTR, _STR, _STR, _STR, _STR, _PTR, c.POINTER(_PTR), _STR),
        "sd_bus_message_read": (_INT, _PTR, _STR),
        "sd_bus_message_enter_container": (_INT, _PTR, c.c_char, _STR),
        "sd_bus_message_read_array": (_INT, _PTR, c.c_char, c.POINTER(_PTR), c.POINTER(c.c_size_t)),
        "sd_bus_message_get_member": (_STR, _PTR),
        "sd_bus_add_match": (_INT, _PTR, c.POINTER(_PTR), _STR, _CALLBACK, _PTR),
        "sd_bus_process": (_INT, _PTR, c.POINTER(_PTR)), "sd_bus_wait": (_INT, _PTR, _U64),
    }
    for name, (result, *args) in signatures.items():
        fn = getattr(lib, name)
        fn.restype, fn.argtypes = result, args
    return lib


def _ok(result):
    if result < 0:
        raise OSError(-result, "local systemd D-Bus observation or call failed")
    return result


class _ManagerBus:
    def __enter__(self):
        uid = os.getuid()
        runtime = Path("/run/user") / str(uid)
        path = runtime / "bus"
        info = path.lstat()
        if (_plain(runtime, directory=True, private=True) != 0o700
                or info.st_uid != uid or not stat.S_ISSOCK(info.st_mode)):
            raise ValueError("unexpected local systemd user bus")
        self.lib, self.bus = _library(), _PTR()
        self.signals, self.invalid_signal = [], False
        try:
            _ok(self.lib.sd_bus_new(c.byref(self.bus)))
            _ok(self.lib.sd_bus_set_address(self.bus, f"unix:path={path}".encode()))
            _ok(self.lib.sd_bus_set_bus_client(self.bus, 1))
            _ok(self.lib.sd_bus_set_method_call_timeout(self.bus, 2_000_000))
            _ok(self.lib.sd_bus_start(self.bus))
            dbus_path = "/org/freedesktop/DBus"
            with self.call(_DBUS, dbus_path, _DBUS, "GetNameOwner", "s", "org.freedesktop.systemd1") as reply:
                self.owner, = self.decode(reply, "s")
            if not re.fullmatch(r":[0-9]+\.[0-9]+", self.owner):
                raise ValueError("unexpected systemd manager D-Bus identity")
            with self.call(_DBUS, dbus_path, _DBUS, "GetConnectionUnixUser", "s", self.owner) as reply:
                if self.decode(reply, "u") != (uid,):
                    raise ValueError("systemd D-Bus manager differs from the service owner")
            with self.call(self.owner, _MANAGER_PATH, _MANAGER, "GetUnit", "s", SERVICE) as reply:
                self.unit, = self.decode(reply, "o")
            self.service_type = self.property(_SERVICE, "Type", "s")
            if (self.property(_UNIT, "Id", "s") != SERVICE
                    or self.property(_UNIT, "LoadState", "s") != "loaded"
                    or self.service_type not in {"simple", "notify", "notify-reload", "forking", "dbus"}):
                raise ValueError("the installed unit does not expose a supported start observation")
            if self.service_type == "simple":
                self.bind_journal(dbus_path, uid)
        except BaseException:
            self.lib.sd_bus_unref(self.bus)
            raise
        return self

    def __exit__(self, *args):
        self.lib.sd_bus_unref(self.bus)

    def bind_journal(self, dbus_path, uid):
        with self.call(_DBUS, dbus_path, _DBUS, "GetConnectionUnixProcessID", "s", self.owner) as reply:
            pid, = self.decode(reply, "u")
        self.manager_proc = Path("/proc") / str(pid)
        self.manager_start = _start_time(self.manager_proc, uid)
        exe = os.readlink(self.manager_proc / "exe")
        boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip().replace("-", "")
        if Path(exe).name != "systemd" or not Path(exe).is_absolute() or not re.fullmatch(r"[0-9a-f]{32}", boot):
            raise ValueError("cannot bind the local systemd manager journal principal")
        self.journal_identity = {"_PID": str(pid), "_UID": str(uid), "_EXE": exe,
                                 "_BOOT_ID": boot, "USER_UNIT": SERVICE}

    def journal(self, selector):
        uid = int(self.journal_identity["_UID"])
        if _start_time(self.manager_proc, uid) != self.manager_start:
            raise ValueError("local systemd manager changed before journal observation")
        completed = subprocess.run(
            ["/usr/bin/journalctl", "--user", "--no-pager", "--quiet", "--output=json",
             "--output-fields=" + ",".join(_JOURNAL_FIELDS), selector,
             *(f"{key}={value}" for key, value in self.journal_identity.items())],
            stdin=subprocess.DEVNULL, capture_output=True, check=True, timeout=3,
        )
        if len(completed.stdout) > 262_144 or _start_time(self.manager_proc, uid) != self.manager_start:
            raise ValueError("systemd manager journal observation is incomplete or changed")
        rows = [json.loads(line) for line in completed.stdout.splitlines()]
        if any(any(row.get(key) != value for key, value in self.journal_identity.items()) for row in rows):
            raise ValueError("systemd manager journal rows have an unexpected trusted principal")
        return rows

    def journal_anchor(self):
        rows = self.journal("--lines=32")
        if not any(row.get("MESSAGE_ID") == _STARTED and row.get("JOB_TYPE") == "start"
                   and row.get("JOB_RESULT") == "done"
                   and re.fullmatch(r"[0-9a-f]{32}", row.get("USER_INVOCATION_ID", ""))
                   and re.fullmatch(r"[1-9][0-9]*", row.get("JOB_ID", "")) for row in rows):
            return None
        return rows[-1]

    def journal_from(self, anchor):
        return self.journal("--cursor=" + anchor["__CURSOR"])

    @contextmanager
    def call(self, destination, path, interface, method, signature="", *args):
        reply = _PTR()
        fixed = (destination, path, interface, method)
        try:
            _ok(self.lib.sd_bus_call_method(self.bus, *(item.encode() for item in fixed), None,
                                            c.byref(reply), signature.encode(), *(_STR(arg.encode()) for arg in args)))
            yield reply
        finally:
            self.lib.sd_bus_message_unref(reply)

    def decode(self, reply, signature):
        receivers = [_UINT() if item == "u" else _STR() for item in signature]
        if _ok(self.lib.sd_bus_message_read(reply, signature.encode(), *(c.byref(item) for item in receivers))) != 1:
            raise ValueError("unexpected systemd D-Bus response")
        return tuple(item.value if isinstance(item, _UINT) else item.value.decode("utf-8") for item in receivers)

    def property(self, interface, name, signature):
        with self.call(self.owner, self.unit, _PROPERTIES, "Get", "ss", interface, name) as reply:
            if _ok(self.lib.sd_bus_message_enter_container(reply, b"v", signature.encode())) != 1:
                raise ValueError("missing systemd D-Bus property value")
            if signature == "ay":
                data, size = _PTR(), c.c_size_t()
                if _ok(self.lib.sd_bus_message_read_array(reply, b"y", c.byref(data), c.byref(size))) != 1 or size.value != 16:
                    raise ValueError("unexpected systemd invocation identity")
                return c.string_at(data, size.value).hex()
            if signature == "(uo)":
                if _ok(self.lib.sd_bus_message_enter_container(reply, b"r", b"uo")) != 1:
                    raise ValueError("missing systemd pending job identity")
                job_id, path = self.decode(reply, "uo")
                if path != ("/" if job_id == 0 else f"{_MANAGER_PATH}/job/{job_id}"):
                    raise ValueError("systemd pending job id and path disagree")
                return path
            value, = self.decode(reply, signature)
            return value

    def snapshot(self):
        # Unit.Job brackets the other properties while no local signal is dispatched.
        before = self.property(_UNIT, "Job", "(uo)")
        sample = {"state": self.property(_UNIT, "ActiveState", "s"),
                  "substate": self.property(_UNIT, "SubState", "s"), "job": before,
                  "pid": self.property(_SERVICE, "MainPID", "u"),
                  "invocation": self.property(_UNIT, "InvocationID", "ay"),
                  "restarts": self.property(_SERVICE, "NRestarts", "u")}
        if self.property(_UNIT, "Job", "(uo)") != before:
            raise ValueError(_UNKNOWN)
        return sample

    def subscribe(self):
        self.callback = _CALLBACK(self.collect)
        match = f"type='signal',sender='{self.owner}',path='{_MANAGER_PATH}',interface='{_MANAGER}'"
        _ok(self.lib.sd_bus_add_match(self.bus, None, match.encode(), self.callback, None))
        with self.call(self.owner, _MANAGER_PATH, _MANAGER, "Subscribe"):
            pass

    def collect(self, message, *_):
        kind = self.lib.sd_bus_message_get_member(message)
        try:
            if kind == b"JobNew":
                job_id, path, unit = self.decode(message, "uos")
                event = ("new", path, unit, None)
            elif kind == b"JobRemoved":
                job_id, path, unit, result = self.decode(message, "uoss")
                event = ("removed", path, unit, result)
            else:
                return 0
            if path != f"{_MANAGER_PATH}/job/{job_id}":
                raise ValueError(_UNKNOWN)
            self.signals.append(event)
        except (OSError, ValueError, AttributeError):
            self.invalid_signal = True
        return 0

    def submit(self, unit, mode):
        with self.call(self.owner, _MANAGER_PATH, _MANAGER, "StartUnit", "ss", unit, mode) as reply:
            path, = self.decode(reply, "o")
            return path

    def events(self):
        for _ in range(256):
            if not _ok(self.lib.sd_bus_process(self.bus, None)):
                break
        else:
            raise ValueError("too many systemd D-Bus events to establish job identity")
        if self.invalid_signal:
            raise ValueError(_UNKNOWN)
        signals, self.signals = self.signals, []
        return signals

    def wait(self, seconds):
        _ok(self.lib.sd_bus_wait(self.bus, round(seconds * 1_000_000)))
