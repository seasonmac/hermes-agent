"""Recover the original closed advisory through the controller and worker journals."""

from base64 import b64decode
from datetime import datetime
import json
from math import ceil
from pathlib import Path
import subprocess
import sys

import pytest

from c4_native_router import AdvisoryRequest, AdvisoryRoute, dispatch_advisory, reconcile_advisory
from collab_runtime.kernel import Kernel
from collab_runtime.store import Rejected
from request_routing import RequestRouting, RouterAllowance
from test_c4_advisory_worker import HERE, WORKER_PIN, configured, file_ref, pin, put, raw


OVER_LIMIT_USAGE = {"prompt_tokens": 4, "completion_tokens": 9, "total_tokens": 13}


def register_advisory(ledger, fixture, node, deadline):
    mission, binding, payload = (fixture[field] for field in ("mission", "binding", "payload"))
    request = AdvisoryRequest(mission, "group", "lead-attempt", payload["request_id"], "lead")
    kernel = Kernel(ledger)
    kernel.bootstrap(mission, request.collaboration, ("lead", "peer"), 50)
    kernel.add_step(mission, "lead-work", "lead")
    kernel.bind(mission, "lead-slot", "lead", "hermes", "lead-node")
    kernel.bind(mission, binding, "peer", "collaboration-router", node)
    kernel.admit(mission, "lead-work", request.source_attempt, "lead-slot", {}, reserve=2)
    kernel.claim(request.source_attempt)
    kernel.accept(request.source_attempt, "lead-native")
    allowance = RouterAllowance(binding, 12)
    routing = RequestRouting(kernel, router_allowances={(mission, request.collaboration, request.principal): allowance})
    registered = routing.route(
        mission, request.collaboration, request.source_attempt, request.request_id, "bound-message",
        principal=request.principal, body=payload["body"], deadline=deadline,
    )
    assert registered["state"] == "routing_registered"
    attempt = registered["attempt_id"]
    assert kernel.attempt(attempt).payload_hash == pin(payload)
    return kernel, allowance, request, dict(fixture, attempt=attempt)


@pytest.mark.parametrize(
    ("configured", "mode"),
    [
        pytest.param(None, "confirmed", id="confirmed"),
        pytest.param(None, "lost-confirmation", id="lost-confirmation"),
        pytest.param(OVER_LIMIT_USAGE, "over-limit", id="over-limit"),
        pytest.param(OVER_LIMIT_USAGE, "over-limit-unavailable", id="over-limit-unavailable"),
    ],
    indirect=["configured"],
)
def test_advisory_dispatch_and_cold_reconciliation_use_one_original_worker(configured, mode):
    root, state, fixture, scope = configured
    deadline = ceil(datetime.fromisoformat(scope["expires_at_utc"]).timestamp())
    kernel, allowance, request, packet = register_advisory(root / "ledger.sqlite", fixture, scope["hostname"], deadline)
    attempt = packet["attempt"]
    scope["packet_sha256"] = pin(packet)
    authority = put(root / "authority.json", raw(scope))
    wrapper = file_ref(HERE / "c4_advisory_worker.py")
    route = AdvisoryRoute(
        packet["binding"], scope["hostname"], "fixture-controller", "hm-" + pin([
            packet["mission"], attempt, packet["binding"],
        ]), "fixture-router-principal", authority["sha256"], allowance.reserve,
    )
    worker_files = {
        "authority": (Path(authority["path"]), authority["sha256"]),
        "entrypoint": (Path(wrapper["path"]), wrapper["sha256"]),
        "python": Path(sys.executable),
    }
    over_limit = mode in {"over-limit", "over-limit-unavailable"}
    operations = []
    receipts = []

    from c4_advisory_transport import AdvisoryWorkerTransport, WORKER_RECEIPT, _run_cli

    def archived_receipts(ledger):
        with ledger.store.transaction(write=False) as db:
            rows = db.execute(
                "SELECT details FROM journal WHERE mission=? AND event=? AND subject=? ORDER BY rowid",
                (request.mission, WORKER_RECEIPT, attempt),
            ).fetchall()
        return [b64decode(json.loads(row[0])["raw_base64"], validate=True) for row in rows]

    def invoke(argv, **kwargs):
        assert kwargs["input"] == raw(packet)
        operation = "query" if "--query-only" in argv else "submit"
        operations.append(operation)
        if operation == "query" and mode == "over-limit-unavailable":
            raise subprocess.TimeoutExpired(argv, kwargs["timeout"])
        completed = _run_cli(argv, **kwargs)
        assert completed.returncode == 0
        original = json.loads(completed.stdout)
        assert original["source_sha256"] == WORKER_PIN and original["session_id"] == route.session_id
        if over_limit:
            assert original["status"] == "failed" and original["usage"] is None
            assert original["provider_requests"][0]["provider_usage"] == OVER_LIMIT_USAGE
        else:
            assert original["status"] == "completed" and original["native_id"] == "native-fixture-turn"
        receipts.append((completed.stdout, original))
        if operation == "submit" and mode == "lost-confirmation":
            raise subprocess.TimeoutExpired(argv, kwargs["timeout"])
        return completed

    transport = AdvisoryWorkerTransport(kernel, route, run=invoke, **worker_files)
    dispatched = "running" if mode == "confirmed" else "unknown"
    assert dispatch_advisory(kernel, request, allowance, route, transport) == dispatched
    assert kernel.attempt(attempt).state == dispatched
    original_admission = kernel.attempt(attempt).native_id
    assert (original_admission is None) == (mode != "confirmed")
    assert operations == ["submit"]
    assert kernel.status(request.mission)["used"] == 0
    assert not kernel.messages(request.mission)
    assert archived_receipts(kernel) == ([] if mode == "lost-confirmation" else [receipts[0][0]])

    journal = state / pin([packet["mission"], attempt])
    files = (journal / "progress.json", journal / "provider.json", journal / "fixture-provider-count")
    recorded = [path.read_bytes() for path in files]
    assert recorded[-1] == b"sent\n"
    Path(scope["credential"]["path"]).unlink()

    reopened = Kernel(kernel.store.path, clock=kernel.clock)
    cold = AdvisoryWorkerTransport(reopened, route, run=invoke, **worker_files)
    outcome = "unknown" if over_limit else "completed"
    assert reconcile_advisory(reopened, request, route, cold) == {attempt: outcome}
    expected_used = 13 if over_limit else 10
    assert reopened.status(request.mission)["used"] == expected_used
    settled = reopened.attempt(attempt)
    assert settled.state == outcome and settled.native_id and settled.native_id.startswith("c4-local-")
    assert original_admission in (None, settled.native_id)
    assert not reopened.messages(request.mission)
    assert reconcile_advisory(reopened, request, route, cold) == ({attempt: "unknown"} if over_limit else {})
    assert operations == ["submit", "query"] + (["query"] if over_limit else [])
    assert all(receipt == dict(receipts[0][1], receipt_replay=True) for _, receipt in receipts[1:])
    assert [path.read_bytes() for path in files] == recorded
    assert reopened.status(request.mission)["used"] == expected_used
    accepted = receipts[1:2] if mode == "lost-confirmation" else receipts[:2]
    assert archived_receipts(reopened) == [stdout for stdout, _ in accepted]

    routing = RequestRouting(reopened, router_allowances={(request.mission, request.collaboration, request.principal): allowance})
    if over_limit:
        with pytest.raises(Rejected, match="router_result_unavailable"):
            routing.apply_recommendation(request.mission, request.source_attempt, request.request_id, principal=request.principal)
        assert not reopened.messages(request.mission)
        return
    assert routing.apply_recommendation(
        request.mission, request.source_attempt, request.request_id, principal=request.principal,
    )["state"] == "admitted"
    assert len(reopened.messages(request.mission)) == 1
