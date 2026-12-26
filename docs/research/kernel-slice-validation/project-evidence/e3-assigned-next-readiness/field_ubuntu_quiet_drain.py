"""Hold one separately approved, reversible drain on the exact Ubuntu owner.

The authorized operator must have exclusive control of the marker throughout
the lease, including other Dashboard and lifecycle operators. The local lock
serializes this wrapper. The native marker has its own one-hour stale limit if
the operator process is killed. The shorter sealed window bounds readiness.
"""

from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
import json
import os
from pathlib import Path
from secrets import token_hex
from tempfile import TemporaryDirectory
from time import monotonic

from activate_controller import _sync
from field_resident_stage import _document, _sealed
from field_ubuntu_activation import _check_system, _lock, _process, _read
from gateway import drain_control
from hermes_cli.gateway_client import private_control_query
from hermes_cli.gateway_runtime_discovery import _identify_response


def _plan(reference, approval):
    plan = _document(_sealed(reference))
    grant = _document(_sealed(approval))
    if (grant != {"operation": "quiet_drain_e3_ubuntu", "plan_sha256": reference[1], "approved": True,
                  "exclusive_marker_writer": True}
            or grant["approved"] is not True or grant["exclusive_marker_writer"] is not True):
        raise ValueError("quiet drain needs its own sealed approval and exclusive marker operator")
    if (set(plan) != {"schema", "system", "previous_process", "restart_count", "control_profile_labels",
                      "issued_utc", "expires_utc"} or plan["schema"] != "hermes-e3-ubuntu-quiet-drain-plan-v1"
            or not _process(plan["previous_process"]) or type(plan["restart_count"]) is not int
            or plan["restart_count"] < 0):
        raise ValueError("invalid Ubuntu quiet drain plan")
    _check_system(plan["system"])
    labels = plan["control_profile_labels"]
    if (not isinstance(labels, list) or not all(isinstance(label, str) and label for label in labels)
            or labels != sorted(set(labels)) or len(labels) != len(plan["system"]["profiles"])):
        raise ValueError("quiet drain requires the complete control profile set")
    issued, expires = (datetime.fromisoformat(plan[key]) for key in ("issued_utc", "expires_utc"))
    if (issued.tzinfo is None or expires.tzinfo is None or expires - issued > timedelta(minutes=5)
            or not issued <= datetime.now(UTC) < expires):
        raise ValueError("quiet drain authorization window is absent, too long or expired")
    return plan, expires


def _control(home, verb):
    request = json.dumps({"protocol": 1, "id": 1, "verb": verb}).encode() + b"\n"
    return _identify_response(private_control_query(home, request))


def _marker_identity(path):
    before = path.lstat()
    observed, _ = _read(path)
    after = path.lstat()
    if (observed["identity"] != [after.st_dev, after.st_ino] or not os.path.samestat(before, after)
            or before.st_mtime_ns != after.st_mtime_ns):
        raise ValueError("quiet drain marker changed during observation")
    return dict(observed, mtime_ns=after.st_mtime_ns)


class _Lease:
    def __init__(self, plan, expires, observe, control):
        self.plan = plan
        self.expires = expires
        self.deadline = monotonic() + (expires - datetime.now(UTC)).total_seconds()
        self.observe = observe
        self.control = control
        self.home = Path(plan["system"]["profile"])
        self.path = drain_control.drain_request_path(self.home)
        self.process = plan["previous_process"]
        self.marker = None

    def _within_window(self):
        if monotonic() >= self.deadline or datetime.now(UTC) >= self.expires:
            raise ValueError("quiet drain authorization window expired")

    def _unit_state(self):
        info = self.observe()
        if (info["system"] != self.plan["system"] or info["job_pending"] is not False
                or info["exclusive_writer"] is not True or type(info["restart_count"]) is not int
                or info["restart_count"] != self.plan["restart_count"]):
            raise ValueError("quiet drain unit, invocation or writer boundary changed")
        if info["state"] == "running" and info["process"] == self.process and info["cgroup_empty"] is False:
            return "running"
        if (info["state"] == "stopped" and info["process"] is None and info["cgroup_empty"] is True
                and self.process["pid"] in info["retired_pids"]):
            return "stopped"
        raise ValueError("quiet drain cannot bind the authorized running or retired process")

    def _idle(self, state):
        if self._unit_state() != "running":
            raise ValueError("quiet drain requires the original running Gateway")
        status = self.control(self.home, "status")
        work = self.control(self.home, "active-work")
        labels = status.get("served_profiles")
        pid = self.process["pid"]
        if (status.get("pid") != pid or status.get("answering_pid") != pid or work.get("pid") != pid
                or status.get("start_time") != self.process["start_time"]
                or status.get("hermes_home") != str(self.home) or not isinstance(labels, list)
                or not all(isinstance(label, str) for label in labels)
                or sorted(labels) != self.plan["control_profile_labels"] or status.get("restart_requested") is not False
                or status.get("gateway_state") != state or work.get("active_work") != []
                or any(type(reply.get("active_agents")) is not int or reply["active_agents"] != 0
                       for reply in (status, work))):
            raise ValueError("quiet drain control scope, gateway state or zero work is unverified")
        if self._unit_state() != "running":
            raise ValueError("quiet drain Gateway changed during control observation")

    def _exact_marker(self):
        try:
            observed = _marker_identity(self.path)
        except (OSError, ValueError) as error:
            raise ValueError("quiet drain marker changed or disappeared") from error
        if observed != self.marker:
            raise ValueError("quiet drain marker changed or disappeared")

    def require_ready(self):
        """Fresh same-process readiness. Call immediately before any separately authorized stop."""
        self._within_window()
        self._exact_marker()
        self._idle("draining")
        if not drain_control.drain_notification_suppressed(home=self.home):
            raise ValueError("native home-channel suppression is unverified")
        self._exact_marker()
        self._within_window()
        return {
            "schema": "hermes-e3-ubuntu-quiet-drain-readiness-v1", "process": self.process.copy(),
            "system": {key: self.plan["system"][key] for key in ("service", "unit_sha256", "installed_version_sha256", "profile")},
            "marker_sha256": self.marker["sha256"], "valid_until_utc": self.expires.isoformat(),
            "suppression_scope": "home_channel_shutdown_broadcast",
            "ready_for_bounded_maintenance": True,
            "control": {"gateway_state": "draining", "status_active_agents": 0,
                        "active_work_agents": 0, "active_work_rows": 0},
        }

    def _clear(self, *, require_stopped=False):
        if self.marker is None:
            return
        observed = self._unit_state()
        if require_stopped and observed != "stopped":
            raise ValueError("stop must be proved before clearing the quiet marker for the next boot")
        self._exact_marker()
        # Native unlink is safe only in the explicitly exclusive operator scope.
        if not drain_control.clear_drain_request(home=self.home):
            raise ValueError("native quiet drain marker cleanup was not acknowledged")
        self.marker = None
        _sync(self.home, directory=True)
        if os.path.lexists(self.path):
            raise ValueError("another quiet drain marker appeared during cleanup")

    def clear_after_stop(self):
        """Release the proved old-instance quiet drain before any approved replacement starts."""
        self._clear(require_stopped=True)


@contextmanager
def quiet_drain(reference, *, approval, observe, control=_control):
    """Yield a lease under the same marker lock until stop cleanup or a safe abort.

    `observe` is the existing authenticated Ubuntu activation service observation.
    This wrapper actuates the drain marker only. Every service operation requires
    separate authorization and must recheck its own exact scope and obligations.
    """
    plan, expires = _plan(reference, approval)
    lease = _Lease(plan, expires, observe, control)
    if lease._unit_state() != "running":
        raise ValueError("quiet drain requires the original running Gateway")
    directory = lease.home / ".e3-quiet-drain"
    with _lock(directory, create=True):
        if os.path.lexists(lease.path):
            raise ValueError("quiet drain marker already exists")
        lease._idle("running")
        epoch = drain_control.current_instantiation_epoch()
        if not epoch:
            raise ValueError("quiet drain native expiry requires a Linux instantiation epoch")
        try:
            with TemporaryDirectory(prefix="marker-", dir=directory) as staged:
                home = Path(staged)
                staged_marker = drain_control.drain_request_path(home)
                # The stock writer preserves an existing file's mode. Pin it in the
                # private staging directory before writing the native marker bytes.
                os.close(os.open(staged_marker, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600))
                payload = drain_control.write_drain_request(principal="hermes-e3-quiet-drain:" + token_hex(16),
                                                            suppress_notification=True, home=home)
                if payload["epoch"] != epoch or not drain_control.drain_notification_suppressed(home=home):
                    raise ValueError("native quiet drain marker is unverified")
                expected = _marker_identity(staged_marker)
                lease._within_window()
                if lease._unit_state() != "running":
                    raise ValueError("quiet drain old instance disappeared before marker publication")
                lease.marker = expected
                try:
                    os.link(staged_marker, lease.path, follow_symlinks=False)
                except FileExistsError as error:
                    lease.marker = None
                    raise ValueError("quiet drain marker already exists") from error
                except OSError:
                    lease.marker = None
                    raise
            _sync(lease.home, directory=True)
            lease._exact_marker()
            yield lease
        finally:
            lease._clear()
