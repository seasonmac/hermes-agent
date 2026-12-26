"""Quiet-drain scope and marker lifetime in owner-private fixtures."""

from copy import deepcopy
from datetime import UTC, datetime, timedelta
from hashlib import sha256
import json
import os
from pathlib import Path

import pytest

from field_ubuntu_quiet_drain import quiet_drain
from field_ubuntu_stage import TARGET
from gateway import drain_control


@pytest.fixture
def site(tmp_path, monkeypatch):
    profile = tmp_path.resolve() / "profile"
    profile.mkdir(mode=0o700)
    marker = drain_control.drain_request_path(profile)
    monkeypatch.setattr(drain_control, "current_instantiation_epoch", lambda: "fixture:1")
    old = {"pid": 45, "start_time": 3119, "invocation_sha256": "1" * 64}
    system = {
        "target": TARGET, "service": "hermes-gateway.service", "hostname": "isolated-fixture",
        "uid": os.geteuid(), "unit_sha256": "2" * 64, "installed_version_sha256": "3" * 64,
        "python": "/usr/bin/python3", "profile": str(profile),
        "profiles": [str(profile), str(profile / "profiles" / "secondary")],
        "cgroup": "/user.slice/fixture/hermes-gateway.service",
    }
    now = datetime.now(UTC)
    plan = {
        "schema": "hermes-e3-ubuntu-quiet-drain-plan-v1", "system": system,
        "previous_process": old, "restart_count": 0, "control_profile_labels": ["default", "secondary"],
        "issued_utc": (now - timedelta(seconds=1)).isoformat(), "expires_utc": (now + timedelta(seconds=50)).isoformat(),
    }
    private = tmp_path.resolve() / "sealed"
    private.mkdir(mode=0o700)

    def seal(name, value):
        path = private / name
        path.unlink(missing_ok=True)
        raw = json.dumps(value, sort_keys=True).encode()
        path.write_bytes(raw)
        path.chmod(0o400)
        return path, sha256(raw).hexdigest()

    def references(**approval_changes):
        reference = seal("plan.json", plan)
        approval = seal("approval.json", {"approved": True, "operation": "quiet_drain_e3_ubuntu",
                                          "plan_sha256": reference[1], "exclusive_marker_writer": True,
                                          **approval_changes})
        return reference, approval

    state = {"state": "running", "process": old.copy(), "restart_count": 0, "system": deepcopy(system),
             "job_pending": False, "exclusive_writer": True, "cgroup_empty": False, "retired_pids": []}
    status_overrides, work_overrides, calls = {}, {}, []

    def control(home, verb):
        assert isinstance(home, Path) and home == profile
        calls.append(verb)
        if verb == "status":
            return {"pid": 45, "answering_pid": 45, "start_time": 3119, "hermes_home": str(profile),
                    "served_profiles": ["default", "secondary"], "active_agents": 0, "restart_requested": False,
                    "gateway_state": "draining" if marker.exists() else "running", **status_overrides}
        assert verb == "active-work"
        return {"pid": 45, "active_agents": 0, "active_work": [], **work_overrides}

    def start(*, approval_changes=None, control_override=None):
        reference, approval = references(**(approval_changes or {}))
        return quiet_drain(reference, approval=approval, observe=lambda: deepcopy(state),
                           control=control_override or control)

    return profile, marker, state, status_overrides, work_overrides, calls, plan, start, control


def test_quiet_drain_checks_native_marker_and_both_zero_work_observations(site):
    home, marker, state, _, _, calls, _, start, _ = site
    with start() as lease:
        assert drain_control.drain_requested(home=home)
        assert drain_control.drain_notification_suppressed(home=home)
        report = lease.require_ready()
        assert report["ready_for_bounded_maintenance"] is True
        assert report["process"] == state["process"]
        assert report["control"] == {"gateway_state": "draining", "status_active_agents": 0,
                                     "active_work_agents": 0, "active_work_rows": 0}
        assert report["marker_sha256"] == sha256(marker.read_bytes()).hexdigest()
        assert marker.stat().st_nlink == 1
        state.update(state="stopped", process=None, cgroup_empty=True, retired_pids=[45])
        lease.clear_after_stop()
    assert not marker.exists()
    assert calls == ["status", "active-work"] * 2


@pytest.mark.parametrize("item", ["foreign", "symlink", "bad_grant", "wrong_instance", "expired", "long_window"])
def test_refusal_never_touches_existing_or_unapproved_marker(site, item):
    _, marker, state, _, _, calls, plan, start, _ = site
    target = marker.with_name("foreign")
    target.write_bytes(b"foreign")
    approval = {}
    if item == "foreign":
        marker.write_bytes(b"foreign")
    elif item == "symlink":
        marker.symlink_to(target)
    elif item == "bad_grant":
        approval["exclusive_marker_writer"] = False
    elif item == "wrong_instance":
        state["process"]["invocation_sha256"] = "a" * 64
    elif item == "expired":
        plan["issued_utc"] = "2020-01-01T00:00:00Z"
        plan["expires_utc"] = "2020-01-01T00:00:30Z"
    else:
        plan["expires_utc"] = (datetime.now(UTC) + timedelta(minutes=10)).isoformat()
    with pytest.raises(ValueError):
        with start(approval_changes=approval):
            pytest.fail("must not begin an unbound quiet drain")
    assert calls == []
    assert target.read_bytes() == b"foreign"
    assert marker.exists() == (item in {"foreign", "symlink"})
    if marker.exists():
        assert marker.read_bytes() == b"foreign"


@pytest.mark.parametrize(("source", "overrides"), [
    ("status", {"active_agents": 1}),
    ("work", {"active_agents": 1}),
    ("work", {"active_work": [{"kind": "turn"}]}),
    ("status", {"gateway_state": "running"}),
    ("status", {"start_time": 3120}),
    ("work", {"pid": 46}),
])
def test_no_maintenance_readiness_when_draining_or_idle_not_proven(site, source, overrides):
    _, marker, _, status, work, _, _, start, _ = site
    with start() as lease:
        (status if source == "status" else work).update(overrides)
        with pytest.raises(ValueError):
            lease.require_ready()
    assert not marker.exists()


def test_unexpected_native_marker_replacement_is_preserved(site):
    _, marker, _, _, _, _, _, start, _ = site
    with pytest.raises(ValueError, match="marker changed"):
        with start():
            replacement = marker.with_name("newer")
            replacement.write_bytes(marker.read_bytes())
            replacement.chmod(0o600)
            replacement.replace(marker)
            new_inode = marker.stat().st_ino
    assert marker.stat().st_ino == new_inode


def test_newer_same_inode_marker_is_preserved(site):
    _, marker, _, _, _, _, _, start, _ = site
    with pytest.raises(ValueError, match="marker changed"):
        with start():
            previous = marker.stat()
            os.utime(marker, ns=(previous.st_atime_ns, previous.st_mtime_ns + 1_000_000))
            changed = marker.stat()
    assert marker.stat().st_mtime_ns == changed.st_mtime_ns


def test_marker_cleanup_refuses_to_affect_a_replacement_gateway(site):
    _, marker, state, _, _, _, _, start, _ = site
    with pytest.raises(ValueError, match="authorized running or retired process"):
        with start():
            state["process"]["invocation_sha256"] = "4" * 64
            raw = marker.read_bytes()
    assert marker.read_bytes() == raw


def test_requires_native_suppression_and_stopped_proof_for_explicit_release(site, monkeypatch):
    _, marker, _, _, _, _, _, start, _ = site
    with start() as lease:
        monkeypatch.setattr(drain_control, "drain_notification_suppressed", lambda **_: False)
        with pytest.raises(ValueError, match="native home-channel suppression"):
            lease.require_ready()
        with pytest.raises(ValueError, match="stop must be proved"):
            lease.clear_after_stop()
        assert marker.exists()
    assert not marker.exists()


def test_marker_raced_into_publication_is_never_overwritten(site, monkeypatch):
    _, marker, _, _, _, _, _, start, _ = site
    write = drain_control.write_drain_request

    def external_writer(**kwargs):
        payload = write(**kwargs)
        marker.write_bytes(b"other actor")
        return payload

    monkeypatch.setattr(drain_control, "write_drain_request", external_writer)
    with pytest.raises(ValueError, match="marker already exists"):
        with start():
            pytest.fail("must not replace the other actor's marker")
    assert marker.read_bytes() == b"other actor"


def test_hold_same_owner_lock_and_cleanup_on_abort(site):
    _, marker, _, _, _, _, _, start, _ = site
    with pytest.raises(RuntimeError, match="operator abort"):
        with start():
            with pytest.raises(BlockingIOError):
                with start():
                    pytest.fail("same marker scope may have one operator")
            raise RuntimeError("operator abort")
    assert not marker.exists()
