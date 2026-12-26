"""Prove a parent ended on an unavailable independent opinion using settled child receipts."""
import json

from collab_runtime.store import digest


def child_exit(db, config):
    from private_empty_review_retry import blocked_result
    from private_mission_lineage import _plan

    parent = config["mission"]
    found = None
    rows = db.execute("SELECT * FROM private_child_assignments WHERE parent=? ORDER BY ordinal", (parent,)).fetchall()
    for row in rows:
        if row["result"] is None:
            if found and db.execute("SELECT 1 FROM attempts WHERE mission=?", (row["child"],)).fetchone():
                raise ValueError("native work after terminal independent review failure")
            continue
        result = json.loads(row["result"])
        if found:
            raise ValueError("assignment returned after terminal independent review failure")
        if result.get("release_blocked") != "independent_review_unavailable":
            continue
        if result != blocked_result(db, row["child"]) or digest(result) != json.loads(row["evidence"])["result_sha256"]:
            raise ValueError("child review failure differs from its original evidence")
        found = dict(mission=row["child"], **result["review_failure"])
    if found:
        failed_index = next(i for i, row in enumerate(rows) if row["child"] == found["mission"])
        if any(row["result"] is None for row in rows[:failed_index]):
            raise ValueError("unresolved earlier assignment prevents an audited review stop")
        plan = db.execute("SELECT attempt,plan_hash FROM private_parent_plans WHERE parent=?", (parent,)).fetchone()
        registered = _plan(db, parent, plan["attempt"], config["lead"], config["goal"])
        assignments = [json.loads(row["assignment"]) for row in rows]
        if (digest(registered) != plan["plan_hash"] or assignments != registered["assignments"]
                or db.execute("SELECT 1 FROM attempts WHERE mission=? AND step LIKE 'summary%'", (parent,)).fetchone()):
            raise ValueError("independent review failure conflicts with native planning or summary")
    return found
