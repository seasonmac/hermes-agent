"""Verify routing uses authenticated Mission ownership and real admission."""

import pytest

from collab_runtime.kernel import Kernel
from collab_runtime.store import Rejected


@pytest.fixture
def mission(tmp_path):
    kernel = Kernel(tmp_path / "ledger.sqlite", clock=lambda: 100)
    kernel.bootstrap("mission", "collaboration", ("lead", "helper"), 10)
    kernel.add_step("mission", "lead-work", "lead")
    kernel.bind("mission", "lead-slot", "lead", "hermes", "lead-node")
    kernel.bind(
        "mission", "router-slot", "helper", "collaboration-router", "helper-node"
    )
    kernel.admit("mission", "lead-work", "lead-attempt", "lead-slot", {}, reserve=2)
    assert kernel.claim("lead-attempt") is not None
    kernel.accept("lead-attempt", "lead-native")
    return kernel


def routing(kernel, *, grant=True, reserve=3):
    from request_routing import RequestRouting, RouterAllowance

    scope = ("mission", "collaboration", "lead")
    allowances = {scope: RouterAllowance("router-slot", reserve)} if grant else {}
    return RequestRouting(kernel, router_allowances=allowances)


def route(service, request="request", **overrides):
    params = {
        "mission": "mission",
        "collaboration_id": "collaboration",
        "source_attempt": "lead-attempt",
        "request_id": request,
        "message_id": request + "-message",
        "principal": "lead",
        "body": "Count only sealed boxes for the handoff.",
    }
    return service.route(**{**params, **overrides})


def apply(service, **overrides):
    return service.apply_recommendation(
        **{
            "mission": "mission",
            "source_attempt": "lead-attempt",
            "request_id": "request",
            "principal": "lead",
            **overrides,
        }
    )


def finish_route(kernel, attempt_id, result):
    assert kernel.claim(attempt_id) is not None
    kernel.accept(attempt_id, "router-native")
    kernel.finish(attempt_id, "router-native", "completed", result=result)
    kernel.usage(attempt_id, "routing-usage", 1, complete=True)


def test_explicit_mention_and_existing_request_owner_are_direct_and_idempotent(mission):
    service = routing(mission)
    direct = route(service, mentioned_member="helper")
    assert direct["state"] == "direct"
    assert direct["recipient"] == "helper"
    restarted = Kernel(mission.store.path, clock=lambda: 100)
    assert route(routing(restarted), mentioned_member="helper") == direct
    followup = route(
        routing(restarted),
        "followup",
        previous_message="request-message",
        body="Include boxes only in aisle 2.",
    )
    assert (followup["state"], followup["recipient"]) == ("direct", "helper")
    assert [item["message"]["body"] for item in restarted.messages("mission")] == [
        "Count only sealed boxes for the handoff.",
        "Include boxes only in aisle 2.",
    ]
    assert len(restarted.status("mission")["attempts"]) == 1
    assert restarted.status("mission")["reserved"] == 2
    with pytest.raises(Rejected, match="id_conflict"):
        route(
            routing(restarted),
            mentioned_member="helper",
            body="Change the original text.",
        )
    with pytest.raises(Rejected, match="unauthorized_routing"):
        route(
            routing(restarted),
            "other-actor",
            principal="helper",
            previous_message="request-message",
        )


def test_unknown_and_unfunded_scope_never_register_router(mission):
    before = mission.status("mission")
    remote = route(routing(mission), mission="unknown")
    unbound = route(routing(mission), collaboration_id="other")
    unfunded = route(routing(mission, grant=False))
    assert remote == unbound == unfunded == {"state": "clarification_required"}
    with pytest.raises(Rejected, match="unknown_recipient"):
        route(routing(mission), mentioned_member="stranger")
    assert mission.status("mission") == before
    assert not mission.messages("mission")


def test_ambiguous_route_reserves_once_and_only_program_admission_creates_a_request(
    mission,
):
    service = routing(mission)
    receipt = route(service)
    assert receipt["state"] == "routing_registered"
    attempt_id = receipt["attempt_id"]
    attempt = mission.attempt(attempt_id)
    assert attempt.payload == {
        "action": "suggest_request_recipient",
        "request_id": "request",
        "body": "Count only sealed boxes for the handoff.",
        "candidate_members": ["helper"],
        "messages": [],
    }
    assert mission.status("mission")["reserved"] == 5
    assert not mission.messages("mission")
    with pytest.raises(Rejected, match="router_result_unavailable"):
        apply(service)
    finish_route(
        mission,
        attempt_id,
        {
            "request_id": "request",
            "recipient": "helper",
            "reason": "Handles inventory.",
        },
    )
    restarted = Kernel(mission.store.path, clock=lambda: 100)
    assert route(routing(restarted)) == receipt
    assert len(restarted.status("mission")["attempts"]) == 2
    assert not restarted.messages("mission")
    with pytest.raises(Rejected, match="unauthorized_routing"):
        apply(routing(restarted), principal="helper")
    with pytest.raises(Rejected, match="router_not_authorized"):
        apply(routing(restarted, grant=False))
    admitted = apply(routing(restarted))
    assert admitted["recipient"] == "helper" and admitted["state"] == "admitted"
    assert apply(routing(restarted)) == admitted
    assert len(restarted.messages("mission")) == 1
    assert restarted.status("mission")["used"] == 1


@pytest.mark.parametrize(
    "recommendation",
    [
        {"request_id": "wrong", "recipient": "helper", "reason": "Unrelated."},
        {"request_id": "request", "recipient": "stranger", "reason": "Outside scope."},
        {"request_id": "request", "recipient": "lead", "reason": "Self assignment."},
    ],
)
def test_router_cannot_retarget_the_bound_request(mission, recommendation):
    service = routing(mission)
    receipt = route(service)
    finish_route(mission, receipt["attempt_id"], recommendation)
    with pytest.raises(Rejected, match="router_recommendation_out_of_scope"):
        apply(service)
    assert not mission.messages("mission")


def test_routing_budget_and_advisory_role_do_not_grant_request_authority(mission):
    before = mission.status("mission")
    with pytest.raises(Rejected, match="budget_exceeded"):
        route(routing(mission, reserve=9))
    assert mission.status("mission") == before
    service = routing(mission)
    attempt_id = route(service)["attempt_id"]
    assert mission.claim(attempt_id) is not None
    mission.accept(attempt_id, "router-native")
    with pytest.raises(Rejected, match="advisory_source"):
        route(
            service,
            "router-command",
            source_attempt=attempt_id,
            principal="helper",
            mentioned_member="lead",
        )
    assert not mission.messages("mission")


def test_deadline_is_rechecked_at_application(mission):
    service = routing(mission)
    receipt = route(service, deadline=101)
    finish_route(
        mission,
        receipt["attempt_id"],
        {"request_id": "request", "recipient": "helper", "reason": "Inventory."},
    )
    restarted = Kernel(mission.store.path, clock=lambda: 101)
    with pytest.raises(Rejected, match="invalid_deadline"):
        apply(routing(restarted))
    assert not restarted.messages("mission")
