"""Exercise opportunity O17 through the local SQLite kernel using scripted turns."""

import argparse
from contextlib import contextmanager
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory


MISSION = "opportunity-review-fixture"
COLLABORATION = "o17-evidence"
PHASE = "o17-review"
LEAD = "opportunity"
REQUEST = "o17-original-request"
REPLY = "o17-evidence-reply"
REQUEST_ID = "o17-source-independence"
RESERVE = 20

SOURCES = [
    {
        "ref": "fixture:community-note@1",
        "lineage": "community-note",
        "observation": "Two contributors describe manually sorting saved links.",
    },
    {
        "ref": "fixture:newsletter-repost@1",
        "lineage": "community-note",
        "observation": "The newsletter quotes the same two reports.",
    },
    {
        "ref": "fixture:pilot-summary@2",
        "lineage": "pilot-summary",
        "observation": "The summary gives first-use counts. Week-four return counts and denominator are absent.",
    },
]
DRAFT = {
    "proposal_id": "O17",
    "version": 1,
    "claim": "People may repeatedly need to sort saved links on a phone.",
    "evidence_refs": [source["ref"] for source in SOURCES],
}
REQUEST_BODY = (
    "  @codex 请核对 O17 的来源独立性。\n"
    "Does the repost count as independent evidence, and do we know week-four reuse?\n"
    "Sources: fixture:community-note@1, fixture:newsletter-repost@1, fixture:pilot-summary@2\n"
)
REPLY_BODY = (
    "  O17 需要补证。\n"
    "The newsletter repeats the community note. The pilot has no week-four denominator.\n"
)


@contextmanager
def expect_rejection(code):
    from collab_runtime.kernel import Rejected

    try:
        yield
    except Rejected as error:
        assert error.code == code, (error.code, code)
    else:
        raise AssertionError(f"Expected rejection {code}")


def start_turn(kernel, attempt):
    from collab_runtime.demo import FixtureAdapter
    from collab_runtime.runner import dispatch

    dispatched = dispatch(kernel, attempt.attempt_id, FixtureAdapter())
    assert dispatched == "running"
    return kernel.attempt(attempt.attempt_id)


def finish_turn(kernel, attempt, amount, **terminal):
    kernel.finish(attempt.attempt_id, attempt.native_id, "completed", **terminal)
    kernel.usage(attempt.attempt_id, "fixture-usage", amount, complete=True)


def install_phase(kernel, workflow):
    kernel.bootstrap(MISSION, COLLABORATION, ("hermes", "codex"), 4 * RESERVE)
    kernel.add_step(MISSION, "planning", "hermes")
    kernel.add_step(MISSION, LEAD, "hermes")
    kernel.bind(MISSION, "H", "hermes", "hermes", "fixture")
    kernel.bind(MISSION, "C", "codex", "codex", "fixture")

    planning = kernel.admit(
        MISSION,
        "planning",
        "plan",
        "H",
        {"text": "Plan the O17 review"},
        reserve=RESERVE,
    )
    planning = start_turn(kernel, planning)
    run_node = {
        "action": "run_step",
        "step": LEAD,
        "step_revision": 1,
        "reserve": RESERVE,
    }
    proposal = {
        "start": "open-review",
        "max_turns": 2,
        "max_budget": 2 * RESERVE,
        "nodes": {
            "open-review": {
                **run_node,
                "on": {"waiting": "continue-review"},
                "default": "stop",
            },
            "continue-review": {
                **run_node,
                "on": {"completed": "stop"},
                "default": "stop",
            },
            "stop": {"action": "end"},
        },
    }
    finish_turn(kernel, planning, 5, result={"proposal": proposal})
    kernel.verify(MISSION, "planning", "operator")
    return workflow.install(MISSION, PHASE, proposal, expected_control_version=1)


def open_review(kernel, workflow, cursor):
    lead = workflow.admit(
        MISSION, PHASE, cursor["version"], "H", {"draft": DRAFT, "sources": SOURCES}
    )
    lead = start_turn(kernel, lead)
    receipt = kernel.request(
        lead.attempt_id, REQUEST, REQUEST_ID, "codex", REQUEST_BODY
    )
    assert receipt["in_reply_to"] == REQUEST
    finish_turn(kernel, lead, 7, wait_for=receipt["in_reply_to"])
    assert kernel.step_state(MISSION, LEAD) == "waiting_event"
    return lead, receipt, workflow.advance(MISSION, PHASE, cursor["version"])


def peer_review(kernel, request_receipt):
    request = kernel.messages(MISSION)[0]["message"]
    peer_step = request_receipt["recipient_step"]["step_id"]
    assert peer_step != LEAD
    peer = kernel.admit(
        MISSION, peer_step, "peer-review", "C", {"sources": SOURCES}, reserve=RESERVE
    )
    assert peer.payload["messages"] == [request]
    peer = start_turn(kernel, peer)
    reply_receipt = kernel.reply(
        peer.attempt_id, REPLY, REQUEST, "needs_evidence", REPLY_BODY
    )
    finish_turn(
        kernel,
        peer,
        11,
        result={
            "status": "needs_evidence",
            "reviewed_proposal": {
                "id": DRAFT["proposal_id"],
                "version": DRAFT["version"],
            },
            "evidence_refs": DRAFT["evidence_refs"],
            "basis": REPLY_BODY,
        },
    )
    assert kernel.step_state(MISSION, peer_step) == "result_pending"
    assert kernel.step_state(MISSION, LEAD) == "ready"
    return peer, reply_receipt


def continue_review(kernel, workflow, cursor, peer):
    # The receipt supplies the generated peer Step ID. This kernel can attach a
    # dependency only while the lead is ready, before its continuation starts.
    kernel.add_dependency(MISSION, LEAD, peer.step)
    delivery = workflow.admit(
        MISSION, PHASE, cursor["version"], "H", {"draft": DRAFT, "sources": SOURCES}
    )
    reply = kernel.messages(MISSION)[1]["message"]
    assert delivery.payload["messages"] == [reply]
    delivery = start_turn(kernel, delivery)
    finish_turn(
        kernel,
        delivery,
        9,
        result={
            **DRAFT,
            "version": 2,
            "assessment": "The repost adds no independent demand evidence.",
            "week_four_reuse": None,
            "recommendation": "hold_for_evidence",
            "next_check": "Find an independent observation and a cohort with a week-four denominator.",
            "review_message_id": reply["message_id"],
        },
    )
    return delivery


def persisted_evidence(kernel, lead, peer, delivery, receipts):
    messages = kernel.messages(MISSION)
    request, reply = (row["message"] for row in messages)
    assert [row["receipt"] for row in messages] == list(receipts)
    assert all(row["receipt"]["status"] == "runtime_recorded" for row in messages)
    assert [receipt["in_reply_to"] for receipt in receipts] == [REQUEST, REPLY]
    assert (request["body"], reply["body"]) == (REQUEST_BODY, REPLY_BODY)
    assert (request["sender_agent_id"], request["recipient_agent_id"]) == (
        "hermes",
        "codex",
    )
    assert (reply["sender_agent_id"], reply["recipient_agent_id"]) == (
        "codex",
        "hermes",
    )
    assert reply["response_status"] == "needs_evidence"
    assert reply["reply_to"] == request["message_id"] == REQUEST
    assert reply["request_id"] == request["request_id"] == REQUEST_ID
    assert reply["sender_step"] == request["recipient_step"]
    assert reply["recipient_step"] == request["sender_step"]
    assert all(
        message["collaboration_id"] == COLLABORATION for message in (request, reply)
    )
    assert all(message["mission_id"] == MISSION for message in (request, reply))
    assert kernel.attempt(peer.attempt_id).payload["messages"] == [request]
    assert kernel.attempt(delivery.attempt_id).payload["messages"] == [reply]
    replayed_request = kernel.request(
        lead.attempt_id, REQUEST, REQUEST_ID, "codex", REQUEST_BODY
    )
    replayed_reply = kernel.reply(
        peer.attempt_id, REPLY, REQUEST, "needs_evidence", REPLY_BODY
    )
    assert (replayed_request, replayed_reply) == receipts
    assert kernel.messages(MISSION) == messages
    return messages


def review_evidence(kernel, lead, peer, delivery):
    events = kernel.events(MISSION)
    results = {
        event["subject"]: event["details"]["result"]
        for event in events
        if event["event"] == "terminal"
    }
    decisions = {
        event["subject"]: event["details"]["principal"]
        for event in events
        if event["event"] == "result_accepted"
    }
    assert decisions == {"planning": "operator"}
    routed = {
        event["subject"]: event["details"]["source_attempt"]
        for event in events
        if event["event"] == "runtime_recorded"
    }
    assert routed == {REQUEST: lead.attempt_id, REPLY: peer.attempt_id}
    dependencies = {
        event["subject"]: event["details"]["required_step"]
        for event in events
        if event["event"] == "dependency_added"
    }
    assert dependencies == {LEAD: peer.step}
    assert results[peer.attempt_id]["status"] == "needs_evidence"
    assert results[delivery.attempt_id]["review_message_id"] == REPLY
    assert results[delivery.attempt_id]["week_four_reuse"] is None
    usage = [
        (event["subject"], event["details"]["amount"])
        for event in events
        if event["event"] == "usage" and event["details"]["complete"]
    ]
    status = kernel.status(MISSION)
    assert [attempt["id"] for attempt in status["attempts"]] == [
        key for key, _ in usage
    ]
    assert usage == [
        ("plan", 5),
        (lead.attempt_id, 7),
        (peer.attempt_id, 11),
        (delivery.attempt_id, 9),
    ]
    assert (
        status["used"] == sum(amount for _, amount in usage) == 32
        and status["reserved"] == 0
    )
    assert kernel.outstanding(MISSION) == []
    original = kernel.attempt(lead.attempt_id).payload
    return {
        "attempts": status["attempts"],
        "message_attempts": routed,
        "accepted_steps": decisions,
        "required_for_acceptance": dependencies,
        "synthetic_usage": {
            "by_attempt": dict(usage),
            "total": status["used"],
            "reserved": status["reserved"],
            "budget": status["budget"],
        },
        "draft": original["draft"],
        "source_snapshots": original["sources"],
        "peer_result": results[peer.attempt_id],
        "lead_result": results[delivery.attempt_id],
    }


def exercise(ledger):
    from collab_runtime.kernel import Kernel
    from collab_runtime.workflow import Workflow

    kernel = Kernel(ledger)
    workflow = Workflow(kernel)
    start = install_phase(kernel, workflow)
    lead, request_receipt, continuation = open_review(kernel, workflow, start)
    assert continuation == {"node": "continue-review", "version": 2}

    kernel = Kernel(ledger)
    workflow = Workflow(kernel)
    recorded_continuation = workflow.advance(MISSION, PHASE, start["version"])
    assert recorded_continuation == continuation
    assert kernel.step_state(MISSION, LEAD) == "waiting_event"
    with expect_rejection("step_not_ready"):
        workflow.admit(MISSION, PHASE, continuation["version"], "H", {})
    assert len(kernel.status(MISSION)["attempts"]) == 2

    peer, reply_receipt = peer_review(kernel, request_receipt)
    delivery = continue_review(kernel, workflow, continuation, peer)
    kernel = Kernel(ledger)
    with expect_rejection("unauthorized"):
        kernel.verify(MISSION, LEAD, "hermes")
    with expect_rejection("dependency_unsatisfied"):
        kernel.verify(MISSION, LEAD, "operator")
    with expect_rejection("phase_outcome_unavailable"):
        Workflow(kernel).advance(MISSION, PHASE, continuation["version"])
    assert (
        kernel.step_state(MISSION, LEAD)
        == kernel.step_state(MISSION, peer.step)
        == "result_pending"
    )

    return {
        "scope": "Disposable SQLite ledger and workflow with scripted roles, fixture sources, and direct trusted-controller calls.",
        "real_model_calls": 0,
        "native_harnesses_exercised": [],
        "mission": MISSION,
        "collaboration": COLLABORATION,
        "phase": continuation,
        "messages": persisted_evidence(
            kernel, lead, peer, delivery, (request_receipt, reply_receipt)
        ),
        "lead_state": kernel.step_state(MISSION, LEAD),
        "peer_state": kernel.step_state(MISSION, peer.step),
        "rejections": {
            "continuation_before_reply": "step_not_ready",
            "self_acceptance": "unauthorized",
            "operator_acceptance_without_accepted_independent_result": "dependency_unsatisfied",
            "phase_advance_before_acceptance": "phase_outcome_unavailable",
        },
        **review_evidence(kernel, lead, peer, delivery),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--runtime", type=Path, required=True, help="Collaboration runtime checkout"
    )
    args = parser.parse_args()
    runtime_src = args.runtime.resolve() / "src"
    if not (runtime_src / "collab_runtime" / "kernel.py").is_file():
        parser.error("--runtime must identify the collaboration runtime checkout")
    sys.path.insert(0, str(runtime_src))
    with TemporaryDirectory(prefix="opportunity-review-") as directory:
        evidence = exercise(Path(directory) / "runtime.sqlite")
    print(json.dumps(evidence, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
