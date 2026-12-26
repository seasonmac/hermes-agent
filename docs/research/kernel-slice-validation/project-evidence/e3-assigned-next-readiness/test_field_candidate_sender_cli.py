"""Exercise the managed candidate CLI in an isolated child with no network."""

from hashlib import sha256
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
from types import SimpleNamespace

import pytest

from field_sender_operator import PEER
from field_ubuntu_sender_fence import hold_sender_fence
import field_ubuntu_sender_fence
from test_field_ubuntu_sender_fence import scope


_HERE = Path(__file__).resolve().parent
_SOURCE = _HERE.parents[1] / "integration" / "mission_feishu_gateway" / "__init__.py"
_PROJECTION_ID = "00000000-0000-0000-0000-000000000001"
_PROJECTION = {"projection_id": _PROJECTION_ID, "uuid": _PROJECTION_ID, "chat_id": "oc_fixture",
               "mention_id": "ou_fixture", "text": f"[MissionBridge {_PROJECTION_ID}]\n【测试】one fixture"}
_RECEIPT = sha256(b"fixture settlement").hexdigest()

# On macOS, prove the actual shared lock blocks an independent descriptor.
# Linux runs the deployment helper's per-descriptor kernel proof unchanged.
_MAC_OBSERVER = """
def _require_shared_flock(fd):
    probe = os.open(TEST_LOCK, os.O_RDONLY)
    try:
        try:
            fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        raise ValueError("fixture maintenance probe unexpectedly acquired the lock")
    finally:
        os.close(probe)
"""

_TRANSPORT_FIXTURE = """
import io
import socket
import urllib.request
from types import SimpleNamespace
from unittest.mock import Mock
import lark_oapi


def deny_connect(*args):
    raise AssertionError("isolated sender tried real network")


def record(label):
    with open(trace, "a", encoding="utf-8") as stream:
        stream.write(label + "\\n")


def response(request, *, timeout):
    assert request.get_header("Authorization") == "Bearer fixture-token"
    route = request.full_url.rsplit("/", 1)[1]
    record(route)
    if route == "outbox":
        body = {"projections": [projection]}
    elif route == "project":
        assert json.loads(request.data) == {"projection_id": projection["uuid"],
                                            "chat_id": projection["chat_id"], "message_id": "om_fixture"}
        body = {"action": "recorded"}
    else:
        raise AssertionError(route)
    return io.BytesIO(json.dumps(body).encode())


def send(request):
    assert request.request_body.uuid == projection["uuid"]
    record("sdk")
    return SimpleNamespace(success=lambda: True, data=SimpleNamespace(message_id="om_fixture"))


socket.socket.connect = deny_connect
urllib.request.build_opener = lambda *_: SimpleNamespace(open=response)
client = Mock()
client.im.v1.message.create.side_effect = send
builder = Mock()
builder.app_id.return_value = builder
builder.app_secret.return_value = builder
builder.build.return_value = client
lark_oapi.Client.builder = lambda: builder
"""


@pytest.fixture
def candidate(scope, tmp_path):
    _, seal, journal, lock, config = scope
    directory, app_id = journal.parent, "fixture-app"
    profile = directory.parent.parent
    plugin = directory / "__init__.py"
    plugin.write_bytes(_SOURCE.read_bytes())
    plugin.chmod(0o400)
    settings = {"app_id": app_id, "endpoint": "http://127.0.0.1:1", "token": "fixture-token",
                "chat_id": "oc_fixture", "peer_open_id": "ou_fixture"}
    config.write_text(json.dumps(settings))
    reference = seal(config_sha256=sha256(config.read_bytes()).hexdigest())
    journal.write_bytes(b"")
    bridge = runpy.run_path(str(plugin))["configured"](directory)
    (profile / ".env").touch(mode=0o600)
    helper = Path(reference[0]).with_name("field_ubuntu_sender_fence.py")
    raw = Path(field_ubuntu_sender_fence.__file__).read_bytes()
    if sys.platform == "darwin":
        raw += (f"\nTEST_LOCK = {str(lock)!r}\n" + _MAC_OBSERVER).encode()
    helper.write_bytes(raw)
    helper.chmod(0o400)
    spec = {"scope_path": reference[0], "scope_sha256": reference[1], "helper_path": str(helper),
            "helper_sha256": sha256(raw).hexdigest(), "ready_sha256": _RECEIPT}
    with hold_sender_fence(reference, mode="maintenance") as lease:
        operation = sha256(b"fixture operation").hexdigest()
        lease.pause_sender(operation)
        lease.resume_sender(operation, _RECEIPT)
    trace = tmp_path / "fixture-trace"
    imports = [path for path in sys.path if path and Path(path).is_absolute()]
    prelude = (f"import json, sys\nsys.path[:0] = {imports!r}\n"
               f"trace = {str(trace)!r}\nprojection = {_PROJECTION!r}\n" + _TRANSPORT_FIXTURE)
    peer = {"__name__": "isolated_peer"}
    exec(PEER, peer)
    return SimpleNamespace(bridge=bridge, reference=reference, journal=journal, profile=profile, plugin=plugin,
                           spec=spec, trace=trace, prelude=prelude, peer=peer, app_id=app_id)


@pytest.mark.parametrize("stale", [False, True])
def test_manager_executes_the_exact_working_candidate_under_the_current_lease(candidate, stale):
    state = candidate
    invocation = "3" * 32
    selector = {"node": "ubuntu", "service": "hermes-gateway.service",
                "previous_process": {"pid": 101}, "active_process": {
                    "pid": 202, "invocation_sha256": sha256(invocation.encode()).hexdigest()},
                "cli": {"journal_directory": str(state.journal.parent), "plugin_path": str(state.plugin),
                        "plugin_sha256": sha256(state.plugin.read_bytes()).hexdigest()}}
    request = {"selector": selector, "projection": _PROJECTION, "mode": "send-with-fence",
               "sender_fence": state.spec, "receiving_app_id": state.app_id}

    def run(argv, **kwargs):
        if argv[0].endswith("systemctl"):
            reply = f"ActiveState=active\nSubState=running\nMainPID=202\nInvocationID={invocation}\n"
            return subprocess.CompletedProcess(argv, 0, stdout=reply.encode())
        launch = list(argv)
        launch[4] = state.prelude + "\n" + launch[4]
        kwargs["env"]["HERMES_HOME"] = str(state.profile)
        if stale:
            binding = json.loads(launch[7])
            binding["scope"]["ready_sha256"] = "7" * 64
            launch[7] = json.dumps(binding)
        return subprocess.run(launch, **kwargs)

    runtime = {"start_time": 1200, "platforms": {"feishu": {
        "state": "connected", "writer_pid": 202, "writer_start_time": 1200}}}
    status = SimpleNamespace(read_runtime_status=lambda _: runtime, runtime_status_is_stale=lambda _: False,
                             get_runtime_status_running_pid=lambda *_, **__: 202)

    def invoke():
        return state.peer["invoke"](
            request, run=run, status=status, prior_alive=lambda _: False,
            credentials=lambda _: {"FEISHU_APP_ID": state.app_id, "FEISHU_APP_SECRET": "fixture-secret"},
        )

    before = state.journal.read_bytes(), state.journal.stat().st_mtime_ns
    if stale:
        with pytest.raises(subprocess.CalledProcessError) as error:
            invoke()
        assert b"different settlement receipt" in error.value.stderr
        assert (state.journal.read_bytes(), state.journal.stat().st_mtime_ns) == before
        assert not state.trace.exists()
        return
    assert invoke() == {"projection_id": _PROJECTION_ID, "native_message": "om_fixture", "recorded": 1}
    assert state.trace.read_text().splitlines() == ["outbox", "sdk", "project"]
    with state.bridge.db() as db:
        row = db.execute("SELECT native_message,recorded FROM outbox WHERE id=?", (_PROJECTION_ID,)).fetchone()
    assert tuple(row) == ("om_fixture", 1)


@pytest.mark.parametrize("stale", [False, True])
def test_recover_child_holds_the_same_lease_before_opening_the_journal(candidate, stale):
    state = candidate
    with state.bridge.db() as db:
        state.bridge.queue_projection(db, _PROJECTION)
    before = state.journal.read_bytes(), state.journal.stat().st_mtime_ns
    env = {**os.environ, "HERMES_HOME": str(state.profile),
           "FEISHU_APP_ID": state.app_id, "FEISHU_APP_SECRET": "fixture-secret"}
    with hold_sender_fence(state.reference, mode="sender") as lease:
        spec = state.spec | ({"ready_sha256": "7" * 64} if stale else {})
        args = [sys.executable, "-I", "-B", "-c", state.prelude + "\n" + state.peer["CLI"],
                str(state.plugin), sha256(state.plugin.read_bytes()).hexdigest(),
                json.dumps({"fd": lease.fd, "scope": spec}), "recover"]
        result = subprocess.run(args, env=env, pass_fds=(lease.fd,), capture_output=True, timeout=12)
    if stale:
        assert result.returncode and b"different settlement receipt" in result.stderr
        assert (state.journal.read_bytes(), state.journal.stat().st_mtime_ns) == before
        assert not state.trace.exists()
        return
    assert result.returncode == 0, result.stderr
    assert state.trace.read_text().splitlines() == ["sdk", "project"]
