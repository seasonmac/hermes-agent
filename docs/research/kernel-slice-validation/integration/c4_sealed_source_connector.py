"""Apply a sealed exact GitHub issue capture to its accepted local C4 source."""

from copy import copy
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from hashlib import sha256
import json

from collab_runtime import collaboration, wire
from collab_runtime.feishu_bridge import _BoundStore
from collab_runtime.store import Rejected, digest, record

from private_evidence_handoff import capture_set
from private_primary_evidence_identity import API, _unique_fields, verified
from source_revalidation import SourceRevalidation, _accepted_attempt


@dataclass(frozen=True)
class CaptureScope:
    mission: str
    collaboration: str
    collaboration_version: int
    source_url: str
    accepted_attempt: str
    action: str
    event_id: str
    expected_version: int


@dataclass(frozen=True)
class CaptureGrant:
    """A trusted controller's current grant and independent archive seal."""

    principal: str
    scope: CaptureScope
    native_receipt_sha256: str


_EVENT = "c4_sealed_source_applied"


def _authorize(scope, principal, grant, receipt):
    if (
        type(grant) is not CaptureGrant
        or type(scope) is not CaptureScope
        or type(grant.scope) is not CaptureScope
        or grant.principal != principal
        or type(receipt) is not bytes
        or sha256(receipt).hexdigest() != grant.native_receipt_sha256
        or digest(asdict(scope)) != digest(asdict(grant.scope))
    ):
        raise Rejected("unauthorized_source_capture")
    wire.ids(
        scope.mission,
        scope.collaboration,
        scope.accepted_attempt,
        scope.event_id,
        principal,
    )
    if (
        type(scope.expected_version) is not int
        or scope.action not in ("bind", "observe")
        or (
            scope.expected_version != 0
            if scope.action == "bind"
            else scope.expected_version < 1
        )
    ):
        raise Rejected("revision_conflict")


def _capture(scope, receipt_bytes, raw, seal):
    url = scope.source_url
    match = API.fullmatch(url) if isinstance(url, str) else None
    if not match or match[2] in (".", ".."):
        raise Rejected("invalid_source_identity")
    try:
        receipt = json.loads(receipt_bytes, object_pairs_hook=_unique_fields)
        if receipt["status"] != "completed" or receipt["mode"] != "public_research":
            raise ValueError("capture requires a sealed terminal research receipt")
        (cap,) = [item for item in receipt["captures"] if item["requested_url"] == url]
        if cap.get("mime") != "application/json":
            raise ValueError("capture requires an exact JSON issue")
        sources = capture_set([url], receipt, lambda _: raw)
        proof = verified(
            {"primary_request_url": url, "sources": [url]},
            {url: sources[url][0]},
            receipts=[receipt],
        )
        timestamp = datetime.fromisoformat(cap["at"])
        if timestamp.utcoffset() != timedelta(0):
            raise ValueError("capture requires an explicit UTC timestamp")
    except (KeyError, AttributeError, TypeError, ValueError, RecursionError) as error:
        raise Rejected("unverified_source_capture") from error
    source_id = "gh-issue:" + digest([match[1].lower(), match[2].lower(), match[3]])
    return (
        source_id,
        timestamp,
        {
            "source_url": url,
            "content_sha256": proof["sha256"],
            "native_receipt_sha256": seal,
        },
    )


def _replay(db, mission, subject, fingerprint):
    rows = db.execute(
        "SELECT details FROM journal WHERE mission=? AND subject=? AND event=?",
        (mission, subject, _EVENT),
    ).fetchall()
    if not rows:
        return None
    if len(rows) != 1:
        raise Rejected("source_capture_conflict")
    item = json.loads(rows[0][0])
    if item["fingerprint"] != fingerprint:
        raise Rejected("source_capture_conflict")
    return item["result"]


def _source_state(db, scope, source_id, baseline, capture, captured_at):
    current = db.execute(
        "SELECT * FROM source_freshness WHERE mission=? AND source=?",
        (scope.mission, source_id),
    ).fetchone()
    if scope.action == "bind":
        if baseline != capture:
            raise Rejected("unverified_source_acceptance")
        if current:
            raise Rejected("source_capture_conflict")
        return
    if not current or current["accepted_attempt"] != scope.accepted_attempt:
        raise Rejected("unverified_source_acceptance")
    previous = db.execute(
        """SELECT details FROM journal WHERE mission=? AND event=?
           AND json_extract(details,'$.source_id')=? ORDER BY seq DESC LIMIT 1""",
        (scope.mission, _EVENT, source_id),
    ).fetchone()
    if not previous:
        raise Rejected("unverified_source_acceptance")
    history = json.loads(previous[0])
    original = history["baseline"]
    last = history["result"]
    if (
        baseline != original
        or original["source_url"] != scope.source_url
        or current["content_sha256"] != last["capture"]["content_sha256"]
        or current["version"] != last["version"]
    ):
        raise Rejected("unverified_source_acceptance")
    if scope.expected_version != current["version"]:
        raise Rejected("revision_conflict")
    if captured_at <= last["captured_at_utc"]:
        raise Rejected("stale_source_capture")


def apply_sealed_capture(
    kernel, *, principal, scope, grant, native_receipt, captured_bytes
):
    """Consume a preverified grant, an independently sealed receipt and its exact raw source."""
    _authorize(scope, principal, grant, native_receipt)
    source_id, timestamp, capture = _capture(
        scope,
        native_receipt,
        captured_bytes,
        grant.native_receipt_sha256,
    )
    captured_at = timestamp.isoformat(timespec="microseconds")
    fingerprint = digest(asdict(grant))
    subject = digest([scope.mission, scope.event_id])
    with kernel.store.transaction() as db:
        contract = db.execute(
            "SELECT collaboration,collaboration_version,collaboration_closed FROM missions WHERE id=?",
            (scope.mission,),
        ).fetchone()
        if not contract or contract["collaboration"] != scope.collaboration:
            raise Rejected("unauthorized_source_capture")
        collaboration.require_open(contract)
        collaboration.require_version(contract, scope.collaboration_version)
        if timestamp.timestamp() > kernel.clock():
            raise Rejected("unverified_source_capture")
        accepted = _accepted_attempt(db, scope.mission, scope.accepted_attempt)
        baseline = json.loads(accepted["result"]).get("source_evidence")
        if cached := _replay(db, scope.mission, subject, fingerprint):
            return cached
        bound = copy(kernel)
        bound.store = _BoundStore(db)
        service = SourceRevalidation(
            bound,
            observation_grants={(scope.mission, source_id, principal)},
        )
        _source_state(db, scope, source_id, baseline, capture, captured_at)
        if scope.action == "bind":
            result = service.bind(
                scope.mission,
                source_id,
                principal=principal,
                content_sha256=capture["content_sha256"],
                accepted_attempt=scope.accepted_attempt,
            )
        else:
            result = service.observe(
                scope.mission,
                source_id,
                subject,
                principal=principal,
                expected_version=scope.expected_version,
                content_sha256=capture["content_sha256"],
            )
        result.update(capture=capture, captured_at_utc=captured_at, source_id=source_id)
        record(
            db,
            scope.mission,
            _EVENT,
            subject,
            fingerprint=fingerprint,
            source_id=source_id,
            baseline=baseline,
            result=result,
        )
        return result
