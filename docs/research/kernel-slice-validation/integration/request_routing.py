"""Opt-in request routing below an authenticated collaboration controller."""

import json
from dataclasses import asdict, dataclass

from collab_runtime import collaboration, messaging, wire
from collab_runtime.store import MAX_SQLITE_INTEGER, Rejected, digest, one, record


_ROUTER_HARNESS = "collaboration-router"
_CLARIFY = "clarification_required"
_MAX_REQUEST_CHARS = 65536
_MAX_ROUTER_CHARS = 8192


@dataclass(frozen=True)
class RouterAllowance:
    binding: str
    reserve: int


def _active_source(db, source):
    collaboration.require_open(source)
    if source["paused"]:
        raise Rejected("paused")
    if source["state"] != "running" or source["disposed"]:
        raise Rejected("inactive_sender")
    current = one(
        db,
        """SELECT m.control_version,b.harness FROM bindings b JOIN missions m ON m.id=b.mission
           WHERE b.id=? AND b.mission=?""",
        (source["binding"], source["mission"]),
    )
    if current["harness"] == _ROUTER_HARNESS:
        raise Rejected("advisory_source")
    if current["control_version"] != source["control_version"]:
        raise Rejected("revision_conflict")


def _read_event(db, mission, event, subject):
    row = db.execute(
        "SELECT details FROM journal WHERE mission=? AND event=? AND subject=?",
        (mission, event, subject),
    ).fetchone()
    return json.loads(row["details"]) if row else None


def _previous_owner(db, source, previous_message):
    row = db.execute(
        """SELECT s.owner FROM requests r JOIN messages m ON m.mission=r.mission AND m.id=r.message_id
           JOIN steps s ON s.mission=m.mission AND s.id=m.target_step
           JOIN attempts a ON a.id=m.source_attempt
           WHERE r.mission=? AND r.message_id=? AND r.sender=? AND a.step=?""",
        (source["mission"], previous_message, source["owner"], source["step"]),
    ).fetchone()
    if row is None:
        raise Rejected("routing_reference_mismatch")
    return row["owner"]


def _request(db, source, envelope, recipient, now):
    return messaging.request(
        db,
        source["id"],
        envelope["message_id"],
        envelope["request_id"],
        recipient,
        envelope["body"],
        envelope["deadline"],
        now,
        envelope["collaboration_version"],
    )


def _recommendation(db, mission, attempt_id, request_id, candidates):
    row = one(
        db,
        """SELECT a.state,a.disposed,a.native_id,a.terminal_fingerprint,s.result_attempt,s.result
           FROM attempts a JOIN steps s ON s.mission=a.mission AND s.id=a.step
           WHERE a.mission=? AND a.id=?""",
        (mission, attempt_id),
    )
    if (
        row["state"] != "completed"
        or row["disposed"]
        or not row["native_id"]
        or row["result_attempt"] != attempt_id
        or row["result"] is None
    ):
        raise Rejected("router_result_unavailable")
    result = json.loads(row["result"])
    if (
        digest(["completed", result, None]) != row["terminal_fingerprint"]
        or not isinstance(result, dict)
        or result.keys() != {"request_id", "recipient", "reason"}
        or result["request_id"] != request_id
        or (result["recipient"] is not None and result["recipient"] not in candidates)
        or not isinstance(result["reason"], str)
        or not 0 < len(result["reason"].strip()) <= 512
    ):
        raise Rejected("router_recommendation_out_of_scope")
    return result


class RequestRouting:
    """Direct requests use the normal inbox. A Router only creates an advisory Attempt.

    The adapter passes an authenticated principal and a transport-validated
    mention. Allowances come from the controller and authorize exactly one
    reserved routing Attempt per original request and dedicated binding.
    """

    def __init__(self, kernel, *, router_allowances):
        self.kernel = kernel
        self.router_allowances = dict(router_allowances)

    def route(
        self,
        mission,
        collaboration_id,
        source_attempt,
        request_id,
        message_id,
        *,
        principal,
        body,
        mentioned_member=None,
        previous_message=None,
        deadline=None,
        expected_collaboration_version=1,
    ):
        wire.ids(principal, message_id, request_id)
        for optional_id in (
            mission,
            collaboration_id,
            source_attempt,
            mentioned_member,
            previous_message,
        ):
            if optional_id is not None:
                wire.ids(optional_id)
        if (
            not isinstance(body, str)
            or not body.strip()
            or len(body) > _MAX_REQUEST_CHARS
        ):
            raise Rejected("invalid_message")
        if deadline is not None and (
            type(deadline) is not int or not 0 < deadline <= MAX_SQLITE_INTEGER
        ):
            raise Rejected("invalid_deadline")
        if (
            type(expected_collaboration_version) is not int
            or expected_collaboration_version < 1
        ):
            raise Rejected("revision_conflict")
        if None in (mission, collaboration_id, source_attempt):
            return {"state": _CLARIFY}
        envelope = {
            "source_attempt": source_attempt,
            "request_id": request_id,
            "message_id": message_id,
            "body": body,
            "mentioned_member": mentioned_member,
            "previous_message": previous_message,
            "deadline": deadline,
            "collaboration_version": expected_collaboration_version,
        }
        subject = digest([principal, request_id])
        with self.kernel.store.transaction() as db:
            try:
                source = messaging._source(db, source_attempt)
            except Rejected as error:
                if error.code != "not_found":
                    raise
                return {"state": _CLARIFY}
            if (source["mission"], source["collaboration"]) != (
                mission,
                collaboration_id,
            ):
                return {"state": _CLARIFY}
            if source["owner"] != principal:
                raise Rejected("unauthorized_routing")
            previous = _read_event(db, mission, "request_routed", subject)
            if previous:
                if previous["envelope"] != envelope:
                    raise Rejected("id_conflict")
                return previous["receipt"]
            now = self.kernel.clock()
            _active_source(db, source)
            collaboration.require_version(source, expected_collaboration_version)
            if deadline is not None and deadline <= now:
                raise Rejected("invalid_deadline")

            candidates = sorted(set(json.loads(source["members"])) - {principal})
            owner = (
                _previous_owner(db, source, previous_message)
                if previous_message
                else None
            )
            if owner and mentioned_member and owner != mentioned_member:
                raise Rejected("routing_recipient_conflict")
            recipient = owner or mentioned_member
            if recipient and recipient not in candidates:
                raise Rejected("unknown_recipient")
            allowance = self.router_allowances.get(
                (mission, collaboration_id, principal)
            )
            if not recipient and (
                allowance is None or len(body) > _MAX_ROUTER_CHARS or not candidates
            ):
                return {"state": _CLARIFY}

            _check_message_id(db, mission, message_id)
            policy = None
            if recipient:
                result = {
                    "state": "direct",
                    "recipient": recipient,
                    "request_receipt": _request(db, source, envelope, recipient, now),
                }
            else:
                result = self._register(
                    db, source, envelope, subject, candidates, allowance
                )
                policy = asdict(allowance)
            record(
                db,
                mission,
                "request_routed",
                subject,
                envelope=envelope,
                receipt=result,
                policy=policy,
            )
            return result

    def _register(self, db, source, envelope, subject, candidates, allowance):
        mission = source["mission"]
        wire.ids(allowance.binding)
        slot = one(
            db,
            "SELECT agent,harness,native_target FROM bindings WHERE mission=? AND id=?",
            (mission, allowance.binding),
        )
        if slot["harness"] != _ROUTER_HARNESS or slot["native_target"] is not None:
            raise Rejected("router_binding_required")
        identity = "route:" + digest([mission, subject])
        self.kernel._add_step(
            db, mission, identity, slot["agent"], source["collaboration_version"]
        )
        attempt = self.kernel._admit(
            db,
            mission,
            identity,
            identity,
            allowance.binding,
            {
                "action": "suggest_request_recipient",
                "request_id": envelope["request_id"],
                "body": envelope["body"],
                "candidate_members": candidates,
            },
            reserve=allowance.reserve,
        )
        return {"state": "routing_registered", "attempt_id": attempt.attempt_id}

    def apply_recommendation(self, mission, source_attempt, request_id, *, principal):
        wire.ids(mission, source_attempt, request_id, principal)
        subject = digest([principal, request_id])
        with self.kernel.store.transaction() as db:
            source = messaging._source(db, source_attempt)
            if (source["mission"], source["owner"]) != (mission, principal):
                raise Rejected("unauthorized_routing")
            routing = _read_event(db, mission, "request_routed", subject)
            if (
                not routing
                or routing["policy"] is None
                or routing["envelope"]["source_attempt"] != source_attempt
            ):
                raise Rejected("router_result_unavailable")
            previous = _read_event(
                db, mission, "routing_recommendation_applied", subject
            )
            if previous:
                return previous
            allowance = self.router_allowances.get(
                (mission, source["collaboration"], principal)
            )
            if allowance is None or asdict(allowance) != routing["policy"]:
                raise Rejected("router_not_authorized")
            _active_source(db, source)
            envelope = routing["envelope"]
            collaboration.require_version(source, envelope["collaboration_version"])
            now = self.kernel.clock()
            if envelope["deadline"] is not None and envelope["deadline"] <= now:
                raise Rejected("invalid_deadline")
            attempt_id = routing["receipt"]["attempt_id"]
            candidates = sorted(set(json.loads(source["members"])) - {principal})
            result = _recommendation(db, mission, attempt_id, request_id, candidates)
            recipient = result["recipient"]
            receipt = {"state": _CLARIFY, "recommendation": result}
            if recipient is not None:
                receipt.update(
                    state="admitted",
                    recipient=recipient,
                    request_receipt=_request(db, source, envelope, recipient, now),
                )
            record(db, mission, "routing_recommendation_applied", subject, **receipt)
            return receipt


def _check_message_id(db, mission, message_id):
    wire.assert_unused(db, mission, message_id)
    if db.execute(
        """SELECT 1 FROM journal WHERE mission=? AND event='request_routed'
           AND json_extract(details,'$.envelope.message_id')=?""",
        (mission, message_id),
    ).fetchone():
        raise Rejected("message_id_conflict")
