"""Exercise Hermes's public Gateway RPCs with an isolated owner and a loopback model."""

import argparse
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import sys
import tempfile
import threading
import time


def connect(home, descriptor):
    from tests.gateway.fixtures.local_recovery_probe import control
    from websockets.sync.client import connect as connect_websocket

    grant = control(home, "session-ticket", {
        "profile_id": str(home.resolve()), "instance_id": descriptor["instance_id"], "purpose": "interactive",
    })
    url = descriptor["api_origin"].replace("http:", "ws:", 1) + "/api/ws"
    return connect_websocket(url, proxy=None, subprotocols=[
        "hermes-gateway-v1", "hermes-gateway-ticket." + grant["ticket"],
    ])


def rpc(socket, method, params):
    socket.send(json.dumps({"jsonrpc": "2.0", "id": method, "method": method, "params": params}))
    end = time.monotonic() + 20
    while time.monotonic() < end:
        response = json.loads(socket.recv(timeout=max(0, end - time.monotonic())))
        if response.get("id") == method:
            if "error" in response:
                raise RuntimeError(f"{method}: {response['error']}")
            return response["result"]
    raise TimeoutError(method)


def settle(kernel, adapter, attempt, reconcile):
    deadline = time.monotonic() + 25
    while time.monotonic() < deadline:
        outcome = reconcile(kernel, "experiment", adapter).get(attempt)
        if outcome == "completed":
            return
        if outcome in ("failed", "cancelled"):
            raise AssertionError(f"unexpected fixture outcome {outcome}")
        time.sleep(0.05)
    raise TimeoutError(f"terminal result unavailable for {attempt}")


def run_sessions(home, descriptor, ledger, model, *, terminal_before_recovery=False):
    from collab_runtime.kernel import Kernel
    from collab_runtime.runner import NativeRoutes, dispatch, reconcile
    from gateway.owner_identity import host_owner_subject

    kernel = Kernel(ledger)
    kernel.bootstrap("experiment", "peer-review", ("hermes", "codex"), 100)
    kernel.add_step("experiment", "plain", "hermes")
    kernel.add_step("experiment", "loss", "hermes")
    kernel.bind("experiment", "H", "hermes", "hermes", "local")
    with connect(home, descriptor) as socket:
        def call(method, params):
            return rpc(socket, method, params)

        created = call("session.create", {"request_id": "controlled-session", "source": "tool",
                                         "model": "recovery-fixture", "cwd": str(home), "toolsets": []})
        session = created["session_id"]
        kernel.attach_native_binding("experiment", "H", authority="fixture-profile", native_target=session,
                                     submission_principal=host_owner_subject())
        adapter = NativeRoutes({("hermes", "local", "fixture-profile"): call}, hermes_terminal_token_usage=True)
        kernel.admit("experiment", "plain", "known", "H", {"text": "normal terminal"}, reserve=30)
        assert dispatch(kernel, "known", adapter) == "running"
        settle(kernel, adapter, "known", reconcile)
        assert kernel.step_state("experiment", "plain") == "result_pending"

        observed_admission = None

        def lost_receipt(method, params):
            nonlocal observed_admission
            result = call(method, params)
            if method == "prompt.submit":
                observed_admission = result["admission_id"]
                assert observed_admission
                raise ConnectionError("fixture drops accepted submit response at controller boundary")
            return result

        kernel.admit("experiment", "loss", "dropped", "H", {"text": "drop accepted receipt"}, reserve=30)
        assert dispatch(kernel, "dropped", NativeRoutes({("hermes", "local", "fixture-profile"): lost_receipt}, hermes_terminal_token_usage=True)) == "unknown"
        assert model.entered.wait(15), "fixture model did not start the second request"

    if terminal_before_recovery:
        return recover_after_terminal(home, descriptor, ledger, model, observed_admission)

    with connect(home, descriptor) as socket:
        calls = []

        def call(method, params):
            assert method in {"prompt.lookup_receipt", "prompt.receipt"}, method
            calls.append(method)
            return rpc(socket, method, params)

        adapter = NativeRoutes({("hermes", "local", "fixture-profile"): call}, hermes_terminal_token_usage=True)
        kernel = Kernel(ledger)
        assert reconcile(kernel, "experiment", adapter) == {"dropped": "running"}
        recovered_id = kernel.attempt("dropped").native_id
        assert recovered_id == observed_admission
        assert calls == ["prompt.lookup_receipt"]
        model.release.set()
        settle(kernel, adapter, "dropped", reconcile)
        assert kernel.step_state("experiment", "loss") == "result_pending"
        assert len(model.requests) == 2
        status = kernel.status("experiment")
        assert (status["used"], status["reserved"]) == (30, 30)
        return {
            "scope": "isolated Hermes Gateway + loopback synthetic model + independent SQLite",
            "provider_requests": len(model.requests), "real_model_calls": 0, "native_terminal_reconciled": True,
            "dropped_receipt_result": "reconciled_from_original_submission",
            "recovery_submits": 0, "synthetic_usage_is_cost_calibration": False,
            "observed_synthetic_usage": status["used"], "reservation_after_recovery": status["reserved"],
        }


def recover_after_terminal(home, descriptor, ledger, model, observed_admission):
    from collab_runtime.kernel import Kernel
    from collab_runtime.runner import NativeRoutes, reconcile

    kernel = Kernel(ledger)
    mission = "experiment"
    session = kernel.native_binding(mission, "H").native_target
    payload_hash = next(row["payload_hash"] for row in kernel.status(mission)["attempts"] if row["id"] == "dropped")
    kernel.control(mission, "pause", 1)
    model.release.set()
    # An independent fixture observer retained the ID removed from the
    # controller's submit response. Use it only to prove the failure window.
    with connect(home, descriptor) as observer:
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            terminal = rpc(observer, "prompt.receipt", {
                "session_id": session, "admission_id": observed_admission, "include_result": True,
            })
            if terminal["status"] == "terminal":
                assert terminal["outcome"] == "completed" and terminal["result"] is not None
                break
            time.sleep(0.05)
        else:
            raise TimeoutError("fixture observer did not see a terminal result")

    calls = []
    with connect(home, descriptor) as socket:
        def query(method, params):
            assert method == "prompt.lookup_receipt", method
            calls.append(method)
            return rpc(socket, method, params)

        kernel = Kernel(ledger)
        adapter = NativeRoutes({("hermes", "local", "fixture-profile"): query}, hermes_terminal_token_usage=True)
        before = kernel.status(mission)
        assert kernel.attempt("dropped").native_id is None
        assert (before["paused"], before["control_version"], before["used"], before["reserved"]) == (True, 2, 15, 45)
        assert kernel.step_state(mission, "loss") == "blocked"
        assert reconcile(kernel, mission, adapter) == {"dropped": "completed"}
        assert reconcile(Kernel(ledger), mission, adapter) == {}

    after = kernel.status(mission)
    recovered = next(row for row in after["attempts"] if row["id"] == "dropped")
    terminal_events = [
        event for event in kernel.events(mission)
        if event["event"] == "terminal" and event["subject"] == "dropped"
    ]
    assert recovered["native_id"] == observed_admission
    assert len(terminal_events) == 1 and terminal_events[0]["details"]["result"] == terminal["result"]
    assert recovered["payload_hash"] == payload_hash and len(after["attempts"]) == 2
    assert kernel.step_state(mission, "loss") == "result_pending"
    assert calls == ["prompt.lookup_receipt"]
    assert (after["paused"], after["control_version"], after["used"], after["reserved"]) == (True, 2, 30, 30)
    assert len(model.requests) == 2
    return {
        "scope": "isolated Hermes Gateway + loopback synthetic model + independent SQLite",
        "real_model_calls": 0,
        "provider_requests": len(model.requests),
        "without_exact_admission_id": "original_result_reconciled",
        "recovery_rpc_calls": calls,
        "recovery_submits": 0,
        "pause_and_input_preserved": True,
        "terminal_usage_fields": sorted(terminal.get("usage") or {}),
        "used_units": after["used"],
        "reservation_after_recovery": after["reserved"],
    }


def exercise(repo, *, terminal_before_recovery=False, scenario=None):
    from tests.gateway.fixtures.local_recovery_probe import Model, child_env, daemon

    class GatedModel(Model):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if "drop accepted receipt" in json.dumps(body.get("messages", [])):
                self.server.entered.set()
                if not self.server.release.wait(25):
                    self.send_error(503, "fixture timed out")
                    return
            if body.get("messages"):
                self.server.requests.append(body)
            message = {"role": "assistant", "content": "RECOVERY_FIXTURE_ACK"}
            usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
            if body.get("stream"):
                chunks = [
                    {"id": "fixture", "object": "chat.completion.chunk", "choices": [{"index": 0, "delta": message, "finish_reason": "stop"}]},
                    {"id": "fixture", "object": "chat.completion.chunk", "choices": [], "usage": usage},
                ]
                payload = "".join(f"data: {json.dumps(chunk)}\n\n" for chunk in chunks) + "data: [DONE]\n\n"
                content_type = "text/event-stream"
            else:
                payload = json.dumps({
                    "id": "fixture", "choices": [{"index": 0, "message": message, "finish_reason": "stop"}],
                    "usage": usage,
                })
                content_type = "application/json"
            encoded = payload.encode()
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

    server = ThreadingHTTPServer(("127.0.0.1", 0), GatedModel)
    server.requests = []
    server.entered, server.release = threading.Event(), threading.Event()
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        with tempfile.TemporaryDirectory(prefix="hk-") as temporary:
            root = Path(temporary)
            home, user, runtime = root / "hermes", root / "user", root / "run"
            home.mkdir(mode=0o700)
            user.mkdir()
            runtime.mkdir(mode=0o700)
            url = f"http://127.0.0.1:{server.server_port}/v1"
            (home / "config.yaml").write_text(json.dumps({
                "gateway": {"multiplex_profiles": False},
                "model": {"provider": "custom", "default": "recovery-fixture", "base_url": url},
                "auxiliary": {"title_generation": {"enabled": False}}, "platform_toolsets": {"cli": []},
            }))
            env = {**child_env(), "HOME": str(user), "USERPROFILE": str(user), "HERMES_HOME": str(home),
                   "HERMES_RUNTIME_DIR": str(runtime), "PYTHONPATH": str(repo), "PYTHONDONTWRITEBYTECODE": "1",
                   "OPENAI_API_KEY": "synthetic-loopback-only", "OPENAI_BASE_URL": url,
                   "NO_PROXY": "127.0.0.1,localhost", "no_proxy": "127.0.0.1,localhost",
                   "HTTP_PROXY": "http://127.0.0.1:1", "HTTPS_PROXY": "http://127.0.0.1:1",
                   "ALL_PROXY": "http://127.0.0.1:1"}
            try:
                if scenario is not None:
                    return scenario(root, home, env, server)
                with daemon(repo, home, env, barrier=False) as (_, descriptor):
                    return run_sessions(
                        home, descriptor, root / "runtime.sqlite", server,
                        terminal_before_recovery=terminal_before_recovery,
                    )
            except (AssertionError, RuntimeError, TimeoutError):
                log = home / "restart.log"
                if log.is_file():
                    print(log.read_text()[-4500:], file=sys.stderr)
                raise
    finally:
        server.release.set()
        server.shutdown()
        server.server_close()
        worker.join(timeout=5)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime", type=Path, required=True)
    parser.add_argument("--terminal-before-recovery", action="store_true")
    args = parser.parse_args()
    repo = Path(__file__).resolve().parents[4]
    sys.path[:0] = [str(repo), str(args.runtime.resolve() / "src")]
    print(json.dumps(exercise(repo, terminal_before_recovery=args.terminal_before_recovery), indent=2))


if __name__ == "__main__":
    main()
