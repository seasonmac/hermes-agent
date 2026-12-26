"""Stop a confirmed scoped channel resource and reconcile its original exit."""

from contextlib import suppress
from dataclasses import dataclass
import json

from collab_runtime.store import canonical, digest, record

from release_channel_gate import _blocked, _has_creation_witness, _nonempty, _nonnegative, _now, _sha, _verified_occurrence


@dataclass(frozen=True)
class ExitAuthority:
    """Current, independently verified authority for the precommitted stop."""

    principal: str
    receipt_sha256: str


_OPERATIONS = {"publish": "unpublish", "promote": "stop_promotion"}
_FUTURE_FACT = "scoped_public_exit_future_fact"
_SCHEMA = """CREATE TABLE IF NOT EXISTS release_channel_exits (
             original_request_id TEXT PRIMARY KEY, body TEXT NOT NULL, observation TEXT NOT NULL,
             queries_claimed INTEGER NOT NULL DEFAULT 0)"""


def _target(db, mission, checksum, action, authority):
    if not db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='release_channel_commitments'"
    ).fetchone():
        return None, _blocked("confirmed_scoped_publication_required")
    row = db.execute(
        """SELECT h.body, h.submission_id, p.id, p.state, p.receipt FROM release_channel_commitments h
           JOIN release_intents p ON p.candidate=h.candidate AND p.action=h.action
           JOIN release_candidates c ON c.sha256=h.candidate
           WHERE c.mission=? AND h.candidate=? AND h.action=? AND p.state IN ('succeeded','failed')""",
        (mission, checksum, action),
    ).fetchone()
    if not row or row["id"] != row["submission_id"]:
        return None, _blocked("confirmed_scoped_publication_required")
    commitment = json.loads(row["body"])
    receipt = json.loads(row["receipt"])
    plan, quote = commitment["plan"], commitment["quote"]
    pin = commitment["commitment_sha256"]
    if pin != digest({k: v for k, v in commitment.items() if k != "commitment_sha256"}):
        return None, _blocked("channel_commitment_conflict")
    if authority != ExitAuthority(plan["exit_owner"], plan["exit_receipt_sha256"]):
        return None, _blocked("channel_exit_unauthorized")
    bound = {
        "request_id": row["id"],
        "channel_commitment_sha256": pin,
        "candidate_sha256": checksum,
        **{key: plan[key] for key in ("account", "channel", "scope", "action")},
    }
    if (
        any(receipt.get(key) != value for key, value in bound.items())
        or (row["state"] == "failed" and receipt.get("resource_created") is not True)
        or not _nonempty(receipt.get("native_id"))
        or not _nonempty(receipt.get("public_version"))
    ):
        return None, _blocked("confirmed_scoped_publication_required")
    intent = {
        "mission": mission,
        "candidate_sha256": checksum,
        "delivery_action": action,
        "operation": _OPERATIONS[action],
        "account": plan["account"],
        "channel": plan["channel"],
        "scope": plan["scope"],
        "channel_commitment_sha256": pin,
        "delivery_request_id": row["id"],
        "delivery_receipt_sha256": digest(receipt),
        "resource_id": receipt["native_id"],
        "public_version": receipt["public_version"],
        "exit_authority_sha256": authority.receipt_sha256,
        "exit_owner": authority.principal,
        "currency": quote["currency"],
        "exit_reserve_minor": quote["exit_ceiling_minor"],
        "valid_from": plan["valid_from"],
        "exit_until": plan["exit_until"],
        "exit_query_cap": plan.get("exit_query_cap", 0),
        "route_sha256": quote["route_sha256"],
    }
    return {**intent, "request_id": digest(intent)}, None


def _view(intent, fact):
    state, billing = fact["state"], fact["billing"]
    result = dict(
        state=state,
        billing=billing,
        request_id=intent["request_id"],
        exit_reserve_minor=intent["exit_reserve_minor"],
        closed=state == "stopped"
        and billing["state"] == "settled"
        and not fact.get("stop_disputed"),
    )
    if state == "stopped":
        result["stopped_at"] = fact["stopped_at"]
    if fact.get("stop_disputed"):
        result["stop_disputed"] = True
    return result


def _within(intent, now):
    return intent["valid_from"] <= now < intent["exit_until"]


def _promotion_needs_stop(db, intent):
    """An earlier marketing handoff must resolve before the listing can exit."""
    row = db.execute(
        """SELECT h.body,p.id,p.state,p.receipt,x.observation
           FROM release_channel_commitments h JOIN release_intents p ON p.id=h.submission_id
           LEFT JOIN release_channel_exits x ON x.original_request_id=p.id
           WHERE h.candidate=? AND h.action='promote'
             AND json_extract(h.body,'$.publication.request_id')=?""",
        (intent["candidate_sha256"], intent["delivery_request_id"]),
    ).fetchone()
    if row is None:
        return False
    if row["observation"]:
        exit_fact = json.loads(row["observation"])
        if exit_fact["state"] == "stopped" and not exit_fact.get("stop_disputed"):
            return False
    if row["state"] == "failed" and row["receipt"]:
        commitment, receipt = json.loads(row["body"]), json.loads(row["receipt"])
        # The port must prove absence, since a failed publication may have residual effects.
        if (
            receipt.get("resource_created") is False
            and receipt.get("request_id") == row["id"]
            and receipt.get("channel_commitment_sha256")
            == commitment["commitment_sha256"]
            and _verified_occurrence(db, commitment["plan"], receipt)
            and not _has_creation_witness(db, intent["mission"], receipt)
        ):
            return False
    return True


def _prepare(gate, mission, checksum, action, authority, port, clock):
    with gate.kernel.store.transaction() as db:
        intent, blocked = _target(db, mission, checksum, action, authority)
        if blocked:
            return None, False, blocked
        db.execute(_SCHEMA)
        previous = db.execute(
            "SELECT body, observation, queries_claimed FROM release_channel_exits WHERE original_request_id=?",
            (intent["delivery_request_id"],),
        ).fetchone()
        if previous:
            if json.loads(previous["body"]) != intent:
                return None, False, _blocked("channel_exit_commitment_conflict")
            result = _view(intent, json.loads(previous["observation"]))
            if result["closed"]:
                return None, False, result
        now = clock()
        if not _within(intent, now):
            result = (
                dict(result, reason="channel_exit_window_closed")
                if previous
                else _blocked("channel_exit_window_closed")
            )
            return None, False, result
        if getattr(port, "route_sha256", None) != intent["route_sha256"] or not all(
            callable(getattr(port, name, None))
            for name in ("stop_scoped", "query_stop_scoped")
        ):
            result = (
                dict(result, reason="channel_exit_route_unavailable")
                if previous
                else _blocked("channel_exit_route_unavailable")
            )
            return None, False, result
        if previous is None:
            if action == "publish" and _promotion_needs_stop(db, intent):
                return None, False, _blocked("promotion_stop_required")
            initial = {
                "state": "unknown",
                "billing": {"state": "pending"},
                "dispatched_at": now,
            }
            db.execute(
                "INSERT INTO release_channel_exits(original_request_id,body,observation) VALUES (?, ?, ?)",
                (intent["delivery_request_id"], canonical(intent), canonical(initial)),
            )
            record(
                db,
                mission,
                "scoped_public_exit_dispatched",
                intent["request_id"],
                delivery_request_id=intent["delivery_request_id"],
                dispatched_at=now,
                reserved_minor=intent["exit_reserve_minor"],
            )
        else:
            if previous["queries_claimed"] >= intent["exit_query_cap"]:
                return (
                    None,
                    False,
                    dict(result, reason="channel_exit_query_cap_reached"),
                )
            db.execute(
                "UPDATE release_channel_exits SET queries_claimed=queries_claimed+1 WHERE original_request_id=?",
                (intent["delivery_request_id"],),
            )
    return intent, previous is None, None


def _timely_fact(db, intent, kind, fact, now):
    pin = digest(fact)
    mission, request_id = intent["mission"], intent["request_id"]
    # A previously rejected provider fact cannot age into valid evidence.
    rejected = db.execute(
        """SELECT 1 FROM journal WHERE mission=? AND subject=? AND event=?
           AND json_extract(details,'$.kind')=?
           AND json_extract(details,'$.fact_sha256')=?""",
        (mission, request_id, _FUTURE_FACT, kind, pin),
    ).fetchone()
    if rejected:
        return False
    if fact["observed_at"] > now:
        record(db, mission, _FUTURE_FACT, request_id, kind=kind, fact=fact,
               fact_sha256=pin, first_seen_at=now)
        return False
    return True


def _billing(db, intent, receipt, now):
    found = receipt.get("billing")
    if (
        not isinstance(found, dict)
        or found.get("request_id") != intent["request_id"]
        or found.get("delivery_request_id") != intent["delivery_request_id"]
        or found.get("resource_id") != intent["resource_id"]
        or found.get("kind") != "resource_tail_final"
        or found.get("currency") != intent["currency"]
        or not _sha(found.get("receipt_sha256"))
        or not _nonnegative(found.get("amount_minor"))
        or found.get("state") != "final"
        or not _nonnegative(found.get("observed_at"))
        or not _nonnegative(found.get("coverage_through"))
        or not _within(intent, found["observed_at"])
        or not receipt["stopped_at"]
        <= found["coverage_through"]
        <= found["observed_at"]
    ):
        return None
    amount = found["amount_minor"]
    state = "settled" if amount <= intent["exit_reserve_minor"] else "exceeds_reserve"
    fact = dict(
        state=state,
        amount_minor=amount,
        currency=found["currency"],
        receipt_sha256=found["receipt_sha256"],
        observed_at=found["observed_at"],
        coverage_through=found["coverage_through"],
    )
    return fact if _timely_fact(db, intent, "billing", fact, now) else None


def _merge_billing(previous, confirmed):
    if confirmed is None or previous["state"] == "disputed":
        return previous
    if previous["state"] == "pending":
        return confirmed
    if previous["amount_minor"] != confirmed["amount_minor"]:
        return {"state": "disputed", "confirmed_amounts": [previous, confirmed]}
    return previous


def _observation(db, intent, old, receipt, now):
    if not isinstance(receipt, dict) or any(
        receipt.get(key) != value for key, value in intent.items()
    ):
        return old
    native_id, observed_at, state = (
        receipt.get(key) for key in ("native_stop_id", "observed_at", "state")
    )
    if (
        not _nonempty(native_id)
        or native_id != old.get("native_stop_id", native_id)
        or not _nonnegative(observed_at)
        or not _within(intent, observed_at)
        or observed_at < old["dispatched_at"]
        or state not in ("stopping", "stopped", "failed")
        or (old["state"] == "stopped" and state != "stopped")
    ):
        return old
    stop = receipt.get("stopped_at")
    fact = dict(state=state, native_stop_id=native_id, observed_at=observed_at)
    money = None
    if state == "stopped":
        if not _nonnegative(stop) or not old["dispatched_at"] <= stop <= observed_at:
            return old
        fact["stopped_at"] = stop
        money = _billing(db, intent, receipt, now)
    if not _timely_fact(db, intent, "stop", fact, now):
        return old
    if state == "stopped" and stop != old.get("stopped_at", stop):
        return dict(
            old,
            stop_disputed=True,
            conflicting_stopped_at=stop,
            observed_at=max(observed_at, old["observed_at"]),
        )
    billing = _merge_billing(old["billing"], money)
    if observed_at < old.get("observed_at", 0):
        return dict(old, billing=billing)
    return dict(old, **fact, billing=billing)


def _observe(gate, intent, receipt, now):
    with gate.kernel.store.transaction() as db:
        key = intent["delivery_request_id"]
        row = db.execute(
            "SELECT observation FROM release_channel_exits WHERE original_request_id=?",
            (key,),
        ).fetchone()
        old = json.loads(row["observation"])
        observed = _observation(db, intent, old, receipt, now)
        if observed != old:
            db.execute(
                "UPDATE release_channel_exits SET observation=? WHERE original_request_id=?",
                (canonical(observed), key),
            )
            record(
                db,
                intent["mission"],
                "scoped_public_exit_observed",
                intent["request_id"],
                observation=observed,
            )
    return _view(intent, observed)


def stop_scoped_public(gate, mission, checksum, action, *, authority, port, clock=_now):
    """Trusted controller entry for one action already covered by the exit grant.

    The configured native port applies the provider deadline and verifies native
    stop and billing facts. This controller only registers a stop once and
    reconciles its exact request key. Its result is not independent access QA.
    """
    if (
        type(authority) is not ExitAuthority
        or not _nonempty(authority.principal)
        or not _sha(authority.receipt_sha256)
        or action not in _OPERATIONS
    ):
        return _blocked("channel_exit_unauthorized")
    intent, submit, finished = _prepare(
        gate, mission, checksum, action, authority, port, clock
    )
    if finished:
        return finished
    receipt = None
    if _within(intent, clock()):
        with suppress(ConnectionError, TimeoutError):
            operation = port.stop_scoped if submit else port.query_stop_scoped
            receipt = operation(dict(intent))
    return _observe(gate, intent, receipt, clock())
