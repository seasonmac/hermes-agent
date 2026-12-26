"""Exercise isolated real Mac and Ubuntu Gateways from one controller over SSH."""

import argparse
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
import json
from pathlib import Path
import platform
import shlex
import socket
import subprocess
import sys
from urllib.parse import urlsplit

from cold_recovery_probe import REPO

sys.path[:0] = [str(REPO), str(Path(__file__).resolve().parents[1] / "integration")]

SSH = ("ssh", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=8")
MISSION = "two-node-recovery"


def pilot(_root, home, env, model):
    """Serve owner ticket requests on the launch SSH session, independently of the tunnel."""
    from gateway.owner_identity import host_owner_subject
    from tests.gateway.fixtures.local_recovery_probe import control, daemon

    with daemon(REPO, home, env, barrier=False) as (process, descriptor):
        print(json.dumps({
            "port": urlsplit(descriptor["api_origin"]).port,
            "subject": host_owner_subject(),
            "pid": process.pid,
            "os": platform.system(),
            "python": platform.python_version(),
        }), flush=True)
        for line in sys.stdin:
            command = line.strip()
            if command == "ticket":
                report = control(home, "session-ticket", {
                    "profile_id": str(home.resolve()), "instance_id": descriptor["instance_id"],
                    "purpose": "interactive",
                })["ticket"]
            elif command == "model_entered":
                report = model.entered.wait(15)
            elif command == "model_release":
                model.release.set()
                report = True
            elif command == "request_count":
                report = len(model.requests)
            else:
                raise ValueError(command)
            print(json.dumps(report), flush=True)


@dataclass
class Node:
    pilot: subprocess.Popen
    port: int
    subject: str
    pid: int
    os: str
    python: str

    def command(self, command):
        self.pilot.stdin.write(command + "\n")
        self.pilot.stdin.flush()
        return json.loads(self.pilot.stdout.readline())


@contextmanager
def start_node(command):
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as process:
        try:
            line = process.stdout.readline()
            if not line:
                raise RuntimeError("Gateway pilot exited before it became ready")
            ready = json.loads(line)
            yield Node(process, **ready)
        finally:
            process.stdin.close()
            try:
                process.wait(timeout=12)
            except subprocess.TimeoutExpired:
                process.terminate()
                process.wait(timeout=5)


def shell_pilot(stage, interpreter):
    probe = Path(__file__).resolve().relative_to(REPO)
    command = shlex.join([interpreter, "-B", str(probe), "--pilot"])
    return (
        f"cd {shlex.quote(str(stage))} && "
        'isolated_user=$(mktemp -d) && trap \'rmdir "$isolated_user"\' EXIT && '
        f'env -i HOME="$isolated_user" PATH=/usr/bin:/bin LANG=C.UTF-8 TZ=UTC {command}'
    )


@dataclass
class GatewayWire:
    socket: object

    def call(self, method, params):
        from hermes_kernel import rpc
        from websockets.exceptions import ConnectionClosed

        try:
            return rpc(self.socket, method, params)
        except (ConnectionClosed, OSError) as exc:
            raise ConnectionError(f"Gateway connection lost during {method}") from exc


@contextmanager
def authenticate(node, port):
    from websockets.sync.client import connect

    with connect(f"ws://127.0.0.1:{port}/api/ws", proxy=None, open_timeout=8,
                 subprotocols=["hermes-gateway-v1", "hermes-gateway-ticket." + node.command("ticket")]) as ws:
        yield GatewayWire(ws)


@contextmanager
def tunnel(host, port, remote_port):
    with subprocess.Popen([*SSH, "-N", "-o", "ExitOnForwardFailure=yes",
                           "-L", f"127.0.0.1:{port}:127.0.0.1:{remote_port}", host]) as process:
        try:
            from tests.waiting import wait_until

            def listening():
                if process.poll() is not None:
                    raise RuntimeError(f"SSH forwarding exited: {process.returncode}")
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=0.1):
                        return True
                except OSError:
                    return False

            wait_until(listening, timeout=12, what="SSH forwarding listener")
            yield process
        finally:
            if process.poll() is None:
                process.terminate()
            process.wait(timeout=8)


def free_port():
    with socket.socket() as selector:
        selector.bind(("127.0.0.1", 0))
        return selector.getsockname()[1]


def new_session(wire, name):
    return wire.call("session.create", {
        "request_id": name, "source": "tool", "model": "recovery-fixture", "toolsets": [],
    })["session_id"]


def admit(kernel, target, zone, principal, attempt, text):
    kernel.bind(MISSION, attempt, zone, "hermes", zone)
    kernel.attach_native_binding(
        MISSION, attempt, authority=f"{zone}-probe", native_target=target, submission_principal=principal,
    )
    kernel.add_step(MISSION, attempt, zone)
    kernel.admit(MISSION, attempt, attempt, attempt, {"text": text}, reserve=30)


def read_only(routes, phase, wire, method, params):
    assert method in {"prompt.lookup_receipt", "prompt.receipt"}, (phase, method)
    routes.append((phase, method))
    return wire.call(method, params)


def submit_lost(kernel, mac, local, wire, remote, route):
    from collab_runtime.runner import NativeRoutes, dispatch

    local_session = new_session(local, "local-pause-loser")
    remote_session = new_session(wire, "original-ubuntu-session")
    admit(kernel, local_session, "mac", mac.subject, "pause-wins", "must never execute")
    admit(kernel, remote_session, "ubuntu", remote.subject, "claim-wins", "drop accepted receipt")
    native = {}

    def lost_submit(method, params):
        assert method == "prompt.submit"
        native.update(wire.call(method, params))
        raise ConnectionError("controller never received the accepted dispatch receipt")

    assert dispatch(kernel, "claim-wins", NativeRoutes({route: lost_submit})) == "unknown"
    assert native["status"] in {"queued", "started"} and remote.command("model_entered")
    assert kernel.attempt("claim-wins").native_id is None
    return remote_session, native["admission_id"]


def original_lookup(wire, subject, attempt, session, native_id, rotated):
    params = {
        "session_id": session, "request_id": attempt.attempt_id, "input_digest": attempt.payload_hash,
        "principal_id": subject,
    }
    for overrides in ({"session_id": rotated}, {"principal_id": "uid:0"},
                      {"input_digest": "0" * 64}, {"request_id": "unrelated-request"}):
        assert wire.call("prompt.lookup_receipt", {**params, **overrides}) == {"receipt": None}, overrides
    original = wire.call("prompt.lookup_receipt", params)["receipt"]
    assert original["admission_id"] == native_id and original["status"] == "started"


def result_after_reconnect(kernel, wire, remote, route, remote_session, native_id, calls):
    from collab_runtime.kernel import Rejected
    from collab_runtime.runner import NativeRoutes, reconcile, request_cancellations
    from tests.waiting import wait_until

    rotated = new_session(wire, "rotated-ubuntu-session")
    assert rotated != remote_session
    try:
        kernel.attach_native_binding(MISSION, "claim-wins", authority=route[2],
                                     native_target=rotated, submission_principal=remote.subject)
    except Rejected as exc:
        assert exc.code == "native_binding_conflict"
    else:
        raise AssertionError("session rotation silently rebound an original attempt")
    original_lookup(wire, remote.subject, kernel.attempt("claim-wins"), remote_session, native_id, rotated)
    reader = NativeRoutes({
        route: lambda *rpc: read_only(calls, "reconnect", wire, *rpc),
    }, hermes_terminal_token_usage=True)
    assert reconcile(kernel, MISSION, reader) == {"claim-wins": "running"}
    assert kernel.attempt("claim-wins").native_id == native_id
    assert kernel.status(MISSION)["reserved"] == 30

    def cancel(method, params):
        assert method == "prompt.cancel"
        assert params == {"session_id": remote_session, "admission_id": native_id}
        calls.append(("cancel", method))
        return wire.call(method, params)

    canceller = NativeRoutes({route: cancel})
    assert request_cancellations(kernel, MISSION, canceller) == ["claim-wins"]
    assert request_cancellations(kernel, MISSION, canceller) == []
    assert kernel.attempt("claim-wins").state == "running", "cancel acknowledgement is not a terminal receipt"
    assert remote.command("model_release")
    wait_until(lambda: reconcile(kernel, MISSION, reader).get("claim-wins") == "cancelled",
               timeout=30, what="original cancellation receipt")
    assert reconcile(kernel, MISSION, reader) == {}
    assert kernel.step_state(MISSION, "claim-wins") == "blocked"


def terminal_receipt(wire, session, native_id):
    from tests.waiting import wait_until

    def check():
        result = wire.call("prompt.receipt", {
            "session_id": session, "admission_id": native_id, "include_result": True,
        })
        return result if result["status"] == "terminal" else None

    receipt = wait_until(check, timeout=20, what="synthetic native terminal")
    assert receipt["outcome"] == "completed" and receipt["admission_id"] == native_id
    assert receipt["result"] is not None
    return receipt


def deadline_case(path, mac, local, peer, wire, receipt_time):
    from collab_runtime.kernel import Kernel
    from collab_runtime.runner import NativeRoutes, dispatch, reconcile

    now = [4]
    kernel = Kernel(path, clock=lambda: now[0])
    mission, ask, reply, deadline = "deadline", "ask", "reply", 10
    kernel.bootstrap(mission, "deadline-fixture", ("mac", "ubuntu"), 100)
    lead, peer_attempt = "lead-attempt", "peer-attempt"
    bindings = {}
    for attempt, name, node, connection in (
        (lead, "mac", mac, local), (peer_attempt, "ubuntu", peer, wire),
    ):
        session = new_session(connection, f"{attempt}-{receipt_time}")
        kernel.bind(mission, attempt, name, "hermes", name)
        kernel.attach_native_binding(mission, attempt, authority=f"{name}-probe",
                                     native_target=session, submission_principal=node.subject)
        bindings[attempt] = session
    routes = NativeRoutes({
        ("hermes", "mac", "mac-probe"): local.call,
        ("hermes", "ubuntu", "ubuntu-probe"): wire.call,
    }, hermes_terminal_token_usage=True)
    kernel.add_step(mission, "lead", "mac")
    kernel.admit(mission, "lead", lead, lead, {"text": "deadline fixture lead"}, reserve=30)
    assert dispatch(kernel, lead, routes) == "running"
    lead_native = kernel.attempt(lead).native_id
    request = kernel.request(lead, ask, "business-id", "ubuntu", "Observe", deadline=deadline)
    terminal_receipt(local, bindings[lead], lead_native)
    kernel.finish(lead, lead_native, "completed", wait_for=ask)
    assert kernel.step_state(mission, "lead") == "waiting_event"

    kernel.admit(mission, request["recipient_step"]["step_id"], peer_attempt, peer_attempt,
                 {"text": "deadline fixture answer"}, reserve=30)
    assert dispatch(kernel, peer_attempt, routes) == "running"
    terminal = terminal_receipt(wire, bindings[peer_attempt], kernel.attempt(peer_attempt).native_id)
    now[0] = receipt_time
    content = json.dumps(terminal["result"], sort_keys=True)
    first = kernel.reply(peer_attempt, reply, ask, "answered", content)
    assert reconcile(kernel, mission, routes) == {peer_attempt: "completed"}

    now[0] = 20
    replacement = Kernel(path, clock=lambda: now[0])
    assert replacement.reply(peer_attempt, reply, ask, "answered", content) == first
    assert replacement.expire_wait(mission, ask) == (receipt_time == deadline)
    assert replacement.expire_wait(mission, ask) is False
    assert len(replacement.messages(mission)) == 2
    final = replacement.step_state(mission, "lead")
    assert final == ("ready" if receipt_time < deadline else "waiting_human")
    return {"receipt_time": receipt_time, "deadline": deadline, "state": final,
            "native_gateways": 2, "replayed_messages": 0}


def run_controller(root, mac, local, remote, host):
    from collab_runtime.kernel import Kernel, Rejected
    from collab_runtime.runner import NativeRoutes, dispatch, reconcile

    assert mac.os == "Darwin" and remote.os == ("Linux" if host else "Darwin")
    if not host:
        assert mac.pid != remote.pid
    ledger = root / "controller.sqlite"
    kernel = Kernel(ledger)
    kernel.bootstrap(MISSION, "recovery-experiment", ("mac", "ubuntu"), 120)
    route = ("hermes", "ubuntu", "ubuntu-probe")
    port = free_port() if host else remote.port

    def forwarding():
        return tunnel(host, port, remote.port) if host else nullcontext()

    calls = []
    with forwarding() as forwarder, authenticate(remote, port) as wire:
        remote_session, native_id = submit_lost(kernel, mac, local, wire, remote, route)
        # Abruptly cut the actual forwarding channel while the Ubuntu Gateway and provider stay alive.
        if forwarder:
            forwarder.terminate()
            forwarder.wait(timeout=8)
        else:
            wire.socket.socket.shutdown(socket.SHUT_RDWR)
        reader = NativeRoutes({route: lambda *rpc: read_only(calls, "outage", wire, *rpc)})
        assert reconcile(Kernel(ledger), MISSION, reader) == {"claim-wins": "unknown"}

    kernel = Kernel(ledger)
    kernel.set_node_online(MISSION, "ubuntu", False, 1)
    assert kernel.control(MISSION, "pause", 1) == {"paused": True, "control_version": 2}
    assert kernel.attempt("pause-wins").state == "cancelled"
    assert kernel.attempt("claim-wins").native_id is None
    assert kernel.status(MISSION)["reserved"] == 30

    def refused_submit(*_args):
        raise AssertionError("paused unclaimed intent reached Gateway")

    local_route = ("hermes", "mac", "mac-probe")
    assert dispatch(kernel, "pause-wins", NativeRoutes({local_route: refused_submit})) is None
    with forwarding(), authenticate(remote, port) as reconnected:
        try:
            kernel.set_node_online(MISSION, "ubuntu", True, 2)
        except Rejected as exc:
            assert exc.code == "reconciliation_required"
        else:
            raise AssertionError("node admitted new work before reconciliation")
        result_after_reconnect(kernel, reconnected, remote, route, remote_session, native_id, calls)
        assert kernel.set_node_online(MISSION, "ubuntu", True, 2) == 3

    state = kernel.status(MISSION)
    events = kernel.events(MISSION)
    terminal_events = [event for event in events if event["event"] == "terminal"]
    assert len(terminal_events) == 1 and terminal_events[0]["subject"] == "claim-wins"
    assert kernel.attempt("claim-wins").state == "cancelled"
    assert state["paused"] and state["control_version"] == 2
    assert state["reserved"] == 30, "unreported provider tail usage must remain reserved"
    assert calls[0:3] == [("outage", "prompt.lookup_receipt"),
                          ("reconnect", "prompt.lookup_receipt"), ("cancel", "prompt.cancel")]
    assert mac.command("request_count") == 0 and remote.command("request_count") == 1

    with forwarding(), authenticate(remote, port) as peer:
        deadline_results = [
            deadline_case(root / f"deadline-{at}.sqlite", mac, local, remote, peer, at)
            for at in (9, 10)
        ]
    assert mac.command("request_count") == 2 and remote.command("request_count") == 3
    return {
        "gateways": {
            "controller_host": {"os": mac.os, "python": mac.python},
            "peer": {"os": remote.os, "python": remote.python},
        },
        "gateway_ticket_redeemed_on_reconnect": True,
        "node_reopened_only_after_reconciliation": True,
        "connection_replaced": "SSH forwarding" if host else "loopback TCP",
        "claim_first": "unknown during loss, original native admission recovered, cancelled once",
        "pause_first": "admitted but never claimed or dispatched",
        "rotation": "new session rejects old lookup; original input/session/principal/attempt still prove original",
        "lookup_rejects_wrong_session_principal_digest_or_request": True,
        "calls": calls,
        "terminal_events": len(terminal_events),
        "reserved_for_unreported_usage": state["reserved"],
        "synthetic_provider_requests": {
            "disconnect_cancel": {"first": 0, "second": 1},
            "deadline": {"first": 2, "second": 2},
        },
        "deadline_matrix": deadline_results,
        "deadline_clock": "controlled fixture clock at durable reply ingress",
        "recovery_submissions": 0,
        "paid_calls": 0,
        "external_messages": 0,
    }


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, epilog="Without --ubuntu the two Gateways both run on this Mac.",
    )
    parser.add_argument("--runtime", type=Path, default=REPO / "collaboration-runtime")
    parser.add_argument("--pilot", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--ubuntu")
    parser.add_argument("--ubuntu-source", type=Path)
    parser.add_argument("--ubuntu-python")
    args = parser.parse_args()
    from hermes_kernel import exercise

    if args.pilot:
        exercise(REPO, scenario=pilot)
        return
    if args.ubuntu and not (args.ubuntu_source and args.ubuntu_python):
        parser.error("--ubuntu requires --ubuntu-source and --ubuntu-python")

    import tempfile
    sys.path.insert(0, str(args.runtime.resolve() / "src"))
    local_command = ["/bin/bash", "-c", shell_pilot(REPO, sys.executable)]
    peer_command = (
        [*SSH, args.ubuntu, shell_pilot(args.ubuntu_source, args.ubuntu_python)]
        if args.ubuntu else local_command
    )
    with tempfile.TemporaryDirectory(prefix="hk-controller-") as temporary:
        with (start_node(local_command) as mac,
              start_node(peer_command) as peer,
              authenticate(mac, mac.port) as local):
            result = run_controller(Path(temporary), mac, local, peer, args.ubuntu)
        print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
