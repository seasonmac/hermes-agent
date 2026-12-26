"""Offline, pull-only publication of context to preapproved Mission members."""

import json

from collab_runtime import collaboration, wire
from collab_runtime.store import Rejected, canonical, digest, record


def _scope(db, scope):
    mission, collaboration_id, _, publisher = scope
    row = db.execute("SELECT * FROM missions WHERE id=?", (mission,)).fetchone()
    if row is None or row["collaboration"] != collaboration_id:
        raise Rejected("unauthorized_context")
    members = json.loads(row["members"])
    if publisher not in members:
        raise Rejected("unauthorized_context")
    collaboration.require_open(row)
    return members


def _subscription(db, scope, principal):
    subject = digest([scope, principal])
    row = db.execute(
        """SELECT details FROM journal WHERE mission=? AND event='context_subscription'
           AND subject=? ORDER BY seq DESC LIMIT 1""",
        (scope[0], subject),
    ).fetchone()
    return json.loads(row["details"]) if row else {"version": 0, "enabled": False}


class ContextSubscriptions:
    """Use caller authentication and an existing deployment sharing policy.

    Grants are (mission, collaboration, topic, publisher, subscriber) tuples.
    The journal stores opt-in versions and immutable publications. There is
    no worker wake-up, message delivery, or evidence acceptance side effect.
    """

    def __init__(self, kernel, *, grants):
        self.store = kernel.store
        self.clock = kernel.clock
        self.grants = frozenset(grants)

    def _subscribers(self, scope):
        if not isinstance(scope, tuple) or len(scope) != 4:
            raise Rejected("invalid_context_scope")
        wire.ids(*scope)
        return sorted({grant[4] for grant in self.grants if grant[:4] == scope})

    def _require_reader(self, db, scope, principal):
        if principal not in self._subscribers(scope) or principal == scope[3]:
            raise Rejected("unauthorized_context")
        if principal not in _scope(db, scope):
            raise Rejected("unauthorized_context")

    def set_subscription(self, scope, *, principal, enabled, expected_version):
        wire.ids(principal)
        if (
            type(enabled) is not bool
            or type(expected_version) is not int
            or expected_version < 0
        ):
            raise Rejected("invalid_subscription")
        with self.store.transaction() as db:
            self._require_reader(db, scope, principal)
            previous = _subscription(db, scope, principal)
            version = previous["version"]
            if enabled == previous["enabled"] and expected_version in (
                version,
                version - 1,
            ):
                return previous
            if expected_version != version:
                raise Rejected("revision_conflict")
            receipt = {"version": version + 1, "enabled": enabled}
            record(
                db,
                scope[0],
                "context_subscription",
                digest([scope, principal]),
                **receipt,
            )
            return receipt

    def publish(
        self, scope, *, principal, context_id, version, source, summary, expires_at
    ):
        wire.ids(principal, context_id)
        subscribers = self._subscribers(scope)
        if principal != scope[3] or not subscribers:
            raise Rejected("unauthorized_context")
        if (
            type(version) is not int
            or version < 1
            or type(expires_at) is not int
            or any(
                not isinstance(value, str) or not value.strip()
                for value in (source, summary)
            )
        ):
            raise Rejected("invalid_context")
        envelope = {
            "scope": list(scope),
            "context_id": context_id,
            "version": version,
            "source": source,
            "summary": summary,
            "expires_at": expires_at,
        }
        subject = digest([scope, context_id, version])
        with self.store.transaction() as db:
            members = _scope(db, scope)
            previous = db.execute(
                "SELECT details FROM journal WHERE mission=? AND event='context_published' AND subject=?",
                (scope[0], subject),
            ).fetchone()
            if previous:
                receipt = json.loads(previous["details"])
                context = receipt["context"]
                if any(context[key] != value for key, value in envelope.items()):
                    raise Rejected("context_version_conflict")
                return receipt
            if expires_at <= self.clock():
                raise Rejected("context_expired")
            recipients = {}
            for reader in subscribers:
                if reader != principal and reader in members:
                    subscription = _subscription(db, scope, reader)
                    if subscription["enabled"]:
                        recipients[reader] = subscription["version"]
            context = {**envelope, "subscribers": recipients}
            receipt = {"context": context, "sha256": digest(context)}
            record(db, scope[0], "context_published", subject, **receipt)
            return receipt

    def read(self, scope, *, principal):
        wire.ids(principal)
        with self.store.transaction(write=False) as db:
            self._require_reader(db, scope, principal)
            current = _subscription(db, scope, principal)
            if not current["enabled"]:
                raise Rejected("inactive_subscription")
            now = self.clock()
            receipts = (
                json.loads(row["details"])
                for row in db.execute(
                    """SELECT details FROM journal WHERE mission=? AND event='context_published'
                       AND json_extract(details,'$.context.scope')=? ORDER BY seq""",
                    (scope[0], canonical(scope)),
                )
            )
            return [
                receipt
                for receipt in receipts
                if receipt["context"]["expires_at"] > now
                and receipt["context"]["subscribers"].get(principal)
                == current["version"]
            ]
