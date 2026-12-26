from contextlib import contextmanager
from copy import deepcopy
from datetime import UTC, datetime, timedelta
import json
import os
from types import SimpleNamespace

import pytest

from field_native_start import SENDER_PLUGIN_SHA256
from field_ubuntu_activation import OLD_PLUGIN
import field_ubuntu_live_profile as live


@pytest.fixture
def running(tmp_path, monkeypatch):
    from hermes_cli import gateway_runtime_discovery

    home = tmp_path.resolve()
    secondary = home / "profiles" / "secondary"
    process = {"pid": 2001, "invocation_sha256": "3" * 64, "start_time": 991}
    system = {"uid": os.getuid(), "profile": str(home), "profiles": [str(home), str(secondary)],
              "unit_sha256": "4" * 64, "cgroup": "/cgroup/hermes-gateway.service"}
    unit = {"uid": os.getuid(), "state": "running", "process": process, "cgroup_empty": False,
            "job_pending": False, "control_group": system["cgroup"], "unit_sha256": system["unit_sha256"],
            "restart_count": 0, "retired_pids": [2000]}
    ident = {"kind": "hermes-gateway", "pid": process["pid"], "start_time": process["start_time"],
             "hermes_home": str(home), "state": "ready", "supervisor": "systemd", "profile": "default",
             "instance_id": "6" * 32, "authority_epoch": 3, "runtime_protocol": 1,
             "served_profiles": [{"home": str(p), "profile_id": str(p)} for p in (home, secondary)]}
    status = {"pid": process["pid"], "answering_pid": process["pid"], "hermes_home": str(home),
              "start_time": process["start_time"], "active_agents": 0, "restart_requested": False,
              "gateway_state": "running", "updated_at": datetime.now(UTC).isoformat(),
              "served_profiles": ["default", "secondary"], "platforms": {"feishu": {
                  "state": "connected", "writer_pid": process["pid"], "writer_start_time": process["start_time"],
              }}}
    work = {"pid": process["pid"], "active_agents": 0, "active_work": []}
    fact = {"uid": system["uid"], "profile": str(home), "process": process, "feishu_app_lock_sha256": "7" * 64,
            "sender_cli_absent": True}
    case = SimpleNamespace(system=system, unit=deepcopy(unit), native=deepcopy(unit), fact=fact, calls=[],
                           responses={"identify": ident, "status": status, "active-work": work},
                           peer=(process["pid"], system["uid"]))

    class Control:
        def sendall(self, raw):
            request = json.loads(raw)
            assert request == {"protocol": 1, "id": 1, "verb": request["verb"]}
            case.calls.append(request["verb"])
            result = case.responses[request["verb"]]
            self.pending = json.dumps({"id": 1, "protocol": 1, "ok": True, "result": result}).encode() + b"\n"

        def recv(self, size):
            out, self.pending = self.pending[:min(size, 20)], self.pending[min(size, 20):]
            return out

        def settimeout(self, timeout):
            assert timeout > 0

    @contextmanager
    def bridge(profile, timeout):
        assert profile == home and timeout > 0
        yield Control()

    def observed():
        case.calls.append("unit")
        return dict(deepcopy(case.native), retired_pids=[])

    def writer(scope, identity):
        assert scope == system and identity == process
        case.calls.append("writer")
        return case.fact

    case.writer = writer
    monkeypatch.setattr(gateway_runtime_discovery, "connect_private", bridge)
    monkeypatch.setattr(live, "_peer_identity", lambda _peer: case.peer)
    monkeypatch.setattr(live, "observe_unit", observed)
    return case


def _read(case, **options):
    return live.read_live_profile(case.system, case.unit, **options)


def test_stock_reports_unknown_load_and_requires_independent_exclusivity(running):
    result = _read(running)
    assert result["loaded_plugin_sha256"] is result["source_cache_safe"] is None
    assert result["exclusive_writer"] is False
    assert result["heartbeat"] == {"connected": True, "fresh": True, "pid": 2001, "start_time": 991}
    assert running.calls == ["unit", "identify", "status", "active-work", "identify", "unit"]
    assert _read(running, read_writer=running.writer)["exclusive_writer"] is True
    running.fact["sender_cli_absent"] = False
    assert _read(running, read_writer=running.writer)["exclusive_writer"] is False


@pytest.mark.parametrize("role,pin", [("baseline", OLD_PLUGIN), ("candidate", SENDER_PLUGIN_SHA256)])
def test_only_ready_calls_pinned_role_and_drain_keeps_authenticated_control(running, monkeypatch, role, pin):
    def load(**args):
        assert args == {"system": running.system, "process": running.unit["process"],
                        "manifest_sha256": "a" * 64, "approval_sha256": "b" * 64}
        running.calls.append("nonce")
        return {"loaded_plugin_sha256": pin, "source_cache_safe": True, "runtime_instance_id": "6" * 32,
                "authority_epoch": 3, "uid": running.system["uid"], "process": running.unit["process"]}

    monkeypatch.setattr(live, f"read_{role}_load", load)
    kw = {"role": role, "manifest_sha256": "a" * 64, "approval_sha256": "b" * 64, "read_writer": running.writer}
    assert _read(running, **kw)["loaded_plugin_sha256"] == pin
    assert running.calls.count("nonce") == 1
    running.responses["status"]["gateway_state"] = "draining"
    for state in ("ready", "draining"):
        running.responses["identify"]["state"] = state
        result = _read(running, **kw)
        assert result["exclusive_writer"] is True and result["loaded_plugin_sha256"] is None
        assert result["source_cache_safe"] is None and running.calls.count("nonce") == 1


def test_nonce_cannot_lend_another_runtime_instance(running, monkeypatch):
    with pytest.raises(ValueError, match="pinned role and approval"):
        _read(running, role="candidate", manifest_sha256="a" * 64)

    def foreign_load(**_args):
        return {"loaded_plugin_sha256": SENDER_PLUGIN_SHA256, "source_cache_safe": True,
                "runtime_instance_id": "8" * 32, "authority_epoch": 3,
                "uid": running.system["uid"], "process": running.unit["process"]}

    monkeypatch.setattr(live, "read_candidate_load", foreign_load)
    with pytest.raises(ValueError, match="observer load changed identity"):
        _read(running, role="candidate", manifest_sha256="a" * 64, approval_sha256="b" * 64)


def test_rejects_foreign_peer_scope_staleness_and_systemd_drift(running):
    old = running.peer
    running.peer = (99, old[1])
    with pytest.raises(ValueError, match="control peer"):
        _read(running)
    running.peer = old
    ident = running.responses["identify"]
    served = ident["served_profiles"]
    ident["served_profiles"] = served[1:]
    with pytest.raises(ValueError, match="profile"):
        _read(running)
    ident["served_profiles"] = served
    status = running.responses["status"]
    status["updated_at"] = (datetime.now(UTC) - timedelta(minutes=3)).isoformat()
    with pytest.raises(ValueError, match="Feishu"):
        _read(running)
    status["updated_at"] = datetime.now(UTC).isoformat()

    def changes_unit(_system, _process):
        running.native["restart_count"] = 1
        return running.fact

    with pytest.raises(ValueError, match="systemd"):
        _read(running, read_writer=changes_unit)


def test_nonempty_work_cannot_be_reported_as_idle(running):
    running.responses["active-work"]["active_work"] = [{"kind": "delegation"}]
    assert _read(running)["active_agents"] == 1


@pytest.fixture
def stopped(running, monkeypatch):
    case = running
    original = case.unit["process"]
    previous = dict(original, pid=2000, start_time=990, invocation_sha256="2" * 64)
    case.retirees = (previous, original)
    case.unit.update(state="stopped", process=None, cgroup_empty=True, retired_pids=[2000, 2001])
    case.native = deepcopy(case.unit)

    def observe(*, retiring):
        case.calls.append("stopped-unit")
        assert list(retiring) == [dict(old, control_group=case.system["cgroup"]) for old in case.retirees]
        return deepcopy(case.native)

    monkeypatch.setattr(live, "observe_unit", observe)
    return case


def _stopped(case, **options):
    return live.read_stopped_profile(case.system, case.unit, retiring=case.retirees, **options)


def test_stopped_profile_does_not_claim_a_live_source_writer_or_heartbeat(stopped):
    actual = _stopped(stopped)
    assert actual == {"system": stopped.system, "process": None, "exclusive_writer": False,
                      "source_cache_safe": None, "loaded_plugin_sha256": None, "heartbeat": None,
                      "active_agents": 0, "restart_requested": False}
    assert stopped.calls == ["stopped-unit", "stopped-unit"]


def test_stopped_profile_brackets_independent_workspace_and_startup_proof(stopped):
    fence = "a" * 64
    manifest, approval = "b" * 64, "c" * 64
    system = stopped.system
    bound = {key: system[key] for key in ("uid", "profile", "profiles", "unit_sha256", "cgroup")}
    quiet = dict(bound, retired_pids=[2000, 2001], sender_fence_sha256=fence,
                 all_profile_gateways_absent=True, sender_cli_absent=True)
    launch = dict(bound, manifest_sha256=manifest, approval_sha256=approval,
                  source_sha256=SENDER_PLUGIN_SHA256, source_cache_safe=True)
    options = {"sender_fence_sha256": fence, "read_quiescence": lambda *_: quiet,
               "role": "candidate", "manifest_sha256": manifest, "approval_sha256": approval,
               "read_startup": lambda _: launch}
    actual = _stopped(stopped, **options)
    assert actual["exclusive_writer"] is True and actual["source_cache_safe"] is True
    assert actual["loaded_plugin_sha256"] is actual["heartbeat"] is None
    assert stopped.calls == ["stopped-unit", "stopped-unit"]

    quiet["profiles"] = quiet["profiles"][:1]
    launch["source_sha256"] = OLD_PLUGIN
    actual = _stopped(stopped, **options)
    assert actual["exclusive_writer"] is False and actual["source_cache_safe"] is None


@pytest.mark.parametrize("change", ["retirement", "pending-job", "foreign-unit", "became-active"])
def test_stopped_profile_rejects_incomplete_or_changing_native_proof(stopped, change):
    if change == "retirement":
        stopped.native["retired_pids"].pop()
    elif change == "pending-job":
        stopped.native["job_pending"] = True
    elif change == "foreign-unit":
        stopped.native["unit_sha256"] = "8" * 64

    def quiescence(*_):
        if change == "became-active":
            stopped.native.update(state="running", cgroup_empty=False)
        return None

    with pytest.raises(ValueError, match="exact stopped|changed"):
        _stopped(stopped, sender_fence_sha256="a" * 64, read_quiescence=quiescence)
    assert all(call == "stopped-unit" for call in stopped.calls)
