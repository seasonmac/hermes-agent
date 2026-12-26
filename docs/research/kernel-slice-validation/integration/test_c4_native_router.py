"""Run the scoped advisory port against the real runner and durable C3a lookup."""

import asyncio
from dataclasses import replace
import json
from types import SimpleNamespace

import pytest

from collab_runtime.kernel import Kernel
from collab_runtime.store import MAX_SQLITE_INTEGER, Rejected
from gateway.session_authority import SessionAuthority
from gateway.session_controls import AuthorityConnection
from hermes_state import SessionDB
from hermes_state_runtime import (
    admit_session_input,
    begin_runtime_epoch,
    claim_session_input,
    list_session_admissions,
    settle_session_input,
)
from request_routing import RequestRouting, RouterAllowance


PRINCIPAL = 'auth:v1:["","","router"]'
ANSWER = {
    "request_id": "inventory-request",
    "recipient": "peer",
    "reason": "Inventory role.",
}


class NativeFixture:
    def __init__(self, path, route, mode):
        self.path = path
        self.route = route
        self.mode = mode
        self.calls = []
        with SessionDB(db_path=path) as db:
            db.create_session(route.session_id, source="test")
            self.epoch = begin_runtime_epoch(db, instance_id="c4-fixture")

    def submit_advisory(self, params, *, route):
        self.calls.append(("submit", params))
        assert self.route == route and route.max_tokens == 12
        assert params["session_id"] == route.session_id
        assert params["submission_principal"] == route.submission_principal
        assert json.loads(params["text"]) == {
            "action": "suggest_request_recipient",
            "request_id": ANSWER["request_id"],
            "candidate_members": ["peer"],
            "body": "Review sealed stock.",
            "messages": [],
        }
        answer = json.dumps(self.mode.get("answer", ANSWER))
        messages = self.mode.get(
            "messages",
            [{"role": "assistant", "content": answer, **self.mode.get("message", {})}],
        )
        usage = self.mode.get(
            "usage", {"input_tokens": 4, "output_tokens": 2, "total_tokens": 6}
        )
        with SessionDB(db_path=self.path) as db:
            row = admit_session_input(
                db,
                epoch=self.epoch,
                principal_id=params["submission_principal"],
                session_id=params["session_id"],
                request_id=params["input_id"],
                payload={"text": params["text"]},
            )
            started = claim_session_input(
                db, epoch=self.epoch, session_id=route.session_id
            )
            settle_session_input(
                db,
                epoch=self.epoch,
                admission_id=row["admission_id"],
                generation=started["generation"],
                outcome="completed",
                result={
                    "result": {
                        "final_response": answer,
                        "messages": messages,
                        **self.mode.get("result", {}),
                    },
                    "usage": usage,
                },
            )
        if self.mode.get("lost"):
            raise TimeoutError
        return {
            "ref": {"profile_id": route.authority, "session_id": route.session_id},
            "admission_id": row["admission_id"],
            "status": "started",
        }

    def lookup_advisory_receipt(self, params, *, route):
        self.calls.append(("lookup", params))
        assert self.route == route

        async def lookup():
            with SessionDB(db_path=self.path) as db:
                authority = SessionAuthority(
                    SimpleNamespace(_draining=False),
                    profile_id=route.authority,
                    instance_id="c4-fixture",
                    db=db,
                    epoch=self.epoch,
                )
                connection = AuthorityConnection(
                    authority,
                    object(),
                    {"user_id": self.mode.get("lookup_actor", "router")},
                )
                frame = await connection.dispatch(
                    {"id": 1, "method": "prompt.lookup_receipt", "params": params},
                )
                assert not authority.sessions and not connection.subscriptions
                result = frame["result"]
                if self.mode.get("receipt_override") and result["receipt"]:
                    result["receipt"].update(self.mode["receipt_override"])
                return result

        return asyncio.run(lookup())

    def native_count(self):
        with SessionDB(db_path=self.path) as db:
            return len(
                list_session_admissions(
                    db, session_id=self.route.session_id, pending_only=False
                )
            )


@pytest.fixture
def registered(tmp_path):
    from c4_native_router import AdvisoryRequest, AdvisoryRoute

    kernel = Kernel(tmp_path / "ledger.sqlite", clock=lambda: 100)
    kernel.bootstrap("inventory", "group", ("lead", "peer"), 50)
    kernel.add_step("inventory", "lead-work", "lead")
    kernel.bind("inventory", "lead-slot", "lead", "hermes", "lead-node")
    kernel.bind(
        "inventory", "router-slot", "peer", "collaboration-router", "router-node"
    )
    kernel.admit("inventory", "lead-work", "lead-attempt", "lead-slot", {}, reserve=2)
    kernel.claim("lead-attempt")
    kernel.accept("lead-attempt", "lead-native")
    allowance = RouterAllowance("router-slot", 12)
    routing = RequestRouting(
        kernel, router_allowances={("inventory", "group", "lead"): allowance}
    )
    receipt = routing.route(
        "inventory",
        "group",
        "lead-attempt",
        ANSWER["request_id"],
        "bound-message",
        principal="lead",
        body="Review sealed stock.",
        deadline=110,
    )
    assert receipt["state"] == "routing_registered"
    request = AdvisoryRequest(
        "inventory", "group", "lead-attempt", ANSWER["request_id"], "lead"
    )
    route = AdvisoryRoute(
        "router-slot",
        "router-node",
        "advisory-profile",
        "closed-session",
        PRINCIPAL,
        "a" * 64,
        12,
    )
    return (
        kernel,
        receipt["attempt_id"],
        allowance,
        request,
        route,
        tmp_path / "native.sqlite",
    )


@pytest.mark.parametrize("lost", [False, True])
def test_real_lookup_uses_original_principal_digest_and_scope_even_with_known_id(
    registered, lost
):
    from c4_native_router import dispatch_advisory, reconcile_advisory

    kernel, aid, allowance, request, route, native_db = registered
    port = NativeFixture(native_db, route, {"lost": lost})
    assert dispatch_advisory(kernel, request, allowance, route, port) == (
        "unknown" if lost else "running"
    )
    original = kernel.attempt(aid)
    assert not kernel.messages("inventory")
    reopened = Kernel(kernel.store.path, clock=kernel.clock)
    assert reconcile_advisory(reopened, request, route, port) == {aid: "completed"}
    assert reconcile_advisory(reopened, request, route, port) == {}
    assert [call[0] for call in port.calls] == ["submit", "lookup"]
    assert port.calls[1][1] == {
        "session_id": route.session_id,
        "request_id": aid,
        "principal_id": PRINCIPAL,
        "input_digest": original.payload_hash,
        "include_result": True,
    }
    assert port.native_count() == 1
    assert not reopened.messages("inventory")
    assert reopened.status("inventory")["used"] == 6
    routing = RequestRouting(
        reopened, router_allowances={("inventory", "group", "lead"): allowance}
    )
    assert (
        routing.apply_recommendation(
            "inventory", "lead-attempt", ANSWER["request_id"], principal="lead"
        )["state"]
        == "admitted"
    )
    assert len(reopened.messages("inventory")) == 1


@pytest.mark.parametrize(
    "mode",
    [
        {"answer": {**ANSWER, "action": "send"}},
        {"answer": {**ANSWER, "recipient": "other"}},
        {"messages": [{"role": "assistant", "tool_calls": [{"name": "send"}]}]},
        {"message": {"function_call": {"name": "send"}}},
        {"result": {"function_call": {"name": "send"}}},
        {"usage": {}},
        {"lookup_actor": "replacement"},
        {"receipt_override": {"admission_id": "wrong-native"}},
        {
            "receipt_override": {
                "ref": {"profile_id": "wrong-authority", "session_id": "closed-session"}
            }
        },
    ],
)
def test_nonbinding_or_malformed_result_remains_unknown_and_reserved(registered, mode):
    from c4_native_router import dispatch_advisory, reconcile_advisory

    kernel, aid, allowance, request, route, native_db = registered
    port = NativeFixture(native_db, route, mode)
    assert dispatch_advisory(kernel, request, allowance, route, port) == "running"
    assert reconcile_advisory(kernel, request, route, port) == {aid: "unknown"}
    assert kernel.attempt(aid).state == "unknown"
    status = kernel.status("inventory")
    assert (status["used"], status["reserved"]) == (0, 14)
    assert not kernel.messages("inventory") and port.native_count() == 1


@pytest.mark.parametrize("first", ["dispatch", "reconcile"])
def test_only_original_pending_advisory_expires_without_execution(registered, first):
    from c4_native_router import dispatch_advisory, reconcile_advisory

    kernel, aid, allowance, request, route, native_db = registered
    port = NativeFixture(native_db, route, {})
    kernel.add_step("inventory", "unrelated", "lead")
    kernel.bind("inventory", "other-slot", "lead", "hermes", "other-node")
    kernel.admit("inventory", "unrelated", "other-attempt", "other-slot", {}, reserve=5)
    assert kernel.status("inventory")["reserved"] == 19
    kernel.clock = lambda: 109
    with pytest.raises(Rejected, match="router_route_unbound"):
        reconcile_advisory(kernel, request, route, port)
    assert kernel.status("inventory")["reserved"] == 19

    kernel.clock = lambda: 110
    with pytest.raises(Rejected, match="router_not_authorized"):
        dispatch_advisory(kernel, request, replace(allowance, reserve=13), route, port)
    if first == "dispatch":
        assert dispatch_advisory(kernel, request, allowance, route, port) == "expired"
    else:
        assert reconcile_advisory(kernel, request, route, port) == {aid: "expired"}

    reopened = Kernel(kernel.store.path, clock=kernel.clock)
    assert dispatch_advisory(reopened, request, allowance, route, port) == "expired"
    assert reconcile_advisory(reopened, request, route, port) == {aid: "expired"}
    attempt = reopened.attempt(aid)
    assert (attempt.state, attempt.native_id) == ("cancelled", None)
    assert reopened.attempt("other-attempt").state == "pending"
    status = reopened.status("inventory")
    assert (status["used"], status["reserved"]) == (0, 7)
    events = [e for e in reopened.events("inventory") if e["subject"] == aid]
    expiry = [e for e in events if e["event"] == "unclaimed_cancelled"]
    assert len(expiry) == 1 and expiry[0]["details"]["submitted"] is False
    assert all(
        e["event"] not in {"claimed", "usage", "c4_advisory_native_handoff"}
        for e in events
    )
    assert not port.calls and port.native_count() == 0


def test_frozen_before_claim_expires_only_under_its_original_route(
    registered, monkeypatch
):
    from c4_native_router import dispatch_advisory, reconcile_advisory

    kernel, aid, allowance, request, route, native_db = registered
    port = NativeFixture(native_db, route, {})
    monkeypatch.setattr(kernel, "claim", lambda *args, **kwargs: None)
    assert dispatch_advisory(kernel, request, allowance, route, port) is None
    assert kernel.attempt(aid).state == "pending"
    kernel.clock = lambda: 110
    replacement = replace(route, authority="replacement")
    with pytest.raises(Rejected, match="router_route_unbound"):
        reconcile_advisory(kernel, request, replacement, other_port(replacement))
    assert kernel.status("inventory")["reserved"] == 14
    assert reconcile_advisory(kernel, request, route, port) == {aid: "expired"}
    assert kernel.status("inventory")["reserved"] == 2
    kernel.close_collaboration("inventory", "operator", 1)
    with pytest.raises(Rejected, match="collaboration_closed"):
        reconcile_advisory(kernel, request, route, port)
    assert not port.calls and port.native_count() == 0


@pytest.mark.parametrize("lost", [False, True])
def test_bound_overage_after_deadline_is_accounted_once_without_advice(
    registered, lost
):
    from c4_native_router import dispatch_advisory, reconcile_advisory

    kernel, aid, allowance, request, route, native_db = registered
    usage = {"input_tokens": 29, "output_tokens": 18, "total_tokens": 47}
    port = NativeFixture(native_db, route, {"usage": usage, "lost": lost})
    assert dispatch_advisory(kernel, request, allowance, route, port) == (
        "unknown" if lost else "running"
    )
    kernel.clock = lambda: 110
    assert reconcile_advisory(kernel, request, route, port) == {aid: "unknown"}
    # An inconsistent later receipt cannot erase incurred usage or promote this advice.
    port.mode["receipt_override"] = {
        "usage": {"input_tokens": 4, "output_tokens": 2, "total_tokens": 6}
    }
    assert reconcile_advisory(kernel, request, route, port) == {aid: "unknown"}
    attempt = kernel.attempt(aid)
    assert attempt.state == "unknown" and attempt.native_id
    status = kernel.status("inventory")
    assert (status["used"], status["reserved"]) == (47, 2)
    events = kernel.events("inventory")
    assert (
        len([e for e in events if e["event"] == "usage" and e["subject"] == aid]) == 1
    )
    assert [call[0] for call in port.calls] == ["submit", "lookup", "lookup"]
    kernel.add_step("inventory", "unrelated", "lead")
    kernel.bind("inventory", "other-slot", "lead", "hermes", "other-node")
    with pytest.raises(Rejected, match="budget_exceeded"):
        kernel.admit(
            "inventory", "unrelated", "other-attempt", "other-slot", {}, reserve=2
        )
    assert not kernel.messages("inventory") and port.native_count() == 1


def test_unbound_overage_never_charges_or_pauses_the_mission(registered):
    from c4_native_router import dispatch_advisory, reconcile_advisory

    kernel, aid, allowance, request, route, native_db = registered
    usage = {"input_tokens": 29, "output_tokens": 18, "total_tokens": 47}
    port = NativeFixture(
        native_db,
        route,
        {"usage": usage, "receipt_override": {"admission_id": "wrong"}},
    )
    assert dispatch_advisory(kernel, request, allowance, route, port) == "running"
    assert reconcile_advisory(kernel, request, route, port) == {aid: "unknown"}
    status = kernel.status("inventory")
    assert (status["used"], status["reserved"], status["paused"]) == (0, 14, False)


@pytest.mark.parametrize(("origin", "state", "amount"), [
    ("c4-local-worker", "unknown", 47), ("unproven", "unknown", 47),
    ("c4-local-worker", "unknown", MAX_SQLITE_INTEGER + 1), ("c4-local-worker", "started", 47),
])
def test_unknown_local_reply_preserves_measured_overage_without_advice(registered, origin, state, amount):
    from c4_native_router import dispatch_advisory, reconcile_advisory

    kernel, aid, allowance, request, route, _ = registered
    local_receipt = {
        "origin": origin, "admission_id": "c4-local-" + "a" * 64,
        "ref": {"profile_id": route.authority, "session_id": route.session_id},
        "status": state,
        "usage": {"input_tokens": amount - 1, "output_tokens": 1, "total_tokens": amount},
    }

    def submit(params, *, route):
        assert params["input_id"] == aid and params["session_id"] == route.session_id
        return {**local_receipt, "status": "started"}

    def lookup(params, *, route):
        assert params["request_id"] == aid and params["session_id"] == route.session_id
        assert params["input_digest"] == kernel.attempt(aid).payload_hash
        return {"receipt": local_receipt}

    port = SimpleNamespace(route=route, submit_advisory=submit, lookup_advisory_receipt=lookup)
    assert dispatch_advisory(kernel, request, allowance, route, port) == "running"
    for _ in range(2):
        assert reconcile_advisory(kernel, request, route, port) == {aid: "unknown"}
    assert kernel.attempt(aid).state == "unknown"
    unrepresentable = amount > MAX_SQLITE_INTEGER
    status = kernel.status("inventory")
    assert status["paused"] is unrepresentable
    assert status["used"] == (amount if origin == "c4-local-worker" and not unrepresentable else 0)
    if unrepresentable:
        rows = [row for row in kernel.events("inventory") if row["event"] == "c4_advisory_usage_limit_exceeded"]
        assert [row["details"]["amount"] for row in rows] == [amount]
    assert not kernel.messages("inventory")


def test_unrepresentable_overage_records_exact_witness_and_quarantines(registered):
    from c4_native_router import dispatch_advisory, reconcile_advisory

    kernel, aid, allowance, request, route, native_db = registered
    kernel.usage("lead-attempt", "lead-measured", 2)
    usage = {
        "input_tokens": MAX_SQLITE_INTEGER,
        "output_tokens": 0,
        "total_tokens": MAX_SQLITE_INTEGER,
    }
    port = NativeFixture(native_db, route, {"usage": usage})
    assert dispatch_advisory(kernel, request, allowance, route, port) == "running"
    for _ in range(2):
        assert reconcile_advisory(kernel, request, route, port) == {aid: "unknown"}
    status = kernel.status("inventory")
    assert (status["used"], status["reserved"], status["paused"]) == (2, 12, True)
    events = [
        e["details"]
        for e in kernel.events("inventory")
        if e["event"] == "c4_advisory_usage_limit_exceeded"
    ]
    assert len(events) == 1
    assert (events[0]["amount"], events[0]["accounted"]) == (MAX_SQLITE_INTEGER, False)
    assert not kernel.messages("inventory") and port.native_count() == 1


def test_changed_authorization_or_closed_before_claim_invokes_no_transport(registered):
    from c4_native_router import dispatch_advisory, reconcile_advisory

    kernel, aid, allowance, request, route, native_db = registered
    port = NativeFixture(native_db, route, {})
    with pytest.raises(Rejected):
        dispatch_advisory(
            kernel, replace(request, principal="peer"), allowance, route, port
        )
    with pytest.raises(Rejected):
        dispatch_advisory(kernel, request, replace(allowance, reserve=13), route, port)
    costly = replace(route, max_tokens=13)
    with pytest.raises(Rejected, match="router_route_conflict"):
        dispatch_advisory(kernel, request, allowance, costly, other_port(costly))
    with pytest.raises(Rejected):
        reconcile_advisory(kernel, request, route, port)
    assert kernel.attempt(aid).state == "pending" and not port.calls
    kernel.close_collaboration("inventory", "operator", 1)
    with pytest.raises(Rejected, match="collaboration_closed"):
        dispatch_advisory(kernel, request, allowance, route, port)
    assert not port.calls and port.native_count() == 0


def test_closed_after_handoff_reconciles_original_but_cannot_apply_advice(registered):
    from c4_native_router import dispatch_advisory, reconcile_advisory

    kernel, aid, allowance, request, route, native_db = registered
    port = NativeFixture(native_db, route, {"lost": True})
    assert dispatch_advisory(kernel, request, allowance, route, port) == "unknown"
    kernel.close_collaboration("inventory", "operator", 1)
    replacement = replace(route, authority="replacement")
    with pytest.raises(Rejected, match="router_route_unbound"):
        reconcile_advisory(kernel, request, replacement, other_port(replacement))
    assert [call[0] for call in port.calls] == ["submit"]
    assert reconcile_advisory(kernel, request, route, port) == {aid: "completed"}
    routing = RequestRouting(
        kernel, router_allowances={("inventory", "group", "lead"): allowance}
    )
    with pytest.raises(Rejected, match="collaboration_closed"):
        routing.apply_recommendation(
            "inventory", "lead-attempt", ANSWER["request_id"], principal="lead"
        )
    assert not kernel.messages("inventory") and port.native_count() == 1


def other_port(route):
    def refused(*args, **kwargs):
        pytest.fail("unbound replacement port was contacted")

    return SimpleNamespace(
        route=route, submit_advisory=refused, lookup_advisory_receipt=refused
    )


def test_close_after_kernel_claim_before_port_handoff_never_contacts_native(
    registered, monkeypatch
):
    from c4_native_router import dispatch_advisory, reconcile_advisory

    kernel, aid, allowance, request, route, native_db = registered
    port = NativeFixture(native_db, route, {})
    claim = kernel.claim

    def close_after_claim(attempt, **kwargs):
        result = claim(attempt, **kwargs)
        assert result is not None and result.attempt_id == aid
        kernel.close_collaboration("inventory", "operator", 1)
        return result

    monkeypatch.setattr(kernel, "claim", close_after_claim)
    with pytest.raises(Rejected, match="collaboration_closed"):
        dispatch_advisory(kernel, request, allowance, route, port)
    reopened = Kernel(kernel.store.path, clock=kernel.clock)
    assert reconcile_advisory(reopened, request, route, port) == {aid: "unknown"}
    assert not port.calls and port.native_count() == 0
    assert all(
        event["event"] != "c4_advisory_native_handoff"
        for event in reopened.events("inventory")
    )
