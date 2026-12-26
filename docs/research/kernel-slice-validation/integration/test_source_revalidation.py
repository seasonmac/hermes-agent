"""Exercise source-version fences against a cold-opened collaboration ledger."""

from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from sqlite3 import IntegrityError
from threading import Barrier

import pytest

from collab_runtime.kernel import Kernel
from collab_runtime.store import Rejected
from collab_runtime.workflow import Workflow


def content(value):
    return sha256(value.encode()).hexdigest()


def finish(kernel, attempt, result):
    native_id = attempt.attempt_id + "-native"
    kernel.accept(attempt.attempt_id, native_id)
    kernel.finish(attempt.attempt_id, native_id, "completed", result=result)
    kernel.usage(attempt.attempt_id, native_id + "-usage", 1, complete=True)


@pytest.fixture
def graph(tmp_path):
    kernel = Kernel(tmp_path / "ledger.sqlite")
    for mission in ("mission", "other"):
        kernel.bootstrap(mission, "collaboration", ("analyst", "reviewer"), 40)
        for step, owner in (
            ("source", "analyst"),
            ("history", "reviewer"),
            ("active", "analyst"),
            ("queued", "reviewer"),
            ("ready", "reviewer"),
            ("unrelated", "analyst"),
        ):
            kernel.add_step(mission, step, owner)
        kernel.add_dependency(mission, "history", "source")
        kernel.add_dependency(mission, "active", "history")
        kernel.add_dependency(mission, "queued", "active")
        kernel.add_dependency(mission, "ready", "source")
    for binding, owner in (("analyst-slot", "analyst"), ("reviewer-slot", "reviewer")):
        kernel.bind("mission", binding, owner, "hermes", binding + "-node")

    for step, binding in (("source", "analyst-slot"), ("history", "reviewer-slot")):
        attempt = kernel.admit(
            "mission", step, step + "-attempt", binding, {}, reserve=3
        )
        assert kernel.claim(attempt.attempt_id) is not None
        finish(kernel, attempt, {"accepted": step})
        kernel.verify("mission", step, "operator")
    return kernel


def safeguards(kernel, grants=(("mission", "catalog", "observer"),), reviews=()):
    from source_revalidation import SourceRevalidation

    return SourceRevalidation(kernel, observation_grants=grants, review_grants=reviews)


def install(kernel):
    service = safeguards(kernel)
    service.bind(
        "mission",
        "catalog",
        principal="observer",
        content_sha256=content("original"),
        accepted_attempt="source-attempt",
    )
    return service


def change(service, *, principal="observer", body="changed", event="source-event"):
    return service.observe(
        "mission",
        "catalog",
        event,
        principal=principal,
        expected_version=1,
        content_sha256=content(body),
    )


def test_source_change_fences_pending_and_in_flight_cascade_across_restart(graph):
    service = install(graph)
    active = graph.admit(
        "mission", "active", "active-attempt", "analyst-slot", {}, reserve=3
    )
    assert graph.claim(active.attempt_id) is not None
    graph.unknown(active.attempt_id)
    queued = graph.admit(
        "mission", "queued", "queued-attempt", "reviewer-slot", {}, reserve=4
    )

    receipt = change(service)
    assert receipt["affected_steps"] == [
        "active",
        "history",
        "queued",
        "ready",
        "source",
    ]
    assert receipt["unsubmitted_attempts"] == [queued.attempt_id]

    restarted = Kernel(graph.store.path)
    assert restarted.claim(queued.attempt_id) is None
    assert restarted.status("mission")["reserved"] == 3
    expected_states = {
        "active": "blocked",
        "history": "verified",
        "queued": "blocked",
        "ready": "blocked",
        "source": "verified",
        "unrelated": "ready",
    }
    assert {
        step: restarted.step_state("mission", step) for step in expected_states
    } == expected_states
    assert restarted.step_state("other", "ready") == "ready"
    finish(restarted, active, {"old_input_is_preserved": True})
    assert restarted.status("mission")["used"] == 3
    assert restarted.status("mission")["reserved"] == 0
    assert restarted.step_state("mission", "active") == "result_pending"
    with pytest.raises(IntegrityError, match="source_revalidation_required"):
        restarted.verify("mission", "active", "operator")
    with pytest.raises(Rejected, match="step_not_ready"):
        restarted.admit(
            "mission", "ready", "extra-attempt", "reviewer-slot", {}, reserve=1
        )
    sibling = restarted.admit(
        "mission", "unrelated", "sibling-attempt", "analyst-slot", {}, reserve=1
    )
    assert restarted.claim(sibling.attempt_id) is not None


def test_source_event_replay_is_scoped_and_cannot_change_the_frozen_observation(graph):
    service = install(graph)
    with pytest.raises(Rejected, match="unauthorized_source_observation"):
        change(service, principal="analyst")
    unchanged = change(service, body="original", event="same-content")
    assert unchanged["version"] == 1 and unchanged["affected_steps"] == []
    result = change(service)
    reopened = safeguards(Kernel(graph.store.path))
    assert change(reopened) == result
    with pytest.raises(Rejected, match="id_conflict"):
        change(reopened, body="different")
    with pytest.raises(Rejected, match="revision_conflict"):
        change(reopened, event="stale")
    with pytest.raises(Rejected, match="unauthorized_source_observation"):
        change(safeguards(graph, grants=()))


def test_phase_cannot_advance_from_historical_verification_after_source_change(graph):
    phase = Workflow(graph)
    phase.install(
        "mission",
        "phase",
        {
            "start": "work",
            "max_turns": 1,
            "max_budget": 3,
            "nodes": {
                "work": {
                    "action": "run_step",
                    "step": "ready",
                    "step_revision": 1,
                    "reserve": 3,
                    "on": {},
                    "default": "done",
                },
                "done": {"action": "end"},
            },
        },
        expected_control_version=1,
    )
    attempt = phase.admit("mission", "phase", 1, "reviewer-slot", {})
    assert graph.claim(attempt.attempt_id) is not None
    finish(graph, attempt, {"work": "accepted"})
    graph.verify("mission", "ready", "operator")
    change(install(graph))
    restarted = Kernel(graph.store.path)
    assert restarted.step_state("mission", "ready") == "verified"
    with pytest.raises(IntegrityError, match="source_revalidation_required"):
        Workflow(restarted).advance("mission", "phase", 1)


def test_only_accepted_unchanged_scope_review_releases_the_named_source(graph):
    scope = ("mission", "catalog")
    service = safeguards(
        graph,
        grants=((*scope, "observer"), ("mission", "second", "observer")),
        reviews=((*scope, "delivery-owner"),),
    )
    for source in ("catalog", "second"):
        service.bind(
            "mission",
            source,
            principal="observer",
            content_sha256=content("original"),
            accepted_attempt="source-attempt",
        )
        service.observe(
            "mission",
            source,
            source + "-event",
            principal="observer",
            expected_version=1,
            content_sha256=content("changed"),
        )
    proof_scope = service.review_scope(*scope, principal="delivery-owner")
    assert proof_scope == {
        "source": "catalog",
        "version": 2,
        "content_sha256": content("changed"),
        "affected_results": {
            "active": None,
            "history": "history-attempt",
            "queued": None,
            "ready": None,
            "source": "source-attempt",
        },
    }
    graph.add_step("mission", "independent-recheck", "reviewer")
    review = graph.admit(
        "mission",
        "independent-recheck",
        "review-attempt",
        "reviewer-slot",
        {},
        reserve=3,
    )
    assert graph.claim(review.attempt_id) is not None
    finish(graph, review, {"source_revalidation": proof_scope})
    with pytest.raises(Rejected, match="unauthorized_source_review"):
        service.revalidate(
            *scope,
            principal="observer",
            expected_version=2,
            review_attempt=review.attempt_id,
        )
    with pytest.raises(Rejected, match="unverified_source_attempt"):
        service.revalidate(
            *scope,
            principal="delivery-owner",
            expected_version=2,
            review_attempt=review.attempt_id,
        )
    graph.verify("mission", "independent-recheck", "operator")
    with pytest.raises(Rejected, match="revision_conflict"):
        service.revalidate(
            *scope,
            principal="delivery-owner",
            expected_version=1,
            review_attempt=review.attempt_id,
        )
    result = service.revalidate(
        *scope,
        principal="delivery-owner",
        expected_version=2,
        review_attempt=review.attempt_id,
    )
    assert result["scope"] == proof_scope
    assert (
        service.revalidate(
            *scope,
            principal="delivery-owner",
            expected_version=2,
            review_attempt=review.attempt_id,
        )
        == result
    )
    assert graph.step_state("mission", "ready") == "blocked"
    assert graph.step_state("mission", "history") == "verified"


def test_revalidation_needs_matching_terminal_output_and_resumes_without_reusing_old_attempt(
    graph,
):
    scope = ("mission", "catalog")
    install(graph)
    service = safeguards(graph, reviews=((*scope, "delivery-owner"),))
    active = graph.admit(
        "mission", "active", "active-attempt", "analyst-slot", {}, reserve=3
    )
    assert graph.claim(active.attempt_id) is not None
    graph.unknown(active.attempt_id)
    queued = graph.admit(
        "mission", "queued", "queued-attempt", "reviewer-slot", {}, reserve=4
    )
    change(service)
    with pytest.raises(Rejected, match="source_review_has_inflight_work"):
        service.review_scope(*scope, principal="delivery-owner")
    finish(graph, active, {"useable output": True})
    proof_scope = service.review_scope(*scope, principal="delivery-owner")
    assert proof_scope["affected_results"]["active"] == "active-attempt"
    for step, result in (
        (
            "stale-review",
            {
                **proof_scope,
                "affected_results": {**proof_scope["affected_results"], "active": None},
            },
        ),
        ("valid-review", proof_scope),
    ):
        graph.add_step("mission", step, "reviewer")
        review = graph.admit(
            "mission", step, step + "-attempt", "reviewer-slot", {}, reserve=3
        )
        assert graph.claim(review.attempt_id) is not None
        finish(graph, review, {"source_revalidation": result})
        graph.verify("mission", step, "operator")
    with pytest.raises(Rejected, match="source_review_scope_mismatch"):
        service.revalidate(
            *scope,
            principal="delivery-owner",
            expected_version=2,
            review_attempt="stale-review-attempt",
        )
    service.revalidate(
        *scope,
        principal="delivery-owner",
        expected_version=2,
        review_attempt="valid-review-attempt",
    )
    graph.verify("mission", "active", "operator")
    assert graph.claim(queued.attempt_id) is None
    assert graph.step_state("mission", "queued") == "ready"
    replacement = graph.admit(
        "mission", "queued", "new-attempt", "reviewer-slot", {}, reserve=4
    )
    assert graph.claim(replacement.attempt_id) is not None


def test_claim_race_never_releases_a_claimed_reserve(graph):
    service = install(graph)
    queued = graph.admit(
        "mission", "queued", "queued-attempt", "reviewer-slot", {}, reserve=4
    )
    start = Barrier(2, timeout=5)

    def observe():
        start.wait()
        return change(service)

    def claim():
        peer = Kernel(graph.store.path)
        start.wait()
        return peer.claim(queued.attempt_id)

    with ThreadPoolExecutor(max_workers=2) as pool:
        observation = pool.submit(observe)
        attempted_claim = pool.submit(claim)
        receipt = observation.result(timeout=10)
        claimed = attempted_claim.result(timeout=10)
    assert graph.claim(queued.attempt_id) is None
    if claimed is None:
        assert receipt["unsubmitted_attempts"] == [queued.attempt_id]
        assert graph.attempt(queued.attempt_id).state == "cancelled"
        assert graph.status("mission")["reserved"] == 0
    else:
        assert receipt["unsubmitted_attempts"] == []
        assert graph.attempt(queued.attempt_id).state == "claimed"
        assert graph.status("mission")["reserved"] == 4


def test_reply_retains_inbox_record_without_reopening_held_step(graph):
    service = install(graph)
    active = graph.admit(
        "mission", "active", "active-attempt", "analyst-slot", {}, reserve=3
    )
    assert graph.claim(active.attempt_id) is not None
    graph.accept(active.attempt_id, "active-native")
    receipt = graph.request(
        active.attempt_id,
        "request-message",
        "request",
        "reviewer",
        "Please check the shelf count.",
    )
    graph.finish(
        active.attempt_id, "active-native", "completed", wait_for="request-message"
    )
    peer = graph.admit(
        "mission",
        receipt["recipient_step"]["step_id"],
        "peer-attempt",
        "reviewer-slot",
        {},
        reserve=3,
    )
    assert graph.claim(peer.attempt_id) is not None
    graph.accept(peer.attempt_id, "peer-native")
    change(service)
    graph.reply(
        peer.attempt_id, "reply", "request-message", "answered", "Counted three."
    )
    assert graph.messages("mission")[-1]["message"]["body"] == "Counted three."
    assert graph.step_state("mission", "active") == "blocked"
