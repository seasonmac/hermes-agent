"""Local recipient access is distinct from signing and from historical ZIP authenticity."""
from dataclasses import replace
import json
import sqlite3

import pytest

from collab_runtime.store import canonical, digest
from private_release_channel import Channel, fingerprint, make_key, verify_envelope
from test_private_release_channel import package

NONCE = "d" * 64
OTHER_NONCE = "e" * 64


@pytest.fixture
def channel_fixture(tmp_path, monkeypatch):
    key = tmp_path / "signer.key"
    public = make_key(key)
    config = {"directory": str(tmp_path / "channel"), "signing_key": str(key)}
    channel = Channel(config)
    bundles = {fingerprint(raw): raw for raw in (package("first"), package("second"))}
    state = {"now": 100, "authorized": True}

    def approve(_source, pin):
        if not state["authorized"]:
            raise ValueError("fixture approval withdrawn")
        return bundles[pin], {"qa_receipt_sha256": "1" * 64}

    monkeypatch.setattr("private_release_channel.approved_package", approve)
    first, second = bundles
    channel.stage(tmp_path, first)
    return channel, config, public, key, first, second, state


def authorize(pin):
    from private_release_access import RecipientGrant

    return RecipientGrant("review-consumer", "test-product", pin, "a" * 64, 90, 110)


def issue(channel, grant, now, *, principal="review-consumer", nonce=NONCE):
    from private_release_access import issue_access

    return issue_access(channel, principal=principal, grant=grant, nonce=nonce, clock=lambda: now)


def verify(public, delivery, grant, now, *, nonce=NONCE):
    from private_release_access import verify_access

    return verify_access(public, delivery, recipient=grant.recipient, product=grant.product,
                         package_sha256=grant.package_sha256, nonce=nonce, now=now)


def test_consumer_uses_public_anchor_and_exact_recipient_candidate_and_request(channel_fixture):
    channel, _, public, key, first, second, _ = channel_fixture
    grant = authorize(first)
    delivered = issue(channel, grant, 100)
    assert delivered.receipt["body"]["expires_at"] == 110
    key.unlink()
    assert verify(public, delivered, grant, 101)["package_sha256"] == first
    for expectation, nonce, instant in ((replace(grant, recipient="other-consumer"), NONCE, 100),
                                        (replace(grant, product="other-product"), NONCE, 100),
                                        (replace(grant, package_sha256=second), NONCE, 100),
                                        (grant, OTHER_NONCE, 100), (grant, NONCE, 99), (grant, NONCE, 110)):
        with pytest.raises(ValueError):
            verify(public, delivered, expectation, instant, nonce=nonce)
    with pytest.raises(ValueError, match="signature"):
        verify(public, replace(delivered, receipt={**delivered.receipt, "signature": "0" * 128}), grant, 100)
    with pytest.raises(ValueError, match="bundle"):
        verify(public, replace(delivered, bundle=package("forged")), grant, 100)


@pytest.mark.parametrize("problem", ["other_actor", "expired", "future", "revoked", "invalid_nonce"])
def test_wrong_or_inactive_access_authority_never_records_a_read(channel_fixture, problem):
    channel, _, _, _, first, _, _ = channel_fixture
    grant = authorize(first)
    kwargs = {}
    now = 100
    if problem == "other_actor":
        kwargs["principal"] = "other-consumer"
    if problem == "expired":
        now = 110
    if problem == "future":
        now = 89
    if problem == "revoked":
        grant = replace(grant, revoked=True)
    if problem == "invalid_nonce":
        kwargs["nonce"] = "other-format"
    with pytest.raises(ValueError):
        issue(channel, grant, now, **kwargs)
    with sqlite3.connect(channel.directory / "channel.sqlite") as db:
        assert db.execute("SELECT count(*) FROM events WHERE action='recipient-access'").fetchone()[0] == 0


def test_nonce_replay_is_exact_and_rechecks_active_approval(channel_fixture, tmp_path):
    channel, config, public, _, first, second, state = channel_fixture
    grant = authorize(first)
    earned = issue(channel, grant, 100)
    assert issue(Channel(config), grant, 105) == earned
    with sqlite3.connect(channel.directory / "channel.sqlite") as db:
        assert db.execute("SELECT count(*) FROM events WHERE action='recipient-access'").fetchone()[0] == 1
    with pytest.raises(ValueError):
        issue(channel, replace(grant, authorization_sha256="f" * 64), 105)
    state["authorized"] = False
    with pytest.raises(ValueError, match="approval withdrawn"):
        issue(channel, grant, 105)
    state["authorized"] = True
    channel.stage(tmp_path, second)
    with pytest.raises(ValueError, match="active"):
        issue(channel, grant, 105)
    with pytest.raises(ValueError, match="nonce"):
        issue(channel, authorize(second), 105)
    channel.rollback(second, withdraw=True)
    with pytest.raises(ValueError, match="active"):
        issue(channel, grant, 105, nonce=OTHER_NONCE)
    # Prior copies and issuer attestations independently establish past issuance.
    assert verify_envelope(public, earned.envelope, earned.bundle)["package_sha256"] == first
    assert verify(public, earned, grant, 105)["package_sha256"] == first
    with pytest.raises(ValueError):
        verify(public, earned, grant, 105, nonce=OTHER_NONCE)


def test_grant_must_still_be_fresh_after_approval_verification(channel_fixture, monkeypatch):
    from private_release_access import issue_access

    channel, _, _, _, first, _, state = channel_fixture
    verified = channel.verified

    def expires_during_verification(row):
        result = verified(row)
        state["now"] = 110
        return result

    monkeypatch.setattr(channel, "verified", expires_during_verification)
    with pytest.raises(ValueError, match="expired"):
        issue_access(channel, principal="review-consumer", grant=authorize(first), nonce=NONCE,
                     clock=lambda: state["now"])
    with sqlite3.connect(channel.directory / "channel.sqlite") as db:
        assert db.execute("SELECT count(*) FROM events WHERE action='recipient-access'").fetchone()[0] == 0


@pytest.mark.parametrize("mismatch", ["authorization", "valid_from", "expires_at"])
def test_cold_nonce_replay_rejects_signed_receipt_outside_current_grant(
    channel_fixture, tmp_path, mismatch
):
    channel, config, public, _, first, _, _ = channel_fixture
    grant = authorize(first)
    original = issue(channel, grant, 100)

    # A distinct test channel has its own original receipt under the same signing key.
    sibling = Channel({**config, "directory": str(tmp_path / "sibling-channel")})
    sibling.stage(tmp_path, first)
    other, issued_at = {
        "authorization": (replace(grant, authorization_sha256="b" * 64), 100),
        "valid_from": (replace(grant, valid_from=80), 89),
        "expires_at": (replace(grant, expires_at=120), 100),
    }[mismatch]
    foreign = issue(sibling, other, issued_at)
    assert verify(public, foreign, other, 105)["package_sha256"] == first
    assert original.envelope == foreign.envelope

    # Model a mismatched restored record, keeping its original local grant commitment.
    def put_cached(receipt):
        with sqlite3.connect(channel.directory / "channel.sqlite") as db:
            (row,) = db.execute("SELECT receipt FROM events WHERE action='recipient-access'")
            cached = json.loads(row[0])
            db.execute(
                "UPDATE events SET receipt=? WHERE action='recipient-access'",
                (canonical({**cached, "receipt": receipt}),),
            )

    put_cached(foreign.receipt)
    with pytest.raises(ValueError, match="authorization"):
        issue(Channel(config), grant, 105)
    with sqlite3.connect(channel.directory / "channel.sqlite") as db:
        assert db.execute("SELECT count(*) FROM events WHERE action='recipient-access'").fetchone()[0] == 1
    put_cached(original.receipt)
    assert issue(Channel(config), grant, 105) == original


def submit_feedback(channel, grant, delivered, /, **overrides):
    from private_release_access import record_recipient_feedback

    submission = dict(
        principal=grant.recipient, grant=grant, nonce=NONCE,
        recipient_receipt_sha256=digest(delivered.receipt),
        data_authorization_sha256="c" * 64, event_id="recipient-feedback-1",
        text="I used this version on an original task.", clock=lambda: 102,
    )
    return record_recipient_feedback(channel, **{**submission, **overrides})


def test_authenticated_feedback_keeps_text_in_channel_and_replays_original_signature(channel_fixture):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    from private_release_access import verify_recipient_feedback

    channel, config, public, _, pin, _, _ = channel_fixture
    grant = authorize(pin)
    delivered = issue(channel, grant, 100)
    text = "我试用了这个版本。"
    receipt = submit_feedback(channel, grant, delivered, text=text)
    assert receipt["body"] == {
        "format": "hermes-private-recipient-feedback-v1", "event_id": "recipient-feedback-1",
        "product": grant.product, "package_sha256": pin, "data_authorization_sha256": "c" * 64,
        "recipient_receipt_sha256": digest(delivered.receipt), "text_sha256": fingerprint(text.encode()),
        "received_at": 102,
    }
    Ed25519PublicKey.from_public_bytes(bytes.fromhex(public)).verify(
        bytes.fromhex(receipt["signature"]), canonical(receipt["body"]).encode(),
    )
    assert verify_recipient_feedback(public, receipt) == receipt["body"]
    with pytest.raises(ValueError, match="signature"):
        verify_recipient_feedback(public, dict(receipt, body=dict(receipt["body"], received_at=103)))
    assert submit_feedback(Channel(config), grant, delivered, text=text, clock=lambda: 104) == receipt
    with pytest.raises(ValueError, match="expired"):
        submit_feedback(Channel(config), grant, delivered, text=text, clock=lambda: 110)
    legacy = channel.feedback(pin, "recipient-feedback-1", "Old QA script fixture.")
    assert channel.feedback_for(pin) == [legacy]
    with sqlite3.connect(channel.directory / "channel.sqlite") as db:
        (row,) = db.execute("SELECT receipt FROM events WHERE action='recipient-feedback'").fetchall()
    stored = json.loads(row[0])
    assert stored["text"] == text and stored["receipt"] == receipt
    channel.rollback(pin, withdraw=True)
    assert verify_recipient_feedback(public, receipt) == receipt["body"]
    with pytest.raises(ValueError, match="active"):
        submit_feedback(Channel(config), grant, delivered, text=text, clock=lambda: 104)


def test_feedback_event_cannot_be_rebound_to_other_text_grant_or_recipient(channel_fixture):
    channel, config, _, _, pin, _, _ = channel_fixture
    grant = authorize(pin)
    delivered = issue(channel, grant, 100)
    original = submit_feedback(channel, grant, delivered)
    reopened = Channel(config)
    for overrides in ({"text": "changed"}, {"data_authorization_sha256": "b" * 64}):
        with pytest.raises(ValueError, match="event id"):
            submit_feedback(reopened, grant, delivered, **overrides)
    other_grant = replace(grant, recipient="different-consumer")
    other = issue(channel, other_grant, 100, principal=other_grant.recipient)
    with pytest.raises(ValueError, match="event id"):
        submit_feedback(reopened, other_grant, other)
    assert submit_feedback(reopened, grant, delivered) == original


@pytest.mark.parametrize("problem", ["missing", "wrong_receipt", "tampered_receipt", "wrong_principal", "changed_grant",
                                    "invalid_consent", "revoked", "withdrawn", "altered_bundle"])
def test_feedback_requires_original_local_delivery_and_current_authority(channel_fixture, problem):
    channel, _, _, _, pin, _, _ = channel_fixture
    grant = authorize(pin)
    delivered = issue(channel, grant, 100)
    overrides = {
        "missing": {"nonce": OTHER_NONCE},
        "wrong_receipt": {"recipient_receipt_sha256": "0" * 64},
        "wrong_principal": {"principal": "different-consumer"},
        "changed_grant": {"grant": replace(grant, authorization_sha256="b" * 64)},
        "invalid_consent": {"data_authorization_sha256": "not-a-digest"},
        "revoked": {"grant": replace(grant, revoked=True)},
    }.get(problem, {})
    if problem == "withdrawn":
        channel.rollback(pin, withdraw=True)
    if problem == "altered_bundle":
        with sqlite3.connect(channel.directory / "channel.sqlite") as db:
            db.execute("UPDATE releases SET bundle=? WHERE pin=?", (package("different"), pin))
    if problem == "tampered_receipt":
        tampered = dict(delivered.receipt, signature="0" * 128)
        with sqlite3.connect(channel.directory / "channel.sqlite") as db:
            (row,) = db.execute("SELECT receipt FROM events WHERE action='recipient-access'").fetchone()
            db.execute("UPDATE events SET receipt=? WHERE action='recipient-access'",
                       (canonical(dict(json.loads(row), receipt=tampered)),))
        overrides = {"recipient_receipt_sha256": digest(tampered)}
    with pytest.raises(ValueError):
        submit_feedback(channel, grant, delivered, **overrides)
    with sqlite3.connect(channel.directory / "channel.sqlite") as db:
        assert db.execute("SELECT count(*) FROM events WHERE action='recipient-feedback'").fetchone()[0] == 0


def test_lost_feedback_confirmation_can_be_read_after_access_expiry_and_withdrawal(channel_fixture, monkeypatch):
    from private_release_access import read_recipient_feedback

    channel, _, public, key, pin, _, _ = channel_fixture
    grant = authorize(pin)
    delivered = issue(channel, grant, 100)
    original = []

    def commit_then_lose_confirmation():
        original.append(submit_feedback(channel, grant, delivered))
        raise TimeoutError("fixture confirmation lost after commit")

    with pytest.raises(TimeoutError):
        commit_then_lose_confirmation()
    with pytest.raises(ValueError, match="expired"):
        submit_feedback(channel, grant, delivered, clock=lambda: 110)
    channel.rollback(pin, withdraw=True)
    key.unlink()
    ledger = channel.directory / "channel.sqlite"
    before = fingerprint(ledger.read_bytes())
    connect = sqlite3.connect

    def read_only(uri, /, **kwargs):
        assert uri == ledger.as_uri() + "?mode=ro" and kwargs.get("uri") is True
        return connect(uri, **kwargs)

    def no_writer(*_args, **_kwargs):
        pytest.fail("historical receipt recovery entered the channel writer")

    monkeypatch.setattr(sqlite3, "connect", read_only)
    monkeypatch.setattr(Channel, "transaction", no_writer)
    recovered = read_recipient_feedback(
        channel.directory, public, event_id="recipient-feedback-1", product=grant.product,
        package_sha256=pin, data_authorization_sha256="c" * 64,
    )
    assert recovered == original[0]
    assert set(recovered) == {"body", "signature"} and "text" not in recovered["body"]
    assert fingerprint(ledger.read_bytes()) == before


def test_feedback_history_rejects_other_scope_signature_and_legacy_text(channel_fixture):
    from private_release_access import read_recipient_feedback

    channel, _, public, _, pin, _, _ = channel_fixture
    grant = authorize(pin)
    submitted = submit_feedback(channel, grant, issue(channel, grant, 100))
    channel.feedback(pin, "legacy-only", "Old script feedback remains QA.")
    scope = dict(event_id="recipient-feedback-1", product=grant.product,
                 package_sha256=pin, data_authorization_sha256="c" * 64)
    for mismatch in ({"event_id": "legacy-only"}, {"event_id": "missing"}, {"product": "other-product"},
                     {"package_sha256": "d" * 64}, {"data_authorization_sha256": "e" * 64}):
        with pytest.raises(ValueError):
            read_recipient_feedback(channel.directory, public, **{**scope, **mismatch})
    with pytest.raises(ValueError):
        read_recipient_feedback(channel.directory, "0" * 64, **scope)
    assert read_recipient_feedback(channel.directory, public, **scope) == submitted
    ledger = channel.directory / "channel.sqlite"
    with sqlite3.connect(ledger) as db:
        db.execute("UPDATE events SET receipt=json_set(receipt, '$.receipt.signature', ?) WHERE action='recipient-feedback'",
                   ("0" * 128,))
    with pytest.raises(ValueError, match="signature"):
        read_recipient_feedback(channel.directory, public, **scope)
