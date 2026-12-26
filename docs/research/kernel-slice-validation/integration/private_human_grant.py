"""Controller-local capability for one human-authored private group goal."""

import json
import secrets
import time

from collab_runtime.store import Rejected, canonical, digest, record


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS private_human_grants (
        grant_hash TEXT PRIMARY KEY, lead TEXT NOT NULL, app TEXT NOT NULL, chat TEXT NOT NULL,
        goal_hash TEXT NOT NULL, template TEXT NOT NULL, issued_at INTEGER NOT NULL,
        expires_at INTEGER NOT NULL CHECK (expires_at > issued_at),
        consumed_at INTEGER, sender TEXT, trigger TEXT, attempt TEXT UNIQUE REFERENCES attempts(id),
        CHECK ((consumed_at IS NULL AND sender IS NULL AND trigger IS NULL AND attempt IS NULL)
            OR (consumed_at >= issued_at AND consumed_at < expires_at AND sender IS NOT NULL
                AND trigger IS NOT NULL AND attempt IS NOT NULL)))""")


def issue(bridge, goal, ttl_seconds):
    if not isinstance(goal, str) or not goal.strip() or goal != goal.strip() or len(goal) > 65536:
        raise ValueError("expected exact nonempty goal without surrounding whitespace")
    if type(ttl_seconds) is not int or not 1 <= ttl_seconds <= 86400:
        raise ValueError("goal grant lifetime must be between one second and one day")
    mission = bridge.prefix + secrets.token_urlsafe(16)
    node = bridge.nodes[bridge.lead]
    with bridge.kernel.store.transaction() as db:
        now = int(time.time())
        db.execute("""INSERT INTO private_human_grants
            (grant_hash,lead,app,chat,goal_hash,template,issued_at,expires_at) VALUES(?,?,?,?,?,?,?,?)""",
            (digest(mission), bridge.lead, node["app_id"], node["chat_id"], digest(goal),
             canonical(bridge.group_template()), now, now + ttl_seconds))
    return {"mission": mission, "expires_at": now + ttl_seconds}


def lookup(db, mission):
    return db.execute("SELECT * FROM private_human_grants WHERE grant_hash=?", (digest(mission),)).fetchone()


def permits(grant, node, data, goal):
    if (node, data.get("receiving_app_id"), data.get("chat_id"), digest(goal)) != (
        grant["lead"], grant["app"], grant["chat"], grant["goal_hash"]
    ):
        return False
    if grant["consumed_at"] is not None:
        return (grant["sender"], grant["trigger"]) == (data["sender_id"], data["message_id"])
    return grant["issued_at"] <= time.time() < grant["expires_at"]


def consume(db, grant, mission, attempt, packet):
    now = int(time.time())
    updated = db.execute("""UPDATE private_human_grants SET consumed_at=?,sender=?,trigger=?,attempt=?
        WHERE grant_hash=? AND consumed_at IS NULL AND issued_at<=? AND ?<expires_at""",
        (now, packet["sender_id"], packet["message_id"], attempt, grant["grant_hash"], now, now)).rowcount
    if not updated:
        raise Rejected("human_goal_grant_unavailable")
    record(db, mission, "private_human_grant_consumed", attempt,
           sender_sha256=digest(packet["sender_id"]), trigger_sha256=digest(packet["message_id"]),
           grant_sha256=grant["grant_hash"], consumed_at=now)


def audit(db, mission, packet, node, contract, job):
    # Historical controller archives predate the optional grant table.
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='private_human_grants'").fetchone():
        return False
    grant = lookup(db, mission)
    if grant is None:
        return False
    consumed = grant["consumed_at"]
    event = db.execute("""SELECT details FROM journal WHERE mission=? AND subject=?
        AND event='private_human_grant_consumed'""", (mission, job["attempt"])).fetchall()
    expected = dict(sender_sha256=digest(packet["sender_id"]), trigger_sha256=digest(job["trigger"]),
                    grant_sha256=digest(mission), consumed_at=consumed)
    admitted_template = dict(contract)
    if admitted_template.get("group_demand_alignment_v1") is True:
        from private_prior_demand import audit_snapshot, SNAPSHOT
        audit_snapshot(db, contract)
        admitted_template.pop(SNAPSHOT)
    if (consumed is None or not grant["issued_at"] <= consumed < grant["expires_at"]
            or grant["expires_at"] - grant["issued_at"] > 86400
            or not permits(grant, node, packet, contract["goal"])
            or (grant["trigger"], grant["attempt"]) != (job["trigger"], job["attempt"])
            or dict(json.loads(grant["template"]), mission=mission, goal=contract["goal"]) != admitted_template
            or len(event) != 1 or json.loads(event[0][0]) != expected):
        raise ValueError("single-goal grant differs from the admitted original human group start")
    return True
