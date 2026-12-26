"""Exercise job attribution without connecting to a systemd manager."""

from collections import deque
from hashlib import sha256
from time import monotonic_ns

import pytest


UNIT = "hermes-gateway.service"
JOB = "/org/freedesktop/systemd1/job/23"
OTHER = "/org/freedesktop/systemd1/job/24"
PIN = "a" * 64
HANDOFF = {"nonce": "b" * 64, "purpose": "candidate", "service": UNIT, "plugin_sha256": PIN,
           "plan_sha256": "c" * 64, "approval_sha256": "d" * 64}
INVOCATION = "e" * 32
IDLE = {"state": "inactive", "substate": "dead", "pid": 0, "invocation": "",
        "job": "/", "restarts": 0}
PENDING = dict(IDLE, state="activating", substate="start", pid=51, invocation=INVOCATION, job=JOB)
RUNNING = dict(PENDING, state="active", substate="running", job="/")


class Manager:
    service_type = "notify"

    def __init__(self, *, samples=None, signals=None, early_signals=(), response=JOB, lose_acceptance=False):
        self.samples = deque(samples or [IDLE, PENDING, PENDING, RUNNING, RUNNING])
        self.signals = signals if signals is not None else [("new", JOB, UNIT, None), ("removed", JOB, UNIT, "done")]
        self.response = response
        self.lose_acceptance = lose_acceptance
        self.early_signals = list(early_signals)
        self.calls = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def subscribe(self):
        self.calls.append("subscribe")

    def snapshot(self):
        self.calls.append("snapshot")
        return self.samples.popleft() if len(self.samples) > 1 else self.samples[0]

    def submit(self, unit, mode):
        self.calls.append((unit, mode))
        if self.lose_acceptance:
            raise OSError("manager acceptance unknown")
        return self.response

    def events(self):
        if (UNIT, "fail") not in self.calls:
            result, self.early_signals = self.early_signals, []
            return result
        result, self.signals = self.signals, []
        return result

    def wait(self, seconds):
        assert 0 < seconds <= 0.05
        raise ValueError("fixture has no matching job completion")


def backend(tmp_path, manager, check=lambda *args: None):
    from field_ubuntu_start_job import SystemdStartJob

    tmp_path.chmod(0o700)
    return SystemdStartJob(tmp_path, verify_stopped=check, bus_factory=lambda: manager, read_birth=lambda pid: 400)


def test_receipt_requires_exact_pending_job_and_same_running_incarnation(tmp_path):
    manager = Manager()
    service = backend(tmp_path, manager)
    service.start(UNIT, PIN, handoff=HANDOFF)
    assert manager.calls[:3] == ["subscribe", "snapshot", (UNIT, "fail")]
    receipt = backend(tmp_path, manager).read_start_receipt(HANDOFF)
    assert receipt == {"handoff": HANDOFF, "job_id": JOB,
                       "process": {"pid": 51, "invocation_sha256": sha256(INVOCATION.encode()).hexdigest(),
                                   "start_time": 400}}
    with pytest.raises(ValueError, match="already attempted"):
        service.start(UNIT, PIN, handoff=HANDOFF)
    assert manager.calls.count((UNIT, "fail")) == 1


@pytest.mark.parametrize("case", ["lost-acceptance", "no-pending-proof", "already-active-while-pending", "different-invocation",
                                  "different-pending-job", "failed-job", "unscoped-competing-job",
                                  "different-reply", "missing-completion"])
def test_uncertain_native_job_never_creates_a_receipt_or_repeats_start(tmp_path, case):
    default = [("new", JOB, UNIT, None), ("removed", JOB, UNIT, "done")]
    if case == "lost-acceptance":
        manager = Manager(lose_acceptance=True)
    elif case == "no-pending-proof":
        manager = Manager(samples=[IDLE, RUNNING, RUNNING])
    elif case == "already-active-while-pending":
        active_job = dict(RUNNING, job=JOB)
        manager = Manager(samples=[IDLE, active_job, active_job, RUNNING, RUNNING])
    elif case == "different-invocation":
        new = dict(RUNNING, invocation="f" * 32)
        manager = Manager(samples=[IDLE, PENDING, PENDING, new, new])
    elif case == "different-pending-job":
        manager = Manager(samples=[IDLE, dict(PENDING, job=OTHER), RUNNING])
    elif case == "failed-job":
        manager = Manager(signals=[default[0], ("removed", JOB, UNIT, "failed")])
    elif case == "unscoped-competing-job":
        manager = Manager(signals=[("new", OTHER, UNIT, None), *default])
    elif case == "different-reply":
        manager = Manager(response=OTHER)
    else:
        manager = Manager(signals=default[:1])
    service = backend(tmp_path, manager)
    with pytest.raises((ValueError, OSError)):
        service.start(UNIT, PIN, handoff=HANDOFF)
    assert backend(tmp_path, manager).read_start_receipt(HANDOFF) is None
    with pytest.raises(ValueError, match="already attempted"):
        service.start(UNIT, PIN, handoff=HANDOFF)
    assert manager.calls.count((UNIT, "fail")) == 1


def test_inactive_quiet_unit_check_and_exact_handoff_precede_manager_call(tmp_path):
    manager = Manager()
    with pytest.raises(ValueError):
        backend(tmp_path, manager).start(UNIT, PIN, handoff=dict(HANDOFF, plugin_sha256="f" * 64))
    assert manager.calls == []

    def denied(*args):
        raise ValueError("stopped role not independently verified")

    with pytest.raises(ValueError, match="not independently verified"):
        backend(tmp_path, manager, denied).start(UNIT, PIN, handoff=HANDOFF)
    assert (UNIT, "fail") not in manager.calls


def test_service_job_seen_before_submission_is_never_adopted(tmp_path):
    manager = Manager(early_signals=[("new", JOB, UNIT, None)])
    service = backend(tmp_path, manager)
    with pytest.raises(ValueError, match="unknown"):
        service.start(UNIT, PIN, handoff=HANDOFF)
    assert service.read_start_receipt(HANDOFF) is None and (UNIT, "fail") not in manager.calls


class SimpleManager(Manager):
    service_type = "simple"

    def __init__(self, fault=None, **kwargs):
        super().__init__(samples=[IDLE, RUNNING, RUNNING, RUNNING], signals=[], **kwargs)
        self.fault = fault
        self.manager = {"_PID": "400", "_UID": "501", "_BOOT_ID": "f" * 32, "_EXE": "/usr/lib/systemd/systemd"}
        self.bookmark = {**self.manager, "__CURSOR": "last-retained", "__MONOTONIC_TIMESTAMP": "1000",
                         "USER_UNIT": UNIT, "JOB_ID": "22", "JOB_TYPE": "stop", "JOB_RESULT": "done"}

    def journal_anchor(self):
        if self.fault == "unavailable":
            return None
        return self.bookmark

    def journal_from(self, anchor):
        assert anchor == self.bookmark
        if not hasattr(self, "observed_time"):
            self.observed_time = str(monotonic_ns() // 1000)
        row = {**self.manager, "__CURSOR": "new-row", "__MONOTONIC_TIMESTAMP": self.observed_time,
               "USER_UNIT": UNIT, "JOB_ID": "23", "JOB_TYPE": "start", "JOB_RESULT": "done",
               "USER_INVOCATION_ID": INVOCATION, "MESSAGE_ID": "39f53479d3a045ac8e11786248231fbf"}
        invalid = {"stale": {"__MONOTONIC_TIMESTAMP": "1001"}, "wrong-job": {"JOB_ID": "24"},
                   "wrong-manager": {"_PID": "401"}, "wrong-boot": {"_BOOT_ID": "0" * 32},
                   "wrong-invocation": {"USER_INVOCATION_ID": "1" * 32}}
        if self.fault == "lost-cursor":
            return [row]
        if self.fault == "rival":
            return [anchor, row, dict(row, __CURSOR="rival-row", JOB_ID="24")]
        return [anchor, dict(row, **invalid.get(self.fault, {}))]


def test_simple_unit_settles_from_manager_journal_without_pending_job_sample(tmp_path):
    manager = SimpleManager()
    service = backend(tmp_path, manager)
    service.start(UNIT, PIN, handoff=HANDOFF)
    assert backend(tmp_path, manager).read_start_receipt(HANDOFF)["job_id"] == JOB
    with pytest.raises(ValueError, match="already attempted"):
        service.start(UNIT, PIN, handoff=HANDOFF)
    assert manager.calls.count((UNIT, "fail")) == 1


@pytest.mark.parametrize("fault", ["unavailable", "stale", "wrong-job", "wrong-manager", "wrong-boot",
                                   "wrong-invocation", "lost-cursor", "rival"])
def test_simple_unit_never_uses_unbound_or_unretained_journal_proof(tmp_path, fault):
    manager = SimpleManager(fault)
    service = backend(tmp_path, manager)
    with pytest.raises(ValueError):
        service.start(UNIT, PIN, handoff=HANDOFF)
    assert service.read_start_receipt(HANDOFF) is None
    assert manager.calls.count((UNIT, "fail")) == (0 if fault == "unavailable" else 1)
