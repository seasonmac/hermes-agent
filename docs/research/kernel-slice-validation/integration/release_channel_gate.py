"""Eligible publish and promote dispatch through a scope-aware channel adapter."""

from contextlib import ExitStack, contextmanager
from copy import deepcopy
from dataclasses import asdict, dataclass, replace
import fcntl
from hashlib import sha256
from io import BytesIO
import json
import os
import re
import stat
from time import time_ns
from zipfile import ZipFile

from collab_runtime.native_review import _writable
from collab_runtime.release_gate import _current, _invalidated
from collab_runtime.store import Rejected, canonical, digest, record

from store_promotion import DISPATCHED, PUBLICATION_FIELDS, _availability, promote_verified_store


@dataclass(frozen=True)
class ChannelPlan:
    mission: str
    candidate_sha256: str
    review_attempt: str
    action: str
    operator: str
    account: str
    channel: str
    scope: str
    business_receipt_sha256: str
    exit_receipt_sha256: str
    release_notes_sha256: str
    announcement_sha256: str
    currency: str
    total_minor: int
    business_minor: int
    exit_minor: int
    valid_from: int
    business_until: int
    exit_until: int
    exit_owner: str
    publication_receipt_sha256: str | None = None
    availability_attempt: str | None = None
    exit_query_cap: int = 0


@dataclass(frozen=True)
class ChannelQuote:
    plan_sha256: str
    receipt_sha256: str
    currency: str
    business_ceiling_minor: int
    exit_ceiling_minor: int
    offline_protection: str
    protection_receipt_sha256: str
    route_sha256: str
    provider_cap_minor: int | None = None
    provider_expires_at: int | None = None


def _sha(value):
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value) is not None


def _nonempty(value):
    return isinstance(value, str) and bool(value.strip())


def _nonnegative(value):
    return type(value) is int and value >= 0


def _now():
    return time_ns() // 1_000_000_000


def _blocked(reason):
    return {"state": "blocked", "reason": reason}


def _bounded_protection(plan, quote):
    if quote.offline_protection == "provider_cap":
        return (
            _nonnegative(quote.provider_cap_minor)
            and quote.provider_cap_minor <= plan.total_minor
            and quote.provider_expires_at is None
        )
    if quote.offline_protection == "provider_expiry":
        return (
            _nonnegative(quote.provider_expires_at)
            and plan.business_until <= quote.provider_expires_at <= plan.exit_until
            and quote.provider_cap_minor is None
        )
    return False


def _check_plan(plan, quote):
    identities = (
        plan.mission,
        plan.review_attempt,
        plan.operator,
        plan.account,
        plan.channel,
        plan.scope,
        plan.exit_owner,
    )
    hashes = (
        plan.candidate_sha256,
        plan.business_receipt_sha256,
        plan.exit_receipt_sha256,
        plan.release_notes_sha256,
        plan.announcement_sha256,
    )
    amounts = (
        plan.total_minor,
        plan.business_minor,
        plan.exit_minor,
        plan.exit_query_cap,
    )
    timestamps = (plan.valid_from, plan.business_until, plan.exit_until)
    if (
        not all(map(_nonempty, identities))
        or not all(map(_sha, hashes))
        or not all(map(_nonnegative, (*amounts, *timestamps)))
        or plan.action not in ("publish", "promote")
        or plan.business_receipt_sha256 == plan.exit_receipt_sha256
        or not isinstance(plan.currency, str)
        or not re.fullmatch(r"[A-Z]{3}", plan.currency)
        or plan.business_minor + plan.exit_minor > plan.total_minor
        or not plan.valid_from < plan.business_until < plan.exit_until
    ):
        return "invalid_channel_plan"
    if plan.action == "promote":
        if not _sha(plan.publication_receipt_sha256) or not _nonempty(
            plan.availability_attempt
        ):
            return "invalid_channel_plan"
    elif (
        plan.publication_receipt_sha256 is not None
        or plan.availability_attempt is not None
    ):
        return "invalid_channel_plan"
    if (
        quote.plan_sha256 != digest(asdict(plan))
        or quote.currency != plan.currency
        or not all(
            map(
                _sha,
                (
                    quote.receipt_sha256,
                    quote.protection_receipt_sha256,
                    quote.route_sha256,
                ),
            )
        )
        or not all(
            map(_nonnegative, (quote.business_ceiling_minor, quote.exit_ceiling_minor))
        )
        or quote.business_ceiling_minor > plan.business_minor
        or quote.exit_ceiling_minor > plan.exit_minor
        or not _bounded_protection(plan, quote)
    ):
        return "unbounded_channel_quote"
    return None


def _commitment(plan, quote, route, publication):
    body = dict(
        plan=asdict(plan),
        quote=asdict(quote),
        unit=route.unit,
        reserved_units=route.worst_case_units,
    )
    if publication:
        body["publication"] = publication
    return {**body, "commitment_sha256": digest(body)}


def _has_package_material(bundle, plan):
    if sha256(bundle).hexdigest() != plan.candidate_sha256:
        return False
    with ZipFile(BytesIO(bundle)) as archive:
        return (
            sha256(archive.read("release-notes.md")).hexdigest()
            == plan.release_notes_sha256
            and sha256(archive.read("announcement.md")).hexdigest()
            == plan.announcement_sha256
        )


def _candidate_row(db, plan):
    return db.execute(
        """SELECT a.grant_body, v.decision, c.bundle, c.mission, c.revision, c.developer, i.id, i.state
            FROM release_candidates c
            LEFT JOIN release_acceptance v ON v.candidate=c.sha256
            LEFT JOIN release_authorizations a ON a.candidate=c.sha256 AND a.action=?
            LEFT JOIN release_intents i ON i.candidate=c.sha256 AND i.action=a.action
            WHERE c.sha256=? AND c.mission=?""",
        (plan.action, plan.candidate_sha256, plan.mission),
    ).fetchone()


def _eligible_material(row, plan, route):
    if not row or not row["grant_body"]:
        return _blocked("missing_operator_authorization")
    grant = json.loads(row["grant_body"])
    if any(
        grant[field] != getattr(plan, field)
        for field in ("operator", "account", "channel", "scope")
    ):
        return _blocked("channel_authorization_mismatch")
    if (
        route.unit != grant["unit"]
        or not _nonnegative(route.worst_case_units)
        or route.worst_case_units > grant["max_units"]
    ):
        return _blocked("authorized_limit_exceeded")
    decision = json.loads(row["decision"]) if row["decision"] else {}
    if (
        decision.get("verdict") != "PASS"
        or decision.get("review_attempt") != plan.review_attempt
    ):
        return _blocked("channel_acceptance_mismatch")
    if not _has_package_material(row["bundle"], plan):
        return _blocked("channel_material_mismatch")
    return None


def _publication_exit_started(db, request_id):
    if not db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='release_channel_exits'"
    ).fetchone():
        return False
    return (
        db.execute(
            "SELECT 1 FROM release_channel_exits WHERE original_request_id=?",
            (request_id,),
        ).fetchone()
        is not None
    )


def _publication_subject(db, plan, candidate):
    if plan.action == "publish":
        return None, None
    publication = db.execute(
        "SELECT id,receipt FROM release_intents WHERE candidate=? AND action='publish' AND state='succeeded'",
        (plan.candidate_sha256,),
    ).fetchone()
    if not publication:
        return None, _blocked("published_version_required")
    new_promotion = candidate["state"] not in DISPATCHED
    if new_promotion and _publication_exit_started(db, publication["id"]):
        return None, _blocked("publication_exit_started")
    receipt = json.loads(publication["receipt"])
    if digest(receipt) != plan.publication_receipt_sha256:
        return None, _blocked("channel_publication_mismatch")
    authorizing = db.execute(
        "SELECT body,submission_id FROM release_channel_commitments WHERE candidate=? AND action='publish'",
        (plan.candidate_sha256,),
    ).fetchone()
    publication_commitment = json.loads(authorizing["body"]) if authorizing else {}
    if (
        not authorizing
        or authorizing["submission_id"] != publication["id"]
        or publication_commitment["commitment_sha256"] != receipt.get("channel_commitment_sha256")
    ):
        return None, _blocked("unscoped_channel_publication")
    if new_promotion and not _verified_occurrence(
        db, publication_commitment["plan"], receipt
    ):
        return None, _blocked("channel_publication_occurrence_unverified")
    if blocked := _availability(
        db, plan.mission, candidate, publication, plan.availability_attempt
    ):
        return None, blocked
    return {field: receipt[field] for field in PUBLICATION_FIELDS}, None


def _unknown(intent_id, reason):
    return {"state": "unknown", "intent_id": intent_id, "reason": reason}


_PROMOTION_HANDOFF_BLOCKED = "scoped_promotion_handoff_blocked"
_INCOMPLETE_RECEIPT = "scoped_channel_incomplete_receipt"
_BOUND_RECEIPT = "scoped_channel_bound_receipt"
_SCOPED_HANDOFF = "scoped_channel_handoff"
_INVALID_OCCURRENCE = "channel_receipt_occurrence_invalid"


def _valid_occurrence(db, plan, receipt, observed_at):
    rows = db.execute(
        "SELECT details FROM journal WHERE mission=? AND subject=? AND event=?",
        (plan["mission"], receipt["request_id"], _SCOPED_HANDOFF),
    ).fetchall()
    if len(rows) != 1:
        return False
    handoff = json.loads(rows[0][0])
    handed_off_at = handoff.get("handed_off_at")
    occurred_at = receipt.get("occurred_at")
    return (
        handoff.get("commitment_sha256") == receipt["channel_commitment_sha256"]
        and all(map(_nonnegative, (handed_off_at, occurred_at, observed_at)))
        and plan["valid_from"] <= handed_off_at < plan["business_until"]
        and handed_off_at <= occurred_at <= observed_at
    )


def _verified_occurrence(db, plan, receipt):
    rows = db.execute(
        """SELECT details FROM journal WHERE mission=? AND subject=? AND event=?
           AND json_extract(details,'$.receipt_sha256')=?""",
        (plan["mission"], receipt["request_id"], _BOUND_RECEIPT, digest(receipt)),
    ).fetchall()
    if len(rows) != 1:
        return False
    fact = json.loads(rows[0][0])
    return fact.get("receipt") == receipt and _valid_occurrence(
        db, plan, receipt, fact.get("observed_at")
    )


def _created_resource(receipt):
    return receipt.get("state") == "succeeded" or receipt.get("resource_created") is True


def _unversioned_resource(receipt):
    return (
        isinstance(receipt, dict)
        and _created_resource(receipt)
        and not _nonempty(receipt.get("public_version"))
    )


def _has_creation_witness(db, mission, receipt):
    fields = (
        "request_id", "native_id", "candidate_sha256", "action", "account", "channel",
        "scope", "channel_commitment_sha256",
    )
    rows = db.execute(
        """SELECT details FROM journal WHERE mission=? AND subject=? AND event IN (?,?)
           AND (json_extract(details,'$.receipt.state')='succeeded'
                OR json_type(details,'$.receipt.resource_created')='true')""",
        (mission, receipt["request_id"], _INCOMPLETE_RECEIPT, _BOUND_RECEIPT),
    )
    for (details,) in rows:
        witness = json.loads(details)
        created = witness["receipt"]
        if (
            all(created.get(key) == receipt.get(key) for key in fields)
            and digest(created) == witness["receipt_sha256"]
        ):
            return True
    return False


@contextmanager
def _request_lock(store, plan):
    directory = store.path.with_name(store.path.name + ".scoped-channel-locks")
    leaf = plan.candidate_sha256 + "." + plan.action + ".lock"
    reason = None
    with ExitStack() as descriptors:
        try:
            directory.mkdir(mode=0o700, exist_ok=True)
            parent = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            descriptors.callback(os.close, parent)
            info = os.fstat(parent)
            if info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise PermissionError("expected owner-private channel lock directory")
            fd = os.open(
                leaf, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600,
                dir_fd=parent,
            )
            descriptors.callback(os.close, fd)
            info = os.fstat(fd)
            if (
                not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_mode & 0o077 or info.st_nlink != 1
            ):
                raise PermissionError("expected owner-private channel request lock")
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            reason = "channel_request_busy"
        except OSError:
            reason = "channel_request_lock_unavailable"
        yield reason


def _no_scoped_handoff_reason(db, row, commitment):
    if db.execute(
        """SELECT 1 FROM journal WHERE mission=? AND subject=? AND event=?
           AND json_extract(details,'$.commitment_sha256')=?""",
        (
            row["mission"],
            row["id"],
            _PROMOTION_HANDOFF_BLOCKED,
            commitment["commitment_sha256"],
        ),
    ).fetchone():
        return _PROMOTION_HANDOFF_BLOCKED
    return "unscoped_channel_handoff"


def _window(db, row, plan, now):
    if row["state"] in ("succeeded", "failed"):
        return None
    if row["state"] in ("unknown", "submitted"):
        if not plan.valid_from <= now < plan.exit_until:
            return _unknown(row["id"], "channel_exit_window_closed")
        return None
    if not plan.valid_from <= now < plan.business_until:
        return _blocked("channel_business_window_closed")
    if _invalidated(db, plan.candidate_sha256):
        return _blocked("candidate_invalidated_by_qa")
    if not _current(db, row):
        return _blocked("stale_release_candidate")
    try:
        _writable(db, plan.mission)
    except Rejected as exc:
        return _blocked(str(exc))
    return None


def _preflight(gate, plan, quote, route, clock):
    native = route.adapter
    if (
        getattr(native, "route_sha256", None) != quote.route_sha256
        or not all(
            callable(getattr(native, name, None))
            for name in ("submit_scoped", "query_scoped")
        )
        or any(callable(getattr(native, name, None)) for name in ("submit", "query"))
    ):
        return None, _blocked("channel_route_unavailable")
    with gate.kernel.store.transaction() as db:
        row = _candidate_row(db, plan)
        if blocked := _eligible_material(row, plan, route):
            return None, blocked
        if blocked := _window(db, row, plan, clock()):
            return None, blocked
        db.execute("""CREATE TABLE IF NOT EXISTS release_channel_commitments (
                   candidate TEXT NOT NULL, action TEXT NOT NULL, body TEXT NOT NULL,
                   submission_id TEXT, PRIMARY KEY(candidate, action),
                   FOREIGN KEY(candidate, action) REFERENCES release_authorizations(candidate, action))""")
        publication, blocked = _publication_subject(db, plan, row)
        if blocked:
            return None, blocked
        commitment = _commitment(plan, quote, route, publication)
        key = (plan.candidate_sha256, plan.action)
        old = db.execute(
            "SELECT body,submission_id FROM release_channel_commitments WHERE candidate=? AND action=?",
            key,
        ).fetchone()
        if (old and json.loads(old["body"]) != commitment) or (not old and row["id"]):
            return None, _blocked("channel_commitment_conflict")
        if (
            row["state"] in ("unknown", "submitted")
            and old["submission_id"] != row["id"]
        ):
            return None, _unknown(
                row["id"], _no_scoped_handoff_reason(db, row, commitment)
            )
        if old is None:
            db.execute(
                "INSERT INTO release_channel_commitments(candidate,action,body) VALUES (?,?,?)",
                (*key, canonical(commitment)),
            )
    return commitment, None


class _ScopedAdapter:
    def __init__(self, store, native, plan, commitment, clock):
        self.store = store
        self.native = native
        self.plan = plan
        self.commitment = commitment
        self.clock = clock
        self.commitment_sha256 = commitment["commitment_sha256"]
        self.publication_handoff_blocked = False

    def bound_receipt(self, receipt):
        if (
            not isinstance(receipt, dict)
            or receipt.get("channel_commitment_sha256") != self.commitment_sha256
            or receipt.get("state") not in ("submitted", "succeeded", "failed")
        ):
            return None
        if (
            receipt.get("state") == "failed"
            and type(receipt.get("resource_created")) is not bool
        ):
            return None
        if (
            receipt.get("state") == "succeeded"
            and receipt.get("resource_created") is False
        ):
            return None
        published = self.commitment.get("publication")
        if (
            published
            and receipt.get("public_version") != published["public_version"]
            and not _unversioned_resource(receipt)
        ):
            return None
        return receipt

    def observe_receipt(self, intent, receipt):
        observed_at = self.clock()
        receipt = self.bound_receipt(deepcopy(receipt))
        fields = ("request_id", "candidate_sha256", "action", "account", "channel", "scope")
        if (
            receipt is None
            or any(receipt.get(field) != intent[field] for field in fields)
            or not _nonempty(receipt.get("native_id"))
        ):
            return None
        incomplete = _unversioned_resource(receipt)
        no_resource = (
            receipt.get("state") == "failed" and receipt.get("resource_created") is False
        )
        mission, request_id = self.plan.mission, intent["request_id"]
        history = (mission, request_id, _INCOMPLETE_RECEIPT, _BOUND_RECEIPT)
        with self.store.transaction() as db:
            known = db.execute(
                "SELECT json_extract(details,'$.receipt.native_id') FROM journal "
                "WHERE mission=? AND subject=? AND event IN (?,?) ORDER BY seq LIMIT 1",
                history,
            ).fetchone()
            if known and known[0] != receipt["native_id"]:
                return None
            (current,) = db.execute(
                "SELECT receipt FROM release_intents WHERE id=?",
                (request_id,),
            ).fetchone()
            persisted = json.loads(current) if current else None
            if persisted and persisted["native_id"] != receipt["native_id"]:
                return None
            contradictory = no_resource and (
                (persisted is not None and _created_resource(persisted))
                or _has_creation_witness(db, mission, receipt)
            )
            pin = digest(receipt)
            invalid_occurrence = not _valid_occurrence(db, self.commitment["plan"], receipt, observed_at)
            if not invalid_occurrence:
                # Mere passage of time cannot validate bytes first observed before their claimed occurrence.
                invalid_occurrence = db.execute(
                    """SELECT 1 FROM journal WHERE mission=? AND subject=? AND event=?
                       AND json_extract(details,'$.receipt_sha256')=?
                       AND json_extract(details,'$.reason')=?""",
                    (mission, request_id, _INCOMPLETE_RECEIPT, pin, _INVALID_OCCURRENCE),
                ).fetchone() is not None
            reason = (
                _INVALID_OCCURRENCE if invalid_occurrence
                else "resource_creation_conflict" if contradictory
                else "missing_public_version" if incomplete
                else None
            )
            event = _INCOMPLETE_RECEIPT if reason else _BOUND_RECEIPT
            # Seal identity and charges before ReleaseGate writes its state in a separate transaction.
            if not db.execute(
                "SELECT 1 FROM journal WHERE mission=? AND subject=? AND event=? "
                "AND json_extract(details,'$.receipt_sha256')=?",
                (mission, request_id, event, pin),
            ).fetchone():
                detail = {"receipt": receipt, "receipt_sha256": pin, "observed_at": observed_at}
                if reason:
                    detail["reason"] = reason
                record(
                    db, mission, event, request_id, **detail,
                )
        return None if reason else receipt

    def submit(self, intent, bundle):
        checksum, action = self.plan.candidate_sha256, self.plan.action
        with self.store.transaction() as db:
            handed_off_at = self.clock()
            if not _nonnegative(handed_off_at) or not self.plan.valid_from <= handed_off_at < self.plan.business_until:
                return None
            publication = self.commitment.get("publication")
            if publication and _publication_exit_started(db, publication["request_id"]):
                record(
                    db,
                    self.plan.mission,
                    _PROMOTION_HANDOFF_BLOCKED,
                    intent["request_id"],
                    commitment_sha256=self.commitment_sha256,
                )
                self.publication_handoff_blocked = True
                return None
            changed = db.execute(
                "UPDATE release_channel_commitments SET submission_id=? WHERE candidate=? AND action=? "
                "AND submission_id IS NULL AND body=?",
                (intent["request_id"], checksum, action, canonical(self.commitment)),
            ).rowcount
            if changed:
                record(
                    db, self.plan.mission, _SCOPED_HANDOFF, intent["request_id"],
                    commitment_sha256=self.commitment_sha256, handed_off_at=handed_off_at,
                )
        if changed:
            return self.observe_receipt(
                intent,
                self.native.submit_scoped(
                    dict(intent), bundle, deepcopy(self.commitment)
                ),
            )
        return None

    def has_handoff(self, request_id):
        with self.store.transaction(write=False) as db:
            return (
                db.execute(
                    "SELECT 1 FROM release_channel_commitments WHERE candidate=? AND action=? AND submission_id=? AND body=?",
                    (
                        self.plan.candidate_sha256,
                        self.plan.action,
                        request_id,
                        canonical(self.commitment),
                    ),
                ).fetchone()
                is not None
            )

    def query(self, intent):
        if (
            not self.has_handoff(intent["request_id"])
            or not self.plan.valid_from <= self.clock() < self.plan.exit_until
        ):
            return None
        return self.observe_receipt(
            intent, self.native.query_scoped(dict(intent), deepcopy(self.commitment))
        )


def deliver_scoped_public(gate, plan, quote, route, *, clock=_now):
    """Trusted controller entry. The caller verifies the real grant and quotation receipts.

    The scoped-only adapter must exclusively own its production route and apply
    the committed deadline, monetary ceilings and protection at the provider.
    A legacy delivery that raced the local reservation cannot attest or start
    recovery through this path.
    """
    if reason := _check_plan(plan, quote):
        return _blocked(reason)
    store = gate.kernel.store
    with _request_lock(store, plan) as lock_error:
        if lock_error:
            with store.transaction(write=False) as db:
                row = _candidate_row(db, plan)
            return _unknown(row["id"] if row else None, lock_error)
        return _deliver_locked(gate, plan, quote, route, clock)


def _deliver_locked(gate, plan, quote, route, clock):
    commitment, blocked = _preflight(gate, plan, quote, route, clock)
    if blocked:
        return blocked
    adapter = _ScopedAdapter(gate.kernel.store, route.adapter, plan, commitment, clock)
    scoped = replace(route, adapter=adapter)
    routes = {(plan.action, plan.account, plan.channel): scoped}
    if plan.action == "promote":
        result = promote_verified_store(
            gate,
            plan.mission,
            plan.candidate_sha256,
            plan.availability_attempt,
            routes=routes,
        )
    else:
        result = gate.deliver(
            plan.mission, plan.candidate_sha256, action=plan.action, routes=routes
        )
    if result["state"] in ("succeeded", "failed", "submitted"):
        if not (
            adapter.has_handoff(result["intent_id"])
            and adapter.bound_receipt(result["receipt"])
        ):
            return _unknown(result["intent_id"], "unbound_channel_terminal_receipt")
        if _unversioned_resource(result["receipt"]):
            return _unknown(result["intent_id"], "historical_incomplete_channel_receipt")
        if result["state"] == "failed" and result["receipt"].get("resource_created") is False:
            with gate.kernel.store.transaction(write=False) as db:
                if _has_creation_witness(db, plan.mission, result["receipt"]):
                    return _unknown(result["intent_id"], "channel_resource_creation_conflict")
        with gate.kernel.store.transaction(write=False) as db:
            if not _verified_occurrence(db, commitment["plan"], result["receipt"]):
                return _unknown(result["intent_id"], "historical_channel_occurrence_unverified")
    if result["state"] == "unknown" and adapter.publication_handoff_blocked:
        return dict(result, reason=_PROMOTION_HANDOFF_BLOCKED)
    return result
