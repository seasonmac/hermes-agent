"""Authorize one closed correction by the author of a frozen citation handoff."""

import json

from collab_runtime.kernel import _budget
from collab_runtime.native_review import _terminal
from collab_runtime.native_results import goal_result
from collab_runtime.store import Rejected, digest, one, record
from private_citation_handoff import SELECTOR_COORDINATES_FLAG, SELECTOR_REPAIR_FLAG, repair_payload, resolve_repair
from private_evidence_handoff import EvidenceGap
from private_mission_transport import NativeTurnFailed, validate_receipt

FLAG = "group_proposer_citation_repair_v1"
STEP = "proposal-citation-repair"
AUTHORIZED = "proposer_citation_repair_authorized"


def attempt_id(mission):
    return "turn:" + digest([mission, STEP])


def _owner(actor):
    return tuple(actor[key] for key in ("agent", "node", "authority", "harness"))


def _lineage(db, mission, original, failed_recheck):
    link = one(db, "SELECT previous,successor,reason FROM private_proposal_revisions WHERE mission=?", (mission,))
    if tuple(link) != (original, failed_recheck, "missing_proposer_captures"):
        raise Rejected("citation_correction_requires_original_source_recheck")
    author, proposal, original_input = _terminal(db, mission, original)
    investigator, failed, failed_input = _terminal(db, mission, failed_recheck)
    if (_owner(author) != _owner(investigator) or proposal != failed_input.get("original_proposal")
            or original_input.get("objective") != failed_input.get("objective")
            or failed_input.get("group_citation_handoff_v1") is not True):
        raise Rejected("citation_correction_investigator_or_proposal_mismatch")
    return author, proposal, original_input, investigator, failed, failed_input


def _authorization(db, mission):
    row = db.execute("SELECT details FROM journal WHERE mission=? AND subject=? AND event=?",
                     (mission, attempt_id(mission), AUTHORIZED)).fetchone()
    return json.loads(row[0]) if row else None


def require_authorized(run, mission, owner, payload, route):
    with run.kernel.store.transaction(write=False) as db:
        authorized = _authorization(db, mission)
        if run.config.get(FLAG) is not True or route is not None or not authorized:
            raise Rejected("citation_correction_not_authorized")
        author, _, _, _, _, _ = _lineage(db, mission, authorized["original"], authorized["failed_recheck"])
        if (owner != author["agent"] or run.closed_routes[owner].config["hostname"] != author["authority"]
                or digest(payload) != authorized["inputs_sha256"]):
            raise Rejected("citation_correction_investigator_or_proposal_mismatch")


def _receipt(state, aid):
    return json.loads((state / "receipts" / (digest(aid) + ".json")).read_bytes())


def recover(run, original, recheck, owner, proposal, answer, captures, receipt):
    mission = recheck.mission
    payload = repair_payload(proposal, answer, captures, receipt,
                             objective=original.payload["objective"], parent_goal=recheck.payload.get("parent_goal"),
                             allow_selector_repair=run.config.get(SELECTOR_REPAIR_FLAG) is True,
                             allow_selector_coordinates=run.config.get(SELECTOR_COORDINATES_FLAG) is True)
    aid = attempt_id(mission)
    intent = dict(original=original.attempt_id, failed_recheck=recheck.attempt_id, inputs_sha256=digest(payload))
    with run.kernel.store.transaction() as db:
        author, original_proposal, _, investigator, failed, _ = _lineage(db, mission, original.attempt_id, recheck.attempt_id)
        if (author["agent"] != owner or proposal != original_proposal or answer != failed
                or receipt["attempt"] != recheck.attempt_id or receipt["native_id"] != investigator["native_id"]):
            raise Rejected("citation_correction_investigator_or_proposal_mismatch")
        if prior := _authorization(db, mission):
            if prior != intent:
                raise Rejected("citation_correction_input_changed")
        else:
            if db.execute("SELECT 1 FROM native_review_revisions WHERE mission=?", (mission,)).fetchone():
                raise Rejected("citation_correction_requires_unreviewed_proposal")
            if sum(_budget(db, mission)) >= one(db, "SELECT budget FROM missions WHERE id=?", (mission,))[0]:
                raise EvidenceGap("observations require citation correction but the investigation budget is exhausted")
            record(db, mission, AUTHORIZED, aid, **intent)
    try:
        _, corrected_receipt, corrected = run.turn(mission, STEP, owner, payload)
    except NativeTurnFailed as error:
        if not error.native_id:
            raise
        return error.receipt, None
    except Rejected as error:
        if error.code != "invalid_native_result":
            raise
        return _receipt(run.state, aid), None
    return corrected_receipt, corrected


def _check_receipt(db, config, mission, aid, actor, payload, answer, receipt, *, mode):
    node = actor["node"]
    route = config["nodes"][node]
    if mode == "closed":
        route = {**route, **config.get("closed_nodes", {}).get(node, {})}
    if db.execute("SELECT 1 FROM sqlite_schema WHERE name='private_attempt_routes'").fetchone():
        pin = db.execute("SELECT mission,owner,mode,sha256 FROM private_attempt_routes WHERE attempt=?", (aid,)).fetchone()
        if pin:
            if tuple(pin)[:3] != (mission, actor["agent"], mode):
                raise EvidenceGap("citation correction differs from its authorized worker route")
            route = {**route, "sha256":pin["sha256"]}
    packet = dict(mission=mission, attempt=aid, binding=actor["binding"], payload=payload)
    validate_receipt(route, packet, receipt)
    if (route["hostname"] != actor["authority"] or receipt.get("mode", mode) != mode
            or receipt["status"] != "completed" or receipt["native_id"] != actor["native_id"]
            or receipt["session_id"] != actor["session"]
            or goal_result(dict(receipt, wire_format="json-or-single-fence"), "hermes") != answer):
        raise EvidenceGap("citation correction receipt differs from its native result")


def audit(db, state, mission, original, failed_recheck, captures):
    config = json.loads((state / "contract.json").read_bytes())
    author, proposal, original_input, investigator, failed, failed_input = _lineage(db, mission, original, failed_recheck)
    failed_receipt = _receipt(state, failed_recheck)
    _check_receipt(db, config, mission, failed_recheck, investigator, failed_input, failed, failed_receipt,
                   mode="public_research")
    allow_selector_repair = config.get(SELECTOR_REPAIR_FLAG) is True
    allow_selector_coordinates = config.get(SELECTOR_COORDINATES_FLAG) is True
    expected = repair_payload(proposal, failed, captures, failed_receipt, objective=original_input["objective"],
                              parent_goal=failed_input.get("parent_goal"), allow_selector_repair=allow_selector_repair,
                              allow_selector_coordinates=allow_selector_coordinates)
    aid = attempt_id(mission)
    actor, answer, payload = _terminal(db, mission, aid)
    if (config.get(FLAG) is not True or _owner(actor) != _owner(author)
            or _authorization(db, mission) != dict(original=original, failed_recheck=failed_recheck, inputs_sha256=digest(expected))
            or {k: v for k, v in payload.items() if k not in ("messages", "retry_of")} != expected):
        raise EvidenceGap("citation correction differs from its authorized inputs or original investigator")
    receipt = _receipt(state, aid)
    _check_receipt(db, config, mission, aid, actor, payload, answer, receipt, mode="closed")
    return resolve_repair(proposal, failed, captures, failed_receipt, answer, receipt,
                          allow_selector_repair=allow_selector_repair,
                          allow_selector_coordinates=allow_selector_coordinates)
