"""Opt-in ownership transfer for unstarted work in a verified phase plan."""

import json

from collab_runtime import collaboration, wire
from collab_runtime.kernel import _budget
from collab_runtime.store import Rejected, digest, one, record
from collab_runtime.workflow import _verified_planning_result


def _receipt(db, mission, handoff_id, event):
    row = db.execute(
        "SELECT details FROM journal WHERE mission=? AND subject=? AND event=?",
        (mission, handoff_id, event),
    ).fetchone()
    return json.loads(row["details"]) if row else None


def _owner_version(db, mission, step):
    return db.execute(
        """SELECT COALESCE(MAX(json_extract(details,'$.owner_version')),1) FROM journal
           WHERE mission=? AND event='handoff_accepted' AND json_extract(details,'$.step')=?""",
        (mission, step),
    ).fetchone()[0]


def _dependencies(db, mission, step, successor):
    edges = [
        dict(row)
        for row in db.execute(
            """SELECT d.step,d.required_step,s.owner,s.state FROM dependencies d
           JOIN steps s ON s.mission=d.mission
             AND s.id=CASE WHEN d.step=? THEN d.required_step ELSE d.step END
           WHERE d.mission=? AND (d.step=? OR d.required_step=?)
           ORDER BY d.step,d.required_step""",
            (step, mission, step, step),
        )
    ]
    if any(edge["owner"] == successor for edge in edges):
        raise Rejected("handoff_dependency_conflict")
    return edges


def _snapshot(db, mission, phase_id, step, successor):
    contract = one(db, "SELECT * FROM missions WHERE id=?", (mission,))
    collaboration.require_open(contract)
    if contract["paused"]:
        raise Rejected("paused")
    members = json.loads(contract["members"])
    if successor not in members:
        raise Rejected("unauthorized_handoff")
    if db.execute(
        "SELECT 1 FROM attempts WHERE mission=? AND step=? LIMIT 1", (mission, step)
    ).fetchone():
        raise Rejected("handoff_attempt_exists")
    work = one(db, "SELECT state FROM steps WHERE mission=? AND id=?", (mission, step))
    phase = one(
        db, "SELECT * FROM workflows WHERE mission=? AND id=?", (mission, phase_id)
    )
    plan = json.loads(phase["definition"])
    node = plan["nodes"][phase["node"]]
    planning_attempt = phase["planning_attempt_id"]
    if (
        work["state"] != "ready"
        or not planning_attempt
        or node["action"] != "run_step"
        or node["step"] != step
        or db.execute(
            "SELECT 1 FROM messages WHERE mission=? AND target_step=?", (mission, step)
        ).fetchone()
        or db.execute(
            "SELECT 1 FROM opportunities WHERE mission=?", (mission,)
        ).fetchone()
    ):
        raise Rejected("handoff_scope_unsupported")
    planning_result, goal = _verified_planning_result(db, mission, planning_attempt)
    instruction = next(
        item["instruction"] for item in planning_result["steps"] if item["id"] == step
    )
    scope = {
        "mission": mission,
        "collaboration": contract["collaboration"],
        "members": members,
        "collaboration_version": contract["collaboration_version"],
        "control_version": contract["control_version"],
        "phase": phase_id,
        "phase_version": phase["version"],
        "node": phase["node"],
        "plan_sha256": digest(plan),
        "planning_attempt": planning_attempt,
        "step": step,
        "step_revision": node["step_revision"],
    }
    unresolved = {
        "goal": goal,
        "instruction": instruction,
        "state": work["state"],
        "dependencies": _dependencies(db, mission, step, successor),
    }
    spent, reserved = _budget(db, mission)
    budget = {
        "limit": contract["budget"],
        "spent": spent,
        "reserved": reserved,
        "phase_limit": plan["max_budget"],
        "attempt_reserve": node["reserve"],
    }
    return {"scope": scope, "unresolved_work": unresolved, "budget": budget}


def _confirmation(snapshot, owner_version):
    return {
        "owner_version": owner_version,
        "scope_sha256": digest(snapshot["scope"]),
        "unresolved_work_sha256": digest(snapshot["unresolved_work"]),
        "budget_sha256": digest(snapshot["budget"]),
    }


class WorkHandoff:
    """Local controller API with principals supplied by an authenticated caller.

    Grants are controller-installed (mission, phase, step, owner, successor)
    tuples. The transfer assigns pending work. Workflow admission checks the
    successor's execution binding and node availability when it dispatches.
    """

    def __init__(self, kernel, *, grants):
        self.store = kernel.store
        self.grants = frozenset(grants)

    def _require_grant(self, mission, phase, step, owner, successor):
        if (
            owner == successor
            or (mission, phase, step, owner, successor) not in self.grants
        ):
            raise Rejected("unauthorized_handoff")

    def propose(
        self,
        mission,
        phase,
        step,
        handoff_id,
        *,
        principal,
        successor,
        expected_owner_version,
    ):
        wire.ids(mission, phase, step, handoff_id, principal, successor)
        if type(expected_owner_version) is not int or expected_owner_version < 1:
            raise Rejected("revision_conflict")
        self._require_grant(mission, phase, step, principal, successor)
        with self.store.transaction() as db:
            identity = {
                "phase": phase,
                "step": step,
                "owner": principal,
                "successor": successor,
            }
            previous = _receipt(db, mission, handoff_id, "handoff_proposed")
            if previous:
                if any(previous[key] != value for key, value in identity.items()) or (
                    previous["confirmation"]["owner_version"] != expected_owner_version
                ):
                    raise Rejected("id_conflict")
                return previous
            work = one(
                db, "SELECT owner FROM steps WHERE mission=? AND id=?", (mission, step)
            )
            if work["owner"] != principal:
                raise Rejected("unauthorized_handoff")
            version = _owner_version(db, mission, step)
            if version != expected_owner_version:
                raise Rejected("revision_conflict")
            snapshot = _snapshot(db, mission, phase, step, successor)
            offer = {
                "handoff_id": handoff_id,
                **identity,
                **snapshot,
                "confirmation": _confirmation(snapshot, version),
            }
            record(db, mission, "handoff_proposed", handoff_id, **offer)
            return offer

    def accept(self, mission, handoff_id, *, principal, confirmation):
        wire.ids(mission, handoff_id, principal)
        with self.store.transaction() as db:
            offer = _receipt(db, mission, handoff_id, "handoff_proposed")
            if not offer or offer["successor"] != principal:
                raise Rejected("unauthorized_handoff")
            expected = offer["confirmation"]
            if (
                not isinstance(confirmation, dict)
                or type(confirmation.get("owner_version")) is not int
                or confirmation != expected
            ):
                raise Rejected("handoff_confirmation_mismatch")
            previous = _receipt(db, mission, handoff_id, "handoff_accepted")
            if previous:
                return previous
            phase, step, owner = offer["phase"], offer["step"], offer["owner"]
            self._require_grant(mission, phase, step, owner, principal)
            work = one(
                db, "SELECT owner FROM steps WHERE mission=? AND id=?", (mission, step)
            )
            version = _owner_version(db, mission, step)
            if version != expected["owner_version"] or work["owner"] != owner:
                raise Rejected("handoff_stale")
            current = _snapshot(db, mission, phase, step, principal)
            if _confirmation(current, version) != expected:
                raise Rejected("handoff_stale")
            db.execute(
                "UPDATE steps SET owner=? WHERE mission=? AND id=?",
                (principal, mission, step),
            )
            receipt = {
                "handoff_id": handoff_id,
                "phase": phase,
                "step": step,
                "previous_owner": owner,
                "owner": principal,
                "owner_version": version + 1,
                "confirmation": expected,
            }
            record(db, mission, "handoff_accepted", handoff_id, **receipt)
            return receipt
