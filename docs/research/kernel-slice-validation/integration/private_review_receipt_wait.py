"""End the grant after bounded, read-only reconciliation without settling an unknown worker."""
import json

from collab_runtime.store import digest, record

CHECK = "empty_review_query_unconfirmed"
LIMIT = 2


class QueryUnavailable(RuntimeError):
    """Only the transport boundary may classify a query of the known successor as inconclusive."""

    def __init__(self, reason, receipt_sha256=None):
        super().__init__(reason)
        self.reason = reason
        self.receipt_sha256 = receipt_sha256


def _observations(db, mission, attempt):
    return [json.loads(row[0]) for row in db.execute(
        "SELECT details FROM journal WHERE mission=? AND subject=? AND event=? ORDER BY seq",
        (mission, attempt, CHECK))]


def proof(db, mission, facts):
    from private_empty_review_retry import _event, _receipt
    row, packet, _ = facts
    checks = _observations(db, mission, row["id"])
    if len(checks) < LIMIT:
        return None
    allowed = {"transport_unavailable", "worker_not_finished", "inconclusive_receipt"}
    if (row["state"] != "unknown" or row["native_id"] or len(checks) != LIMIT
            or _event(db, mission, row["id"], "empty_review_receipt")
            or any(c["sequence"] != i or c["reason"] not in allowed or c["payload_sha256"] != digest(packet["payload"])
                   for i, c in enumerate(checks, 1))):
        raise ValueError("unconfirmed review conflicts with its bounded receipt queries")
    if checks[-1]["reason"] == "inconclusive_receipt":
        from private_mission_transport import submission_receipt_digest
        if checks[-1]["receipt_sha256"] != submission_receipt_digest(_receipt(db, facts)):
            raise ValueError("last inconclusive review receipt changed")
    return dict(attempt=row["id"], state="unknown", query_only_checks=len(checks), observations_sha256=digest(checks))


def retry_or_stop(run, mission):
    from private_empty_review_retry import STEP, _id, _event, _receipt, _retry, blocked_result, retry
    from private_mission_transport import submission_receipt_digest
    aid = _id(mission, STEP)
    with run.kernel.store.transaction(write=False) as db:
        row = db.execute("SELECT state FROM attempts WHERE mission=? AND id=?", (mission, aid)).fetchone()
        query_only = row is not None and row["state"] in ("claimed", "running", "unknown")
        if query_only and len(_observations(db, mission, aid)) == LIMIT:
            return blocked_result(db, mission)
    try:
        return retry(run, mission)
    except QueryUnavailable as error:
        if not query_only:
            raise
        reason = error.reason
        with run.kernel.store.transaction() as db:
            _, _, facts = _retry(db, mission, run.config)
            if (not facts or facts[0]["state"] != "unknown" or facts[0]["native_id"]
                    or _event(db, mission, aid, "empty_review_receipt")):
                raise
            checks = _observations(db, mission, aid)
            if len(checks) >= LIMIT:
                raise ValueError("review was already closed after reconciliation")
            detail = dict(sequence=len(checks)+1, reason=reason, payload_sha256=facts[0]["payload_hash"])
            if reason == "inconclusive_receipt":
                detail["receipt_sha256"] = submission_receipt_digest(_receipt(db, facts))
                if detail["receipt_sha256"] != error.receipt_sha256:
                    raise ValueError("inconclusive query differs from its bound review")
            record(db, mission, CHECK, aid, **detail)
            if len(checks)+1 == LIMIT:
                # A late result can never authorize a build under this research grant.
                db.execute("""CREATE TRIGGER IF NOT EXISTS private_close_unconfirmed_review BEFORE INSERT ON native_review_decisions
                       WHEN (SELECT count(*) FROM journal WHERE mission=NEW.mission AND event='empty_review_query_unconfirmed'
                             AND subject IN (SELECT id FROM attempts WHERE mission=NEW.mission AND step='independent-review-empty-retry'))>=2
                       BEGIN SELECT RAISE(ABORT,'review grant closed without a confirmed vote'); END""")
                return blocked_result(db, mission)
        raise
