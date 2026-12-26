"""Apply independently verified local handoff and subscription commands."""

from copy import copy
from dataclasses import asdict, dataclass
import json
import re

from collab_runtime import collaboration, wire
from collab_runtime.feishu_bridge import _BoundStore
from collab_runtime.store import Rejected, digest, record

from context_subscription import ContextSubscriptions, _subscription
from work_handoff import WorkHandoff, _owner_version, _receipt


@dataclass(frozen=True)
class VerifiedOperator:
    """A trusted ingress's independently verified human-to-member mapping."""

    tenant: str
    app: str
    chat: str
    subject: str
    member: str


@dataclass(frozen=True)
class NativeCommandReceipt:
    """Verified native source and event time in UTC Unix seconds."""

    tenant: str
    app: str
    chat: str
    subject: str
    message_id: str
    command_sha256: str
    native_receipt_sha256: str
    occurred_at: int


@dataclass(frozen=True)
class HandoffTarget:
    phase: str
    phase_version: int
    step: str
    step_revision: int
    owner: str
    successor: str
    handoff_id: str
    owner_version: int


@dataclass(frozen=True)
class SubscriptionTarget:
    topic: str
    publisher: str
    subscriber: str
    subscription_version: int


@dataclass(frozen=True)
class HandoffConfirmation:
    owner_version: int
    scope_sha256: str
    unresolved_work_sha256: str
    budget_sha256: str


@dataclass(frozen=True)
class Command:
    mission: str
    collaboration: str
    collaboration_version: int
    action: str
    target: HandoffTarget | SubscriptionTarget
    confirmation: HandoffConfirmation | None = None
    enabled: bool | None = None


@dataclass(frozen=True)
class ScopedGrant:
    grant_id: str
    authorization_sha256: str
    principal: VerifiedOperator
    mission: str
    collaboration: str
    collaboration_version: int
    action: str
    target: HandoffTarget | SubscriptionTarget
    valid_from: int
    expires_at: int
    enabled: bool | None = None
    revoked: bool = False


_EVENT = "c4_command_applied"
_PRIVATE_MISSIONS = {
    "private_group_jobs": "mission=?",
    "private_parent_plans": "parent=?",
    "private_child_assignments": "child=?",
}


def _sha256(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def _version(value, minimum=1):
    return type(value) is int and value >= minimum


def _command_scope(envelope):
    return digest(
        [
            envelope.mission,
            envelope.collaboration,
            envelope.collaboration_version,
            envelope.action,
            asdict(envelope.target),
            envelope.enabled,
        ]
    )


def _command_member(command):
    target = command.target
    if (
        command.action in ("handoff_propose", "handoff_accept")
        and type(target) is HandoffTarget
    ):
        wire.ids(
            target.phase, target.step, target.owner, target.successor, target.handoff_id
        )
        if not all(
            _version(value)
            for value in (
                target.phase_version,
                target.step_revision,
                target.owner_version,
            )
        ):
            raise Rejected("revision_conflict")
        if command.enabled is not None:
            raise Rejected("unauthorized_c4_command")
        if command.action == "handoff_propose" and command.confirmation is None:
            return target.owner
        confirmation = command.confirmation
        if (
            command.action == "handoff_accept"
            and type(confirmation) is HandoffConfirmation
            and _version(confirmation.owner_version)
            and confirmation.owner_version == target.owner_version
            and all(
                map(
                    _sha256,
                    (
                        confirmation.scope_sha256,
                        confirmation.unresolved_work_sha256,
                        confirmation.budget_sha256,
                    ),
                )
            )
        ):
            return target.successor
    if (
        command.action in ("subscription_set", "subscription_read")
        and type(target) is SubscriptionTarget
    ):
        wire.ids(target.topic, target.publisher, target.subscriber)
        if not _version(target.subscription_version, 0):
            raise Rejected("revision_conflict")
        expected_enabled = (
            type(command.enabled) is bool
            if command.action == "subscription_set"
            else command.enabled is None
        )
        if command.confirmation is None and expected_enabled:
            return target.subscriber
    raise Rejected("unauthorized_c4_command")


def _authorize(command, principal, receipt, grant, now):
    if (
        type(principal) is not VerifiedOperator
        or type(receipt) is not NativeCommandReceipt
        or type(grant) is not ScopedGrant
        or type(command) is not Command
    ):
        raise Rejected("unauthorized_c4_command")
    wire.ids(
        principal.tenant,
        principal.app,
        principal.chat,
        principal.subject,
        principal.member,
        receipt.message_id,
        grant.grant_id,
        command.mission,
        command.collaboration,
    )
    if (
        grant.principal != principal
        or (receipt.tenant, receipt.app, receipt.chat, receipt.subject)
        != (principal.tenant, principal.app, principal.chat, principal.subject)
        or not _version(grant.collaboration_version)
        or type(grant.revoked) is not bool
        or grant.revoked
        or not _version(grant.valid_from, 0)
        or not _version(grant.expires_at)
        or not _version(receipt.occurred_at, 0)
        or not grant.valid_from <= receipt.occurred_at <= now < grant.expires_at
        or not _sha256(grant.authorization_sha256)
        or not _sha256(receipt.native_receipt_sha256)
        or _command_member(command) != principal.member
        or type(grant.target) is not type(command.target)
        or _command_scope(grant) != _command_scope(command)
        or receipt.command_sha256 != digest(asdict(command))
    ):
        raise Rejected("unauthorized_c4_command")


def _grant_registry_enabled(db):
    return db.execute(
        "SELECT 1 FROM sqlite_schema WHERE type='table' AND name='c4_individual_grants'"
    ).fetchone() is not None


def _grant_registry_pins_authority(db):
    return db.execute("""SELECT 1 FROM pragma_index_list('c4_individual_grants')
        WHERE name='c4_individual_grants_unique_approval' AND "unique"=1""").fetchone() is not None


def _individual_grant(db, grant_id):
    if not _grant_registry_enabled(db):
        return None
    return db.execute(
        "SELECT authorization_sha256, grant_sha256, revoked_at FROM c4_individual_grants WHERE grant_id=?",
        (grant_id,),
    ).fetchone()


def _require_current_grant(db, grant):
    if not _grant_registry_pins_authority(db):
        raise Rejected("unauthorized_c4_command")
    row = _individual_grant(db, grant.grant_id)
    if row is None or tuple(row) != (grant.authorization_sha256, digest(asdict(grant)), None):
        raise Rejected("unauthorized_c4_command")


def register_individual_grant(kernel, *, grant, expected_authorization_sha256, expected_grant_sha256):
    """Provision through trusted local control with separate approval and normalized grant pins."""
    if (
        type(grant) is not ScopedGrant
        or type(grant.principal) is not VerifiedOperator
        or type(grant.target) not in (HandoffTarget, SubscriptionTarget)
        or grant.revoked is not False
        or not _sha256(expected_authorization_sha256)
        or not _sha256(expected_grant_sha256)
        or grant.authorization_sha256 != expected_authorization_sha256
        or not _version(grant.valid_from, 0)
        or not _version(grant.expires_at)
        or grant.valid_from >= grant.expires_at
    ):
        raise Rejected("unauthorized_c4_grant")
    if digest(asdict(grant)) != expected_grant_sha256:
        raise Rejected("unauthorized_c4_grant")
    wire.ids(grant.grant_id, grant.mission, grant.collaboration)
    with kernel.store.transaction() as db:
        if not _grant_registry_enabled(db):
            db.execute("""CREATE TABLE c4_individual_grants (
                grant_id TEXT PRIMARY KEY, authorization_sha256 TEXT NOT NULL,
                grant_sha256 TEXT NOT NULL, revoked_at REAL
            ) WITHOUT ROWID""")
            db.execute("""CREATE UNIQUE INDEX c4_individual_grants_unique_approval
                ON c4_individual_grants(authorization_sha256)""")
        elif not _grant_registry_pins_authority(db):
            raise Rejected("unauthorized_c4_grant")
        db.execute(
            "INSERT INTO c4_individual_grants VALUES (?,?,?,NULL) ON CONFLICT DO NOTHING",
            (grant.grant_id, expected_authorization_sha256, expected_grant_sha256),
        )
        _require_current_grant(db, grant)


def revoke_individual_grant(kernel, *, grant_id, expected_authorization_sha256):
    """Permanently revoke an exact approval through trusted local control."""
    wire.ids(grant_id)
    with kernel.store.transaction() as db:
        row = _individual_grant(db, grant_id)
        if row is None or row["authorization_sha256"] != expected_authorization_sha256:
            raise Rejected("unauthorized_c4_grant")
        if row["revoked_at"] is None:
            now = kernel.clock()
            if type(now) not in (int, float) or not 0 <= now < 10**16:
                raise Rejected("invalid_c4_grant_revocation_time")
            db.execute("UPDATE c4_individual_grants SET revoked_at=? WHERE grant_id=?", (now, grant_id))


def _authorize_mission(db, command, principal, *, read_only):
    mission = command.mission
    for table, scope in _PRIVATE_MISSIONS.items():
        if db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone():
            if db.execute(
                f"SELECT 1 FROM {table} WHERE {scope}", (mission,)
            ).fetchone():
                raise Rejected("private_c4_scope")
    row = db.execute("SELECT * FROM missions WHERE id=?", (mission,)).fetchone()
    if (
        row is None
        or row["collaboration"] != command.collaboration
        or principal.member not in json.loads(row["members"])
    ):
        raise Rejected("unauthorized_c4_command")
    collaboration.require_open(row)
    collaboration.require_version(row, command.collaboration_version)
    if row["paused"] and not read_only:
        raise Rejected("paused")


def _replay(db, subject, fingerprint):
    rows = db.execute(
        "SELECT details FROM journal WHERE event=? AND subject=?", (_EVENT, subject)
    ).fetchall()
    if not rows:
        return None
    if len(rows) != 1:
        raise Rejected("c4_command_conflict")
    recorded = json.loads(rows[0][0])
    if recorded["fingerprint"] != fingerprint:
        raise Rejected("c4_command_conflict")
    return recorded["result"]


def _handoff(db, kernel, command):
    mission, target = command.mission, command.target
    phase = db.execute(
        "SELECT version,node,definition FROM workflows WHERE mission=? AND id=?",
        (mission, target.phase),
    ).fetchone()
    if (
        phase is None
        or phase["version"] != target.phase_version
        or _owner_version(db, mission, target.step) != target.owner_version
    ):
        raise Rejected("revision_conflict")
    active = json.loads(phase["definition"])["nodes"][phase["node"]]
    if (active.get("action"), active.get("step"), active.get("step_revision")) != (
        "run_step",
        target.step,
        target.step_revision,
    ):
        raise Rejected("revision_conflict")
    service = WorkHandoff(
        kernel,
        grants={(mission, target.phase, target.step, target.owner, target.successor)},
    )
    if command.action == "handoff_propose":
        return service.propose(
            mission,
            target.phase,
            target.step,
            target.handoff_id,
            principal=target.owner,
            successor=target.successor,
            expected_owner_version=target.owner_version,
        )
    offer = _receipt(db, mission, target.handoff_id, "handoff_proposed")
    if not offer or tuple(
        offer[key] for key in ("phase", "step", "owner", "successor")
    ) != (target.phase, target.step, target.owner, target.successor):
        raise Rejected("unauthorized_c4_command")
    return service.accept(
        mission,
        target.handoff_id,
        principal=target.successor,
        confirmation=asdict(command.confirmation),
    )


def _context(db, kernel, command, *, read_only):
    target = command.target
    scope = command.mission, command.collaboration, target.topic, target.publisher
    service = ContextSubscriptions(kernel, grants={(*scope, target.subscriber)})
    if (
        _subscription(db, scope, target.subscriber)["version"]
        != target.subscription_version
    ):
        raise Rejected("revision_conflict")
    if read_only:
        return service.read(scope, principal=target.subscriber)
    return service.set_subscription(
        scope,
        principal=target.subscriber,
        enabled=command.enabled,
        expected_version=target.subscription_version,
    )


def apply_command(kernel, *, command, principal, receipt, grant):
    """Apply trusted typed evidence, using the registry when enabled in this ledger."""
    return _apply_command(kernel, command=command, principal=principal, receipt=receipt, grant=grant,
                          require_registered=False)


def apply_registered_command(kernel, *, command, principal, receipt, grant):
    """Apply an externally corroborated command using the current grant in the mission ledger."""
    return _apply_command(kernel, command=command, principal=principal, receipt=receipt, grant=grant,
                          require_registered=True)


def _apply_command(kernel, *, command, principal, receipt, grant, require_registered):
    read_only = type(command) is Command and command.action == "subscription_read"
    with kernel.store.transaction(write=not read_only) as db:
        _authorize(command, principal, receipt, grant, kernel.clock())
        if require_registered or _grant_registry_enabled(db):
            _require_current_grant(db, grant)
        _authorize_mission(db, command, principal, read_only=read_only)
        # The same platform message can arrive through two authenticated apps.
        subject = digest([receipt.tenant, receipt.chat, receipt.message_id])
        fingerprint = digest([asdict(principal), asdict(receipt), asdict(grant)])
        replayed = _replay(db, subject, fingerprint)
        if replayed is not None:
            return replayed
        bound = copy(kernel)
        bound.store = _BoundStore(db)
        if type(command.target) is HandoffTarget:
            result = _handoff(db, bound, command)
        else:
            result = _context(db, bound, command, read_only=read_only)
        if not read_only:
            record(
                db,
                command.mission,
                _EVENT,
                subject,
                fingerprint=fingerprint,
                result=result,
            )
        return result
