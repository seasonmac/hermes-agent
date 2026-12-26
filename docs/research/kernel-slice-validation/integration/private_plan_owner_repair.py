"""One original-lead correction for an owner omitted from a group plan."""
import json

from collab_runtime.native_results import goal_result
from collab_runtime.native_review import _terminal
from collab_runtime.store import Rejected, digest, one, record
from private_attempt_budget import exhausted
from private_mission_transport import NativeTurnFailed, submission_receipt_digest, validate_receipt

STEP = "plan-owner-revision"
FLAG = "group_plan_owner_repair_v1"
AUTH = "plan_owner_revision_authorized"


def attempt_id(mission, step):
    return "turn:" + digest([mission, step])


def missing_owner(row):
    owner = row.get("owner")
    return owner is None or (isinstance(owner, str) and not owner.strip())


def ownerless(plan):
    rows = plan.get("assignments")
    return (isinstance(rows, list) and len(rows) == 1 and isinstance(rows[0], dict)
            and missing_owner(rows[0]) and isinstance(rows[0].get("objective"), str)
            and bool(rows[0]["objective"].strip()) and isinstance(plan.get("rationale"), str))


def correction_error(plan, original, peer):
    rows = plan.get("assignments")
    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
        return "assignment_count_changed"
    if missing_owner(rows[0]):
        return "owner_missing"
    if rows[0]["owner"] != peer:
        return "wrong_peer"
    if rows[0].get("objective") != original["assignments"][0]["objective"]:
        return "objective_changed"
    if not isinstance(plan.get("rationale"), str) or not plan["rationale"].strip() or plan.get("stop_further_rounds"):
        return "invalid_plan"
    return None


def original_plan(db, mission, lead, goal):
    aid = attempt_id(mission, "plan")
    actor, plan, payload = _terminal(db, mission, aid)
    peer = {"mac": "ubuntu", "ubuntu": "mac"}.get(lead)
    if (actor["agent"] != lead or actor["node"] != lead or payload.get("goal") != goal
            or payload.get(FLAG) is not True or payload.get("source_first") is not True
            or payload.get("investigating_peer") != peer or not ownerless(plan)):
        raise Rejected("plan_owner_revision_source_mismatch")
    return plan, peer


def verify_binding(db, mission, lead, goal, payload):
    plan, peer = original_plan(db, mission, lead, goal)
    original = attempt_id(mission, "plan")
    auth = one(db, "SELECT details FROM journal WHERE mission=? AND subject=? AND event=?", (mission, original, AUTH))
    fields = json.loads(auth[0])
    inputs = {k: v for k, v in payload.items() if k not in ("messages", "retry_of")}
    evidence = payload.get("parent_source_evidence", {})
    if (fields["input_sha256"] != digest(inputs) or fields["owner"] != lead or payload.get("goal") != goal
            or payload.get("plan_owner_revision") is not True or payload.get("revision_of") != original
            or payload.get("investigating_peer") != peer or payload.get("original_plan") != plan
            or evidence.get("plan_attempt") != original or evidence.get("mission") != mission
            or evidence.get("receipt_sha256") != payload.get("original_receipt_sha256")):
        raise Rejected("plan_owner_revision_source_mismatch")
    return plan, peer


def read_receipt(db, state, cfg, step):
    mission, lead = cfg["mission"], cfg["lead"]
    aid = attempt_id(mission, step)
    row = one(db, """SELECT a.*,b.agent,b.node,b.authority,b.native_target FROM attempts a
                  JOIN bindings b ON a.binding=b.id WHERE a.id=? AND a.mission=? AND a.step=?""", (aid, mission, step))
    payload = json.loads(row["payload"])
    packet = dict(mission=mission, attempt=aid, binding=row["binding"], payload=payload)
    receipt = json.loads((state/"receipts"/(digest(aid)+".json")).read_bytes())
    route = dict(cfg["nodes"][lead])
    mode = "public_research" if step == "plan" else "closed"
    if mode == "closed":
        route.update(cfg.get("closed_nodes", {}).get(lead, {}))
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='private_attempt_routes'").fetchone():
        pin = db.execute("SELECT * FROM private_attempt_routes WHERE attempt=?", (aid,)).fetchone()
        if pin:
            if pin["version"] == 4:
                recovery = json.loads((state/"recovery-contract.json").read_bytes())
                route.update(recovery["nodes" if mode == "public_research" else "closed_nodes"][lead])
            if (pin["sha256"], pin["owner"], pin["mode"], pin["mission"]) != (route["sha256"], lead, mode, mission):
                raise Rejected("plan_owner_revision_source_mismatch")
    validate_receipt(route, packet, receipt)
    if (row["agent"] != lead or row["node"] != lead or row["authority"] != receipt["hostname"]
            or row["native_target"] != receipt["session_id"] or not row["native_id"] or row["native_id"] != receipt.get("native_id")
            or row["payload_hash"] != digest(payload) or row["disposed"] or row["cancel_requested"]
            or (step == STEP and receipt.get("captures") != [])):
        raise Rejected("plan_owner_revision_source_mismatch")
    if row["state"] == "completed":
        _, result, _ = _terminal(db, mission, aid)
        if receipt["status"] != "completed" or result != goal_result(dict(receipt, wire_format="json-or-single-fence"), "hermes"):
            raise Rejected("plan_owner_revision_source_mismatch")
    elif (row["state"] != "failed" or row["terminal_fingerprint"] != digest(["failed", None, None])
          or receipt["status"] != "failed" or NativeTurnFailed(receipt).native_id != row["native_id"]):
        raise Rejected("plan_owner_revision_source_mismatch")
    return receipt, payload


def verified_revision(db, state, config):
    """Bind both saved envelopes to their native results and the authorized source snapshot."""
    original_receipt, _ = read_receipt(db, state, config, "plan")
    corrected, payload = read_receipt(db, state, config, STEP)
    original, peer = verify_binding(db, config["mission"], config["lead"], config["goal"], payload)
    if payload["original_receipt_sha256"] != submission_receipt_digest(original_receipt):
        raise Rejected("plan_owner_revision_source_mismatch")
    return corrected, original, peer


def audited_failure(db, state, config):
    """Derive a publishable stop only from settled, identified native work and its frozen contract."""
    if config.get(FLAG) is not True or config.get("group_goal_research_v1") is not True:
        return None
    mission, lead, goal = config["mission"], config["lead"], config["goal"]
    rows = {row["step"]: row["state"] for row in db.execute("SELECT step,state FROM attempts WHERE mission=?", (mission,))}
    if rows.get("plan") != "completed" or rows.keys() - {"plan", STEP} or rows.get(STEP) not in {None, "failed", "completed"}:
        return None
    original = attempt_id(mission, "plan")
    auth = db.execute("SELECT details FROM journal WHERE mission=? AND subject=? AND event=?", (mission, original, AUTH)).fetchone()
    if not auth:
        return None
    if db.execute("SELECT 1 FROM private_parent_plans WHERE parent=?", (mission,)).fetchone():
        return None
    original_plan(db, mission, lead, goal)
    receipt, _ = read_receipt(db, state, config, "plan")
    original_sha = submission_receipt_digest(receipt)
    if json.loads(auth[0])["original_receipt_sha256"] != original_sha:
        raise Rejected("plan_owner_revision_source_mismatch")
    fact = dict(kind="plan_owner_revision", original_attempt=original, original_receipt_sha256=original_sha)
    if STEP not in rows:
        try:
            exhausted(db, mission)
        except Rejected as exc:
            if exc.code == "attempt_budget_not_settled":
                return None
            raise
        return dict(fact, reason="plan_owner_revision_budget_exhausted", detail="no_remaining_slot")
    revision = attempt_id(mission, STEP)
    corrected, plan, peer = verified_revision(db, state, config)
    fact.update(revision_attempt=revision, revision_receipt_sha256=submission_receipt_digest(corrected))
    if rows[STEP] == "failed":
        if corrected.get("native_exit_reason") in {"provider_output_limit", "interrupted_during_api_call"}:
            detail = "native_output_limit"
        elif corrected.get("turns", [{}])[-1].get("format_error"):
            detail = "native_format_failure"
        else:
            detail = "native_failure"
        return dict(fact, reason="plan_owner_revision_failed", detail=detail)
    _, revised_plan, _ = _terminal(db, mission, revision)
    error = correction_error(revised_plan, plan, peer)
    return dict(fact, reason="plan_owner_revision_invalid", detail=error) if error else None


def verified_failure(run):
    with run.kernel.store.transaction(write=False) as db:
        return audited_failure(db, run.state, run.config)


def repair(run):
    from private_mission import packet_of
    from private_parent_sources import planning_evidence

    cfg = run.config
    mission, lead, goal = cfg["mission"], cfg["lead"], cfg["goal"]
    original = run.kernel.attempt(attempt_id(mission, "plan"))
    with run.kernel.store.transaction(write=False) as db:
        plan, peer = original_plan(db, mission, lead, goal)
        receipt, _ = read_receipt(db, run.state, cfg, "plan")
        if db.execute("SELECT 1 FROM private_parent_plans WHERE parent=?", (mission,)).fetchone():
            raise Rejected("parent_plan_conflict")
    prior_failure = verified_failure(run)
    if prior_failure:
        raise Rejected(prior_failure["reason"])
    evidence = planning_evidence(run, original, lead, packet_of(original))
    payload = dict(goal=goal, source_first=True, investigating_peer=peer, plan_owner_revision=True,
                   revision_of=original.attempt_id, original_receipt_sha256=submission_receipt_digest(receipt),
                   original_plan=plan, parent_source_evidence=evidence,
                   worker_limits=dict(max_turns=1, max_reads=0, final_shapes=[["assignments", "rationale"]]),
                   response_contract="Your previous assignment omitted its owner. Return your own corrected full JSON plan. "
                   "Keep the exact original objective and one assignment. Supply the independent investigating_peer "
                   "as the owner in that assignment, and a concise rationale. No new research or assignments.")
    with run.kernel.store.transaction() as db:
        row = db.execute("SELECT details FROM journal WHERE mission=? AND subject=? AND event=?",
                         (mission, original.attempt_id, AUTH)).fetchone()
        if not row:
            record(db, mission, AUTH, original.attempt_id, owner=lead, input_sha256=digest(payload),
                   original_receipt_sha256=payload["original_receipt_sha256"])
        elif json.loads(row[0])["input_sha256"] != digest(payload):
            raise Rejected("plan_owner_revision_source_mismatch")
    try:
        attempt, _, revised = run.turn(mission, STEP, lead, payload)
    except (NativeTurnFailed, Rejected):
        failure = verified_failure(run)
        if failure:
            raise Rejected(failure["reason"]) from None
        raise
    failure = verified_failure(run)
    if failure:
        raise Rejected(failure["reason"])
    return attempt.attempt_id, revised
