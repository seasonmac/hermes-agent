"""Controller-owned adapter for one bounded advisory turn and original-input recovery."""

from dataclasses import asdict, dataclass, replace
import json
import re

from collab_runtime import collaboration, messaging, runner, wire
from collab_runtime.kernel import _budget, _check_native_identity, _record_usage
from collab_runtime.native import HERMES_USAGE_PREFIX, HermesAdapter, Observation
from collab_runtime.native_results import goal_result
from collab_runtime.store import MAX_SQLITE_INTEGER, Rejected, digest, one, record

from request_routing import RouterAllowance, _ROUTER_HARNESS, _active_source


@dataclass(frozen=True)
class AdvisoryRequest:
    mission: str
    collaboration: str
    source_attempt: str
    request_id: str
    principal: str


@dataclass(frozen=True)
class AdvisoryRoute:
    binding: str
    node: str
    authority: str
    session_id: str
    submission_principal: str
    policy_sha256: str
    max_tokens: int


_ROUTE = "c4_advisory_route_frozen"
_HANDOFF = "c4_advisory_native_handoff"
_OVERAGE = "c4_advisory_usage_limit_exceeded"
_EXPIRED = "router_deadline_elapsed"
_LEGACY_FUNCTION_KEYS = {"function_call", "function_calls"}


def _event(db, mission, kind, subject):
    rows = db.execute(
        "SELECT details FROM journal WHERE mission=? AND event=? AND subject=?",
        (mission, kind, subject),
    ).fetchall()
    if len(rows) > 1:
        raise Rejected("router_route_conflict")
    return json.loads(rows[0][0]) if rows else None


def _check_port(request, route, transport):
    if type(request) is not AdvisoryRequest or type(route) is not AdvisoryRoute:
        raise Rejected("router_route_unavailable")
    wire.ids(
        *asdict(request).values(),
        route.binding,
        route.node,
        route.authority,
        route.session_id,
    )
    principal = route.submission_principal
    if (
        not isinstance(principal, str)
        or not principal
        or not principal.isprintable()
        or principal != principal.strip()
        or not isinstance(route.policy_sha256, str)
        or not re.fullmatch(r"[0-9a-f]{64}", route.policy_sha256)
        or type(route.max_tokens) is not int
        or not 0 < route.max_tokens <= MAX_SQLITE_INTEGER
        or getattr(transport, "route", None) != route
        or not callable(getattr(transport, "submit_advisory", None))
        or not callable(getattr(transport, "lookup_advisory_receipt", None))
    ):
        raise Rejected("router_route_unavailable")


def _job(db, request, route):
    mission = request.mission
    subject = digest([request.principal, request.request_id])
    registered = _event(db, mission, "request_routed", subject)
    origin = messaging._source(db, request.source_attempt)
    if (
        not registered
        or not registered["policy"]
        or registered["receipt"]["state"] != "routing_registered"
        or registered["envelope"]["source_attempt"] != request.source_attempt
        or registered["envelope"]["request_id"] != request.request_id
        or registered["envelope"]["mentioned_member"] is not None
        or registered["envelope"]["previous_message"] is not None
        or (origin["mission"], origin["collaboration"], origin["owner"])
        != (mission, request.collaboration, request.principal)
        or digest(json.loads(origin["payload"])) != origin["payload_hash"]
    ):
        raise Rejected("unauthorized_routing")
    attempt = registered["receipt"]["attempt_id"]
    row = db.execute(
        """SELECT a.*, b.node,b.harness,b.native_target FROM attempts a
           JOIN bindings b ON a.binding=b.id AND a.mission=b.mission
           WHERE a.mission=? AND a.id=?""",
        (mission, attempt),
    ).fetchone()
    if (
        not row
        or attempt != "route:" + digest([mission, subject])
        or row["step"] != attempt
        or (row["binding"], row["node"], row["harness"], row["native_target"])
        != (route.binding, route.node, _ROUTER_HARNESS, None)
        or registered["policy"]
        != asdict(RouterAllowance(route.binding, row["reserve"]))
        or route.max_tokens > row["reserve"]
    ):
        raise Rejected("router_route_conflict")
    payload = json.loads(row["payload"])
    candidates = payload.get("candidate_members")
    envelope = registered["envelope"]
    if (
        not isinstance(candidates, list)
        or not candidates
        or not all(isinstance(item, str) and item for item in candidates)
        or candidates != sorted(set(candidates))
        or request.principal in candidates
        or payload
        != dict(
            action="suggest_request_recipient",
            request_id=request.request_id,
            body=envelope["body"],
            candidate_members=candidates,
            messages=[],
        )
        or digest(payload) != row["payload_hash"]
    ):
        raise Rejected("router_route_conflict")
    proof = dict(
        request=asdict(request),
        route=asdict(route),
        attempt=attempt,
        registered_sha256=digest(registered),
        payload_sha256=row["payload_hash"],
        source_payload_sha256=origin["payload_hash"],
        source_native_id=origin["native_id"],
    )
    return origin, row, envelope, proof


def _require_active(db, origin, row, envelope):
    _active_source(db, origin)
    collaboration.require_version(origin, envelope["collaboration_version"])
    expected = sorted(set(json.loads(origin["members"])) - {origin["owner"]})
    if json.loads(row["payload"])["candidate_members"] != expected:
        raise Rejected("router_route_conflict")
    if row["cancel_requested"] or row["disposed"]:
        raise Rejected("inactive_router_attempt")


def _deadline_elapsed(envelope, now):
    return envelope["deadline"] is not None and now >= envelope["deadline"]


def _expire_pending(db, origin, row, envelope, proof):
    mission, attempt = row["mission"], row["id"]
    expiry = dict(
        submitted=False,
        reason=_EXPIRED,
        deadline=envelope["deadline"],
        route_sha256=digest(proof),
    )
    previous = _event(db, mission, "unclaimed_cancelled", attempt)
    if previous and previous.get("reason") == _EXPIRED:
        _require_active(db, origin, row, envelope)
        if (
            previous != expiry
            or row["state"] != "cancelled"
            or row["native_id"] is not None
        ):
            raise Rejected("router_route_conflict")
        return True
    if row["state"] != "pending":
        return False
    _require_active(db, origin, row, envelope)
    if (
        previous is not None
        or row["native_id"] is not None
        or row["coverage_complete"]
        or row["control_version"] != origin["control_version"]
        or _event(db, mission, _HANDOFF, attempt) is not None
    ):
        raise Rejected("router_route_conflict")
    changed = db.execute(
        """UPDATE steps SET state='blocked',blocked_reason=?
           WHERE mission=? AND id=? AND state='running'""",
        (_EXPIRED, mission, row["step"]),
    ).rowcount
    if changed != 1:
        raise Rejected("router_route_conflict")
    db.execute("DELETE FROM consumptions WHERE attempt=?", (attempt,))
    db.execute(
        "UPDATE attempts SET state='cancelled',coverage_complete=1 WHERE id=?",
        (attempt,),
    )
    record(db, mission, "unclaimed_cancelled", attempt, **expiry)
    return True


def _native_ref(receipt, route):
    ref = receipt.get("ref") if isinstance(receipt, dict) else None
    return isinstance(ref, dict) and (ref.get("profile_id"), ref.get("session_id")) == (
        route.authority,
        route.session_id,
    )


def _measured_local_usage(receipt, native_id):
    usage = receipt.get("usage")
    if not isinstance(usage, dict):
        return None
    counts = tuple(usage.get(key) for key in ("input_tokens", "output_tokens", "total_tokens"))
    if not all(type(count) is int and count >= 0 for count in counts):
        return None
    inputs, outputs, total = counts
    if total > 0 and inputs + outputs == total:
        return HERMES_USAGE_PREFIX + native_id, total
    return None


def _recommendation(observation, claim):
    unknown = Observation(observation.native_id, "unknown")
    if observation.status in ("running", "unknown"):
        return observation
    if not observation.partial_usage:
        return unknown
    if observation.status != "completed":
        return observation
    native = observation.result
    if not isinstance(native, dict):
        return unknown
    response = native.get("final_response")
    messages = native.get("messages")
    if (
        not isinstance(response, str)
        or len(response) > 4096
        or not isinstance(messages, list)
        or len(messages) != 1
        or not isinstance(messages[0], dict)
        or messages[0].get("role") != "assistant"
        or messages[0].get("content") != response
        or not _LEGACY_FUNCTION_KEYS.isdisjoint(messages[0])
        or not _LEGACY_FUNCTION_KEYS.isdisjoint(native)
        or messages[0].get("tool_calls")
        or native.get("tools")
        or native.get("tool_calls")
        or native.get("partial")
        or native.get("completed") is False
    ):
        return unknown
    try:
        advice = goal_result(native, "hermes")
    except Rejected:
        return unknown
    if advice.keys() != {"request_id", "recipient", "reason"}:
        return unknown
    recipient, reason = advice["recipient"], advice["reason"]
    if (
        advice["request_id"] != claim.payload["request_id"]
        or (
            recipient is not None
            and recipient not in claim.payload["candidate_members"]
        )
        or not isinstance(reason, str)
        or not 0 < len(reason.strip()) <= 512
    ):
        return unknown
    return replace(observation, result=advice)


class _AdvisoryAdapter:
    def __init__(self, kernel, request, route, transport):
        self.kernel = kernel
        self.request = request
        self.route = route
        self.transport = transport
        self._local_lookup = None
        self.native = HermesAdapter(
            self._rpc,
            {route.binding: route.session_id},
            terminal_token_usage=True,
            submission_principal=route.submission_principal,
        )

    def _rpc(self, method, params):
        if method == "prompt.submit":
            receipt = self.transport.submit_advisory(params, route=self.route)
            if not _native_ref(receipt, self.route):
                raise Rejected("router_native_identity_mismatch")
            return receipt
        if method == "prompt.lookup_receipt":
            result = self.transport.lookup_advisory_receipt(params, route=self.route)
            if isinstance(result, dict) and _native_ref(
                result.get("receipt"), self.route
            ):
                receipt = result["receipt"]
                native_id = receipt.get("admission_id")
                if (receipt.get("origin") == "c4-local-worker" and receipt.get("status") in ("started", "unknown")
                        and isinstance(native_id, str) and re.fullmatch(r"c4-local-[0-9a-f]{64}", native_id)):
                    self._local_lookup = receipt
                return result
            return {"receipt": None}
        raise Rejected("router_native_action_unavailable")

    def _verify(self, db, claim):
        mission = self.request.mission
        origin, row, envelope, proof = _job(db, self.request, self.route)
        if (
            claim.attempt_id != proof["attempt"]
            or claim.payload_hash != proof["payload_sha256"]
            or _event(db, mission, _ROUTE, claim.attempt_id) != proof
        ):
            raise Rejected("router_route_conflict")
        return origin, row, envelope, proof

    def submit(self, claim):
        mission, attempt = self.request.mission, claim.attempt_id
        with self.kernel.store.transaction() as db:
            origin, row, envelope, proof = self._verify(db, claim)
            _require_active(db, origin, row, envelope)
            if _deadline_elapsed(envelope, self.kernel.clock()):
                raise Rejected("invalid_deadline")
            if row["state"] != "claimed" or _event(db, mission, _HANDOFF, attempt):
                raise Rejected("router_native_handoff_conflict")
            record(db, mission, _HANDOFF, attempt, route_sha256=digest(proof))
        return self.native.submit(claim)

    def query(self, claim):
        with self.kernel.store.transaction(write=False) as db:
            _, _, _, proof = self._verify(db, claim)
            if _event(db, self.request.mission, _HANDOFF, claim.attempt_id) != {
                "route_sha256": digest(proof),
            }:
                return None
        # Even a known native ID must be recovered through the original input authorization.
        self._local_lookup = None
        observation = self.native.query(replace(claim, native_id=None))
        if observation is None or claim.native_id not in (None, observation.native_id):
            return None
        if self._local_lookup is not None and observation.native_id == self._local_lookup["admission_id"]:
            # A measured local charge can outlive the missing native turn or unusable advice.
            # Apply the existing overage accounting without promoting the underlying outcome.
            observation = replace(observation, partial_usage=_measured_local_usage(self._local_lookup, observation.native_id))
        if self._usage_limit_exceeded(claim, observation):
            return Observation(observation.native_id, "unknown")
        return _recommendation(observation, claim)

    def _usage_limit_exceeded(self, claim, observation):
        mission, attempt = self.request.mission, claim.attempt_id
        usage = observation.partial_usage
        over = usage is not None and usage[1] > self.route.max_tokens
        with self.kernel.store.transaction(write=over) as db:
            _, row, _, proof = self._verify(db, claim)
            _check_native_identity(db, row, observation.native_id)
            previous = _event(db, mission, _OVERAGE, attempt)
            if previous is not None:
                if previous["native_id"] != observation.native_id:
                    raise Rejected("router_native_identity_mismatch")
                return True
            if not over:
                return False
            if row["state"] not in ("claimed", "running", "unknown") or _event(
                db, mission, _HANDOFF, attempt
            ) != {"route_sha256": digest(proof)}:
                raise Rejected("router_native_handoff_conflict")
            usage_id, amount = usage
            prior = db.execute(
                "SELECT id,amount FROM usage WHERE attempt=?", (attempt,)
            ).fetchall()
            if prior:
                accounted = [tuple(item) for item in prior] == [(usage_id, amount)]
            else:
                spent, _ = _budget(db, mission)
                accounted = amount <= MAX_SQLITE_INTEGER - spent
                if accounted:
                    _record_usage(db, row, usage_id, amount, complete=False)
            if not accounted:
                contract = one(
                    db, "SELECT control_version FROM missions WHERE id=?", (mission,)
                )
                # Preserve the exact measured amount and stop new commitments when
                # the runtime cannot represent it without overflow or double counting.
                self.kernel._control(db, mission, "pause", contract["control_version"])
            record(
                db,
                mission,
                _OVERAGE,
                attempt,
                native_id=observation.native_id,
                usage_id=usage_id,
                amount=amount,
                limit=self.route.max_tokens,
                accounted=accounted,
            )
            return True

    def cancel(self, claim):
        return False


def dispatch_advisory(kernel, request, allowance, route, transport):
    """Use only a trusted, capped, tool-free port installed for the exact advisory route."""
    _check_port(request, route, transport)
    with kernel.store.transaction() as db:
        origin, row, envelope, proof = _job(db, request, route)
        if type(allowance) is not RouterAllowance or asdict(allowance) != asdict(
            RouterAllowance(route.binding, row["reserve"])
        ):
            raise Rejected("router_not_authorized")
        attempt = proof["attempt"]
        frozen = _event(db, request.mission, _ROUTE, attempt)
        if frozen is not None and frozen != proof:
            raise Rejected("router_route_conflict")
        elapsed = _deadline_elapsed(envelope, kernel.clock())
        if elapsed and _expire_pending(db, origin, row, envelope, proof):
            return "expired"
        _require_active(db, origin, row, envelope)
        if elapsed:
            raise Rejected("invalid_deadline")
        if frozen is None:
            if row["state"] != "pending":
                raise Rejected("router_route_unbound")
            record(db, request.mission, _ROUTE, attempt, **proof)
    return runner.dispatch(
        kernel,
        attempt,
        {route.binding: _AdvisoryAdapter(kernel, request, route, transport)},
    )


def reconcile_advisory(kernel, request, route, transport):
    """Reconcile a frozen handoff by original scope, including after collaboration close."""
    _check_port(request, route, transport)
    with kernel.store.transaction() as db:
        origin, row, envelope, proof = _job(db, request, route)
        attempt = proof["attempt"]
        frozen = _event(db, request.mission, _ROUTE, attempt)
        if frozen is not None and frozen != proof:
            raise Rejected("router_route_unbound")
        if _deadline_elapsed(envelope, kernel.clock()) and _expire_pending(
            db, origin, row, envelope, proof
        ):
            return {attempt: "expired"}
        if frozen is None:
            raise Rejected("router_route_unbound")
    return runner.reconcile(
        kernel,
        request.mission,
        {route.binding: _AdvisoryAdapter(kernel, request, route, transport)},
        attempt_id=attempt,
    )
