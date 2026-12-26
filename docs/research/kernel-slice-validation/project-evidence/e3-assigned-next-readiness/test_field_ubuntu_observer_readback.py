"""Exercise authenticated sender readback across the native transport boundaries."""

from contextlib import asynccontextmanager, contextmanager
from copy import deepcopy
from hashlib import sha256
import json
import os
import socket
from types import SimpleNamespace

import pytest

from field_native_start import SENDER_PLUGIN_SHA256
from field_ubuntu_activation import OLD_PLUGIN
from field_ubuntu_observer_readback import read_baseline_load, read_candidate_load
from hermes_cli.gateway_client import GatewayClientError


def _pin(value):
    return sha256(str(value).encode()).hexdigest()


@pytest.fixture
def candidate(tmp_path, monkeypatch):
    from hermes_cli import gateway_client, gateway_runtime_discovery
    import field_ubuntu_observer_readback as readback

    home = tmp_path.resolve() / "launch"
    home.mkdir(mode=0o700)
    uid = os.getuid()
    process = {"pid": 2472373, "start_time": 5647123, "invocation_sha256": _pin("invocation")}
    system = {
        "profile": str(home), "uid": uid, "unit_sha256": _pin("observer unit"),
        "cgroup": "/user.slice/hermes-gateway.service",
    }
    unit = {
        "state": "running", "process": process.copy(), "uid": uid, "unit_sha256": system["unit_sha256"],
        "control_group": system["cgroup"], "cgroup_empty": False, "job_pending": False,
        "restart_count": 0, "retired_pids": [],
    }
    identify = {
        "kind": "hermes-gateway", "pid": process["pid"], "start_time": process["start_time"],
        "hermes_home": str(home), "instance_id": "9c" * 16,
        "supervisor": "systemd", "runtime_protocol": 1,
        "authority_epoch": 3, "state": "ready", "capabilities": ["session-authority-v1"],
        "api_origin": "http://127.0.0.1:47003",
        "served_profiles": [{"profile_id": str(home), "home": str(home)}],
    }
    approval, manifest = _pin("startup approval"), _pin("manifest")
    receipt = {
        "schema": "hermes-e3-sender-startup-observer-v1", "method": "plugin.e3-loader-observer.receipt",
        "approval_sha256": approval, "profile_sha256": _pin(home), "plugin_key": "mission-feishu-gateway",
        "origin_sha256": _pin(home / "plugins/mission-feishu-gateway/__init__.py"),
        "manifest_sha256": manifest, "loaded_plugin_sha256": SENDER_PLUGIN_SHA256, "source_cache_safe": True,
        "unit_sha256": system["unit_sha256"], "process": process.copy(), "load_id": "7a" * 32,
    }
    case = SimpleNamespace(
        home=home, unit=unit, process=process, uid=uid, system=system, identify=identify, receipt=receipt,
        approval=approval, manifest=manifest, calls=[], peer=(process["pid"], uid), reply_update={}, on_rpc=None,
    )

    def native_systemd():
        case.calls.append("systemd")
        return deepcopy(case.unit)

    class Control:
        def sendall(self, data):
            assert json.loads(data) == {"protocol": 1, "id": 1, "verb": "identify"}
            self.pending = json.dumps({"protocol": 1, "id": 1, "ok": True, "result": case.identify}).encode() + b"\n"

        def settimeout(self, timeout):
            assert timeout > 0

        def recv(self, size):
            result, self.pending = self.pending[:31], self.pending[31:]
            assert len(result) <= size
            return result

    @contextmanager
    def connect_private(path, timeout):
        case.calls.append("identify")
        assert path == home and timeout > 0
        yield Control()

    class Client:
        async def rpc(self, method, *, _timeout, **params):
            case.calls.append("rpc")
            assert method == receipt["method"] and _timeout > 0
            assert set(params) == {"nonce"} and len(params["nonce"]) == 64
            if case.on_rpc:
                case.on_rpc()
            return {**case.receipt, "nonce": params["nonce"], **case.reply_update}

    @asynccontextmanager
    async def connect_gateway(*, endpoint):
        from hermes_constants import get_hermes_home
        case.calls.append("connect")
        assert endpoint.instance_id == identify["instance_id"]
        assert endpoint.control_home == endpoint.profile_id == str(home)
        assert get_hermes_home().resolve() == home
        yield Client()

    monkeypatch.setattr(readback, "observe_unit", native_systemd)
    monkeypatch.setattr(readback, "_peer_identity", lambda _peer: case.peer)
    monkeypatch.setattr(gateway_runtime_discovery, "connect_private", connect_private)
    case.native_connect = gateway_client.connect_gateway
    case.client = Client()
    monkeypatch.setattr(gateway_client, "connect_gateway", connect_gateway)
    return case


def _read(case, reader=read_candidate_load):
    return reader(system=case.system, process=case.process, manifest_sha256=case.manifest,
                  approval_sha256=case.approval)


def test_challenges_existing_authenticated_candidate_and_rechecks_identity(candidate):
    first, second = _read(candidate), _read(candidate)
    expected = dict(candidate.receipt, runtime_instance_id=candidate.identify["instance_id"],
                    authority_epoch=3, uid=candidate.uid)
    assert {key: val for key, val in first.items() if key != "nonce"} == expected
    assert first["nonce"] != second["nonce"]
    assert candidate.calls == ["systemd", "identify", "connect", "rpc", "identify", "systemd"] * 2


def test_challenges_existing_authenticated_baseline_and_rechecks_identity(candidate):
    candidate.approval = _pin("independent baseline observer approval")
    candidate.receipt.update(loaded_plugin_sha256=OLD_PLUGIN, approval_sha256=candidate.approval)
    proof = _read(candidate, read_baseline_load)
    expected = dict(candidate.receipt, runtime_instance_id=candidate.identify["instance_id"],
                    authority_epoch=3, uid=candidate.uid)
    assert {key: val for key, val in proof.items() if key != "nonce"} == expected
    assert candidate.calls == ["systemd", "identify", "connect", "rpc", "identify", "systemd"]


def test_baseline_and_candidate_reject_the_other_versions_receipt(candidate):
    with pytest.raises(ValueError, match="loaded sender receipt"):
        _read(candidate, read_baseline_load)
    candidate.receipt["loaded_plugin_sha256"] = OLD_PLUGIN
    with pytest.raises(ValueError, match="loaded sender receipt"):
        _read(candidate, read_candidate_load)


@pytest.mark.parametrize("field,value", [
    ("schema", "isolated_source_to_code"), ("method", "other"), ("nonce", "0" * 64),
    ("approval_sha256", "0" * 64), ("profile_sha256", "0" * 64), ("plugin_key", "other"),
    ("origin_sha256", "0" * 64), ("manifest_sha256", "0" * 64),
    ("loaded_plugin_sha256", "0" * 64), ("source_cache_safe", 1), ("unit_sha256", "0" * 64),
    ("process", {"pid": 2472373}), ("load_id", "unchallenged"), ("unexpected", True),
])
def test_refuses_receipt_with_changed_evidence(candidate, field, value):
    candidate.reply_update[field] = value
    with pytest.raises(ValueError, match="loaded sender receipt"):
        _read(candidate)


@pytest.mark.parametrize("field,value", [
    ("state", "starting"), ("api_origin", "http://198.51.100.1:47003"),
    ("supervisor", "none"), ("pid", 333), ("start_time", 777), ("hermes_home", "/different"),
    ("served_profiles", [{"profile_id": "/alternate", "home": "/alternate"}]),
])
def test_refuses_wrong_or_unready_gateway_before_dial(candidate, field, value):
    candidate.identify[field] = value
    with pytest.raises(ValueError, match="gateway endpoint"):
        _read(candidate)
    assert candidate.calls == ["systemd", "identify"]


@pytest.mark.parametrize("wrong_peer", [(8888, None), (None, 9999)])
def test_refuses_wrong_kernel_peer(candidate, wrong_peer):
    pid, uid = wrong_peer
    candidate.peer = (pid if pid is not None else candidate.process["pid"],
                      uid if uid is not None else candidate.uid)
    with pytest.raises(ValueError, match="control peer"):
        _read(candidate)
    assert "connect" not in candidate.calls


@pytest.mark.parametrize("field,value", [
    ("job_pending", True), ("restart_count", 1), ("unit_sha256", "0" * 64),
    ("process", {"pid": 333}), ("cgroup_empty", True), ("uid", 9999),
])
def test_refuses_unit_change_during_challenge(candidate, field, value):
    candidate.on_rpc = lambda: candidate.unit.update({field: value})
    with pytest.raises(ValueError, match="systemd"):
        _read(candidate)


def test_refuses_runtime_instance_change_and_stock_without_observer(candidate):
    candidate.on_rpc = lambda: candidate.identify.update({"instance_id": "ae" * 16})
    with pytest.raises(ValueError, match="runtime instance"):
        _read(candidate)

    def unknown_method():
        raise GatewayClientError("unknown method")

    candidate.on_rpc = unknown_method
    with pytest.raises(ValueError, match="read-only sender observer"):
        _read(candidate)
    with pytest.raises(ValueError, match="read-only sender observer"):
        _read(candidate, read_baseline_load)


def test_native_attach_binds_the_ticket_to_the_discovered_instance(candidate, monkeypatch):
    from hermes_cli import gateway_client, gateway_runtime
    from websockets.asyncio import client as websocket_client

    def bootstrap(home, request):
        candidate.calls.append("ticket")
        assert home == candidate.home
        assert json.loads(request) == {
            "protocol": 1, "id": 1, "verb": "session-ticket", "params": {
                "profile_id": str(home), "instance_id": candidate.identify["instance_id"], "purpose": "interactive",
            },
        }
        result = {"ticket": "fixture-ticket", "profile_id": str(home),
                  "instance_id": instance, "runtime_protocol": 1}
        return json.dumps({"ok": True, "protocol": 1, "id": 1, "result": result}).encode() + b"\n"

    @asynccontextmanager
    async def dial(url, *, subprotocols, **options):
        candidate.calls.append("dial")
        assert url == "ws://127.0.0.1:47003/api/ws" and options["proxy"] is None
        assert subprotocols == [gateway_client.GATEWAY_WS_PROTOCOL,
                                gateway_client.GATEWAY_WS_TICKET_PREFIX + "fixture-ticket"]
        yield SimpleNamespace(subprotocol=gateway_client.GATEWAY_WS_PROTOCOL)

    @asynccontextmanager
    async def rpc_client(_ws):
        yield candidate.client

    def forbidden_start(*_args, **_kwargs):
        pytest.fail("candidate readback tried to ensure or start a runtime")

    monkeypatch.setattr(gateway_client, "connect_gateway", candidate.native_connect)
    monkeypatch.setattr(gateway_client, "private_control_query", bootstrap)
    monkeypatch.setattr(gateway_client, "GatewayClient", rpc_client)
    monkeypatch.setattr(gateway_runtime, "ensure_gateway_runtime", forbidden_start)
    monkeypatch.setattr(websocket_client, "connect", dial)
    instance = candidate.identify["instance_id"]
    assert _read(candidate)["runtime_instance_id"] == instance
    assert candidate.calls == ["systemd", "identify", "ticket", "dial", "rpc", "identify", "systemd"]
    instance = "ab" * 16
    with pytest.raises(ValueError, match="read-only sender observer"):
        _read(candidate)
    assert candidate.calls[-3:] == ["systemd", "identify", "ticket"]


@pytest.mark.platforms("linux")
@pytest.mark.skipif(not hasattr(socket, "SO_PEERCRED"), reason="Linux peer credentials required")
def test_native_linux_peer_identity_reads_the_kernel_reported_pid_and_uid():
    from field_ubuntu_observer_readback import _peer_identity

    first, second = socket.socketpair()
    with first, second:
        assert _peer_identity(first) == (os.getpid(), os.getuid())
