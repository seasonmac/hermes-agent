"""Exercise ownership transfer through real planning, execution, and restart contracts."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from collab_runtime.kernel import Kernel
from collab_runtime.mission import MissionEntry
from collab_runtime.store import Rejected
from collab_runtime.workflow import Workflow


GRANTS = {
    ("mission", "phase", "inventory", "worker", "lead"),
    ("mission", "phase", "inventory", "lead", "worker"),
}


@pytest.fixture
def planned_work(tmp_path):
    kernel = Kernel(tmp_path / "ledger.sqlite")
    planning = MissionEntry(kernel).start(
        "mission",
        "inventory-audit",
        ["lead", "worker"],
        30,
        goal="Check the stock of the local stores.",
        lead="lead",
        binding={
            "id": "lead-slot",
            "harness": "hermes",
            "node": "lead-node",
            "reserve": 3,
        },
    )
    kernel.bind("mission", "worker-slot", "worker", "hermes", "worker-node")
    kernel.claim(planning.attempt_id)
    kernel.accept(planning.attempt_id, "plan-native")
    kernel.finish(
        planning.attempt_id,
        "plan-native",
        "completed",
        result={
            "proposal": {
                "start": "inventory",
                "max_turns": 2,
                "max_budget": 9,
                "nodes": {
                    "inventory": {
                        "action": "run_step",
                        "step": "inventory",
                        "step_revision": 1,
                        "reserve": 5,
                        "on": {"completed": "summary"},
                        "default": "done",
                    },
                    "summary": {
                        "action": "run_step",
                        "step": "summary",
                        "step_revision": 1,
                        "reserve": 4,
                        "on": {},
                        "default": "done",
                    },
                    "done": {"action": "end"},
                },
            },
            "steps": [
                {
                    "id": "inventory",
                    "owner": "worker",
                    "instruction": "Compare the local count with the catalog.",
                },
                {
                    "id": "summary",
                    "owner": "lead",
                    "instruction": "Summarize the verified count.",
                },
            ],
        },
    )
    kernel.verify("mission", planning.step, "operator")
    Workflow(kernel).install_from_planning(
        "mission",
        "phase",
        planning_attempt_id=planning.attempt_id,
        expected_control_version=1,
    )
    return kernel, planning.attempt_id


def handoff(kernel, grants=GRANTS):
    from work_handoff import WorkHandoff

    return WorkHandoff(kernel, grants=grants)


def propose(
    service, transfer="swap-1", *, principal="worker", successor="lead", version=1
):
    return service.propose(
        "mission",
        "phase",
        "inventory",
        transfer,
        principal=principal,
        successor=successor,
        expected_owner_version=version,
    )


def accept(service, offer, *, principal="lead", **changes):
    return service.accept(
        "mission",
        offer["handoff_id"],
        principal=principal,
        confirmation={**offer["confirmation"], **changes},
    )


def test_only_named_successor_can_take_the_exact_pending_work_and_budget(planned_work):
    kernel, planning = planned_work
    service = handoff(kernel)
    with pytest.raises(Rejected, match="unauthorized_handoff"):
        propose(handoff(kernel, grants=()), "without-grant")
    with pytest.raises(Rejected, match="unauthorized_handoff"):
        propose(service, "wrong-author", principal="lead", successor="worker")

    offer = propose(service)
    assert (
        offer["unresolved_work"]["instruction"]
        == "Compare the local count with the catalog."
    )
    assert offer["budget"]["attempt_reserve"] == 5
    assert (offer["budget"]["limit"], offer["budget"]["reserved"]) == (30, 3)
    with pytest.raises(Rejected, match="binding_owner_mismatch"):
        Workflow(kernel).admit("mission", "phase", 1, "lead-slot", {})
    with pytest.raises(Rejected, match="unauthorized_handoff"):
        accept(service, offer, principal="worker")
    for field in ("scope_sha256", "unresolved_work_sha256", "budget_sha256"):
        with pytest.raises(Rejected, match="handoff_confirmation_mismatch"):
            accept(service, offer, **{field: "0" * 64})

    restarted = Kernel(kernel.store.path)
    service = handoff(restarted)
    assert propose(service) == offer
    restarted.set_node_online("mission", "lead-node", False, 1)
    receipt = accept(service, offer)
    assert receipt["owner"] == "lead" and receipt["owner_version"] == 2
    assert restarted.status("mission")["reserved"] == 3
    with pytest.raises(Rejected, match="binding_owner_mismatch"):
        Workflow(restarted).admit("mission", "phase", 1, "worker-slot", {})
    with pytest.raises(Rejected, match="planning_payload_managed"):
        Workflow(restarted).admit(
            "mission", "phase", 1, "lead-slot", {"text": "Scope expansion"}
        )
    with pytest.raises(Rejected, match="node_unavailable"):
        Workflow(restarted).admit("mission", "phase", 1, "lead-slot", {})
    assert restarted.status("mission")["reserved"] == 3
    restarted.set_node_online("mission", "lead-node", True, 2)
    attempt = Workflow(restarted).admit("mission", "phase", 1, "lead-slot", {})
    assert attempt.step == "inventory"
    assert attempt.payload == {
        "text": "Compare the local count with the catalog.",
        "goal": "Check the stock of the local stores.",
        "planning_attempt_id": planning,
        "messages": [],
    }
    assert restarted.status("mission")["reserved"] == 8
    assert restarted.claim(attempt.attempt_id)
    restarted.close_collaboration("mission", "operator", 1)
    assert accept(handoff(Kernel(kernel.store.path)), offer) == receipt
    transfers = [
        event
        for event in restarted.events("mission")
        if event["event"] == "handoff_accepted"
    ]
    assert len(transfers) == 1


@pytest.mark.parametrize("execution", ["pending", "claimed", "running", "unknown"])
def test_existing_attempt_blocks_transfer_and_keeps_original_budget(
    planned_work, execution
):
    kernel, _ = planned_work
    service = handoff(kernel)
    offer = propose(service)
    attempt = Workflow(kernel).admit("mission", "phase", 1, "worker-slot", {})
    if execution != "pending":
        kernel.claim(attempt.attempt_id)
    if execution == "running":
        kernel.accept(attempt.attempt_id, "inventory-native")
    if execution == "unknown":
        kernel.unknown(attempt.attempt_id)
    with pytest.raises(Rejected, match="handoff_attempt_exists"):
        accept(service, offer)
    assert kernel.attempt(attempt.attempt_id).state == execution
    assert kernel.status("mission")["reserved"] == 8
    assert not any(
        event["event"] == "handoff_accepted" for event in kernel.events("mission")
    )


def test_budget_or_control_changes_require_a_new_offer(planned_work):
    kernel, planning = planned_work
    service = handoff(kernel)
    original = propose(service)
    kernel.usage(planning, "plan-cost", 2, complete=True)
    with pytest.raises(Rejected, match="handoff_stale"):
        accept(service, original)
    second = propose(service, "swap-2")
    kernel.control("mission", "pause", 1)
    with pytest.raises(Rejected, match="paused"):
        accept(service, second)
    kernel.control("mission", "resume", 2)
    with pytest.raises(Rejected, match="handoff_stale"):
        accept(service, second)
    third = propose(service, "swap-3")
    kernel.close_collaboration("mission", "operator", 1)
    with pytest.raises(Rejected, match="collaboration_closed"):
        accept(service, third)


def test_handoff_cannot_collapse_an_independence_dependency(planned_work):
    kernel, _ = planned_work
    service = handoff(kernel)
    offer = propose(service)
    kernel.add_dependency("mission", "summary", "inventory")
    with pytest.raises(Rejected, match="handoff_dependency_conflict"):
        accept(service, offer)
    attempt = Workflow(kernel).admit("mission", "phase", 1, "worker-slot", {})
    assert attempt.binding == "worker-slot"


def test_two_concurrent_acceptances_cannot_overwrite_ownership(planned_work):
    kernel, _ = planned_work
    service = handoff(kernel)
    offers = [propose(service, transfer) for transfer in ("swap-a", "swap-b")]
    start = Barrier(2)

    def consume(offer):
        start.wait(timeout=5)
        try:
            return accept(handoff(Kernel(kernel.store.path)), offer)
        except Rejected as error:
            return error.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.map(consume, offers)
    assert sum(isinstance(item, dict) for item in (first, second)) == 1
    assert "handoff_stale" in (first, second)
    next_offer = propose(
        service, "return", principal="lead", successor="worker", version=2
    )
    assert accept(service, next_offer, principal="worker")["owner_version"] == 3
    loser = offers[0] if first == "handoff_stale" else offers[1]
    with pytest.raises(Rejected, match="handoff_stale"):
        accept(service, loser)
