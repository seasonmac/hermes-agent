"""Use the original scoped publication on a temporary ledger and simulated channel."""

from dataclasses import asdict, replace
import json

import pytest

from collab_runtime.release_gate import DeliveryRoute
from collab_runtime.store import digest
from test_release_channel_gate import ChannelPort, candidate
from test_store_promotion import observe


class ExitPort(ChannelPort):
    def __init__(self):
        super().__init__()
        self.exit_calls = []
        self.drop_stop_ack = False
        self.reply = None
        self.fee = None
        self.first_observed_at = 205

    def stop_scoped(self, intent):
        self.exit_calls.append(("stop", intent))
        self.reply = {
            **intent,
            "native_stop_id": "provider-stop-1",
            "state": "stopping",
            "observed_at": self.first_observed_at,
        }
        if self.drop_stop_ack:
            raise TimeoutError
        return self.reply.copy()

    def query_stop_scoped(self, intent):
        self.exit_calls.append(("query", intent))
        return {**self.reply, "billing": self.fee} if self.reply else None


@pytest.fixture
def released(candidate):
    from release_channel_gate import deliver_scoped_public

    gate, plan, quote = candidate
    port = ExitPort()
    published = deliver_scoped_public(
        gate, plan, quote, DeliveryRoute(port, "requests", 1), clock=lambda: 120
    )
    assert published["state"] == "succeeded"
    return gate, plan, published, port


def stop(released, *, clock=lambda: 205, authority=None):
    from scoped_public_exit import ExitAuthority, stop_scoped_public

    gate, plan, _, port = released
    if authority is None:
        authority = ExitAuthority(plan.exit_owner, plan.exit_receipt_sha256)
    return stop_scoped_public(
        gate,
        plan.mission,
        plan.candidate_sha256,
        plan.action,
        authority=authority,
        port=port,
        clock=clock,
    )


def tail(port, *, amount=15, at=225, **fields):
    return {
        **{
            key: port.reply[key]
            for key in ("request_id", "resource_id", "delivery_request_id")
        },
        "kind": "resource_tail_final",
        "currency": "USD",
        "amount_minor": amount,
        "receipt_sha256": "e" * 64,
        "state": "final",
        "observed_at": at,
        "coverage_through": at,
        **fields,
    }


def mark_stopped(port, at=207, observed=None):
    port.reply.update(
        state="stopped", stopped_at=at, observed_at=at if observed is None else observed
    )


def test_exact_stop_lost_ack_preserves_hold_then_separate_fee_settlement(released):
    gate, plan, published, port = released
    port.drop_stop_ack = True
    dispatch = stop(released)
    assert dispatch["state"] == "unknown"
    assert dispatch["billing"] == {"state": "pending"}
    assert dispatch["exit_reserve_minor"] == 25
    intent = port.exit_calls[0][1]
    assert intent["resource_id"] == published["receipt"]["native_id"]
    assert intent["public_version"] == published["receipt"]["public_version"]
    assert intent["delivery_request_id"] == published["intent_id"]
    assert intent["delivery_receipt_sha256"] == digest(published["receipt"])
    assert (intent["account"], intent["channel"], intent["operation"]) == (
        plan.account,
        plan.channel,
        "unpublish",
    )

    mark_stopped(port)
    stopped = stop(released, clock=lambda: 210)
    assert stopped["state"] == "stopped" and not stopped["closed"]
    assert stopped["billing"] == {"state": "pending"}
    port.fee = tail(port, at=211, state="pending")
    assert not stop(released, clock=lambda: 215)["closed"]
    port.fee["state"] = "final"
    settled = stop(released, clock=lambda: 220)
    assert settled["state"] == "stopped" and settled["closed"] is True
    assert settled["billing"]["amount_minor"] == 15
    assert settled["request_id"] == dispatch["request_id"]
    assert stop(released, clock=lambda: 310) == settled
    assert [case for case, _ in port.exit_calls] == ["stop", "query", "query", "query"]
    assert all(called_intent == intent for _, called_intent in port.exit_calls)
    with gate.kernel.store.transaction(write=False) as db:
        assert (
            db.execute("SELECT COUNT(*) FROM release_channel_exits").fetchone()[0] == 1
        )


def test_wrong_exit_authority_route_or_deadline_do_not_call_channel(released):
    from scoped_public_exit import ExitAuthority

    _, plan, _, port = released
    for auth in (
        ExitAuthority(plan.operator, plan.exit_receipt_sha256),
        ExitAuthority(plan.exit_owner, plan.business_receipt_sha256),
    ):
        assert stop(released, authority=auth)["reason"] == "channel_exit_unauthorized"
    port.route_sha256 = "f" * 64
    assert stop(released)["reason"] == "channel_exit_route_unavailable"
    port.route_sha256 = "1" * 64
    assert stop(released, clock=lambda: 300)["reason"] == "channel_exit_window_closed"
    assert port.exit_calls == []


def test_wrong_resource_and_fee_cannot_close_exit_then_deadline_preserves_state(
    released,
):
    *_, port = released
    assert stop(released)["state"] == "stopping"
    correct = port.reply.copy()
    port.reply.update(resource_id="some-other-object", state="stopped")
    mismatch = stop(released, clock=lambda: 220)
    assert mismatch["state"] == "stopping" and not mismatch["closed"]
    port.reply = correct
    mark_stopped(port, at=221)
    port.fee = tail(port, amount=25, currency="EUR")
    assert stop(released, clock=lambda: 230)["billing"] == {"state": "pending"}
    actual = stop(released, clock=lambda: 300)
    assert actual["state"] == "stopped" and not actual["closed"]
    assert actual["reason"] == "channel_exit_window_closed"
    assert actual["exit_reserve_minor"] == 25
    assert [case for case, _ in port.exit_calls] == ["stop", "query", "query"]


def test_confirmed_overage_is_retained_without_claiming_financial_closure(released):
    *_, port = released
    assert stop(released)["state"] == "stopping"
    mark_stopped(port, at=221)
    port.fee = tail(port, amount=26)
    overage = stop(released, clock=lambda: 230)
    assert overage["billing"]["state"] == "exceeds_reserve"
    assert overage["billing"]["amount_minor"] == 26 and not overage["closed"]


def promotion(candidate, released):
    gate, plan, published, _ = released
    _, _, quote = candidate
    observe(gate, "independent-access", "reviewer", published["receipt"])
    plan = replace(
        plan,
        action="promote",
        channel="test-feed",
        availability_attempt="independent-access",
        publication_receipt_sha256=digest(published["receipt"]),
        business_receipt_sha256="9" * 64,
        exit_receipt_sha256="8" * 64,
    )
    return plan, replace(quote, plan_sha256=digest(asdict(plan)))


def test_legacy_terminal_occurrence_remains_read_only_and_exitable_but_cannot_promote(released, candidate):
    from collab_runtime.store import canonical
    from release_channel_gate import deliver_scoped_public

    gate, listing, published, publisher = released
    _, _, listing_quote = candidate
    original = dict(published["receipt"])
    del original["occurred_at"]
    legacy = canonical(original)
    with gate.kernel.store.transaction() as db:
        db.execute("UPDATE release_intents SET receipt=? WHERE id=?", (legacy, published["intent_id"]))
        db.execute("DELETE FROM journal WHERE subject=? AND event='scoped_channel_handoff'", (published["intent_id"],))
    replay = deliver_scoped_public(
        gate, listing, listing_quote, DeliveryRoute(publisher, "requests", 1), clock=lambda: 170
    )
    assert replay == {
        "state": "unknown", "intent_id": published["intent_id"],
        "reason": "historical_channel_occurrence_unverified",
    }
    listing_state = gate, listing, dict(published, receipt=original), publisher
    plan, quote = promotion(candidate, listing_state)
    promoter = ExitPort()
    refused = deliver_scoped_public(
        gate, plan, quote, DeliveryRoute(promoter, "requests", 1), clock=lambda: 180
    )
    assert refused["reason"] == "channel_publication_occurrence_unverified"
    assert not promoter.calls
    assert stop(listing_state, clock=lambda: 205)["state"] == "stopping"
    assert publisher.exit_calls[0][1]["delivery_receipt_sha256"] == digest(original)
    assert [call[0] for call in publisher.calls] == ["submit"]
    with gate.kernel.store.transaction(write=False) as db:
        assert db.execute("SELECT receipt FROM release_intents WHERE id=?", (published["intent_id"],)).fetchone()[0] == legacy


def test_unverified_promotion_occurrence_keeps_exit_responsibility_without_stop(released, candidate):
    from release_channel_gate import deliver_scoped_public

    gate, _, _, publisher = released
    plan, quote = promotion(candidate, released)
    promoter = ExitPort()
    promoter.first_occurred_at = 181
    route = DeliveryRoute(promoter, "requests", 1)
    pending = deliver_scoped_public(gate, plan, quote, route, clock=lambda: 180)
    assert pending["state"] == "unknown"
    assert stop(released)["reason"] == "promotion_stop_required"
    assert stop((gate, plan, pending, promoter))["reason"] == "confirmed_scoped_publication_required"
    assert not promoter.exit_calls and not publisher.exit_calls
    promoter.submit_receipt.update(occurred_at=208)
    settled = deliver_scoped_public(gate, plan, quote, route, clock=lambda: 209)
    assert settled["state"] == "succeeded" and settled["intent_id"] == pending["intent_id"]
    promoter.first_observed_at = 210
    assert stop((gate, plan, settled, promoter), clock=lambda: 210)["state"] == "stopping"
    assert [call[0] for call in promoter.calls] == ["submit", "query"]


def test_legacy_no_resource_without_verified_occurrence_cannot_clear_listing_exit(released, candidate):
    from collab_runtime.store import canonical
    from release_channel_gate import deliver_scoped_public

    gate, _, _, publisher = released
    plan, quote = promotion(candidate, released)

    class NoResource(ExitPort):
        def submit_scoped(self, *args):
            return dict(super().submit_scoped(*args), state="failed", resource_created=False)

    promoter = NoResource()
    promoter.first_occurred_at = 180
    route = DeliveryRoute(promoter, "requests", 1)
    failed = deliver_scoped_public(gate, plan, quote, route, clock=lambda: 180)
    assert failed["state"] == "failed"
    untimed = {key: value for key, value in failed["receipt"].items() if key != "occurred_at"}
    legacy = canonical(untimed)
    with gate.kernel.store.transaction() as db:
        db.execute("UPDATE release_intents SET receipt=? WHERE id=?", (legacy, failed["intent_id"]))
        db.execute("DELETE FROM journal WHERE subject=? AND event='scoped_channel_handoff'", (failed["intent_id"],))
    assert stop(released)["reason"] == "promotion_stop_required"
    assert not publisher.exit_calls and not promoter.exit_calls
    with gate.kernel.store.transaction(write=False) as db:
        assert db.execute("SELECT receipt FROM release_intents WHERE id=?", (failed["intent_id"],)).fetchone()[0] == legacy


def test_publication_exit_prevents_starting_promotion(released, candidate):
    from release_channel_gate import deliver_scoped_public

    gate, _, _, _ = released
    plan, quote = promotion(candidate, released)
    assert stop(released, clock=lambda: 180)["state"] == "unknown"
    promoter = ExitPort()
    actual = deliver_scoped_public(
        gate, plan, quote, DeliveryRoute(promoter, "requests", 1), clock=lambda: 190
    )
    assert actual == {"state": "blocked", "reason": "publication_exit_started"}
    assert promoter.calls == []


def test_publication_exit_fences_promotion_racing_at_the_native_handoff(
    released, candidate, monkeypatch
):
    from release_channel_gate import deliver_scoped_public

    gate, _, _, _ = released
    plan, quote = promotion(candidate, released)
    original = gate.deliver

    def racing_deliver(*args, **kwargs):
        stop(released, clock=lambda: 180)
        return original(*args, **kwargs)

    monkeypatch.setattr(gate, "deliver", racing_deliver)
    promoter = ExitPort()
    result = deliver_scoped_public(
        gate, plan, quote, DeliveryRoute(promoter, "requests", 1), clock=lambda: 190
    )
    assert (result["state"], result["reason"]) == (
        "unknown",
        "scoped_promotion_handoff_blocked",
    )
    monkeypatch.setattr(gate, "deliver", original)
    cold_result = deliver_scoped_public(
        gate, plan, quote, DeliveryRoute(promoter, "requests", 1), clock=lambda: 195
    )
    assert cold_result == {key: result[key] for key in ("state", "intent_id", "reason")}
    assert promoter.calls == []


def test_handed_off_promotion_is_stopped_before_original_listing_is_withdrawn(
    released, candidate
):
    from release_channel_gate import deliver_scoped_public

    gate, _, _, publisher = released
    plan, quote = promotion(candidate, released)

    class InterleavedPromotion(ExitPort):
        def submit_scoped(self, intent, bundle, commitment):
            self.exit_before_visible = stop(released, clock=lambda: 185)
            return super().submit_scoped(intent, bundle, commitment)

    promoter = InterleavedPromotion()
    promoter.first_occurred_at = 180
    published = deliver_scoped_public(
        gate, plan, quote, DeliveryRoute(promoter, "requests", 1), clock=lambda: 180
    )
    assert published["state"] == "succeeded"
    assert promoter.exit_before_visible == {
        "state": "blocked",
        "reason": "promotion_stop_required",
    }
    assert not publisher.exit_calls
    assert stop((gate, plan, published, promoter))["state"] == "stopping"
    mark_stopped(promoter)
    assert (
        stop((gate, plan, published, promoter), clock=lambda: 210)["state"] == "stopped"
    )
    publisher.first_observed_at = 211
    assert stop(released, clock=lambda: 211)["state"] == "stopping"
    assert publisher.exit_calls[0][0] == "stop"


def test_provider_stop_fact_cannot_predate_the_first_handoff(released):
    *_, port = released
    port.drop_stop_ack = True
    assert stop(released)["state"] == "unknown"
    mark_stopped(port, at=121)
    port.fee = tail(port, amount=0, at=122)
    actual = stop(released, clock=lambda: 215)
    assert actual["state"] == "unknown" and not actual["closed"]


def test_future_stop_replay_stays_unknown_after_reopening_the_ledger(released):
    from collab_runtime.kernel import Kernel
    from collab_runtime.release_gate import ReleaseGate

    gate, plan, published, port = released
    port.drop_stop_ack = True
    assert stop(released)["state"] == "unknown"
    mark_stopped(port, at=210, observed=225)
    assert stop(released, clock=lambda: 215)["state"] == "unknown"

    reopened = ReleaseGate(Kernel(gate.kernel.store.path)), plan, published, port
    assert stop(reopened, clock=lambda: 226)["state"] == "unknown"

    mark_stopped(port, at=210, observed=227)
    confirmed = stop(reopened, clock=lambda: 228)
    assert confirmed["state"] == "stopped" and confirmed["stopped_at"] == 210
    assert confirmed["billing"] == {"state": "pending"}


def test_future_tail_replay_cannot_settle_a_verified_stop(released):
    *_, port = released
    assert stop(released)["state"] == "stopping"
    mark_stopped(port, at=207, observed=210)
    port.fee = tail(port, at=225)
    first = stop(released, clock=lambda: 215)
    assert first["state"] == "stopped"
    assert first["billing"] == {"state": "pending"} and not first["closed"]

    mark_stopped(port, at=207, observed=226)
    replayed = stop(released, clock=lambda: 227)
    assert replayed["stopped_at"] == 207
    assert replayed["billing"] == {"state": "pending"} and not replayed["closed"]

    port.fee = tail(port, at=228, receipt_sha256="d" * 64)
    confirmed = stop(released, clock=lambda: 230)
    assert confirmed["closed"] and confirmed["billing"]["amount_minor"] == 15


def test_query_cap_persists_across_controller_restart_without_settling_action_fee(
    released,
):
    from collab_runtime.kernel import Kernel
    from collab_runtime.release_gate import ReleaseGate

    gate, plan, published, port = released
    assert stop(released)["state"] == "stopping"
    mark_stopped(port)
    port.fee = tail(port, amount=0, kind="stop_action_fee")
    for _ in range(plan.exit_query_cap - 1):
        pending = stop(released, clock=lambda: 230)
        assert pending["state"] == "stopped" and not pending["closed"]
    reopened = ReleaseGate(Kernel(gate.kernel.store.path))
    same_resource = reopened, plan, published, port
    port.fee = tail(port, amount=12, coverage_through=206)
    assert not stop(same_resource, clock=lambda: 231)["closed"]
    port.fee = tail(port, amount=12)
    blocked = stop(same_resource, clock=lambda: 232)
    assert (
        blocked["reason"] == "channel_exit_query_cap_reached" and not blocked["closed"]
    )
    assert [kind for kind, _ in port.exit_calls] == ["stop"] + [
        "query"
    ] * plan.exit_query_cap


def test_later_query_time_does_not_change_the_authoritative_stop_time(released):
    *_, port = released
    assert stop(released)["state"] == "stopping"
    mark_stopped(port, at=207, observed=240)
    port.fee = tail(port, at=220)
    result = stop(released, clock=lambda: 245)
    assert result["closed"] and result["stopped_at"] == 207
    assert result["billing"]["coverage_through"] == 220


def test_already_claimed_older_poll_cannot_hide_conflicting_stop_time(
    released, monkeypatch
):
    *_, port = released
    assert stop(released)["state"] == "stopping"
    original = port.query_stop_scoped
    newer_results = []

    def interleaved(intent):
        port.exit_calls.append(("query", intent))
        contradictory = {
            **port.reply,
            "state": "stopped",
            "stopped_at": 209,
            "observed_at": 225,
        }
        with monkeypatch.context() as inner:
            inner.setattr(port, "query_stop_scoped", original)
            mark_stopped(port, at=207, observed=230)
            port.fee = tail(port, at=220)
            newer_results.append(stop(released, clock=lambda: 245))
        return contradictory

    monkeypatch.setattr(port, "query_stop_scoped", interleaved)
    result = stop(released, clock=lambda: 245)
    assert newer_results[0]["closed"]
    assert result["stop_disputed"] and not result["closed"]
    assert result["stopped_at"] == 207 and result["billing"]["coverage_through"] == 220


def test_failed_promotion_with_a_known_resource_can_be_stopped(released, candidate):
    from release_channel_gate import deliver_scoped_public

    gate, _, _, publisher = released
    plan, quote = promotion(candidate, released)

    class PartialFailure(ExitPort):
        def submit_scoped(self, intent, bundle, commitment):
            reply = super().submit_scoped(intent, bundle, commitment)
            reply.update(state="failed", resource_created=True)
            return reply

    port = PartialFailure()
    port.first_occurred_at = 180
    failed = deliver_scoped_public(
        gate, plan, quote, DeliveryRoute(port, "requests", 1), clock=lambda: 180
    )
    assert failed["state"] == "failed"
    assert stop(released, clock=lambda: 201)["reason"] == "promotion_stop_required"
    assert publisher.exit_calls == []
    assert stop((gate, plan, failed, port))["state"] == "stopping"
    assert port.exit_calls[0][1]["resource_id"] == failed["receipt"]["native_id"]
    mark_stopped(port)
    assert stop((gate, plan, failed, port), clock=lambda: 210)["state"] == "stopped"
    publisher.first_observed_at = 215
    assert stop(released, clock=lambda: 215)["state"] == "stopping"


def test_no_resource_commit_blocks_an_interleaved_promotion_query(
    released, candidate, monkeypatch
):
    from release_channel_gate import _ScopedAdapter, deliver_scoped_public

    gate, _, _, publisher = released
    plan, quote = promotion(candidate, released)
    promoter = ExitPort()
    promoter.drop_ack = True
    promoter.first_occurred_at = 180
    route = DeliveryRoute(promoter, "requests", 1)

    def deliver(at):
        return deliver_scoped_public(gate, plan, quote, route, clock=lambda: at)

    initial = deliver(180)
    assert initial["state"] == "unknown"
    promoter.submit_receipt.update(state="failed", resource_created=False)
    observe_receipt = _ScopedAdapter.observe_receipt
    competing = []

    def interleave(self, intent, receipt):
        result = observe_receipt(self, intent, receipt)
        if receipt.get("resource_created") is False:
            promoter.submit_receipt.update(state="submitted", resource_created=True)
            competing.append(deliver(206))
            assert stop(released, clock=lambda: 206)["reason"] == "promotion_stop_required"
        return result

    monkeypatch.setattr(_ScopedAdapter, "observe_receipt", interleave)
    original = deliver(205)
    assert original["state"] == "failed" and original["receipt"]["resource_created"] is False
    assert competing == [{
        "state": "unknown", "intent_id": original["intent_id"], "reason": "channel_request_busy",
    }]
    assert publisher.exit_calls == []
    assert [call[0] for call in promoter.calls] == ["submit", "query"]
    assert deliver(207) == original
    publisher.first_observed_at = 208
    assert stop(released, clock=lambda: 208)["state"] == "stopping"


def test_historical_no_resource_receipt_with_creation_witness_cannot_clear_promotion(
    released, candidate
):
    from collab_runtime.kernel import Kernel
    from collab_runtime.release_gate import ReleaseGate
    from collab_runtime.store import record
    from release_channel_gate import deliver_scoped_public

    gate, _, _, publisher = released
    plan, quote = promotion(candidate, released)

    class NoResource(ExitPort):
        def submit_scoped(self, *args):
            return dict(super().submit_scoped(*args), state="failed", resource_created=False)

    promoter = NoResource()
    promoter.first_occurred_at = 180
    route = DeliveryRoute(promoter, "requests", 1)
    failed = deliver_scoped_public(gate, plan, quote, route, clock=lambda: 180)
    original = failed["receipt"]
    created = dict(original, state="submitted", resource_created=True)
    with gate.kernel.store.transaction() as db:
        record(
            db, plan.mission, "scoped_channel_bound_receipt", failed["intent_id"],
            receipt=created, receipt_sha256=digest(created),
        )
        (raw,) = db.execute("SELECT receipt FROM release_intents WHERE id=?", (failed["intent_id"],)).fetchone()

    gate = ReleaseGate(Kernel(gate.kernel.store.path))
    replay = deliver_scoped_public(gate, plan, quote, route, clock=lambda: 201)
    publication_exit = stop((gate, *released[1:]), clock=lambda: 205)
    assert replay == {
        "state": "unknown", "intent_id": failed["intent_id"], "reason": "channel_resource_creation_conflict",
    }
    assert publication_exit["reason"] == "promotion_stop_required"
    assert [call[0] for call in promoter.calls] == ["submit"]
    assert publisher.exit_calls == []
    with gate.kernel.store.transaction(write=False) as db:
        assert db.execute("SELECT receipt FROM release_intents WHERE id=?", (failed["intent_id"],)).fetchone()[0] == raw


@pytest.mark.parametrize("terminal_state", ["succeeded", "failed"])
def test_unversioned_resource_receipt_preserves_charge_and_can_be_queried(
    candidate, terminal_state
):
    from collab_runtime.kernel import Kernel
    from collab_runtime.release_gate import ReleaseGate
    from release_channel_gate import deliver_scoped_public

    class LateVersion(ExitPort):
        def submit_scoped(self, intent, bundle, commitment):
            reply = super().submit_scoped(intent, bundle, commitment)
            reply.update(
                state=terminal_state,
                resource_created=True,
                billing={"amount_minor": 65, "currency": "USD", "receipt_sha256": "f" * 64},
            )
            del reply["public_version"]
            return reply.copy()

    gate, plan, quote = candidate
    port = LateVersion()
    route = DeliveryRoute(port, "requests", 1)
    first = deliver_scoped_public(gate, plan, quote, route, clock=lambda: 120)
    assert first["state"] == "unknown"
    assert (
        stop((gate, plan, first, port))["reason"]
        == "confirmed_scoped_publication_required"
    )

    gate = ReleaseGate(Kernel(gate.kernel.store.path))
    assert deliver_scoped_public(gate, plan, quote, route, clock=lambda: 201) == first
    assert (
        deliver_scoped_public(gate, plan, quote, route, clock=lambda: 300)["reason"]
        == "channel_exit_window_closed"
    )
    original_receipt = port.submit_receipt.copy()
    port.submit_receipt.update(state="failed", resource_created=False)
    assert deliver_scoped_public(gate, plan, quote, route, clock=lambda: 202) == first
    port.submit_receipt.update(original_receipt)
    port.submit_receipt.update(native_id="other-resource", public_version="wrong")
    assert deliver_scoped_public(gate, plan, quote, route, clock=lambda: 203) == first
    port.submit_receipt.update(native_id="public-release", public_version="original-v1")
    del port.submit_receipt["billing"]
    received = deliver_scoped_public(gate, plan, quote, route, clock=lambda: 204)
    assert received["state"] == terminal_state
    assert received["intent_id"] == first["intent_id"]
    assert [call[0] for call in port.calls] == ["submit", "query", "query", "query", "query"]
    assert all(call[1]["request_id"] == first["intent_id"] for call in port.calls)

    with gate.kernel.store.transaction(write=False) as db:
        rows = db.execute(
            "SELECT details FROM journal WHERE mission=? AND subject=? "
            "AND event='scoped_channel_incomplete_receipt' ORDER BY seq",
            (plan.mission, first["intent_id"]),
        ).fetchall()
    preserved, contradictory = [json.loads(row[0]) for row in rows]
    assert preserved["receipt"] == original_receipt
    assert contradictory["receipt"] == dict(original_receipt, state="failed", resource_created=False)
    assert stop((gate, plan, received, port))["state"] == "stopping"


def test_unversioned_pending_can_settle_as_explicit_no_resource_failure(candidate):
    from release_channel_gate import deliver_scoped_public

    class Pending(ExitPort):
        def submit_scoped(self, *args):
            reply = super().submit_scoped(*args)
            reply["state"] = "submitted"
            del reply["public_version"]
            return reply.copy()

    gate, plan, quote = candidate
    port = Pending()
    route = DeliveryRoute(port, "requests", 1)
    first = deliver_scoped_public(gate, plan, quote, route, clock=lambda: 120)
    assert first["state"] == "submitted"
    port.submit_receipt.update(state="failed", resource_created=False)
    failed = deliver_scoped_public(gate, plan, quote, route, clock=lambda: 205)
    assert failed["state"] == "failed"
    assert failed["receipt"]["resource_created"] is False
    assert failed["intent_id"] == first["intent_id"]
    assert [call[0] for call in port.calls] == ["submit", "query"]
