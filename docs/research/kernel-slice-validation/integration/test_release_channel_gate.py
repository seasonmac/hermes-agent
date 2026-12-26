"""Exercise scoped release with the SQLite release gate and an isolated route."""

from dataclasses import asdict, replace
from hashlib import sha256
from io import BytesIO
import json
from zipfile import ZipFile

import pytest

from collab_runtime.release_gate import DeliveryRoute
from collab_runtime.store import digest
from test_store_promotion import Port, observe, setup


class ChannelPort:
    def __init__(self, route_sha256="1" * 64):
        self.route_sha256 = route_sha256
        self.first_occurred_at = 120
        self.calls = []
        self.drop_ack = False
        self.submit_receipt = None

    def submit_scoped(self, intent, bundle, commitment):
        assert sha256(bundle).hexdigest() == intent["candidate_sha256"]
        self.calls.append(("submit", intent, commitment))
        self.submit_receipt = {
            **intent,
            "native_id": "public-release",
            "state": "succeeded",
            "public_version": "local-fixture-v1",
            "occurred_at": self.first_occurred_at,
            "channel_commitment_sha256": commitment["commitment_sha256"],
        }
        if self.drop_ack:
            raise TimeoutError
        return self.submit_receipt

    def query_scoped(self, intent, commitment):
        self.calls.append(("query", intent, commitment))
        return self.submit_receipt


@pytest.fixture
def candidate(tmp_path):
    from release_channel_gate import ChannelPlan, ChannelQuote

    gate, pin = setup(tmp_path)
    with gate.kernel.store.transaction(write=False) as db:
        bundle = db.execute(
            "SELECT bundle FROM release_candidates WHERE sha256=?", (pin,)
        ).fetchone()[0]
    with ZipFile(BytesIO(bundle)) as archive:
        notes, announcement = (
            sha256(archive.read(name)).hexdigest()
            for name in ("release-notes.md", "announcement.md")
        )
    plan = ChannelPlan(
        mission="mission",
        candidate_sha256=pin,
        review_attempt="private-acceptance",
        action="publish",
        operator="test-operator",
        account="test-account",
        channel="test-store",
        scope="approved-preview",
        business_receipt_sha256="a" * 64,
        exit_receipt_sha256="b" * 64,
        release_notes_sha256=notes,
        announcement_sha256=announcement,
        currency="USD",
        total_minor=100,
        business_minor=60,
        exit_minor=30,
        valid_from=100,
        business_until=200,
        exit_until=300,
        exit_owner="exit-operator",
        exit_query_cap=4,
    )
    quote = ChannelQuote(
        plan_sha256=digest(asdict(plan)),
        receipt_sha256="c" * 64,
        currency="USD",
        business_ceiling_minor=50,
        exit_ceiling_minor=25,
        offline_protection="provider_cap",
        protection_receipt_sha256="d" * 64,
        route_sha256="1" * 64,
        provider_cap_minor=90,
    )
    return gate, plan, quote


@pytest.mark.parametrize("reported", [None, 119, 121, True])
def test_invalid_provider_occurrence_preserves_bound_resource_and_cost_until_original_query(candidate, reported):
    from release_channel_gate import deliver_scoped_public

    class UntimedPort(ChannelPort):
        def submit_scoped(self, *args):
            receipt = super().submit_scoped(*args)
            if reported is None:
                del receipt["occurred_at"]
            else:
                receipt["occurred_at"] = reported
            receipt["billing"] = {"currency": "USD", "amount_minor": 65, "receipt_sha256": "7" * 64}
            return receipt

    gate, plan, quote = candidate
    port = UntimedPort()
    route = DeliveryRoute(port, "requests", 1)

    def deliver(at):
        return deliver_scoped_public(gate, plan, quote, route, clock=lambda: at)

    initial = deliver(120)
    assert initial["state"] == "unknown"
    receipt = port.submit_receipt.copy()
    assert deliver(130)["state"] == "unknown"
    with gate.kernel.store.transaction(write=False) as db:
        journal = db.execute(
            "SELECT details FROM journal WHERE subject=? AND event='scoped_channel_incomplete_receipt'",
            (initial["intent_id"],),
        ).fetchall()
        assert len(journal) == 1
        observed = json.loads(journal[0][0])
        assert observed["receipt"] == receipt
        assert observed["receipt_sha256"] == digest(receipt)
        assert observed["reason"] == "channel_receipt_occurrence_invalid"
    port.submit_receipt.update(occurred_at=205)
    final = deliver(220)
    assert final["state"] == "succeeded"
    assert final["receipt"]["occurred_at"] == 205 > plan.business_until
    assert final["intent_id"] == initial["intent_id"]
    assert deliver(400) == final
    assert [sample[0] for sample in port.calls] == ["submit", "query", "query"]


def test_occurrence_is_checked_at_receipt_arrival_before_sqlite_lock_wait(candidate, monkeypatch):
    from contextlib import contextmanager
    from release_channel_gate import deliver_scoped_public

    gate, plan, quote = candidate
    now, queued = 120, False
    original = gate.kernel.store.transaction

    class FutureAtArrival(ChannelPort):
        def submit_scoped(self, *args):
            nonlocal queued
            self.first_occurred_at = 125
            receipt = super().submit_scoped(*args)
            queued = True
            return receipt

    @contextmanager
    def delayed(*args, **kwargs):
        nonlocal now, queued
        with original(*args, **kwargs) as db:
            if queued:
                now, queued = 130, False
            yield db

    monkeypatch.setattr(gate.kernel.store, "transaction", delayed)
    port = FutureAtArrival()
    result = deliver_scoped_public(
        gate, plan, quote, DeliveryRoute(port, "requests", 1), clock=lambda: now
    )
    assert result["state"] == "unknown" and now == 130
    with original(write=False) as db:
        (event,) = db.execute(
            "SELECT details FROM journal WHERE subject=? AND event='scoped_channel_incomplete_receipt'",
            (result["intent_id"],),
        ).fetchone()
    assert json.loads(event)["observed_at"] == 120


def test_submitted_creation_and_charge_cannot_be_erased_by_absence(candidate):
    from release_channel_gate import deliver_scoped_public

    class CreatedPort(ChannelPort):
        def submit_scoped(self, *args):
            receipt = super().submit_scoped(*args)
            receipt.update(
                state="submitted",
                resource_created=True,
                billing={"amount_minor": 65, "currency": "USD", "receipt_sha256": "f" * 64},
            )
            del receipt["public_version"]
            return receipt.copy()

    gate, plan, quote = candidate
    port = CreatedPort()
    route = DeliveryRoute(port, "requests", 1)
    first = deliver_scoped_public(gate, plan, quote, route, clock=lambda: 120)
    original = port.submit_receipt.copy()
    port.submit_receipt.update(state="failed", resource_created=False)
    del port.submit_receipt["billing"]
    declined = deliver_scoped_public(gate, plan, quote, route, clock=lambda: 205)
    assert first["state"] == declined["state"] == "unknown"
    assert [call[0] for call in port.calls] == ["submit", "query"]
    with gate.kernel.store.transaction(write=False) as db:
        retained = db.execute(
            "SELECT details FROM journal WHERE subject=? AND event='scoped_channel_incomplete_receipt' ORDER BY seq",
            (first["intent_id"],),
        ).fetchall()
    assert [json.loads(row[0])["receipt"] for row in retained] == [original, port.submit_receipt]


@pytest.mark.parametrize("first_is_complete", [True, False])
def test_concurrent_scoped_responses_cannot_attach_different_native_objects(
    candidate, monkeypatch, first_is_complete
):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from release_channel_gate import _ScopedAdapter, deliver_scoped_public

    gate, plan, quote = candidate
    first_seen, second_seen = Event(), Event()

    class CompetingPort(ChannelPort):
        def query_scoped(self, intent, commitment):
            response = dict(super().query_scoped(intent, commitment), resource_created=True)
            first_query = len(self.calls) == 2
            if first_query == first_is_complete:
                return dict(response, native_id="complete-object")
            del response["public_version"]
            return dict(response, native_id="incomplete-object")

    port = CompetingPort()
    port.drop_ack = True
    route = DeliveryRoute(port, "requests", 1)

    def deliver(at):
        return deliver_scoped_public(gate, plan, quote, route, clock=lambda: at)

    initial = deliver(120)
    assert initial["state"] == "unknown"
    observe = _ScopedAdapter.observe_receipt
    first_native_id = "complete-object" if first_is_complete else "incomplete-object"

    def overlap(self, intent, receipt):
        result = observe(self, intent, receipt)
        if receipt["native_id"] == first_native_id:
            first_seen.set()
            assert second_seen.wait(10)
        return result

    monkeypatch.setattr(_ScopedAdapter, "observe_receipt", overlap)
    with ThreadPoolExecutor(max_workers=1) as executor:
        original = executor.submit(deliver, 201)
        try:
            assert first_seen.wait(10)
            competing = deliver(202)
        finally:
            second_seen.set()
        first = original.result(10)

    assert competing == {
        "state": "unknown", "intent_id": initial["intent_id"], "reason": "channel_request_busy",
    }
    assert [call[0] for call in port.calls] == ["submit", "query"]
    assert first["state"] == ("succeeded" if first_is_complete else "unknown")
    assert deliver(203) == first
    assert [call[0] for call in port.calls] == (
        ["submit", "query"] if first_is_complete else ["submit", "query", "query"]
    )
    with gate.kernel.store.transaction(write=False) as db:
        seen = {
            row[0] for row in db.execute(
                "SELECT json_extract(details,'$.receipt.native_id') FROM journal WHERE subject=? "
                "AND json_extract(details,'$.receipt.native_id') IS NOT NULL",
                (initial["intent_id"],),
            )
        }
    assert seen == {first_native_id}


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"business_minor": 80}, "invalid_channel_plan"),
        ({"exit_receipt_sha256": "a" * 64}, "invalid_channel_plan"),
        ({"announcement_sha256": "f" * 64}, "channel_material_mismatch"),
        ({"account": "other-account"}, "channel_authorization_mismatch"),
        ({"review_attempt": "wrong-review"}, "channel_acceptance_mismatch"),
    ],
)
def test_invalid_scope_has_no_delivery_or_reservation(candidate, changes, reason):
    from release_channel_gate import deliver_scoped_public

    gate, plan, quote = candidate
    plan = replace(plan, **changes)
    quote = replace(quote, plan_sha256=digest(asdict(plan)))
    port = ChannelPort()
    result = deliver_scoped_public(
        gate, plan, quote, DeliveryRoute(port, "requests", 1), clock=lambda: 120
    )
    assert result == {"state": "blocked", "reason": reason}
    with gate.kernel.store.transaction(write=False) as db:
        assert db.execute("SELECT COUNT(*) FROM release_intents").fetchone()[0] == 0
    assert port.calls == []


@pytest.mark.parametrize(
    "changes",
    [
        {"business_ceiling_minor": 61},
        {"exit_ceiling_minor": 31},
        {"currency": "EUR"},
        {"offline_protection": "estimated"},
        {"plan_sha256": "f" * 64},
        {"provider_cap_minor": 101},
        {"provider_cap_minor": None},
        {
            "offline_protection": "provider_expiry",
            "provider_cap_minor": None,
            "provider_expires_at": 301,
        },
    ],
)
def test_unbounded_or_unrelated_quote_does_not_send(candidate, changes):
    from release_channel_gate import deliver_scoped_public

    gate, plan, quote = candidate
    port = ChannelPort()
    result = deliver_scoped_public(
        gate,
        plan,
        replace(quote, **changes),
        DeliveryRoute(port, "requests", 1),
        clock=lambda: 120,
    )
    assert result == {"state": "blocked", "reason": "unbounded_channel_quote"}
    assert port.calls == []


def test_native_expiry_constrains_offline_entitlement_until_exit(candidate):
    from release_channel_gate import deliver_scoped_public

    gate, plan, quote = candidate
    quote = replace(
        quote,
        offline_protection="provider_expiry",
        provider_cap_minor=None,
        provider_expires_at=280,
    )
    port = ChannelPort()
    result = deliver_scoped_public(
        gate, plan, quote, DeliveryRoute(port, "requests", 1), clock=lambda: 120
    )
    assert result["state"] == "succeeded"
    assert port.calls[0][2]["quote"]["provider_expires_at"] == 280


def test_recovery_uses_original_route_and_rejects_unbound_receipt(candidate):
    from release_channel_gate import deliver_scoped_public

    gate, plan, quote = candidate
    port = ChannelPort()
    port.drop_ack = True
    original = deliver_scoped_public(
        gate, plan, quote, DeliveryRoute(port, "requests", 1), clock=lambda: 120
    )
    replacement = ChannelPort("2" * 64)
    mismatched = deliver_scoped_public(
        gate, plan, quote, DeliveryRoute(replacement, "requests", 1), clock=lambda: 201
    )
    assert mismatched["reason"] == "channel_route_unavailable"
    assert replacement.calls == []
    port.submit_receipt["channel_commitment_sha256"] = "e" * 64
    recovered = deliver_scoped_public(
        gate, plan, quote, DeliveryRoute(port, "requests", 1), clock=lambda: 201
    )
    assert recovered == original
    assert [call[0] for call in port.calls] == ["submit", "query"]


def test_lost_ack_queries_same_scoped_request_during_exit_and_stops_at_exit_deadline(
    candidate,
):
    from release_channel_gate import deliver_scoped_public

    gate, plan, quote = candidate
    port = ChannelPort()
    route = DeliveryRoute(port, "requests", 1)
    invoke = lambda now: deliver_scoped_public(
        gate, plan, quote, route, clock=lambda: now
    )
    assert invoke(99)["reason"] == "channel_business_window_closed"
    assert invoke(200)["reason"] == "channel_business_window_closed"
    assert port.calls == []

    port.drop_ack = True
    result = invoke(120)
    assert result["state"] == "unknown"
    assert invoke(300) == {
        "state": "unknown",
        "intent_id": result["intent_id"],
        "reason": "channel_exit_window_closed",
    }
    assert [call[0] for call in port.calls] == ["submit"]

    altered = replace(quote, receipt_sha256="e" * 64)
    assert (
        deliver_scoped_public(gate, plan, altered, route, clock=lambda: 201)["reason"]
        == "channel_commitment_conflict"
    )
    settled = invoke(201)
    assert settled["state"] == "succeeded"
    assert settled["intent_id"] == result["intent_id"]
    assert [call[0] for call in port.calls] == ["submit", "query"]
    assert port.calls[0][1:] == port.calls[1][1:]
    assert invoke(301) == settled
    assert len(port.calls) == 2


def test_business_expiry_between_reservation_and_adapter_handoff_never_submits(
    candidate,
):
    from release_channel_gate import deliver_scoped_public

    gate, plan, quote = candidate
    port = ChannelPort()
    times = iter((199, 200))
    result = deliver_scoped_public(
        gate, plan, quote, DeliveryRoute(port, "requests", 1), clock=lambda: next(times)
    )
    assert result["state"] == "unknown"
    assert port.calls == []


def test_legacy_race_cannot_attest_unbound_terminal(candidate, monkeypatch):
    from release_channel_gate import deliver_scoped_public

    gate, plan, quote = candidate
    scoped_port, legacy_port = ChannelPort(), Port("succeeded")
    original_deliver = gate.deliver

    def race(mission, pin, *, action, routes):
        original_deliver(
            mission,
            pin,
            action=action,
            routes={
                (plan.action, plan.account, plan.channel): DeliveryRoute(
                    legacy_port, "requests", 1
                ),
            },
        )
        return original_deliver(mission, pin, action=action, routes=routes)

    monkeypatch.setattr(gate, "deliver", race)
    result = deliver_scoped_public(
        gate, plan, quote, DeliveryRoute(scoped_port, "requests", 1), clock=lambda: 120
    )
    assert result["state"] == "unknown"
    assert result["reason"] == "unbound_channel_terminal_receipt"
    assert scoped_port.calls == []
    assert len(legacy_port.submitted) == 1


def test_legacy_unknown_handoff_is_not_queried_on_scoped_port(candidate, monkeypatch):
    from release_channel_gate import deliver_scoped_public

    gate, plan, quote = candidate
    scoped_port, legacy_port = ChannelPort(), Port("unknown")
    original_deliver = gate.deliver

    def race(mission, pin, *, action, routes):
        original_deliver(
            mission,
            pin,
            action=action,
            routes={
                (plan.action, plan.account, plan.channel): DeliveryRoute(
                    legacy_port, "requests", 1
                ),
            },
        )
        return original_deliver(mission, pin, action=action, routes=routes)

    with monkeypatch.context() as patch:
        patch.setattr(gate, "deliver", race)
        unknown = deliver_scoped_public(
            gate,
            plan,
            quote,
            DeliveryRoute(scoped_port, "requests", 1),
            clock=lambda: 120,
        )
    blocked = deliver_scoped_public(
        gate, plan, quote, DeliveryRoute(scoped_port, "requests", 1), clock=lambda: 201
    )
    assert blocked == {
        "state": "unknown",
        "intent_id": unknown["intent_id"],
        "reason": "unscoped_channel_handoff",
    }
    assert scoped_port.calls == []
    assert len(legacy_port.submitted) == 1


def test_scoped_promotion_still_needs_non_author_actual_version_evidence(candidate):
    from release_channel_gate import deliver_scoped_public

    gate, plan, quote = candidate
    publishing = ChannelPort()
    published = deliver_scoped_public(
        gate, plan, quote, DeliveryRoute(publishing, "requests", 1), clock=lambda: 120
    )
    promotion_plan = replace(
        plan,
        action="promote",
        channel="test-feed",
        business_receipt_sha256="e" * 64,
        exit_receipt_sha256="f" * 64,
        availability_attempt="non-author-public-access",
        publication_receipt_sha256=digest(published["receipt"]),
    )
    promotion_quote = replace(quote, plan_sha256=digest(asdict(promotion_plan)))

    class WrongVersionReply(ChannelPort):
        def submit_scoped(self, intent, bundle, commitment):
            receipt = super().submit_scoped(intent, bundle, commitment)
            return {**receipt, "public_version": "unexpected-version"}

    promotions = WrongVersionReply()
    route = DeliveryRoute(promotions, "requests", 1)
    blocked = deliver_scoped_public(
        gate, promotion_plan, promotion_quote, route, clock=lambda: 120
    )
    assert blocked["reason"] == "verified_store_availability_required"
    with gate.kernel.store.transaction(write=False) as db:
        assert (
            db.execute(
                "SELECT COUNT(*) FROM release_channel_commitments WHERE action='promote'"
            ).fetchone()[0]
            == 0
        )
    observe(gate, "non-author-public-access", "reviewer", published["receipt"])
    forged_plan = replace(promotion_plan, publication_receipt_sha256="f" * 64)
    forged_quote = replace(promotion_quote, plan_sha256=digest(asdict(forged_plan)))
    forged = deliver_scoped_public(
        gate, forged_plan, forged_quote, route, clock=lambda: 120
    )
    assert forged["reason"] == "channel_publication_mismatch"
    returned_wrong_version = deliver_scoped_public(
        gate, promotion_plan, promotion_quote, route, clock=lambda: 120
    )
    assert returned_wrong_version["state"] == "unknown"
    delivered = deliver_scoped_public(
        gate, promotion_plan, promotion_quote, route, clock=lambda: 201
    )
    assert delivered["state"] == "succeeded"
    assert delivered["intent_id"] == returned_wrong_version["intent_id"]
    assert [call[0] for call in promotions.calls] == ["submit", "query"]
    subject = promotions.calls[0][2]["publication"]
    assert subject["public_version"] == published["receipt"]["public_version"]
    assert subject["request_id"] == published["intent_id"]
    assert (
        promotions.calls[0][2]["plan"]["availability_attempt"]
        == "non-author-public-access"
    )


def test_observed_legacy_publication_cannot_authorize_scoped_promotion(candidate):
    from release_channel_gate import deliver_scoped_public

    gate, plan, quote = candidate
    legacy = Port("succeeded")
    published = gate.deliver(
        plan.mission,
        plan.candidate_sha256,
        action="publish",
        routes={
            (plan.action, plan.account, plan.channel): DeliveryRoute(
                legacy, "requests", 1
            ),
        },
    )
    observe(gate, "non-author-public-access", "reviewer", published["receipt"])
    plan = replace(
        plan,
        action="promote",
        channel="test-feed",
        availability_attempt="non-author-public-access",
        publication_receipt_sha256=digest(published["receipt"]),
    )
    quote = replace(quote, plan_sha256=digest(asdict(plan)))
    port = ChannelPort()
    result = deliver_scoped_public(
        gate, plan, quote, DeliveryRoute(port, "requests", 1), clock=lambda: 120
    )
    assert result == {"state": "blocked", "reason": "unscoped_channel_publication"}
    assert port.calls == []
