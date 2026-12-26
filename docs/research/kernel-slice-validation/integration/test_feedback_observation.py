"""Read-only O3 observation and decision contracts."""

from datetime import UTC, datetime
import json
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from collab_runtime.store import canonical, digest
from feedback_observation import audit


CANDIDATE = "a" * 64
USERS = ["1" * 64, "2" * 64, "3" * 64]
RECEIPT_PINS = [digest(["recipient-receipt", subject]) for subject in USERS]
END = datetime(2026, 11, 3, 0, 0, tzinfo=UTC)
AFTER = datetime(2026, 11, 4, 0, 0, tzinfo=UTC)


def key_info(key, principal):
    return {
        "principal": principal,
        "public_key": key.public_key().public_bytes_raw().hex(),
    }


def sign(key, payload):
    return {"body": payload, "signature": key.sign(canonical(payload).encode()).hex()}


def plan(observer, reviewer):
    return {
        "schema": "o3-feedback-v1",
        "product": "one-tool",
        "candidate_sha256": CANDIDATE,
        "version": "release-1",
        "scope": "private",
        "evidence_class": "field",
        "author": "builder",
        "frozen_at": "2026-11-01T12:00:00Z",
        "period_start": "2026-11-02T00:00:00Z",
        "period_end": "2026-11-03T00:00:00Z",
        "eligible_subjects": USERS,
        "min_observed": 2,
        "min_completion_bps": 5000,
        "observer": key_info(observer, "source-attestor"),
        "reviewer": key_info(reviewer, "reviewer"),
        "delivery_receipt_sha256": "c" * 64,
        "data_authorization_sha256": "d" * 64,
    }


def event(event_id, who=0, **fields):
    return {
        "event_id": event_id,
        "participant": USERS[who],
        "product": "one-tool",
        "candidate_sha256": CANDIDATE,
        "version": "release-1",
        "scope": "private",
        "observed_at": "2026-11-02T09:00:00Z",
        "kind": "verified_use",
        "outcome": "completed",
        "recipient_receipt_sha256": RECEIPT_PINS[who],
        **fields,
    }


def observation(frozen, observer, events, **timestamps):
    coverage = (
        {
            "covered_from": frozen["period_start"],
            "covered_through": frozen["period_end"],
        }
        if frozen["schema"] == "o3-feedback-v2"
        else {}
    )
    return sign(
        observer,
        {
            "schema": "o3-observation-v1",
            "plan_sha256": digest(frozen),
            "principal": "source-attestor",
            "exported_at": "2026-11-03T10:00:00Z",
            "events": events,
            **coverage,
            **timestamps,
        },
    )


def decision(frozen, export, reviewer, **fields):
    return sign(
        reviewer,
        {
            "schema": "o3-decision-v1",
            "plan_sha256": digest(frozen),
            "observation_sha256": digest(export["body"]),
            "principal": "reviewer",
            "decided_at": "2026-11-03T12:00:00Z",
            "action": "continue",
            "reason": "Two independent observed users completed the frozen task.",
            "evidence_event_ids": ["use-1", "use-2"],
            "cost_review_sha256": "e" * 64,
            **fields,
        },
    )


@pytest.fixture
def frozen_plan():
    observer, reviewer = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
    return plan(observer, reviewer), observer, reviewer


def checked(frozen, export, review=None, *, as_of=AFTER, delivery=None):
    return audit(
        frozen,
        digest(frozen),
        export,
        review,
        as_of=as_of,
        signed_delivery=delivery,
    )


def receipt_bound_plan(frozen, delivery_attestor, **delivery_fields):
    body = {
        "schema": "o3-delivery-v1",
        "principal": "delivery-attestor",
        **{
            k: frozen[k]
            for k in (
                "product",
                "candidate_sha256",
                "version",
                "scope",
                "data_authorization_sha256",
            )
        },
        "verified_at": "2026-11-01T10:00:00Z",
        "recipients": [
            {
                "participant": subject,
                "recipient_receipt_sha256": release_pin,
                "access_ack_sha256": digest(["recipient-ack", subject]),
                "received_at": "2026-11-01T09:00:00Z",
            }
            for subject, release_pin in zip(USERS, RECEIPT_PINS, strict=True)
        ],
        **delivery_fields,
    }
    return {
        **frozen,
        "schema": "o3-feedback-v2",
        "delivery_attestor": key_info(delivery_attestor, "delivery-attestor"),
        "delivery_receipt_sha256": digest(body),
    }, sign(delivery_attestor, body)


def private_feedback_receipt(key, **changes):
    body = {
        "format": "hermes-private-recipient-feedback-v1",
        "event_id": "recipient-feedback-1",
        "product": "one-tool",
        "package_sha256": CANDIDATE,
        "data_authorization_sha256": "d" * 64,
        "recipient_receipt_sha256": RECEIPT_PINS[1],
        "text_sha256": digest("private feedback"),
        "received_at": int(datetime(2026, 11, 2, 9, tzinfo=UTC).timestamp()),
        **changes,
    }
    return sign(key, body)


@pytest.fixture
def private_feedback_chain(frozen_plan, tmp_path, monkeypatch):
    from feedback_observation import project_private_feedback
    from private_release_access import RecipientGrant, issue_access, record_recipient_feedback
    from private_release_channel import Channel, fingerprint, make_key
    from test_private_release_channel import package

    frozen, observer, reviewer = frozen_plan
    raw = package("feedback")
    frozen = {**frozen, "product": "test-product", "candidate_sha256": fingerprint(raw), "min_observed": 1}
    key = tmp_path / "channel.key"
    public = make_key(key)
    channel = Channel({"directory": str(tmp_path / "channel"), "signing_key": str(key)})
    monkeypatch.setattr(
        "private_release_channel.approved_package", lambda _state, _pin: (raw, {})
    )
    received = datetime(2026, 11, 1, 9, tzinfo=UTC)
    grant = RecipientGrant(
        "actual-recipient", frozen["product"], frozen["candidate_sha256"], "b" * 64,
        int(received.timestamp()), int(END.timestamp()),
    )
    channel.stage(tmp_path, grant.package_sha256)
    nonce = "c" * 64
    access = issue_access(
        channel, principal=grant.recipient, grant=grant, nonce=nonce,
        clock=lambda: int(received.timestamp()),
    )
    recipient_receipt = digest(access.receipt)
    frozen, delivery = receipt_bound_plan(
        frozen, Ed25519PrivateKey.generate(), recipients=[{
            "participant": USERS[1],
            "recipient_receipt_sha256": recipient_receipt,
            "access_ack_sha256": digest(["ack", recipient_receipt]),
            "received_at": "2026-11-01T09:00:00Z",
        }],
    )
    receipt = record_recipient_feedback(
        channel, principal=grant.recipient, grant=grant, nonce=nonce,
        recipient_receipt_sha256=recipient_receipt,
        data_authorization_sha256=frozen["data_authorization_sha256"],
        event_id="recipient-feedback-1", text="private feedback",
        clock=lambda: int(datetime(2026, 11, 2, 9, tzinfo=UTC).timestamp()),
    )
    projected = project_private_feedback(
        frozen,
        digest(frozen),
        delivery,
        receipt,
        channel_public_key=public,
    )
    return SimpleNamespace(frozen=frozen, delivery=delivery, observer=observer, reviewer=reviewer, receipt=receipt,
                           projected=projected, recipient_receipt=recipient_receipt, channel=channel, key=key,
                           public=public, grant=grant)


def test_recipient_feedback_projects_to_the_attested_subject_without_counting_use(private_feedback_chain):
    chain = private_feedback_chain
    frozen, projected, receipt = chain.frozen, chain.projected, chain.receipt
    assert projected == {
        "event_id": receipt["body"]["event_id"],
        "participant": USERS[1],
        "product": frozen["product"],
        "candidate_sha256": frozen["candidate_sha256"],
        "version": frozen["version"],
        "scope": "private",
        "observed_at": "2026-11-02T09:00:00Z",
        "kind": "user_feedback",
        "recipient_receipt_sha256": chain.recipient_receipt,
        "source_receipt_sha256": digest(receipt),
    }
    report = checked(frozen, observation(frozen, chain.observer, [projected]), delivery=chain.delivery)
    assert report["feedback_events"] == 1
    assert report["observed_subjects"] == report["completed_subjects"] == 0
    assert report["status"] == "needs_use_evidence"


@pytest.mark.parametrize("damage", [None, "source-pin", "same-source-new-event", "wrong-authorization"])
def test_cold_private_receipt_custody_verifies_exact_independent_decision_once(
    private_feedback_chain, damage, tmp_path, monkeypatch, capsys
):
    from feedback_observation import PrivateFeedbackArchive
    from private_release_channel import fingerprint

    chain = private_feedback_chain
    chain.channel.rollback(chain.grant.package_sha256, withdraw=True)
    chain.key.unlink()
    ledger = chain.channel.directory / "channel.sqlite"
    saved = fingerprint(ledger.read_bytes())
    frozen, feedback = chain.frozen, chain.projected
    use = event("use-1", 1, product=frozen["product"], candidate_sha256=frozen["candidate_sha256"],
                recipient_receipt_sha256=chain.recipient_receipt)
    repeated = dict(feedback)
    if damage == "source-pin":
        feedback = repeated = dict(feedback, source_receipt_sha256="0" * 64)
    elif damage == "same-source-new-event":
        repeated["event_id"] = "copied-original-event"
    export = observation(frozen, chain.observer, [feedback, repeated, use])
    original = decision(frozen, export, chain.reviewer, action="revise", cost_review_sha256=None,
                        evidence_event_ids=[feedback["event_id"], use["event_id"]])
    authorization = "0" * 64 if damage == "wrong-authorization" else frozen["data_authorization_sha256"]
    kwargs = dict(as_of=AFTER, signed_delivery=chain.delivery)
    archive = PrivateFeedbackArchive(chain.channel.directory, chain.public, authorization)
    if damage:
        assert audit(frozen, digest(frozen), export, original, **kwargs)["status"] == "decision_verified"
        with pytest.raises(ValueError):
            audit(frozen, digest(frozen), export, original, private_feedback_archive=archive, **kwargs)
    else:
        report = audit(frozen, digest(frozen), export, original, private_feedback_archive=archive, **kwargs)
        assert report["status"] == "decision_verified"
        assert report["decision"]["decision_sha256"] == digest(original["body"])
        assert report["verified_private_feedback_events"] == report["feedback_events"] == 1
        assert report["duplicate_deliveries"] == report["completed_subjects"] == 1
        assert feedback["event_id"] not in str(report) and "private feedback" not in str(report)
        from feedback_observation import main

        argv = ["feedback_observation.py", "--plan-sha256", digest(frozen),
                "--private-feedback-directory", str(chain.channel.directory),
                "--private-feedback-public-key", chain.public,
                "--private-feedback-authorization-sha256", authorization]
        for name, value in (("plan", frozen), ("delivery", chain.delivery), ("observation", export), ("decision", original)):
            path = tmp_path / (name + ".json")
            path.write_text(json.dumps(value))
            argv.extend((f"--{name}", str(path)))
        monkeypatch.setattr("sys.argv", argv)
        main()
        assert json.loads(capsys.readouterr().out) == report
    assert fingerprint(ledger.read_bytes()) == saved


@pytest.mark.parametrize(
    "changes",
    [
        {"data_authorization_sha256": "f" * 64},
        {"package_sha256": "b" * 64},
        {"recipient_receipt_sha256": "f" * 64},
        {"received_at": int(END.timestamp())},
    ],
)
def test_private_feedback_cannot_project_from_mismatched_scope_or_window(frozen_plan, changes):
    from feedback_observation import project_private_feedback

    frozen, _, _ = frozen_plan
    frozen, delivery = receipt_bound_plan(frozen, Ed25519PrivateKey.generate())
    channel = Ed25519PrivateKey.generate()
    with pytest.raises(ValueError):
        project_private_feedback(
            frozen,
            digest(frozen),
            delivery,
            private_feedback_receipt(channel, **changes),
            channel_public_key=key_info(channel, "private-channel")["public_key"],
        )


def test_private_feedback_requires_the_pinned_channel_signer(frozen_plan):
    from feedback_observation import project_private_feedback

    frozen, _, _ = frozen_plan
    frozen, delivery = receipt_bound_plan(frozen, Ed25519PrivateKey.generate())
    other = Ed25519PrivateKey.generate()
    with pytest.raises(ValueError, match="signature"):
        project_private_feedback(
            frozen,
            digest(frozen),
            delivery,
            private_feedback_receipt(Ed25519PrivateKey.generate()),
            channel_public_key=key_info(other, "private-channel")["public_key"],
        )


def test_legacy_field_digest_without_original_deliveries_cannot_verify_decision(
    frozen_plan,
):
    frozen, observer, reviewer = frozen_plan
    export = observation(frozen, observer, [event("use-1"), event("use-2", 1)])
    report = checked(frozen, export, decision(frozen, export, reviewer))
    assert report["status"] == "legacy_unbound_delivery" and report["decision"] is None


def test_independent_delivery_binds_same_package_and_each_recipient(frozen_plan):
    legacy, observer, reviewer = frozen_plan
    frozen, delivery = receipt_bound_plan(legacy, Ed25519PrivateKey.generate())
    export = observation(
        frozen,
        observer,
        [
            event("use-1"),
            event("use-2", 1),
            event("unmatched", 2, recipient_receipt_sha256=RECEIPT_PINS[1]),
            event(
                "feedback-unmatched",
                2,
                kind="user_feedback",
                outcome=None,
                recipient_receipt_sha256=None,
            ),
        ],
    )
    report = audit(
        frozen,
        digest(frozen),
        export,
        decision(frozen, export, reviewer),
        as_of=AFTER,
        signed_delivery=delivery,
    )
    assert report["status"] == "decision_verified"
    assert (
        report["observed_subjects"],
        report["completed_subjects"],
        report["feedback_events"],
        report["excluded_events"],
    ) == (2, 2, 0, 2)
    assert not (
        {"recipients", "recipient_receipt_sha256", "access_ack_sha256"} & report.keys()
    )


@pytest.mark.parametrize(
    "changes",
    [
        {"candidate_sha256": "b" * 64},
        {"version": "another-version"},
        {"scope": "public"},
        {"data_authorization_sha256": "f" * 64},
        {"verified_at": "2026-11-01T13:00:00Z"},
    ],
)
def test_exact_independently_pinned_delivery_scope_and_order_are_required(
    frozen_plan, changes
):
    legacy, observer, _ = frozen_plan
    frozen, delivery = receipt_bound_plan(
        legacy, Ed25519PrivateKey.generate(), **changes
    )
    export = observation(frozen, observer, [])
    with pytest.raises(ValueError, match="delivery"):
        checked(frozen, export, delivery=delivery)


def test_delivery_key_is_independent_and_missing_or_changed_proof_cannot_admit(
    frozen_plan,
):
    legacy, observer, _ = frozen_plan
    shared, forged = receipt_bound_plan(legacy, observer)
    with pytest.raises(ValueError, match="independent"):
        checked(shared, observation(shared, observer, []), delivery=forged)
    frozen, delivery = receipt_bound_plan(legacy, Ed25519PrivateKey.generate())
    export = observation(frozen, observer, [])
    with pytest.raises(ValueError, match="signed delivery"):
        checked(frozen, export)
    with pytest.raises(ValueError, match="signature"):
        checked(frozen, export, delivery=sign(observer, delivery["body"]))
    with pytest.raises(ValueError, match="pinned delivery"):
        checked(
            {**frozen, "delivery_receipt_sha256": "0" * 64},
            observation({**frozen, "delivery_receipt_sha256": "0" * 64}, observer, []),
            delivery=delivery,
        )


def test_unconfirmed_recipient_stays_in_the_frozen_denominator(frozen_plan):
    legacy, observer, reviewer = frozen_plan
    attestor = Ed25519PrivateKey.generate()
    _, base = receipt_bound_plan(legacy, attestor)
    frozen, delivery = receipt_bound_plan(
        legacy, attestor, recipients=base["body"]["recipients"][:1]
    )
    export = observation(frozen, observer, [event("use-1"), event("use-2", 1)])
    report = checked(
        frozen, export, decision(frozen, export, reviewer), delivery=delivery
    )
    assert report["delivery_verified"] is True
    assert (
        report["frozen_denominator"],
        report["observed_subjects"],
        report["excluded_events"],
    ) == (3, 1, 1)
    assert report["status"] == "needs_use_evidence" and report["decision"] is None


@pytest.mark.parametrize(
    "changes",
    [
        {"recipient_receipt_sha256": RECEIPT_PINS[1]},
        {"participant": USERS[1]},
        {"access_ack_sha256": digest(["recipient-ack", USERS[1]])},
        {"received_at": "2026-11-01T10:00:01Z"},
    ],
)
def test_delivery_witness_cannot_reuse_or_backdate_recipient_receipts(
    frozen_plan, changes
):
    legacy, observer, _ = frozen_plan
    attestor = Ed25519PrivateKey.generate()
    _, base = receipt_bound_plan(legacy, attestor)
    first, *others = base["body"]["recipients"]
    frozen, delivery = receipt_bound_plan(
        legacy, attestor, recipients=[{**first, **changes}, *others]
    )
    with pytest.raises(ValueError, match="recipient"):
        checked(frozen, observation(frozen, observer, []), delivery=delivery)


def test_frozen_denominator_counts_people_and_excludes_qa_old_version_and_late(
    frozen_plan,
):
    legacy, observer, reviewer = frozen_plan
    frozen, delivery = receipt_bound_plan(legacy, Ed25519PrivateKey.generate())
    first = event("use-1")
    export = observation(
        frozen,
        observer,
        [
            first,
            first,
            event("repeat-of-first"),
            event("use-2", 1),
            event("old", 2, candidate_sha256="b" * 64),
            event("qa", 2, kind="qa", outcome=None),
            event("late", 2, observed_at=END.isoformat()),
            event("comment", 2, kind="user_feedback", outcome=None),
        ],
    )
    report = checked(
        frozen, export, decision(frozen, export, reviewer), delivery=delivery
    )
    assert report["frozen_denominator"] == 3
    assert (
        report["observed_subjects"],
        report["completed_subjects"],
        report["feedback_events"],
    ) == (2, 2, 1)
    assert (report["duplicate_deliveries"], report["excluded_events"]) == (1, 3)
    assert (
        report["status"] == "decision_verified"
        and report["decision"]["action"] == "continue"
    )
    assert not ({"events", "participants", "feedback_text"} & report.keys())


def test_zero_complaints_or_feedback_only_cannot_support_continue(frozen_plan):
    legacy, observer, reviewer = frozen_plan
    frozen, delivery = receipt_bound_plan(legacy, Ed25519PrivateKey.generate())
    export = observation(
        frozen, observer, [event("thanks", kind="user_feedback", outcome=None)]
    )
    report = checked(
        frozen,
        export,
        decision(frozen, export, reviewer, evidence_event_ids=["thanks"]),
        delivery=delivery,
    )
    assert report["status"] == "needs_use_evidence"
    assert report["completed_subjects"] == 0 and report["decision"] is None


def test_source_and_decision_are_distinct_and_pinned(frozen_plan):
    legacy, observer, reviewer = frozen_plan
    frozen, delivery = receipt_bound_plan(legacy, Ed25519PrivateKey.generate())
    export = observation(frozen, observer, [event("use-1"), event("use-2", 1)])
    with pytest.raises(ValueError, match="signature"):
        checked(frozen, export, decision(frozen, export, observer), delivery=delivery)
    with pytest.raises(ValueError, match="signature"):
        checked(
            frozen, observation(frozen, reviewer, [event("use-1")]), delivery=delivery
        )
    with pytest.raises(ValueError, match="independent"):
        checked({**frozen, "author": "reviewer"}, export)
    with pytest.raises(ValueError, match="frozen plan"):
        audit({**frozen, "min_observed": 1}, digest(frozen), export, None, as_of=AFTER)


def test_conflicting_replay_rejected_even_if_claimed_event_is_late(frozen_plan):
    frozen, observer, _ = frozen_plan
    export = observation(
        frozen, observer, [event("same"), event("same", observed_at=END.isoformat())]
    )
    with pytest.raises(ValueError, match="event id"):
        checked(frozen, export)


def test_failed_observations_allow_signed_revision_but_refuse_continue(frozen_plan):
    legacy, observer, reviewer = frozen_plan
    frozen, delivery = receipt_bound_plan(legacy, Ed25519PrivateKey.generate())
    export = observation(
        frozen,
        observer,
        [event("use-1", outcome="failed"), event("use-2", 1, outcome="failed")],
    )
    with pytest.raises(ValueError, match="criteria"):
        checked(frozen, export, decision(frozen, export, reviewer), delivery=delivery)
    report = checked(
        frozen,
        export,
        decision(frozen, export, reviewer, action="revise", cost_review_sha256=None),
        delivery=delivery,
    )
    assert (
        report["status"] == "decision_verified"
        and report["decision"]["action"] == "revise"
    )
    assert report["completed_subjects"] == 0


def test_fixture_cannot_be_field_success(frozen_plan):
    frozen, observer, reviewer = frozen_plan
    frozen = {**frozen, "evidence_class": "fixture"}
    export = observation(frozen, observer, [event("use-1"), event("use-2", 1)])
    report = checked(frozen, export, decision(frozen, export, reviewer))
    assert report["status"] == "fixture"
    assert report["decision"] is None


def test_window_waits_until_predeclared_end(frozen_plan):
    legacy, observer, _ = frozen_plan
    frozen, delivery = receipt_bound_plan(legacy, Ed25519PrivateKey.generate())
    export = observation(
        frozen,
        observer,
        [event("use-1"), event("use-2", 1)],
        exported_at="2026-11-02T12:00:00Z",
        covered_through="2026-11-02T12:00:00Z",
    )
    report = checked(
        frozen,
        export,
        as_of=datetime(2026, 11, 2, 17, 0, tzinfo=UTC),
        delivery=delivery,
    )
    assert report["status"] == "waiting_for_window"


@pytest.mark.parametrize(
    "coverage",
    [
        {"covered_through": "2026-11-02T12:00:00Z"},
        {"covered_from": "2026-11-02T08:00:00Z"},
    ],
)
def test_late_signed_partial_export_cannot_close_the_window_even_with_enough_use(
    frozen_plan,
    coverage,
):
    legacy, observer, reviewer = frozen_plan
    frozen, delivery = receipt_bound_plan(legacy, Ed25519PrivateKey.generate())
    events = [event("use-1"), event("use-2", 1)]
    partial = observation(frozen, observer, events, **coverage)
    report = checked(
        frozen, partial, decision(frozen, partial, reviewer), delivery=delivery
    )
    assert report["minimum_sample_met"] and report["completion_criteria_met"]
    assert report["coverage_complete"] is False
    assert (
        report["status"] == "waiting_for_source_coverage" and report["decision"] is None
    )

    complete = observation(frozen, observer, events)
    with pytest.raises(ValueError, match="different observation export"):
        checked(
            frozen, complete, decision(frozen, partial, reviewer), delivery=delivery
        )
    closed = checked(
        frozen, complete, decision(frozen, complete, reviewer), delivery=delivery
    )
    assert closed["status"] == "decision_verified"
    assert closed["coverage_complete"] is True
    assert (closed["covered_from"], closed["covered_through"]) == (
        "2026-11-02T00:00:00+00:00",
        END.isoformat(),
    )


def test_events_outside_signed_source_coverage_do_not_count(frozen_plan):
    legacy, observer, reviewer = frozen_plan
    frozen, delivery = receipt_bound_plan(legacy, Ed25519PrivateKey.generate())
    export = observation(
        frozen,
        observer,
        [event("use-1"), event("use-2", 1, observed_at="2026-11-02T12:00:00Z")],
        covered_through="2026-11-02T12:00:00Z",
    )
    report = checked(
        frozen, export, decision(frozen, export, reviewer), delivery=delivery
    )
    assert (
        report["status"] == "waiting_for_source_coverage" and report["decision"] is None
    )
    assert (
        report["observed_subjects"],
        report["completed_subjects"],
        report["excluded_events"],
    ) == (1, 1, 1)


def test_unsigned_extension_of_source_coverage_is_rejected(frozen_plan):
    legacy, observer, _ = frozen_plan
    frozen, delivery = receipt_bound_plan(legacy, Ed25519PrivateKey.generate())
    partial = observation(frozen, observer, [], covered_through="2026-11-02T12:00:00Z")
    changed = {
        **partial,
        "body": {**partial["body"], "covered_through": END.isoformat()},
    }
    with pytest.raises(ValueError, match="signature"):
        checked(frozen, changed, delivery=delivery)


@pytest.mark.parametrize(
    "coverage",
    [
        {"covered_from": None},
        {"covered_through": None},
        {"covered_from": "2026-11-03T00:00:00Z"},
        {"covered_through": "2026-11-03T10:00:01Z"},
    ],
)
def test_missing_or_contradictory_signed_coverage_fails_closed(frozen_plan, coverage):
    legacy, observer, _ = frozen_plan
    frozen, delivery = receipt_bound_plan(legacy, Ed25519PrivateKey.generate())
    export = observation(frozen, observer, [], **coverage)
    with pytest.raises(ValueError, match="source coverage"):
        checked(frozen, export, delivery=delivery)
