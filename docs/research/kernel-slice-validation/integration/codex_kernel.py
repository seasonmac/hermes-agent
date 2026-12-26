"""Exercise the independent ledger against installed AppServer and a loopback model fixture."""

import argparse
import json
from pathlib import Path
import sys
import tempfile
import time


PREFLIGHT = Path(__file__).resolve().parents[1] / "preflight"


def next_event(client, pointer, predicate):
    with client.cv:
        deadline = time.monotonic() + 20
        while True:
            while pointer < len(client.events):
                event = client.events[pointer]
                pointer += 1
                if predicate(event):
                    return pointer, event
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("expected AppServer event")
            client.cv.wait(remaining)


def unpack(client, method, params):
    response = client.rpc(method, params)
    if "error" in response:
        raise RuntimeError(f"{method}: {response['error']}")
    return response["result"]


def exercise(binary):
    # Reuse precisely the fixture provider and effective configuration already documented by T0-P.
    from fixture_responses import BODY, TOOL, Fixture
    from probe_codex import CONFIG, Client
    from collab_runtime.kernel import Kernel
    from collab_runtime.runner import NativeRoutes, dispatch, reconcile

    fixture = Fixture()
    client = None
    try:
        with tempfile.TemporaryDirectory(prefix="codex-kernel-") as temporary:
            root = Path(temporary)
            work, state, user = (root / name for name in ("work", "state", "user"))
            for path in (work, state, user):
                path.mkdir(mode=0o700)
            (state / "config.toml").write_text(CONFIG.format(port=fixture.http.server_port))
            env = {
                "HOME": str(user), "PATH": "/usr/bin:/bin",
                "CODEX_HOME": str(state), "TMPDIR": temporary,
                "NO_PROXY": "127.0.0.1,localhost", "no_proxy": "127.0.0.1,localhost",
                "HTTP_PROXY": "http://127.0.0.1:1", "HTTPS_PROXY": "http://127.0.0.1:1",
                "ALL_PROXY": "http://127.0.0.1:1",
            }
            client = Client(binary, env, work, True)
            thread = unpack(client, "thread/start", {
                "cwd": str(work), "model": "gpt-6.1-sol", "modelProvider": "preflight_fixture",
                "approvalPolicy": "never", "sandbox": "read-only",
                "baseInstructions": "Synthetic local fixture only.", "dynamicTools": [TOOL],
            })["thread"]["id"]
            ledger = root / "kernel.sqlite"
            kernel = Kernel(ledger)
            kernel.bootstrap("experiment", "peer-review", ("codex", "peer-fixture"), 100)
            kernel.add_step("experiment", "start", "codex")
            kernel.bind("experiment", "codex-binding", "codex", "codex", "local")
            kernel.admit("experiment", "start", "first", "codex-binding", {"text": "codex-before"}, reserve=30)
            kernel.attach_native_binding("experiment", "codex-binding", authority="fixture-app-server", native_target=thread)
            adapter = NativeRoutes({("codex", "local", "fixture-app-server"): lambda method, params: unpack(client, method, params)})
            assert dispatch(kernel, "first", adapter) == "running"
            native_turn = kernel.attempt("first").native_id
            pointer, call = next_event(client, 0, lambda item: item.get("method") == "item/tool/call")
            params = call["params"]
            assert params["threadId"] == thread and params["turnId"] == native_turn and params["callId"]
            assert params["tool"] == "collab_send"
            arguments = params["arguments"]
            assert arguments == {"request_id": "codex-before", "target": "peer-fixture", "body": BODY}
            receipt = kernel.request("first", params["callId"], arguments["request_id"], arguments["target"], arguments["body"])
            client.send({
                "id": call["id"], "result": {"success": True, "contentItems": [
                    {"type": "inputText", "text": "receipt:codex-before " + receipt["message_id"]}
                ]},
            })
            next_event(client, pointer, lambda item: item.get("method") == "turn/completed")
            assert reconcile(kernel, "experiment", adapter) == {"first": "completed"}
            assert len(fixture.requests) == 2
            assert kernel.messages("experiment")[0]["message"]["body"] == BODY
            first_exit = client.close()
            client = None
            assert first_exit == {"exit_code": 0, "forced": False}

            client = Client(binary, env, work, True)
            assert unpack(client, "thread/resume", {"threadId": thread})["thread"]["id"] == thread

            def lost_receipt(method, params):
                result = unpack(client, method, params)
                if method == "turn/start":
                    assert result["turn"]["id"]
                    raise ConnectionError("fixture drops accepted submit response at controller boundary")
                return result

            kernel = Kernel(ledger)
            kernel.add_step("experiment", "loss-window", "codex")
            kernel.admit("experiment", "loss-window", "second", "codex-binding", {"text": "codex-after"}, reserve=30)
            dropout = NativeRoutes({("codex", "local", "fixture-app-server"): lost_receipt})
            assert dispatch(kernel, "second", dropout) == "unknown"
            _, call = next_event(client, 0, lambda item: item.get("method") == "item/tool/call")
            assert call["params"]["threadId"] == thread
            assert call["params"]["arguments"]["request_id"] == "codex-after"

            # Without an authenticated turn-to-Attempt binding this diagnostic leaves the callback unanswered.
            # Closing the original owned server ensures it cannot accept any additional input.
            old_exit = client.close()
            client = None
            client = Client(binary, env, work, True)
            kernel = Kernel(ledger)
            original_thread = kernel.native_binding("experiment", "codex-binding").native_target
            assert unpack(client, "thread/resume", {"threadId": original_thread})["thread"]["id"] == thread
            assert reconcile(kernel, "experiment", adapter) == {"second": "unknown"}
            assert kernel.attempt("second").native_id is None and kernel.status("experiment")["reserved"] == 60
            assert len(kernel.messages("experiment")) == 1
            assert len(fixture.requests) == 3 and not fixture.failures
            return {
                "scope": "installed Codex AppServer + local synthetic Responses provider + independent SQLite",
                "provider_requests": len(fixture.requests), "real_model_calls": 0, "native_terminal_reconciled": True,
                "business_messages": len(kernel.messages("experiment")), "dropped_receipt_result": "safely_blocked",
                "reservation_after_restart": kernel.status("experiment")["reserved"], "owner_process_exit": old_exit,
            }
    finally:
        if client:
            client.close()
        fixture.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime", type=Path, required=True)
    parser.add_argument("--binary", required=True)
    args = parser.parse_args()
    sys.path[:0] = [str(PREFLIGHT), str(args.runtime.resolve() / "src")]
    print(json.dumps(exercise(args.binary), indent=2))


if __name__ == "__main__":
    main()
