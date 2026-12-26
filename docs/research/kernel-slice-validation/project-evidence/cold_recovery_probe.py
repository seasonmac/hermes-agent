"""Test receipt reconciliation after real controller and Gateway restarts on loopback."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

REPO = Path(__file__).resolve().parents[4]
PROBE = Path(__file__).resolve()
ROUTE = ("hermes", "local", "fixture-profile")
MISSION = "experiment"
PAYLOADS = {
    "before-submit": "must not be sent",
    "inflight": "drop accepted receipt",
    "terminal": "known terminal",
    "unseen-terminal": "terminal before first recovery",
}


def admit_all(kernel, home, descriptor):
    from gateway.owner_identity import host_owner_subject
    from hermes_kernel import connect, rpc

    kernel.bootstrap(MISSION, "cold-recovery", ("hermes", "codex"), 140)
    targets = {}
    with connect(home, descriptor) as socket:
        for attempt, text in PAYLOADS.items():
            session = rpc(socket, "session.create", {
                "request_id": attempt, "source": "tool", "model": "recovery-fixture",
                "cwd": str(home), "toolsets": [],
            })["session_id"]
            kernel.bind(MISSION, attempt, "hermes", "hermes", "local")
            kernel.attach_native_binding(
                MISSION, attempt, authority=ROUTE[2], native_target=session,
                submission_principal=host_owner_subject(),
            )
            kernel.add_step(MISSION, attempt, "hermes")
            kernel.admit(MISSION, attempt, attempt, attempt, {"text": text}, reserve=30)
            targets[attempt] = session
    return targets


def crash_controller(home, ledger, attempt):
    from collab_runtime.kernel import Kernel
    from collab_runtime.runner import NativeRoutes, dispatch
    from hermes_kernel import connect, rpc
    from tests.gateway.fixtures.local_recovery_probe import control

    kernel = Kernel(ledger)
    binding = kernel.native_binding(MISSION, attempt)
    with connect(home, control(home, "identify")) as socket:
        rpc(socket, "session.resume", {"session_id": binding.native_target})

        def submit(method, params):
            assert method == "prompt.submit"
            if attempt != "before-submit":
                receipt = rpc(socket, method, params)
                assert receipt["status"] in ("queued", "started")
                print(receipt["admission_id"], flush=True)
            os._exit(17)

        dispatch(kernel, attempt, NativeRoutes({ROUTE: submit}))
    raise AssertionError("fixture controller did not exit during dispatch")


def read_status(socket, session, native_id):
    from hermes_kernel import rpc

    return rpc(socket, "prompt.receipt", {
        "session_id": session, "admission_id": native_id, "include_result": True,
    })


def original_attempts(home, descriptor, ledger, model, runtime, env):
    from collab_runtime.kernel import Kernel
    from collab_runtime.runner import NativeRoutes, dispatch
    from hermes_kernel import connect, rpc
    from tests.waiting import wait_until

    kernel = Kernel(ledger)
    sessions = admit_all(kernel, home, descriptor)
    with connect(home, descriptor) as socket:
        session = sessions["terminal"]
        rpc(socket, "session.resume", {"session_id": session})
        assert dispatch(kernel, "terminal", NativeRoutes({
            ROUTE: lambda method, params: rpc(socket, method, params),
        })) == "running"

    native_ids = {"terminal": kernel.attempt("terminal").native_id}
    for attempt in ("before-submit", "inflight", "unseen-terminal"):
        child = subprocess.run(
            [sys.executable, "-B", str(PROBE), "--runtime", str(runtime),
             "--crash", str(home), str(ledger), attempt],
            env=env, check=False, capture_output=True, text=True, timeout=25,
        )
        assert child.returncode == 17, child.stderr
        assert kernel.attempt(attempt).state == "claimed"
        assert kernel.attempt(attempt).native_id is None
        native_ids[attempt] = child.stdout.strip() or None

    assert model.entered.wait(15), "fixture provider did not receive the original in-flight attempt"
    assert native_ids["before-submit"] is None and all(native_ids[a] for a in ("inflight", "unseen-terminal"))
    with connect(home, descriptor) as observer:
        for attempt in ("terminal", "unseen-terminal"):
            receipt = wait_until(
                lambda: (value if (value := read_status(
                    observer, sessions[attempt], native_ids[attempt],
                ))["status"] == "terminal" else None),
                timeout=25, what="original terminal receipt",
            )
            assert receipt["outcome"] == "completed" and receipt["usage"]["total_tokens"] == 15

    kernel.control(MISSION, "pause", 1)
    hashes = {attempt: kernel.attempt(attempt).payload_hash for attempt in PAYLOADS}
    return sessions, native_ids, hashes


def reconcile_after_restart(home, descriptor, ledger, sessions, native_ids, hashes):
    from collab_runtime.kernel import Kernel
    from collab_runtime.runner import NativeRoutes, dispatch, reconcile
    from hermes_kernel import connect, rpc

    kernel = Kernel(ledger)
    with connect(home, descriptor) as observer:
        observed = {
            attempt: read_status(observer, sessions[attempt], native_ids[attempt])["status"]
            for attempt in ("inflight", "unseen-terminal")
        }
    assert observed == {"inflight": "unknown", "unseen-terminal": "terminal"}

    calls = []
    with connect(home, descriptor) as socket:
        def query(method, params):
            assert method in {"prompt.lookup_receipt", "prompt.receipt"}, method
            calls.append(method)
            return rpc(socket, method, params)

        routes = NativeRoutes({ROUTE: query}, hermes_terminal_token_usage=True)
        unknown = {"before-submit": "unknown", "inflight": "unknown"}
        outcomes = reconcile(kernel, MISSION, routes)
        assert outcomes == {**unknown, "terminal": "completed", "unseen-terminal": "completed"}
        assert reconcile(Kernel(ledger), MISSION, routes) == unknown
        for attempt in unknown:
            assert dispatch(kernel, attempt, routes) is None
            assert kernel.step_state(MISSION, attempt) == "blocked"

    for attempt, native_id in native_ids.items():
        assert kernel.attempt(attempt).native_id == native_id
    current = kernel.status(MISSION)
    assert (current["paused"], current["control_version"], current["used"], current["reserved"]) == (True, 2, 30, 90)
    assert len(current["attempts"]) == 4
    assert {attempt: kernel.attempt(attempt).payload_hash for attempt in PAYLOADS} == hashes
    events = kernel.events(MISSION)
    assert sum(event["event"] == "terminal" for event in events) == 2
    assert sum(event["event"] == "usage" for event in events) == 2
    assert calls.count("prompt.lookup_receipt") == 4 and calls.count("prompt.receipt") == 2
    return {
        "outcomes": outcomes, "original_gateway_status": observed, "recovery_rpc_methods": calls,
        "inflight_native_id_retained": True, "original_input_hashes_retained": True,
        "recovery_submissions": 0, "paused": current["paused"], "control_version": current["control_version"],
        "synthetic_usage_recorded_once": current["used"], "synthetic_reservation_retained": current["reserved"],
    }


def run_probe(root, home, env, model, runtime):
    from tests.gateway.fixtures.local_recovery_probe import daemon

    ledger = root / "runtime.sqlite"
    with daemon(REPO, home, env, barrier=False) as (owner, descriptor):
        sessions, ids, hashes = original_attempts(home, descriptor, ledger, model, runtime, env)
    model.release.set()
    with daemon(REPO, home, env, barrier=False) as (replacement, recovered):
        assert owner.pid != replacement.pid and descriptor["authority_epoch"] < recovered["authority_epoch"]
        result = reconcile_after_restart(home, recovered, ledger, sessions, ids, hashes)
    assert len(model.requests) == 3
    return {
        **result, "new_gateway_process": True, "synthetic_provider_requests": len(model.requests),
        "paid_model_calls": 0, "external_messages": 0,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime", type=Path, required=True)
    parser.add_argument("--crash", nargs=3, help=argparse.SUPPRESS)
    args = parser.parse_args()
    runtime = args.runtime.resolve()
    integration = PROBE.parent.parent / "integration"
    sys.path[:0] = [str(REPO), str(integration), str(runtime / "src")]
    if args.crash:
        home, ledger, attempt = args.crash
        crash_controller(Path(home), Path(ledger), attempt)
    else:
        from functools import partial
        from hermes_kernel import exercise

        report = exercise(REPO, scenario=partial(run_probe, runtime=runtime))
        print(json.dumps(report, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
