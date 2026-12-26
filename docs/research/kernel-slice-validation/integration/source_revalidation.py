"""Opt-in source freshness fences for known SQLite Mission dependencies."""

import json
import re

from collab_runtime import collaboration, wire
from collab_runtime.store import Rejected, canonical, digest, one, record


_SHA256 = re.compile(r"[0-9a-f]{64}")
_BLOCKED = "source_revalidation_required"

_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS source_freshness (
        mission TEXT NOT NULL REFERENCES missions(id), source TEXT NOT NULL,
        accepted_attempt TEXT NOT NULL REFERENCES attempts(id),
        version INTEGER NOT NULL, content_sha256 TEXT NOT NULL,
        PRIMARY KEY (mission, source)
    )""",
    """CREATE TABLE IF NOT EXISTS source_revalidation_holds (
        mission TEXT NOT NULL, source TEXT NOT NULL, step TEXT NOT NULL,
        PRIMARY KEY (mission, source, step),
        FOREIGN KEY (mission, source) REFERENCES source_freshness(mission, source),
        FOREIGN KEY (mission, step) REFERENCES steps(mission, id)
    )""",
    """CREATE INDEX IF NOT EXISTS source_revalidation_by_step
       ON source_revalidation_holds(mission, step)""",
    f"""CREATE TRIGGER IF NOT EXISTS source_freshness_ready
        AFTER UPDATE OF state ON steps WHEN NEW.state='ready' AND NEW.blocked_reason IS NULL
        AND EXISTS (
            SELECT 1 FROM source_revalidation_holds WHERE mission=NEW.mission AND step=NEW.id
        ) BEGIN UPDATE steps SET state='blocked',blocked_reason='{_BLOCKED}'
                  WHERE mission=NEW.mission AND id=NEW.id; END""",
    """CREATE TRIGGER IF NOT EXISTS source_freshness_attempt
       BEFORE INSERT ON attempts WHEN EXISTS (
           SELECT 1 FROM source_revalidation_holds WHERE mission=NEW.mission AND step=NEW.step
       ) BEGIN SELECT RAISE(ABORT, 'source_revalidation_required'); END""",
    """CREATE TRIGGER IF NOT EXISTS source_freshness_acceptance
       BEFORE UPDATE OF state ON steps WHEN NEW.state='verified' AND OLD.state<>'verified'
       AND EXISTS (
           SELECT 1 FROM source_revalidation_holds WHERE mission=NEW.mission AND step=NEW.id
       ) BEGIN SELECT RAISE(ABORT, 'source_revalidation_required'); END""",
    """CREATE TRIGGER IF NOT EXISTS source_freshness_dependency
       BEFORE INSERT ON dependencies WHEN EXISTS (
           SELECT 1 FROM source_revalidation_holds
           WHERE mission=NEW.mission AND step=NEW.required_step
       ) BEGIN SELECT RAISE(ABORT, 'source_revalidation_required'); END""",
    """CREATE TRIGGER IF NOT EXISTS source_freshness_phase_install
       BEFORE INSERT ON workflows WHEN EXISTS (
           SELECT 1 FROM attempts a JOIN source_revalidation_holds h
             ON h.mission=a.mission AND h.step=a.step
           WHERE a.id=NEW.planning_attempt_id AND h.mission=NEW.mission
       ) BEGIN SELECT RAISE(ABORT, 'source_revalidation_required'); END""",
    """CREATE TRIGGER IF NOT EXISTS source_freshness_phase_advance
       BEFORE INSERT ON workflow_advances WHEN EXISTS (
           SELECT 1 FROM workflows w
           LEFT JOIN workflow_runs r
             ON r.mission=w.mission AND r.workflow=w.id AND r.version=NEW.version
           JOIN attempts a ON a.id IN (w.planning_attempt_id, r.attempt)
           JOIN source_revalidation_holds h ON h.mission=a.mission AND h.step=a.step
           WHERE w.mission=NEW.mission AND w.id=NEW.workflow
       ) BEGIN SELECT RAISE(ABORT, 'source_revalidation_required'); END""",
)


def _validate_sha256(content_sha256):
    if not isinstance(content_sha256, str) or not _SHA256.fullmatch(content_sha256):
        raise Rejected("invalid_source_digest")


def _accepted_attempt(db, mission, attempt):
    row = db.execute(
        """SELECT a.step,s.owner,s.result FROM attempts a JOIN steps s
           ON s.mission=a.mission AND s.id=a.step AND s.result_attempt=a.id
           WHERE a.mission=? AND a.id=? AND a.state='completed' AND a.disposed=0
             AND s.state='verified'""",
        (mission, attempt),
    ).fetchone()
    if row is None:
        raise Rejected("unverified_source_attempt")
    return row


def _affected_steps(db, mission, accepted_attempt):
    return [
        row["step"]
        for row in db.execute(
            """WITH RECURSIVE edges(required_step, step) AS (
                   SELECT required_step, step FROM dependencies WHERE mission=:mission
                   UNION SELECT a.step,json_extract(n.value,'$.step') FROM workflows w
                     JOIN attempts a ON a.id=w.planning_attempt_id
                     JOIN json_each(w.definition,'$.nodes') n
                     WHERE w.mission=:mission AND json_extract(n.value,'$.action')='run_step'
               ), affected(step) AS (
                   SELECT step FROM attempts WHERE mission=:mission AND id=:attempt
                   UNION SELECT e.step FROM edges e JOIN affected x ON e.required_step=x.step
               ) SELECT step FROM affected ORDER BY step""",
            {"mission": mission, "attempt": accepted_attempt},
        )
    ]


def _block(db, mission, step):
    queued = db.execute(
        "SELECT id FROM attempts WHERE mission=? AND step=? AND state='pending'",
        (mission, step),
    ).fetchone()
    if queued:
        db.execute("DELETE FROM consumptions WHERE attempt=?", (queued["id"],))
        db.execute(
            "UPDATE attempts SET state='cancelled',coverage_complete=1 WHERE id=?",
            (queued["id"],),
        )
        record(db, mission, "unclaimed_cancelled", queued["id"], submitted=False)
    db.execute(
        """UPDATE steps SET state='blocked',blocked_reason=? WHERE mission=? AND id=?
           AND (state='ready' OR (state='running' AND ?))""",
        (_BLOCKED, mission, step, queued is not None),
    )
    return queued["id"] if queued else None


def _review_scope(db, mission, source):
    current = one(
        db,
        "SELECT * FROM source_freshness WHERE mission=? AND source=?",
        (mission, source),
    )
    affected = {
        row["step"]: row["result_attempt"]
        for row in db.execute(
            """SELECT h.step,s.result_attempt FROM source_revalidation_holds h JOIN steps s
               ON s.mission=h.mission AND s.id=h.step WHERE h.mission=? AND h.source=?
               ORDER BY h.step""",
            (mission, source),
        )
    }
    if not affected:
        raise Rejected("source_review_not_required")
    if db.execute(
        """SELECT 1 FROM attempts a JOIN source_revalidation_holds h
           ON a.mission=h.mission AND a.step=h.step WHERE h.mission=? AND h.source=?
             AND a.state IN ('pending','claimed','running','unknown') AND a.disposed=0""",
        (mission, source),
    ).fetchone():
        raise Rejected("source_review_has_inflight_work")
    return current, {
        "source": source,
        "version": current["version"],
        "content_sha256": current["content_sha256"],
        "affected_results": affected,
    }


class SourceRevalidation:
    """Use verified source digests and authenticated principals supplied by the controller.

    Grants are (Mission, source, principal) tuples. Observation and review
    grants authorize distinct operations. SQLite fences apply even when
    another process opens the original Kernel.
    """

    def __init__(self, kernel, *, observation_grants, review_grants=()):
        self.store = kernel.store
        self.observation_grants = frozenset(observation_grants)
        self.review_grants = frozenset(review_grants)
        with self.store.transaction() as db:
            for statement in _SCHEMA:
                db.execute(statement)

    def _require_observer(self, mission, source, principal):
        wire.ids(mission, source, principal)
        if (mission, source, principal) not in self.observation_grants:
            raise Rejected("unauthorized_source_observation")

    def bind(self, mission, source, *, principal, content_sha256, accepted_attempt):
        self._require_observer(mission, source, principal)
        wire.ids(accepted_attempt)
        _validate_sha256(content_sha256)
        with self.store.transaction() as db:
            _accepted_attempt(db, mission, accepted_attempt)
            initial = {
                "version": 1,
                "content_sha256": content_sha256,
                "accepted_attempt": accepted_attempt,
            }
            previous = db.execute(
                "SELECT details FROM journal WHERE mission=? AND event='source_bound' AND subject=?",
                (mission, source),
            ).fetchone()
            if previous:
                if json.loads(previous["details"]) != {
                    **initial,
                    "principal": principal,
                }:
                    raise Rejected("id_conflict")
                return initial
            db.execute(
                "INSERT INTO source_freshness VALUES(?,?,?,1,?)",
                (mission, source, accepted_attempt, content_sha256),
            )
            record(db, mission, "source_bound", source, principal=principal, **initial)
            return initial

    def observe(
        self, mission, source, event, *, principal, expected_version, content_sha256
    ):
        self._require_observer(mission, source, principal)
        wire.ids(event)
        _validate_sha256(content_sha256)
        if type(expected_version) is not int or expected_version < 1:
            raise Rejected("revision_conflict")
        observation = {
            "source": source,
            "principal": principal,
            "expected_version": expected_version,
            "content_sha256": content_sha256,
        }
        with self.store.transaction() as db:
            previous = db.execute(
                """SELECT details FROM journal WHERE mission=? AND event='source_observed' AND subject=?""",
                (mission, event),
            ).fetchone()
            if previous:
                receipt = json.loads(previous["details"])
                if receipt["observation"] != observation:
                    raise Rejected("id_conflict")
                return receipt
            current = one(
                db,
                "SELECT * FROM source_freshness WHERE mission=? AND source=?",
                (mission, source),
            )
            if current["version"] != expected_version:
                raise Rejected("revision_conflict")
            receipt = {
                "observation": observation,
                "version": expected_version,
                "affected_steps": [],
                "unsubmitted_attempts": [],
            }
            if current["content_sha256"] != content_sha256:
                affected = _affected_steps(db, mission, current["accepted_attempt"])
                db.executemany(
                    "INSERT INTO source_revalidation_holds VALUES(?,?,?) ON CONFLICT DO NOTHING",
                    [(mission, source, step) for step in affected],
                )
                cancelled = []
                for step in affected:
                    if attempt := _block(db, mission, step):
                        cancelled.append(attempt)
                version = expected_version + 1
                db.execute(
                    "UPDATE source_freshness SET version=?,content_sha256=? WHERE mission=? AND source=?",
                    (version, content_sha256, mission, source),
                )
                receipt.update(
                    version=version,
                    affected_steps=affected,
                    unsubmitted_attempts=cancelled,
                )
            record(db, mission, "source_observed", event, **receipt)
            return receipt

    def _require_reviewer(self, mission, source, principal):
        wire.ids(mission, source, principal)
        if (mission, source, principal) not in self.review_grants:
            raise Rejected("unauthorized_source_review")

    def review_scope(self, mission, source, *, principal):
        self._require_reviewer(mission, source, principal)
        with self.store.transaction(write=False) as db:
            return _review_scope(db, mission, source)[1]

    def revalidate(
        self, mission, source, *, principal, expected_version, review_attempt
    ):
        self._require_reviewer(mission, source, principal)
        wire.ids(review_attempt)
        if type(expected_version) is not int or expected_version < 2:
            raise Rejected("revision_conflict")
        subject = digest([source, expected_version])
        with self.store.transaction() as db:
            previous = db.execute(
                "SELECT details FROM journal WHERE mission=? AND event='source_revalidated' AND subject=?",
                (mission, subject),
            ).fetchone()
            identity = {"principal": principal, "review_attempt": review_attempt}
            if previous:
                receipt = json.loads(previous["details"])
                if any(receipt[key] != value for key, value in identity.items()):
                    raise Rejected("id_conflict")
                return receipt
            contract = one(db, "SELECT * FROM missions WHERE id=?", (mission,))
            collaboration.require_open(contract)
            if contract["paused"]:
                raise Rejected("paused")
            current, scope = _review_scope(db, mission, source)
            if scope["version"] != expected_version:
                raise Rejected("revision_conflict")
            review = _accepted_attempt(db, mission, review_attempt)
            producer = _accepted_attempt(db, mission, current["accepted_attempt"])
            if (
                review["owner"] == producer["owner"]
                or db.execute(
                    "SELECT 1 FROM source_revalidation_holds WHERE mission=? AND step=?",
                    (mission, review["step"]),
                ).fetchone()
            ):
                raise Rejected("source_review_not_independent")
            if review["result"] != canonical({"source_revalidation": scope}):
                raise Rejected("source_review_scope_mismatch")
            db.execute(
                "DELETE FROM source_revalidation_holds WHERE mission=? AND source=?",
                (mission, source),
            )
            db.executemany(
                """UPDATE steps SET state='ready',blocked_reason=NULL
                   WHERE mission=? AND id=? AND state='blocked' AND blocked_reason=?
                     AND NOT EXISTS (SELECT 1 FROM source_revalidation_holds h
                                     WHERE h.mission=steps.mission AND h.step=steps.id)""",
                [(mission, step, _BLOCKED) for step in scope["affected_results"]],
            )
            receipt = {**identity, "scope": scope}
            record(db, mission, "source_revalidated", subject, **receipt)
            return receipt
