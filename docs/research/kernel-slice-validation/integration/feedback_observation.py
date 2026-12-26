"""Audit versioned O3 feedback and an independent decision from offline evidence."""

import argparse
from dataclasses import dataclass
from datetime import UTC, datetime
import json
from pathlib import Path
import re

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from collab_runtime.store import canonical, digest
from observability import _utc


IDENTITY = ("product", "candidate_sha256", "version", "scope")
PIN = re.compile(r"[0-9a-f]{64}")
RECEIPTED_PLAN = "o3-feedback-v2"


@dataclass(frozen=True)
class PrivateFeedbackArchive:
    """An owner-local observer's independently authorized historical read boundary."""

    directory: Path
    channel_public_key: str
    data_authorization_sha256: str


def _is_pin(value):
    return isinstance(value, str) and PIN.fullmatch(value) is not None


def _label(value):
    return isinstance(value, str) and bool(value.strip())


def _plan(frozen, expected_pin):
    if digest(frozen) != expected_pin:
        raise ValueError("input differs from the independently pinned frozen plan")
    if (
        frozen.get("schema") not in {"o3-feedback-v1", RECEIPTED_PLAN}
        or frozen.get("scope") not in {"private", "public"}
        or frozen.get("evidence_class") not in {"field", "fixture"}
        or not all(_label(frozen.get(k)) for k in ("author", "product", "version"))
        or not all(
            _is_pin(frozen.get(k))
            for k in (
                "candidate_sha256",
                "delivery_receipt_sha256",
                "data_authorization_sha256",
            )
        )
    ):
        raise ValueError(
            "incomplete frozen observation identity or authorization evidence"
        )
    frozen_at, start, end = (
        _utc(frozen.get(k)) for k in ("frozen_at", "period_start", "period_end")
    )
    if not frozen_at <= start < end:
        raise ValueError("the observation window must be fixed before it starts")

    members, sample, threshold = (
        frozen.get(k)
        for k in ("eligible_subjects", "min_observed", "min_completion_bps")
    )
    if (
        not isinstance(members, list)
        or not all(_is_pin(subject) for subject in members)
        or len(set(members)) != len(members)
        or type(sample) is not int
        or not 1 <= sample <= len(members)
        or type(threshold) is not int
        or not 1 <= threshold <= 10000
    ):
        raise ValueError(
            "expected a frozen denominator, minimum sample and positive completion threshold"
        )

    roles = ["observer", "reviewer"]
    if frozen["schema"] == RECEIPTED_PLAN:
        roles.append("delivery_attestor")
    signers = [frozen.get(role) for role in roles]
    for signer in signers:
        if (
            not isinstance(signer, dict)
            or not _label(signer.get("principal"))
            or not _is_pin(signer.get("public_key"))
        ):
            raise ValueError(
                "expected a named signer and corresponding pinned public key"
            )
    if len({frozen["author"], *(signer["principal"] for signer in signers)}) != len(
        roles
    ) + 1 or len({signer["public_key"] for signer in signers}) != len(roles):
        raise ValueError("expected independent evidence signers apart from the author")
    return frozen_at, start, end, set(members)


def _signed_body(envelope, signer):
    if (
        not isinstance(envelope, dict)
        or envelope.keys() != {"body", "signature"}
        or not isinstance(envelope["body"], dict)
    ):
        raise ValueError("invalid signed evidence envelope")
    body = envelope["body"]
    try:
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(signer["public_key"])).verify(
            bytes.fromhex(envelope["signature"]),
            canonical(body).encode(),
        )
    except (InvalidSignature, TypeError, ValueError) as exc:
        raise ValueError("evidence signature does not match the frozen signer") from exc
    return body


def _verify(envelope, signer, schema, plan_pin):
    body = _signed_body(envelope, signer)
    if (body.get("schema"), body.get("plan_sha256"), body.get("principal")) != (
        schema,
        plan_pin,
        signer["principal"],
    ):
        raise ValueError("signed evidence does not match the frozen plan and signer")
    return body


def _delivery(envelope, frozen, frozen_at, members):
    if envelope is None:
        raise ValueError("signed delivery evidence is required for this plan")
    attestor = frozen["delivery_attestor"]
    body = _signed_body(envelope, attestor)
    if digest(body) != frozen["delivery_receipt_sha256"]:
        raise ValueError("evidence differs from the independently pinned delivery")
    scope = (*IDENTITY, "data_authorization_sha256")
    if (
        body.keys() != {"schema", "principal", "verified_at", "recipients", *scope}
        or (body["schema"], body["principal"])
        != ("o3-delivery-v1", attestor["principal"])
        or any(body[key] != frozen[key] for key in scope)
        or not isinstance(body["recipients"], list)
        or not 1 <= len(body["recipients"]) <= len(members)
    ):
        raise ValueError(
            "delivery evidence differs from the exact scope or frozen audience"
        )
    verified_at = _utc(body["verified_at"])
    if verified_at > frozen_at:
        raise ValueError(
            "delivery evidence must have been verified before the plan was frozen"
        )
    recipients, pins = {}, set()
    for row in body["recipients"]:
        if (
            not isinstance(row, dict)
            or row.keys()
            != {
                "participant",
                "recipient_receipt_sha256",
                "access_ack_sha256",
                "received_at",
            }
            or not all(
                _is_pin(row[key])
                for key in (
                    "participant",
                    "recipient_receipt_sha256",
                    "access_ack_sha256",
                )
            )
        ):
            raise ValueError(
                "expected exact recipient receipt and confirmed access evidence"
            )
        participant, receipt, ack = (
            row[key]
            for key in ("participant", "recipient_receipt_sha256", "access_ack_sha256")
        )
        received_at = _utc(row["received_at"])
        if (
            participant not in members
            or participant in recipients
            or receipt == ack
            or pins & {receipt, ack}
            or received_at > verified_at
        ):
            raise ValueError(
                "recipient evidence is reused, outside the frozen audience or later than its verification"
            )
        recipients[participant] = (receipt, received_at)
        pins.update((receipt, ack))
    return recipients


def project_private_feedback(
    frozen, expected_pin, signed_delivery, receipt, *, channel_public_key
):
    """Map a channel-signed receipt to an O3 event for the independent observer."""
    frozen_at, start, end, members = _plan(frozen, expected_pin)
    if (frozen["schema"], frozen["scope"]) != (RECEIPTED_PLAN, "private"):
        raise ValueError("expected a private observation with attested deliveries")
    recipients = _delivery(signed_delivery, frozen, frozen_at, members)
    return _project_private_feedback(frozen, recipients, start, end, receipt, channel_public_key)


def _project_private_feedback(frozen, recipients, start, end, receipt, channel_public_key):
    from private_release_access import verify_recipient_feedback

    body = verify_recipient_feedback(channel_public_key, receipt)
    received_scope = (
        body["product"], body["package_sha256"], body["data_authorization_sha256"]
    )
    frozen_scope = (
        frozen["product"], frozen["candidate_sha256"], frozen["data_authorization_sha256"]
    )
    if received_scope != frozen_scope:
        raise ValueError("private feedback differs from the frozen product or data scope")

    receipt_pin = body["recipient_receipt_sha256"]
    recipient = next(
        (
            (participant, when)
            for participant, (pin, when) in recipients.items()
            if pin == receipt_pin
        ),
        None,
    )
    try:
        instant = datetime.fromtimestamp(body["received_at"], UTC)
    except (OverflowError, OSError, ValueError) as error:
        raise ValueError("invalid private feedback time") from error
    if recipient is None or instant < recipient[1] or not start <= instant < end:
        raise ValueError("private feedback is outside the attested delivery or observation window")

    return {
        **{key: frozen[key] for key in IDENTITY},
        "event_id": body["event_id"],
        "participant": recipient[0],
        "observed_at": instant.isoformat().replace("+00:00", "Z"),
        "kind": "user_feedback",
        "recipient_receipt_sha256": receipt_pin,
        "source_receipt_sha256": digest(receipt),
    }


def _event(row, observed_at):
    if not _label(row.get("event_id")) or not _is_pin(row.get("participant")):
        raise ValueError("expected an attributable event id and pseudonymous subject")
    instant = _utc(row.get("observed_at"))
    if instant > observed_at:
        raise ValueError("event is later than its trusted export")
    kind, outcome = row.get("kind"), row.get("outcome")
    if kind not in {"verified_use", "user_feedback", "qa"}:
        raise ValueError("unknown observation kind")
    if (kind == "verified_use" and outcome not in {"completed", "failed"}) or (
        kind != "verified_use" and outcome is not None
    ):
        raise ValueError("only verified use records a core task outcome")
    return instant, kind


def _source_coverage(export, exported_at):
    try:
        covered_from = _utc(export.get("covered_from"))
        covered_through = _utc(export.get("covered_through"))
    except ValueError as error:
        raise ValueError("expected signed UTC source coverage bounds") from error
    if not covered_from < covered_through <= exported_at:
        raise ValueError("source coverage must be ordered and end by export time")
    return covered_from, covered_through


def _count(frozen, export, exported_at, start, end, members, deliveries):
    observed, completed = set(), set()
    feedback = {}
    prior, accepted_use = {}, set()
    duplicate_count = excluded_count = 0
    scope = tuple(frozen[field] for field in IDENTITY)
    events = export.get("events")
    if not isinstance(events, list) or any(not isinstance(row, dict) for row in events):
        raise ValueError("expected an observation event list")
    for row in events:
        instant, kind = _event(row, exported_at)
        event_id, participant = row["event_id"], row["participant"]
        if event_id in prior:
            if prior[event_id] != digest(row):
                raise ValueError("same event id has conflicting evidence")
            duplicate_count += 1
            continue
        prior[event_id] = digest(row)
        if (
            kind == "qa"
            or participant not in members
            or not start <= instant < end
            or tuple(row.get(field) for field in IDENTITY) != scope
        ):
            excluded_count += 1
            continue
        if deliveries is not None:
            delivery = deliveries.get(participant)
            if (
                delivery is None
                or row.get("recipient_receipt_sha256") != delivery[0]
                or instant < delivery[1]
            ):
                excluded_count += 1
                continue
        if kind == "user_feedback":
            feedback[event_id] = row
            continue
        accepted_use.add(event_id)
        observed.add(participant)
        if row["outcome"] == "completed":
            completed.add(participant)
    return (
        {
            "observed_subjects": len(observed),
            "completed_subjects": len(completed),
            "feedback_events": len(feedback),
            "duplicate_deliveries": duplicate_count,
            "excluded_events": excluded_count,
        },
        accepted_use,
        accepted_use | feedback.keys(),
        feedback,
    )


def _verify_private_custody(archive, frozen, deliveries, start, end, feedback):
    from private_release_access import read_recipient_feedback

    if (
        type(archive) is not PrivateFeedbackArchive
        or deliveries is None or frozen["scope"] != "private"
        or not _is_pin(archive.channel_public_key)
        or archive.data_authorization_sha256 != frozen["data_authorization_sha256"]
    ):
        raise ValueError("private feedback custody requires the currently authorized exact private plan scope")
    source_pins = set()
    for event_id, row in feedback.items():
        receipt = read_recipient_feedback(
            archive.directory, archive.channel_public_key, event_id=event_id, product=frozen["product"],
            package_sha256=frozen["candidate_sha256"], data_authorization_sha256=archive.data_authorization_sha256,
        )
        projected = _project_private_feedback(frozen, deliveries, start, end, receipt, archive.channel_public_key)
        source_pin = projected["source_receipt_sha256"]
        if projected != row or source_pin in source_pins:
            raise ValueError("signed observation differs from its original private feedback receipt")
        source_pins.add(source_pin)


def _decision(
    envelope,
    frozen,
    pin,
    observation_pin,
    exported_at,
    as_of,
    admitted,
    actual_use,
    meets_criteria,
):
    body = _verify(envelope, frozen["reviewer"], "o3-decision-v1", pin)
    if body.get("observation_sha256") != observation_pin:
        raise ValueError("decision is about a different observation export")
    decided_at = _utc(body.get("decided_at"))
    if not exported_at <= decided_at <= as_of:
        raise ValueError("decision must follow the export and have already occurred")
    action, reason, ids = (
        body.get(k) for k in ("action", "reason", "evidence_event_ids")
    )
    if action not in {"continue", "revise", "stop"} or not _label(reason):
        raise ValueError("expected a reasoned continue, revise or stop decision")
    if (
        not isinstance(ids, list)
        or not all(_label(key) for key in ids)
        or len(set(ids)) != len(ids)
        or not set(ids) <= admitted
        or not set(ids) & actual_use
    ):
        raise ValueError("decision must cite eligible evidence of actual use")
    cost_pin = body.get("cost_review_sha256")
    if action == "continue" and (not meets_criteria or not _is_pin(cost_pin)):
        raise ValueError(
            "continuing requires frozen completion criteria and linked cost review"
        )
    if cost_pin is not None and not _is_pin(cost_pin):
        raise ValueError("invalid cost review digest")
    return {
        "action": action,
        "reviewer": body["principal"],
        "decided_at": decided_at.isoformat(),
        "decision_sha256": digest(body),
        "cost_review_sha256": cost_pin,
    }


def audit(
    frozen,
    expected_pin,
    signed_observation,
    signed_decision=None,
    *,
    as_of,
    signed_delivery=None,
    private_feedback_archive=None,
):
    """Check pinned evidence and count unique users without exposing raw feedback."""
    frozen_at, start, end, members = _plan(frozen, expected_pin)
    deliveries = None
    if frozen["schema"] == RECEIPTED_PLAN:
        deliveries = _delivery(signed_delivery, frozen, frozen_at, members)
    export = _verify(
        signed_observation, frozen["observer"], "o3-observation-v1", expected_pin
    )
    exported_at = _utc(export.get("exported_at"))
    if not frozen_at <= exported_at <= as_of:
        raise ValueError(
            "trusted export time is outside the available observation period"
        )
    coverage = _source_coverage(export, exported_at) if deliveries is not None else None
    count_from, count_until = start, end
    coverage_complete = False
    if coverage is not None:
        covered_from, covered_through = coverage
        count_from, count_until = max(start, covered_from), min(end, covered_through)
        coverage_complete = covered_from <= start and end <= covered_through
    counts, actual_use, admitted, feedback = _count(
        frozen, export, exported_at, count_from, count_until, members, deliveries
    )
    if private_feedback_archive is not None:
        _verify_private_custody(private_feedback_archive, frozen, deliveries, count_from, count_until, feedback)
        counts["verified_private_feedback_events"] = len(feedback)
    evidence_pin = digest(export)
    meets = counts["completed_subjects"] * 10000 >= frozen["min_completion_bps"] * len(
        members
    )
    summary = {
        **{
            key: frozen[key]
            for key in (
                *IDENTITY,
                "evidence_class",
                "delivery_receipt_sha256",
                "data_authorization_sha256",
            )
        },
        **counts,
        "plan_sha256": expected_pin,
        "delivery_verified": deliveries is not None,
        "observation_sha256": evidence_pin,
        "frozen_denominator": len(members),
        "period_start": start.isoformat(),
        "period_end": end.isoformat(),
        "covered_from": coverage[0].isoformat() if coverage else None,
        "covered_through": coverage[1].isoformat() if coverage else None,
        "coverage_complete": coverage_complete,
        "minimum_sample_met": counts["observed_subjects"] >= frozen["min_observed"],
        "completion_criteria_met": meets,
        "decision": None,
    }
    if frozen["evidence_class"] == "fixture":
        status = "fixture"
    elif deliveries is None:
        status = "legacy_unbound_delivery"
    elif as_of < end:
        status = "waiting_for_window"
    elif not coverage_complete:
        status = "waiting_for_source_coverage"
    elif not summary["minimum_sample_met"]:
        status = "needs_use_evidence"
    elif signed_decision is None:
        status = "waiting_for_independent_decision"
    else:
        summary["decision"] = _decision(
            signed_decision,
            frozen,
            expected_pin,
            evidence_pin,
            exported_at,
            as_of,
            admitted,
            actual_use,
            meets,
        )
        status = "decision_verified"
    return {**summary, "status": status}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument(
        "--plan-sha256",
        required=True,
        help="canonical SHA-256 from the pre-window approval",
    )
    parser.add_argument("--observation", type=Path, required=True)
    parser.add_argument(
        "--delivery", type=Path, help="independently signed recipient delivery evidence"
    )
    parser.add_argument("--decision", type=Path)
    parser.add_argument("--private-feedback-directory", type=Path)
    parser.add_argument("--private-feedback-public-key")
    parser.add_argument("--private-feedback-authorization-sha256")
    args = parser.parse_args()
    archive = (args.private_feedback_directory, args.private_feedback_public_key,
               args.private_feedback_authorization_sha256)
    if any(value is not None for value in archive) and not all(archive):
        parser.error("private feedback custody requires the directory, public key and current data authorization pin")
    plan, observed = (
        json.loads(path.read_bytes()) for path in (args.plan, args.observation)
    )
    decision = json.loads(args.decision.read_bytes()) if args.decision else None
    delivery = json.loads(args.delivery.read_bytes()) if args.delivery else None
    print(
        json.dumps(
            audit(
                plan,
                args.plan_sha256,
                observed,
                decision,
                as_of=datetime.now(UTC),
                signed_delivery=delivery,
                private_feedback_archive=PrivateFeedbackArchive(*archive) if all(archive) else None,
            ),
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
