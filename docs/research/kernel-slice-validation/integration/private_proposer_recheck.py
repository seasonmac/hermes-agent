"""Allow an assigned researcher one native recheck of source citations bound to its original goal."""
import json

import private_evidence_handoff as handoff

from collab_runtime.kernel import _budget
from collab_runtime.native_review import _terminal
from collab_runtime.store import Rejected, digest, one, record
from private_mission_transport import NativeTurnFailed, snapshot_sources, submission_receipt_digest, validate_receipt
from private_proposal_recovery import SCHEMA, SHAPES, STEP

REASON = "missing_proposer_captures"
BLOCKED = "unverified_proposer_sources"
ASSIGNED_READS_FLAG = "group_proposer_assigned_reads_v1"


def assigned_reads_enabled(config):
    if ASSIGNED_READS_FLAG not in config:
        return False
    if not all(config.get(key) is True for key in (
        ASSIGNED_READS_FLAG, "group_goal_research_v1", "numbered_public_indexes_v1",
        handoff.FLAG, "group_citation_handoff_v1",
    )):
        raise ValueError(f"{ASSIGNED_READS_FLAG} requires numbered research and proposer citation handoff")
    return True


def _exact(captures):
    return {c["url"] for c in captures if c.get("status") == 200 and c.get("truncated") is False
            and c.get("requested_url") == c.get("url") and c.get("url") and c.get("sha256") and c.get("bytes")}


def needed(run, attempt, receipt, proposal):
    if not (run.config.get("group_goal_research_v1") and run.config.get("numbered_public_indexes_v1")):
        return []
    return _missing_from_input(attempt.payload, receipt, proposal, run.config)


def _supplement_sources(original_input):
    captures = original_input["parent_source_evidence"]["captures"]
    eligible = {url for cap in captures for url in cap.get("record_links", [])}
    history = original_input.get("group_opportunity_history", {})
    origin = history.get("origin_mission")
    # A previous group's archival observations may also occur in this array.
    if origin:
        count = history["round_number"] - 1
        current = history["previous_rounds"][-count:] if count else []
        for i, prior in enumerate(current):
            expected = origin if i == 0 else f"{origin}.r{i}"
            if prior["mission"] != expected:
                raise Rejected("source_recheck_round_history_mismatch")
            eligible.update(source["url"] for source in prior["sources"])
    return eligible


def _missing_from_input(original_input, receipt, proposal, config):
    inherited = original_input.get("parent_source_evidence", {})
    urls = proposal.get("sources")
    if (not isinstance(urls, list) or not urls or not all(isinstance(u, str) for u in urls)
            or len(set(urls)) != len(urls) or not inherited):
        return []
    own = ({c["url"] for c in receipt["captures"] if handoff.exact_capture(c)}
           if config.get(handoff.FLAG) is True else _exact(receipt["captures"]))
    missing = [u for u in urls if u not in own]
    eligible = _exact(inherited["captures"])
    if config.get("group_source_supplement_v1") is True:
        eligible.update(_supplement_sources(original_input))
    if not (0 < len(missing) <= 6 and set(missing) <= eligible):
        return []
    return missing


def unsupported(run, receipt, proposal):
    """A history reference alone does not grant access to a raw source from another investigation."""
    if not (run.config.get("group_goal_research_v1") and run.config.get("numbered_public_indexes_v1")):
        return False
    urls = proposal.get("sources")
    if proposal.get("stop_reason"):
        return False
    if not isinstance(urls, list) or not urls or not all(isinstance(u, str) and u for u in urls):
        return True
    if run.config.get(handoff.FLAG) is True:
        exact = {c["url"] for c in receipt["captures"] if handoff.exact_capture(c)}
        return len(set(urls)) != len(urls) or any(u not in exact for u in urls)
    available = {url for capture in receipt["captures"]
                 if capture.get("status") == 200 and capture.get("truncated") is False
                 for url in (capture.get("url"), capture.get("requested_url"))}
    return any(url not in available for url in urls)


def original_for_recheck(run, mission, owner, objective, parent_evidence):
    """Recover the already-completed proposal without rendering newer prompt text into its identity."""
    from private_mission import packet_of, goal_result

    if not (run.config.get("group_goal_research_v1") and run.config.get("numbered_public_indexes_v1")
            and parent_evidence):
        return None
    aid = "turn:" + digest([mission, "proposal"])
    with run.kernel.store.transaction(write=False) as db:
        row = db.execute("SELECT state FROM attempts WHERE id=? AND mission=?", (aid, mission)).fetchone()
        if not row or row["state"] != "completed":
            return None
        actor, native, packet = _terminal(db, mission, aid)
    attempt = run.kernel.attempt(aid)
    receipt = json.loads((run.state / "receipts" / (digest(aid) + ".json")).read_bytes())
    validate_receipt(run.routes[owner].config, packet_of(attempt), receipt)
    if (actor["agent"] != owner or actor["native_id"] != receipt["native_id"] or receipt["status"] != "completed"
            or packet.get("objective") != objective or packet.get("parent_source_evidence") != parent_evidence
            or digest(packet) != attempt.payload_hash or native != goal_result({**receipt,"wire_format":"json-or-single-fence"}, "hermes")):
        raise Rejected("source_recheck_original_mismatch")
    return (attempt, receipt, native) if unsupported(run, receipt, native) else None


def _check_parent_plan(db, parent, evidence):
    source_plan = one(db, "SELECT attempt FROM private_parent_plans WHERE parent=?", (parent,))[0]
    if source_plan != evidence["plan_attempt"]:
        _, _, repair = _terminal(db, parent, source_plan)
        is_revision = repair.get("plan_format_revision") is True or repair.get("plan_owner_revision") is True
        if (not is_revision or repair.get("parent_source_evidence") != evidence
                or repair.get("revision_of") != evidence["plan_attempt"]):
            raise Rejected("source_recheck_parent_mismatch")


def _check_assignment(run, db, mission, owner, old_input):
    evidence = old_input["parent_source_evidence"]
    challenge = run.config.get("challenge_stop")
    if challenge and run.config.get("group_source_supplement_v1") is True:
        from contextlib import closing
        from pathlib import Path
        from private_group_reference import source_db

        if (challenge.get("slots") != run.config["slots"] or challenge["child"] != mission
                or challenge["challenger"] != owner or challenge["parent"] != evidence["mission"]
                or challenge["state"] != str(run.state) or old_input["original_decision"] != challenge["conclusion"]):
            raise Rejected("source_recheck_parent_mismatch")
        with closing(source_db(Path(challenge["parent_state"]))) as parent:
            registered = one(parent, "SELECT contract FROM private_stop_challenges WHERE parent=?", (evidence["mission"],))
            if json.loads(registered[0]) != challenge:
                raise Rejected("source_recheck_parent_mismatch")
            _check_parent_plan(parent, evidence["mission"], evidence)
        db.execute(SCHEMA)
        return
    assigned = one(db, "SELECT parent,assignment FROM private_child_assignments WHERE child=?", (mission,))
    if assigned["parent"] != evidence["mission"] or json.loads(assigned["assignment"])["owner"] != owner:
        raise Rejected("source_recheck_parent_mismatch")
    _check_parent_plan(db, assigned["parent"], evidence)


def authorize(run, mission, owner, payload):
    """Called with the actual, enriched input that the native worker will see."""
    previous = payload["revision_of"]
    successor = "turn:" + digest([mission, STEP])
    with run.kernel.store.transaction() as db:
        original, proposal, old_input = _terminal(db, mission, previous)
        evidence = old_input["parent_source_evidence"]
        if original["agent"] != owner or old_input["objective"] != payload["objective"] or proposal != payload["original_proposal"]:
            raise Rejected("source_recheck_parent_mismatch")
        _check_assignment(run, db, mission, owner, old_input)
        original_row = one(db, "SELECT * FROM attempts WHERE id=?", (previous,))
        old_receipt = json.loads((run.state/"receipts"/(digest(previous)+".json")).read_bytes())
        old_packet = dict(mission=mission, attempt=previous, binding=original["binding"], payload=old_input)
        validate_receipt(run.routes[owner].config, old_packet, old_receipt)
        if (old_receipt["native_id"] != original["native_id"] or old_receipt["status"] != "completed"
                or _missing_from_input(old_input, old_receipt, proposal, run.config) != payload["numbered_index_urls"]):
            raise Rejected("source_recheck_evidence_mismatch")
        values = (mission, previous, successor, submission_receipt_digest(old_receipt), REASON, digest(payload))
        link = db.execute("SELECT * FROM private_proposal_revisions WHERE mission=?", (mission,)).fetchone()
        if link:
            if tuple(link)[:5] != values[:5]:
                raise Rejected("proposal_revision_conflict")
            admitted = db.execute("SELECT payload FROM attempts WHERE id=?", (successor,)).fetchone()
            if admitted:
                frozen = {k:v for k,v in json.loads(admitted[0]).items() if k not in {"messages","retry_of"}}
            else:
                marker = one(db, "SELECT details FROM journal WHERE mission=? AND subject=? "
                             "AND event='proposer_source_recheck_authorized'", (mission, successor))
                frozen = json.loads(marker[0]).get("inputs", payload)
            if digest(frozen) != link["inputs_hash"]:
                raise Rejected("source_recheck_frozen_input_mismatch")
            return frozen
        if (original_row["step"] != "proposal" or db.execute(
                "SELECT 1 FROM native_review_revisions WHERE mission=?", (mission,)).fetchone()
                or db.execute("SELECT 1 FROM attempts WHERE id=?", (successor,)).fetchone()):
            raise Rejected("source_recheck_requires_original_unreviewed_proposal")
        used, reserved = _budget(db, mission)
        if used + reserved + 1 > one(db, "SELECT budget FROM missions WHERE id=?", (mission,))[0]:
            raise Rejected("budget_exceeded")
        db.execute("INSERT INTO private_proposal_revisions VALUES(?,?,?,?,?,?)", values)
        record(db, mission, "proposer_source_recheck_authorized", successor, previous=previous,
               parent_attempt=evidence["plan_attempt"], original_receipt_sha256=values[3],
               urls=payload["numbered_index_urls"], inputs_sha256=values[-1], inputs=payload)
        if not run.config.get("challenge_stop"):
            record(db, evidence["mission"], "child_proposal_revision_authorized", mission,
                   previous=previous, successor=successor, inputs_sha256=values[-1], reason=REASON)
        return payload


FAILED_PROPOSAL = "original proposal has no completed, valid native decision"


def failed_original(run, mission, owner, error):
    if isinstance(error, NativeTurnFailed) and error.native_id:
        receipt = error.receipt
    elif isinstance(error, Rejected) and error.code == "invalid_native_result":
        aid = "turn:" + digest([mission, "proposal"])
        receipt = json.loads((run.state / "receipts" / (digest(aid) + ".json")).read_bytes())
    else:
        raise error
    from private_mission import packet_of
    attempt = run.kernel.attempt("turn:" + digest([mission, "proposal"]))
    validate_receipt(run.routes[owner].config, packet_of(attempt), receipt)
    if attempt.state != "failed":
        raise error
    return block(run, mission, receipt, FAILED_PROPOSAL)


def terminal_proposal(db, mission, attempt):
    """A verified terminal failure has an author and a receipt, but no native proposal to return."""
    row = one(db, "SELECT a.state,a.step,a.payload,b.agent FROM attempts a JOIN bindings b ON b.id=a.binding "
              "WHERE a.mission=? AND a.id=?", (mission, attempt))
    if row["state"] != "failed" or row["step"] != "proposal":
        return _terminal(db, mission, attempt)
    stop = blocked_result(db, mission)
    if stop.get("proposal_attempt") != attempt or stop["reason"] != FAILED_PROPOSAL:
        raise Rejected("unbound_failed_original_proposal")
    return {"agent": row["agent"]}, {}, json.loads(row["payload"])


def blocked_result(db, mission):
    row = one(db, "SELECT subject,details FROM journal WHERE mission=? AND event='proposer_source_recheck_blocked'", (mission,))
    detail = json.loads(row["details"])
    native = one(db, "SELECT native_id,state,step FROM attempts WHERE id=? AND mission=?", (row["subject"], mission))
    if not native["native_id"] or native["native_id"] != detail["native_id"] or native["state"] not in {"completed","failed"}:
        raise Rejected("unbound_source_recheck_stop")
    origin = "proposal" if native["step"] == "proposal" else "recheck"
    return {"mission": mission, "development_starts": 0, "release_blocked": BLOCKED,
            origin + "_attempt": row["subject"], origin + "_receipt_sha256": detail["receipt_sha256"],
            "reason": detail["reason"]}


def block(run, mission, receipt, reason):
    with run.kernel.store.transaction() as db:
        detail = dict(native_id=receipt["native_id"], receipt_sha256=submission_receipt_digest(receipt), reason=reason)
        old = db.execute("SELECT details FROM journal WHERE mission=? AND event='proposer_source_recheck_blocked'",
                         (mission,)).fetchone()
        if old and json.loads(old[0]) != detail:
            raise Rejected("source_recheck_stop_changed")
        if not old:
            record(db, mission, "proposer_source_recheck_blocked", receipt["attempt"], **detail)
        return blocked_result(db, mission)


def recover(run, attempt, receipt, proposal, owner, missing, contract):
    from private_mission import packet_of

    objective = attempt.payload["objective"]
    payload = dict(objective=objective, original_proposal=proposal, revision_of=attempt.attempt_id,
                   revision_reason=REASON, numbered_index_urls=missing,
                   worker_limits=dict(max_reads=len(missing), max_turns=min(5, len(missing)+2), final_shapes=SHAPES),
                   response_contract=contract + " You are rechecking your own prior proposal. Only the cited original "
                   "URLs listed in numbered_index_urls need new firsthand reads. Read them with read_index using "
                   "their integer IDs (up to two per action). You may stop with stop_reason. Otherwise return your "
                   "own revised proposal with the same source URLs, the same user need and original criteria "
                   "(copy criteria verbatim). Use your own observations to refine the acceptance examples. In "
                   "acceptance_conditions use concrete DOM literals, e.g. input='abc', expected='ABC', when "
                   "those are the actual tested values. An instruction such as 'fill the field' or 'visible output' "
                   "is not an input or expected literal. Never claim unobserved results.")
    if assigned_reads_enabled(run.config):
        payload["worker_limits"]["require_assigned_read_attempts"] = True
    route = run.routes[owner]
    prior = {}
    if run.config.get(handoff.FLAG) is True:
        try:
            prior = handoff.capture_set([u for u in proposal["sources"] if u not in missing], receipt,
                                        lambda cap: route.capture(packet_of(attempt), cap))
            payload = handoff.prepare(payload, proposal, prior)
            if run.config.get("group_citation_handoff_v1") is True:
                from private_citation_handoff import FLAG, INSTRUCTION
                payload = dict(payload, **{FLAG: True}, response_contract=INSTRUCTION)
        except handoff.EvidenceGap as error:
            return block(run, attempt.mission, receipt, str(error))
    try:
        revised, observed, decision = run.turn(attempt.mission, STEP, owner, payload, route=run.routes[owner])
    except NativeTurnFailed as exc:
        if not exc.native_id:
            raise
        reason = "source recheck ended without a valid native proposal"
        if run.kernel.attempt(exc.receipt["attempt"]).payload.get(handoff.FLAG) is True:
            detail = exc.receipt.get("detail") or exc.receipt.get("error") or "terminal worker failure"
            reason = f"source recheck ended without a valid evidence receipt: {str(detail)[:240]}"
        return block(run, attempt.mission, exc.receipt, reason)
    if revised.payload.get(handoff.FLAG) is True:
        if set(decision) == {"stop_reason"} and isinstance(decision["stop_reason"], str) and decision["stop_reason"].strip():
            return revised, decision, {}, None
        try:
            new = handoff.capture_set(missing, observed, lambda cap: route.capture(packet_of(revised), cap), only_listed=True)
        except handoff.EvidenceGap as error:
            return block(run, attempt.mission, observed, str(error))
        captures = {**prior, **new}
        typed = revised.payload.get("group_citation_handoff_v1") is True
        verifier = handoff.verify
        if typed:
            from private_citation_handoff import resolve
            verifier = resolve
        try:
            evidence = verifier(proposal, decision, captures, observed)
        except handoff.EvidenceGap as error:
            from private_proposer_citation_repair import FLAG, recover as repair
            if not typed or run.config.get(FLAG) is not True:
                return block(run, attempt.mission, observed, str(error))
            from private_citation_handoff import (
                SELECTOR_COORDINATES_FLAG, SELECTOR_REPAIR_FLAG, SelectionGap, quota_mismatch, resolve_repair,
            )
            allow_selector_repair = run.config.get(SELECTOR_REPAIR_FLAG) is True
            if not ((allow_selector_repair and isinstance(error, SelectionGap)) or quota_mismatch(proposal, decision)):
                return block(run, attempt.mission, observed, str(error))
            latest = observed
            try:
                latest, corrected = repair(run, attempt, revised, owner, proposal, decision, captures, observed)
                if corrected is None:
                    raise handoff.EvidenceGap("source recheck ended without a valid citation correction")
                evidence = resolve_repair(proposal, decision, captures, observed, corrected, latest,
                                          allow_selector_repair=allow_selector_repair,
                                          allow_selector_coordinates=run.config.get(SELECTOR_COORDINATES_FLAG) is True)
            except handoff.EvidenceGap as reason:
                return block(run, attempt.mission, latest, str(reason))
        return attempt, proposal, {u: captures[u][0] for u in proposal["sources"]}, evidence
    if decision.get("stop_reason"):
        return revised, decision, {}, None
    captures = observed["captures"]
    if (not isinstance(decision.get("sources"), list) or not all(isinstance(u,str) for u in decision["sources"])
            or sorted(decision["sources"]) != sorted(proposal["sources"]) or decision.get("criteria") != proposal.get("criteria")
            or len(captures) != len(missing) or _exact(captures) != set(missing)):
        return block(run, attempt.mission, observed, "revised proposal did not establish all original firsthand citations and criteria")
    route = run.routes[owner]
    sources = snapshot_sources(missing, observed, lambda c: route.capture(packet_of(revised), c))
    original_urls = [u for u in proposal["sources"] if u not in sources]
    sources.update(snapshot_sources(original_urls, receipt, lambda c: route.capture(packet_of(attempt), c)))
    return revised, decision, sources, None
