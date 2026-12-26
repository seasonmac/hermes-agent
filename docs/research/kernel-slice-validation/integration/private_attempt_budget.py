"""Attest exhausted native-attempt allowances independently of provider currency charges."""
import json

from collab_runtime.kernel import _budget
from collab_runtime.store import Rejected, digest, one, record


def exhausted(db, mission):
    slots = one(db, "SELECT budget FROM missions WHERE id=?", (mission,))[0]
    rows = db.execute(
        """SELECT id,step,state,native_id,terminal_fingerprint,reserve FROM attempts
           WHERE mission=? ORDER BY rowid""", (mission,)
    ).fetchall()
    used, reserved = _budget(db, mission)
    if used + reserved < slots or len(rows) != slots or any(
        r["reserve"] != 1 or not r["native_id"] or not r["terminal_fingerprint"]
        or r["state"] not in {"completed", "failed", "cancelled"} for r in rows
    ):
        raise Rejected("attempt_budget_not_settled")
    return {"slots": slots, "attempts": [dict(r) for r in rows]}


def child_result(db, child):
    decision = db.execute(
        "SELECT body FROM native_review_decisions WHERE mission=? ORDER BY version DESC LIMIT 1", (child,)
    ).fetchone()
    starts = db.execute("SELECT count(*) FROM native_development_attempts WHERE mission=?", (child,)).fetchone()[0]
    result = dict(mission=child, release_blocked="budget_exhausted", development_starts=starts,
                  attempt_budget=exhausted(db, child))
    if decision:
        result["decision"] = json.loads(decision[0])
    return result


def read_parent_exit(db, parent):
    existing = db.execute("SELECT details FROM journal WHERE mission=? AND event='parent_budget_exhausted'",
                          (parent,)).fetchone()
    if not existing:
        return None
    exit_info = dict(reason="budget_exhausted", attempt_budget=exhausted(db, parent))
    if json.loads(existing[0])["result_sha256"] != digest(exit_info):
        raise Rejected("parent_budget_exit_conflict")
    return exit_info


def parent_exit(kernel, parent):
    with kernel.store.transaction() as db:
        existing = read_parent_exit(db, parent)
        if existing:
            return existing
        exit_info = dict(reason="budget_exhausted", attempt_budget=exhausted(db, parent))
        record(db, parent, "parent_budget_exhausted", parent, result=exit_info, result_sha256=digest(exit_info))
        return exit_info
