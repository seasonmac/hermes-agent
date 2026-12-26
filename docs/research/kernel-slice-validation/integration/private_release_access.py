"""Issue local recipient access and record attributed feedback for a private release."""
from contextlib import closing
from dataclasses import asdict, dataclass
import json
import re
import sqlite3
from time import time

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from collab_runtime import wire
from collab_runtime.store import Rejected, canonical, digest
from private_release_channel import _channel_directory, fingerprint, verify_envelope


_FORMAT = "hermes-private-recipient-access-v1"
_EVENT = "recipient-access"
_FEEDBACK_FORMAT = "hermes-private-recipient-feedback-v1"
_FEEDBACK_EVENT = "recipient-feedback"
_FEEDBACK_PINS = {"package_sha256", "recipient_receipt_sha256", "data_authorization_sha256", "text_sha256"}


@dataclass(frozen=True)
class RecipientGrant:
    """The trusted issuer's current authorization for an authenticated recipient."""

    recipient: str
    product: str
    package_sha256: str
    authorization_sha256: str
    valid_from: int
    expires_at: int
    revoked: bool = False


@dataclass(frozen=True)
class Delivery:
    receipt: dict
    envelope: dict
    bundle: bytes


def _hex(value, length=64):
    return isinstance(value, str) and len(value) == length and re.fullmatch("[a-f0-9]+", value) is not None


def _timestamp(value):
    return type(value) is int and value >= 0


def _clock():
    return int(time())


def _request(recipient, product, package_sha256, nonce):
    try:
        wire.ids(recipient, product)
    except Rejected as error:
        raise ValueError("invalid recipient or private product") from error
    if not _hex(package_sha256) or not _hex(nonce):
        raise ValueError("exact candidate and recipient request nonce are required")
    return dict(format=_FORMAT, recipient=recipient, product=product,
                package_sha256=package_sha256, nonce=nonce)


def _authorize(principal, grant, nonce):
    if (type(grant) is not RecipientGrant or principal != grant.recipient
            or grant.revoked is not False or not _hex(grant.authorization_sha256)
            or not all(map(_timestamp, (grant.valid_from, grant.expires_at)))
            or grant.valid_from >= grant.expires_at):
        raise ValueError("current recipient authorization required")
    return _request(grant.recipient, grant.product, grant.package_sha256, nonce)


def _valid_at(grant, now):
    if not _timestamp(now) or not grant.valid_from <= now < grant.expires_at:
        raise ValueError("recipient authorization expired or not yet active")


def _verify_signature(public_key, receipt, message):
    try:
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(public_key)).verify(
            bytes.fromhex(receipt["signature"]), canonical(receipt["body"]).encode(),
        )
    except InvalidSignature as error:
        raise ValueError(message) from error


def _verified_receipt(public_key, receipt, request, envelope, now):
    if (not isinstance(receipt, dict) or set(receipt) != {"body", "signature"}
            or not isinstance(envelope, dict) or not _hex(receipt["signature"], 128) or not _hex(public_key)):
        raise ValueError("invalid private recipient signature envelope")
    body = receipt["body"]
    if (not isinstance(body, dict) or set(body) != {*request, "authorization_sha256", "issued_at", "expires_at", "envelope_sha256"}
            or any(body[key] != value for key, value in request.items())
            or not _hex(body["authorization_sha256"]) or not _hex(body["envelope_sha256"])
            or not all(map(_timestamp, (body["issued_at"], now, body["expires_at"])))
            or not body["issued_at"] <= now < body["expires_at"]):
        raise ValueError("private recipient receipt differs from the fresh request")
    _verify_signature(public_key, receipt, "private recipient signature mismatch")
    if body["envelope_sha256"] != digest(envelope):
        raise ValueError("release envelope differs from the recipient receipt")
    return body


def _access_id(principal, nonce):
    return "recipient-access:" + digest([principal, nonce])


def _active_package(channel, db, grant):
    active = db.execute("""SELECT r.* FROM releases r JOIN products p ON p.active=r.pin AND p.id=r.product
                           WHERE p.id=? AND r.pin=?""", (grant.product, grant.package_sha256)).fetchone()
    if active is None:
        raise ValueError("requested private candidate is no longer active")
    envelope, raw = channel.verified(active)
    if (envelope["descriptor"]["product"], envelope["descriptor"]["package_sha256"]) != (grant.product, grant.package_sha256):
        raise ValueError("signed release differs from the active recipient scope")
    return envelope, raw


def _authorized_receipt(channel, receipt, request, envelope, grant, now):
    body = _verified_receipt(channel.public, receipt, request, envelope, now)
    if (
        body["authorization_sha256"] != grant.authorization_sha256
        or body["expires_at"] != grant.expires_at
        or body["issued_at"] < grant.valid_from
    ):
        raise ValueError("saved recipient receipt differs from the current authorization")
    return body


def issue_access(channel, *, principal, grant, nonce, clock=_clock):
    """The trusted local caller supplies the authenticated principal and current grant."""
    request = _authorize(principal, grant, nonce)
    event = _access_id(principal, nonce)
    authority = digest(asdict(grant))
    with channel.transaction() as db:
        _valid_at(grant, clock())
        row = db.execute("SELECT receipt FROM events WHERE id=? AND action=?", (event, _EVENT)).fetchone()
        previous = json.loads(row[0]) if row else None
        if previous is not None and previous["grant_sha256"] != authority:
            raise ValueError("private recipient nonce already identifies a different authorized request")
        envelope, raw = _active_package(channel, db, grant)
        now = clock()
        _valid_at(grant, now)
        if previous is not None:
            receipt = previous["receipt"]
            _authorized_receipt(channel, receipt, request, envelope, grant, now)
        else:
            body = dict(request, authorization_sha256=grant.authorization_sha256, issued_at=now,
                        expires_at=grant.expires_at, envelope_sha256=digest(envelope))
            receipt = dict(body=body, signature=channel.key.sign(canonical(body).encode()).hex())
            db.execute("INSERT INTO events VALUES (?,?,?)",
                       (event, _EVENT, canonical(dict(grant_sha256=authority, receipt=receipt))))
        return Delivery(receipt, envelope, raw)


def verify_access(public_key, delivery, *, recipient, product, package_sha256, nonce, now):
    """Verify a fresh request with its expected scope and only the trusted public anchor."""
    request = _request(recipient, product, package_sha256, nonce)
    if type(delivery) is not Delivery:
        raise ValueError("invalid private delivery")
    _verified_receipt(public_key, delivery.receipt, request, delivery.envelope, now)
    if type(delivery.bundle) is not bytes or fingerprint(delivery.bundle) != package_sha256:
        raise ValueError("private delivery bundle differs from the authorized candidate")
    descriptor = verify_envelope(public_key, delivery.envelope, delivery.bundle)
    if (descriptor["product"], descriptor["package_sha256"]) != (product, package_sha256):
        raise ValueError("signed release differs from the expected private scope")
    return descriptor


def _event_id(value):
    return isinstance(value, str) and 0 < len(value) <= 256 and value.isprintable() and value == value.strip()


def _feedback_id(event_id):
    return _FEEDBACK_EVENT + ":" + digest(event_id)


def verify_recipient_feedback(public_key, receipt):
    """Verify a historical feedback receipt without opening the restricted text ledger."""
    if (not isinstance(receipt, dict) or receipt.keys() != {"body", "signature"}
            or not _hex(receipt["signature"], 128) or not _hex(public_key)):
        raise ValueError("invalid private recipient feedback envelope")
    body = receipt["body"]
    if (not isinstance(body, dict) or body.keys() != {"format", "event_id", "product", "received_at", *_FEEDBACK_PINS}
            or body["format"] != _FEEDBACK_FORMAT or not _event_id(body["event_id"])
            or not _timestamp(body["received_at"]) or not all(_hex(body[key]) for key in _FEEDBACK_PINS)):
        raise ValueError("invalid private recipient feedback body")
    try:
        wire.ids(body["product"])
    except Rejected as error:
        raise ValueError("invalid private recipient feedback product") from error
    _verify_signature(public_key, receipt, "private recipient feedback signature mismatch")
    return body


def record_recipient_feedback(channel, *, principal, grant, nonce, recipient_receipt_sha256,
                              data_authorization_sha256, event_id, text, clock=_clock):
    """Record feedback from a trusted caller that has authenticated the recipient and data authorization."""
    request = _authorize(principal, grant, nonce)
    if (not _event_id(event_id) or not _hex(recipient_receipt_sha256) or not _hex(data_authorization_sha256)
            or not isinstance(text, str) or not 0 < len(text) <= 8000 or not text.strip()):
        raise ValueError("bounded feedback and its original delivery and data authorization are required")
    fields = dict(format=_FEEDBACK_FORMAT, event_id=event_id, product=grant.product,
                  package_sha256=grant.package_sha256, data_authorization_sha256=data_authorization_sha256,
                  recipient_receipt_sha256=recipient_receipt_sha256, text_sha256=fingerprint(text.encode()))
    event = _feedback_id(event_id)
    with channel.transaction() as db:
        _valid_at(grant, clock())
        row = db.execute("SELECT receipt FROM events WHERE id=? AND action=?", (_access_id(principal, nonce), _EVENT)).fetchone()
        access = json.loads(row[0]) if row else None
        if (not isinstance(access, dict) or access.get("grant_sha256") != digest(asdict(grant))
                or digest(access.get("receipt")) != recipient_receipt_sha256):
            raise ValueError("original local recipient access receipt and current authorization are required")
        envelope, _ = _active_package(channel, db, grant)
        now = clock()
        _valid_at(grant, now)
        access_body = _authorized_receipt(channel, access["receipt"], request, envelope, grant, now)
        previous = db.execute("SELECT receipt FROM events WHERE id=? AND action=?", (event, _FEEDBACK_EVENT)).fetchone()
        if previous is not None:
            saved = json.loads(previous[0])
            receipt = saved["receipt"]
            body = verify_recipient_feedback(channel.public, receipt)
            received_at = body["received_at"]
            if (body != dict(fields, received_at=received_at) or saved.get("text") != text
                    or not access_body["issued_at"] <= received_at <= now):
                raise ValueError("private feedback event id already identifies a different submission")
        else:
            body = dict(fields, received_at=now)
            receipt = dict(body=body, signature=channel.key.sign(canonical(body).encode()).hex())
            db.execute("INSERT INTO events VALUES (?,?,?)", (event, _FEEDBACK_EVENT, canonical(dict(text=text, receipt=receipt))))
        return receipt


def read_recipient_feedback(directory, public_key, *, event_id, product, package_sha256,
                            data_authorization_sha256):
    """Read an original signed envelope for a trusted observer's current data authorization."""
    if (not _event_id(event_id) or not _hex(public_key) or not _hex(package_sha256)
            or not _hex(data_authorization_sha256)):
        raise ValueError("exact event, candidate and verified data authorization are required")
    try:
        wire.ids(product)
    except Rejected as error:
        raise ValueError("invalid private recipient feedback product") from error
    ledger = _channel_directory(directory) / "channel.sqlite"
    if ledger.is_symlink() or not ledger.is_file():
        raise ValueError("private recipient feedback ledger is unavailable")

    scope = dict(event_id=event_id, product=product, package_sha256=package_sha256,
                 data_authorization_sha256=data_authorization_sha256)
    try:
        with closing(sqlite3.connect(ledger.as_uri() + "?mode=ro", uri=True)) as db:
            row = db.execute("""SELECT json_extract(events.receipt, '$.receipt')
                                FROM events JOIN signer ON signer.slot=1 AND signer.public=:public
                                WHERE events.id=:key AND events.action=:action
                                      AND json_extract(events.receipt, '$.receipt.body.product')=:product
                                      AND json_extract(events.receipt, '$.receipt.body.package_sha256')=:package_sha256
                                      AND json_extract(events.receipt, '$.receipt.body.data_authorization_sha256')=:data_authorization_sha256""",
                             dict(scope, key=_feedback_id(event_id), action=_FEEDBACK_EVENT, public=public_key)).fetchone()
    except sqlite3.Error as error:
        raise ValueError("private recipient feedback ledger is unavailable") from error
    if row is None or not isinstance(row[0], str):
        raise ValueError("no original private recipient feedback in the authorized scope")
    receipt = json.loads(row[0])
    body = verify_recipient_feedback(public_key, receipt)
    if any(body[key] != value for key, value in scope.items()):
        raise ValueError("private recipient feedback differs from the authorized scope")
    return receipt
