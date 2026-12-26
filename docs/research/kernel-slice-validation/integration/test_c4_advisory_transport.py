"""Protect one original C4 worker handoff across controller restart."""

from base64 import b64decode
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
import platform
import subprocess
import sys
from types import SimpleNamespace

import pytest

from collab_runtime.kernel import Kernel
from collab_runtime.store import Rejected, canonical, digest
from c4_native_router import AdvisoryRequest, AdvisoryRoute, dispatch_advisory, reconcile_advisory
from request_routing import RequestRouting, RouterAllowance
from test_c4_native_router import ANSWER, PRINCIPAL


HERE = Path(__file__).resolve().parent
WORKER = HERE / "native_mission_worker.py"
ORIGINAL = b'{"fixture":"actual-sealed-worker-reply"}\n'


@pytest.fixture
def target(tmp_path):
    now = int(datetime.now(UTC).timestamp())
    deadline = now + 600
    kernel = Kernel(tmp_path / "ledger.sqlite", clock=lambda: now)
    kernel.bootstrap("inventory", "group", ("lead", "peer"), 50)
    kernel.add_step("inventory", "lead-work", "lead")
    kernel.bind("inventory", "lead-slot", "lead", "hermes", "lead-node")
    kernel.bind("inventory", "router-slot", "peer", "collaboration-router", "router-node")
    kernel.admit("inventory", "lead-work", "lead-attempt", "lead-slot", {}, reserve=2)
    kernel.claim("lead-attempt")
    kernel.accept("lead-attempt", "lead-native")
    allowance = RouterAllowance("router-slot", 12)
    routing = RequestRouting(kernel, router_allowances={("inventory", "group", "lead"): allowance})
    request = AdvisoryRequest("inventory", "group", "lead-attempt", ANSWER["request_id"], "lead")
    aid = routing.route("inventory", "group", "lead-attempt", request.request_id, "bound-message",
                        principal="lead", body="Review sealed stock.", deadline=deadline)["attempt_id"]
    route = AdvisoryRoute("router-slot", "router-node", "advisory-profile", "closed-session", PRINCIPAL, "a" * 64, 12)
    packet = {"mission": request.mission, "attempt": aid, "binding": route.binding, "payload": kernel.attempt(aid).payload}
    worker_state = (tmp_path / "c4-state").resolve()
    worker_state.mkdir(mode=0o700)
    authority = tmp_path.resolve() / "authority.json"
    contents = {
        "schema": "hermes-c4-advisory-worker-authority-v1", "hostname": platform.node(),
        "expires_at_utc": (datetime.fromtimestamp(now, UTC) + timedelta(minutes=5)).isoformat(),
        "packet_sha256": digest(packet), "state": str(worker_state), "provider": "fixture-provider",
        "worker": {"path": str(WORKER), "sha256": sha256(WORKER.read_bytes()).hexdigest()},
        "policy": {"endpoint": "https://advisory.invalid/v1/chat/completions", "model": "glm-5.2", "total_tokens": 12,
                   "renderer_sha256": "2" * 64, "counter_sha256": "3" * 64, "completion_field": "max_tokens",
                   "reasoning_parameters": [["enable_thinking", False]]},
    }
    authority.write_text(canonical(contents))
    authority.chmod(0o600)
    pin = sha256(authority.read_bytes()).hexdigest()
    session = "hm-" + digest([request.mission, aid, route.binding])
    route = replace(route, policy_sha256=pin, session_id=session)
    entrypoint = tmp_path.resolve() / "c4_advisory_worker.py"
    entrypoint.write_bytes((HERE / entrypoint.name).read_bytes())
    opts = {"authority": (authority, pin), "entrypoint": (entrypoint, sha256(entrypoint.read_bytes()).hexdigest()),
            "python": Path(sys.executable)}
    return SimpleNamespace(kernel=kernel, aid=aid, allowance=allowance, request=request, route=route,
                           packet=packet, opts=opts, deadline=deadline)


def _events(kernel, name, aid):
    with kernel.store.transaction(write=False) as db:
        return [json.loads(row[0]) for row in db.execute("SELECT details FROM journal WHERE event=? AND subject=?",
                                                       (name, aid))]


def _verified(target, raw, *, original_packet, scope, expected_native_id=None):
    assert original_packet == target.packet and raw == ORIGINAL
    assert scope["packet_sha256"] == digest(target.packet)
    assert expected_native_id in (None, "worker-turn")
    response = canonical(ANSWER)
    return SimpleNamespace(status="completed", native_id="worker-turn", session_id=target.route.session_id,
                           receipt_sha256=sha256(raw).hexdigest(),
                           result={"completed": True, "final_response": response,
                                   "messages": [{"role": "assistant", "content": response}]},
                           usage={"input_tokens": 3, "output_tokens": 3, "total_tokens": 6},
                           provider_response_id="provider-wire-id")


def test_commit_before_spawn_then_ack_loss_preserves_local_identity_and_exact_original_bytes(target, monkeypatch):
    import c4_advisory_transport as bridge

    monkeypatch.setattr(bridge, "_verify_receipt", lambda raw, **kwargs: _verified(target, raw, **kwargs))
    calls = []

    def run(argv, *, input, **kwargs):
        with target.kernel.store.transaction() as db:
            # This also proves the process callback is outside the acceptance transaction.
            row = db.execute("SELECT count(*) FROM journal WHERE event='c4_advisory_local_accepted'").fetchone()
            assert tuple(row) == (1,)
        calls.append(argv)
        assert json.loads(input) == target.packet
        if len(calls) == 1:
            raise subprocess.TimeoutExpired(argv, timeout=1)
        assert argv[-1] == "--query-only"
        return subprocess.CompletedProcess(argv, 0, stdout=ORIGINAL)

    port = bridge.AdvisoryWorkerTransport(target.kernel, target.route, run=run, **target.opts)
    assert dispatch_advisory(target.kernel, target.request, target.allowance, target.route, port) == "unknown"
    assert not target.kernel.messages(target.request.mission)
    frozen = _events(target.kernel, "c4_advisory_local_accepted", target.aid)
    assert len(frozen) == 1 and frozen[0]["local_id"].startswith("c4-local-")
    assert frozen[0]["input_digest"] == digest(target.packet["payload"])
    native = target.kernel.attempt(target.aid)
    assert native.state == "unknown" and native.native_id is None

    reopened = Kernel(target.kernel.store.path, clock=target.kernel.clock)
    fresh = bridge.AdvisoryWorkerTransport(reopened, target.route, run=run, **target.opts)
    with pytest.raises(ConnectionError):
        fresh.submit_advisory({"input_id": target.aid, "session_id": target.route.session_id,
                               "submission_principal": target.route.submission_principal,
                               "text": canonical(target.packet["payload"])}, route=target.route)
    assert len(calls) == 1
    assert reconcile_advisory(reopened, target.request, target.route, fresh) == {target.aid: "completed"}
    assert len(calls) == 2
    attempt = reopened.attempt(target.aid)
    assert attempt.native_id == frozen[0]["local_id"] and not reopened.messages(target.request.mission)
    retained, = _events(reopened, "c4_advisory_local_worker_receipt", target.aid)
    assert b64decode(retained["raw_base64"]) == ORIGINAL
    assert retained["worker_turn_id"] == "worker-turn" and retained["origin"] == "c4-local-worker"


def test_wrong_lookup_scope_never_runs_and_invalid_stdout_cannot_settle(target, monkeypatch):
    import c4_advisory_transport as bridge

    def verify(raw, **kwargs):
        if raw != ORIGINAL:
            raise ValueError("malformed local worker receipt")
        return _verified(target, raw, **kwargs)

    monkeypatch.setattr(bridge, "_verify_receipt", verify)
    calls = []

    def run(argv, **kwargs):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, stdout=b"incomplete receipt")

    port = bridge.AdvisoryWorkerTransport(target.kernel, target.route, run=run, **target.opts)
    assert dispatch_advisory(target.kernel, target.request, target.allowance, target.route, port) == "unknown"
    lookup = {"request_id": target.aid, "session_id": target.route.session_id, "principal_id": target.route.submission_principal,
              "input_digest": digest(target.packet["payload"]), "include_result": True}
    for drift in ({"principal_id": "other"}, {"session_id": "other"}, {"input_digest": "0" * 64}):
        assert port.lookup_advisory_receipt(dict(lookup, **drift), route=target.route) == {"receipt": None}
    assert len(calls) == 1
    assert reconcile_advisory(target.kernel, target.request, target.route, port) == {target.aid: "unknown"}
    assert len(calls) == 2 and calls[1][-1] == "--query-only"
    assert not _events(target.kernel, "c4_advisory_local_worker_receipt", target.aid)
    assert target.kernel.status(target.request.mission)["used"] == 0


def test_changed_authority_is_rejected_before_spawning_or_local_acceptance(target):
    from c4_advisory_transport import AdvisoryWorkerTransport

    def forbidden(*args, **kwargs):
        raise AssertionError("invalid route cannot invoke worker")

    target.opts["authority"][0].write_text("{}")
    port = AdvisoryWorkerTransport(target.kernel, target.route, run=forbidden, **target.opts)
    with pytest.raises(Rejected):
        dispatch_advisory(target.kernel, target.request, target.allowance, target.route, port)
    assert not _events(target.kernel, "c4_advisory_local_accepted", target.aid)


def test_cold_terminal_envelope_can_only_differ_in_the_worker_replay_flag(target, monkeypatch):
    import c4_advisory_transport as bridge

    raw = b'{"status":"completed","finished_at":"original","receipt_replay":false}\n'
    corrupt = b'{"status":"completed","finished_at":"changed","receipt_replay":true}\n'
    replay = b'{"status":"completed","finished_at":"original","receipt_replay":true}\n'
    candidates = iter((raw, corrupt, replay))

    def verify(value, **kwargs):
        result = _verified(target, ORIGINAL, **kwargs)
        result.receipt_sha256 = sha256(value).hexdigest()
        return result

    monkeypatch.setattr(bridge, "_verify_receipt", verify)

    def run(argv, **kwargs):
        return subprocess.CompletedProcess(argv, 0, stdout=next(candidates))

    port = bridge.AdvisoryWorkerTransport(target.kernel, target.route, run=run, **target.opts)
    assert dispatch_advisory(target.kernel, target.request, target.allowance, target.route, port) == "running"
    assert reconcile_advisory(target.kernel, target.request, target.route, port) == {target.aid: "unknown"}
    assert target.kernel.status(target.request.mission)["used"] == 0
    assert reconcile_advisory(target.kernel, target.request, target.route, port) == {target.aid: "completed"}
    records = _events(target.kernel, "c4_advisory_local_worker_receipt", target.aid)
    assert [b64decode(record["raw_base64"]) for record in records] == [raw, replay]
    assert target.kernel.status(target.request.mission)["used"] == 6


def test_raw_completed_unknown_cannot_be_replaced_by_an_eligible_final(target, monkeypatch):
    import c4_advisory_transport as bridge

    raw = b'{"status":"completed","finished_at":"original","receipt_replay":false}\n'
    changed = b'{"status":"completed","finished_at":"different","receipt_replay":true}\n'
    replies = iter((raw, changed))

    def verify(value, **kwargs):
        outcome = _verified(target, ORIGINAL, **kwargs)
        outcome.receipt_sha256 = sha256(value).hexdigest()
        if value == raw:
            outcome.status, outcome.result = "unknown", None
        return outcome

    monkeypatch.setattr(bridge, "_verify_receipt", verify)

    def run(argv, **kwargs):
        return subprocess.CompletedProcess(argv, 0, stdout=next(replies))

    port = bridge.AdvisoryWorkerTransport(target.kernel, target.route, run=run, **target.opts)
    assert dispatch_advisory(target.kernel, target.request, target.allowance, target.route, port) == "unknown"
    assert reconcile_advisory(target.kernel, target.request, target.route, port) == {target.aid: "unknown"}
    retained, = _events(target.kernel, "c4_advisory_local_worker_receipt", target.aid)
    assert retained["worker_terminal"] and b64decode(retained["raw_base64"]) == raw
    assert target.kernel.status(target.request.mission)["used"] == 0


@pytest.mark.parametrize("query", ["timeout", "missing", "malformed", "partial-timeout", "exit-rejected", "source-gone"])
def test_archived_terminal_is_reverified_only_when_original_query_is_unavailable(target, monkeypatch, query):
    import c4_advisory_transport as bridge

    raw = b'{"status":"completed","finished_at":"original","receipt_replay":false}\n'
    missing = b'{"status":"missing","receipt_replay":false}\n'
    checked = []
    calls = []

    def verify(value, **kwargs):
        checked.append(value)
        if value == missing:
            return None
        if value != raw:
            raise ValueError("invalid receipt")
        outcome = _verified(target, ORIGINAL, **kwargs)
        outcome.receipt_sha256 = sha256(value).hexdigest()
        return outcome

    monkeypatch.setattr(bridge, "_verify_receipt", verify)

    def run(argv, **kwargs):
        calls.append(argv)
        if argv[-1] != "--query-only":
            return subprocess.CompletedProcess(argv, 0, stdout=raw)
        if query in {"timeout", "partial-timeout"}:
            output = b"partial" if query == "partial-timeout" else None
            raise subprocess.TimeoutExpired(argv, timeout=1, output=output)
        if query == "exit-rejected":
            return subprocess.CompletedProcess(argv, 1, stdout=b"")
        return subprocess.CompletedProcess(argv, 0, stdout=missing if query == "missing" else b"malformed")

    port = bridge.AdvisoryWorkerTransport(target.kernel, target.route, run=run, **target.opts)
    assert dispatch_advisory(target.kernel, target.request, target.allowance, target.route, port) == "running"
    if query == "source-gone":
        target.opts["entrypoint"][0].unlink()
    fresh = bridge.AdvisoryWorkerTransport(target.kernel, target.route, run=run, **target.opts)
    expect = "completed" if query in {"timeout", "missing"} else "unknown"
    assert reconcile_advisory(target.kernel, target.request, target.route, fresh) == {target.aid: expect}
    assert checked.count(raw) == (2 if expect == "completed" else 1)
    assert len(calls) == (1 if query == "source-gone" else 2)
    retained, = _events(target.kernel, "c4_advisory_local_worker_receipt", target.aid)
    assert b64decode(retained["raw_base64"]) == raw
    assert target.kernel.status(target.request.mission)["used"] == (6 if expect == "completed" else 0)


def test_worker_lease_cannot_extend_the_original_routing_deadline(target):
    from c4_advisory_transport import AdvisoryWorkerTransport

    authority = target.opts["authority"][0]
    scope = json.loads(authority.read_bytes())
    scope["expires_at_utc"] = datetime.fromtimestamp(target.deadline + 1, UTC).isoformat()
    authority.write_text(canonical(scope))
    pin = sha256(authority.read_bytes()).hexdigest()
    route = replace(target.route, policy_sha256=pin)

    def forbidden(*args, **kwargs):
        pytest.fail("a worker lease past the request deadline cannot spawn")

    port = AdvisoryWorkerTransport(target.kernel, route, run=forbidden, **dict(target.opts, authority=(authority, pin)))
    with pytest.raises(Rejected):
        dispatch_advisory(target.kernel, target.request, target.allowance, route, port)
    assert not _events(target.kernel, "c4_advisory_local_accepted", target.aid)


def test_default_process_never_reads_past_stdout_limit():
    from c4_advisory_transport import MAX_RECEIPT_BYTES, _run_cli

    program = f"import sys; sys.stdout.buffer.write(b'x' * {MAX_RECEIPT_BYTES + 1})"
    with pytest.raises(ValueError, match="response bound"):
        _run_cli([sys.executable, "-I", "-B", "-c", program], input=b"", timeout=5, capture_output=True, check=False)
