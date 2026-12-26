"""A single charged, closed retry of the same independent review after a proved empty native return."""

import json
from pathlib import Path

from collab_runtime.native_results import goal_result
from collab_runtime.native_review import _terminal
from collab_runtime.store import Rejected, digest, record
from private_attempt_budget import exhausted
from private_mission_transport import NativeTurnFailed, identity, submission_receipt_digest, validate_receipt

FLAG = "group_empty_review_retry_v1"
ORIGINAL = "independent-review"
STEP = "independent-review-empty-retry"
BLOCKED = "independent_review_unavailable"


def _id(mission, step):
    return "turn:" + digest([mission, step])


def definitive_empty(receipt, *, allow_output_limit=False):
    """Require a final native turn and wire evidence of exactly zero visible bytes."""
    turns = receipt.get("turns")
    wire = receipt.get("provider_requests")
    if not (isinstance(turns, list) and len(turns) == 1 and isinstance(turns[0], dict)
            and isinstance(wire, list) and len(wire) == 1 and isinstance(wire[0], dict)):
        return False
    turn, reply = turns[0], wire[0]
    exit_reason = receipt.get("native_exit_reason")
    finish_reason = reply.get("finish_reason")
    unfilled = (exit_reason, finish_reason) == ("unspecified", "stop")
    output_limited = (allow_output_limit and finish_reason == "length"
                      and exit_reason in {"provider_output_limit", "interrupted_during_api_call"})
    return bool(
        receipt.get("native_id") and receipt.get("native_id_kind") == "turn"
        and receipt.get("status") == "failed" and receipt.get("error") == "RuntimeError"
        and (unfilled or output_limited) and exit_reason == turn.get("native_exit_reason")
        and receipt.get("detail") == f"native turn {exit_reason}" and receipt.get("finished_at")
        and receipt.get("native_entry") == "AIAgent.run_conversation" and receipt.get("mode") == "closed"
        and type(receipt.get("max_reads")) is int and receipt["max_reads"] == 0
        and receipt.get("captures") == [] and receipt.get("final_response") is None
        and receipt.get("native_completed") is False and turn.get("native_completed") is False
        and turn.get("turn_id") == receipt["native_id"] and "response" in turn and turn["response"] is None
        and reply.get("round") == 1 and reply.get("http_status") == 200
        and reply.get("provider_response_id")
        and type(reply.get("visible_bytes")) is int and reply["visible_bytes"] == 0
        and "visible_sha256" in reply and reply["visible_sha256"] is None and reply.get("tool_calls") is False
    )


def _state(db):
    return Path(db.execute("PRAGMA database_list").fetchone()[2]).parent


def _facts(db, mission, config, step):
    aid = _id(mission, step)
    row = db.execute(
        """SELECT a.*, b.node,b.agent,b.authority,b.native_target,b.harness FROM attempts a
           JOIN bindings b ON a.binding=b.id AND a.mission=b.mission WHERE a.id=? AND a.mission=?""",
        (aid, mission),
    ).fetchone()
    if not row:
        return None
    payload = json.loads(row["payload"])
    packet = dict(mission=mission, attempt=aid, binding=row["binding"], payload=payload)
    head = db.execute("SELECT packet FROM native_review_revisions WHERE mission=? ORDER BY version DESC LIMIT 1",
                      (mission,)).fetchone()
    if not head or payload.get("review_packet") != json.loads(head[0]):
        raise ValueError("review does not bind its immutable proposal")
    reviewer = row["agent"]
    author = payload["review_packet"]["author"]
    route = {**config["nodes"][reviewer], **config.get("closed_nodes", {}).get(reviewer, {})}
    if (row["step"] != step or row["binding"] != "member:" + digest([mission, step, reviewer])
            or row["payload_hash"] != digest(payload) or payload.get("messages") != [] or "retry_of" in payload
            or row["harness"] != "hermes" or row["node"] != reviewer or author["agent"] == reviewer
            or row["authority"] != route["hostname"] or row["native_target"] != identity(packet)["session_id"]
            or (row["authority"], row["native_target"]) == (author["authority"], author["session"])
            or row["disposed"] or row["cancel_requested"]):
        raise ValueError("review differs from the original independent reviewer or its frozen packet")
    return row, packet, route


def _receipt(db, facts):
    row, packet, route = facts
    receipt = json.loads((_state(db) / "receipts" / (digest(row["id"]) + ".json")).read_bytes())
    validate_receipt(route, packet, receipt)
    if (receipt.get("fingerprint") != digest([packet, "closed"]) or receipt.get("mode") != "closed"
            or receipt.get("captures") != [] or type(receipt.get("max_reads")) is not int or receipt["max_reads"] != 0
            or row["native_id"] not in (None, receipt["native_id"])):
        raise ValueError("closed review evidence does not match its original submission")
    return receipt


def eligible(db, mission, config):
    """Diagnose a preexisting archived attempt without granting or spending a retry."""
    facts = _facts(db, mission, config, ORIGINAL)
    return bool(facts and facts[0]["state"] in {"unknown", "failed"}
                and definitive_empty(_receipt(db, facts), allow_output_limit=True))


def _event(db, mission, aid, event):
    row = db.execute("SELECT details FROM journal WHERE mission=? AND subject=? AND event=?",
                     (mission, aid, event)).fetchone()
    return json.loads(row[0]) if row else None


def _pin(db, mission, aid, event, details):
    old = _event(db, mission, aid, event)
    if old is None:
        record(db, mission, event, aid, **details)
    elif old != details:
        raise ValueError("native review evidence changed on replay")


def pin_receipt(run, packet, receipt, route):
    """Pin before writing the receipt file so a changed query cannot overwrite accepted evidence."""
    validate_receipt(route.config, packet, receipt)
    if (receipt.get("fingerprint") != digest([packet, "closed"]) or receipt.get("mode") != "closed"
            or type(receipt.get("max_reads")) is not int or receipt["max_reads"] != 0 or receipt.get("captures") != []):
        raise ValueError("native review receipt does not bind the closed review")
    with run.kernel.store.transaction() as db:
        _pin(db, packet["mission"], packet["attempt"], "empty_review_receipt",
             {"receipt_sha256": submission_receipt_digest(receipt)})


def check_unresolved(run, packet):
    with run.kernel.store.transaction(write=False) as db:
        if _event(db, packet["mission"], packet["attempt"], "empty_review_receipt"):
            raise ValueError("query differs from already pinned native review receipt")


def check_submission(run, packet, route):
    with run.kernel.store.transaction(write=False) as db:
        _, _, facts = _retry(db, packet["mission"], run.config)
        original = _facts(db, packet["mission"], run.config, ORIGINAL)
        source = _receipt(db, original)
        if (not facts or facts[1] != packet or packet["payload"] != original[1]["payload"]
                or route.config["hostname"] != source["hostname"] or route.config["sha256"] != source["source_sha256"]):
            raise ValueError("retry worker or packet differs from original")


def _verified(db, facts):
    row, packet, _ = facts
    receipt = _receipt(db, facts)
    pin = submission_receipt_digest(receipt)
    if (not row["native_id"] or row["native_id"] != receipt["native_id"]
            or _event(db, row["mission"], row["id"], "empty_review_receipt") != {"receipt_sha256": pin}):
        raise ValueError("missing or changed independent review receipt")
    return receipt, dict(attempt=packet["attempt"], native_id=receipt["native_id"], receipt_sha256=pin)


def _authority(db, mission, cfg):
    if cfg.get(FLAG) is not True:
        raise ValueError("empty review retry requires a frozen grant")
    facts = _facts(db, mission, cfg, ORIGINAL)
    if not facts or facts[0]["state"] != "failed":
        raise ValueError("no confirmed empty independent review")
    receipt, proof = _verified(db, facts)
    if (not definitive_empty(receipt, allow_output_limit=True)
            or facts[0]["terminal_fingerprint"] != digest(["failed", None, None])):
        raise ValueError("original review lacks a definitive empty response")
    payload = facts[1]["payload"]
    auth = dict(original=proof, reviewer=facts[0]["agent"], payload_sha256=digest(payload),
                revision=payload["review_packet"]["revision"])
    return auth, payload


def require_authorized(run, mission, reviewer, payload, route):
    with run.kernel.store.transaction(write=False) as db:
        auth, frozen = _authority(db, mission, run.config)
        if (route is not None or reviewer != auth["reviewer"] or dict(payload, messages=[]) != frozen
                or _event(db, mission, _id(mission, STEP), "empty_review_retry_authorized") != auth):
            raise ValueError("input differs from authorized empty review retry")


def _retry(db, mission, cfg):
    auth, original = _authority(db, mission, cfg)
    if _event(db, mission, _id(mission, STEP), "empty_review_retry_authorized") != auth:
        raise ValueError("missing or changed empty review retry authorization")
    facts = _facts(db, mission, cfg, STEP)
    if facts and (facts[1]["payload"] != original or facts[0]["agent"] != auth["reviewer"]):
        raise ValueError("replacement changed reviewer or review packet")
    return auth, original["review_packet"], facts


def effective_review(db, mission, config=None):
    row = db.execute("SELECT id FROM attempts WHERE mission=? AND step=? AND state='completed'",
                     (mission, ORIGINAL)).fetchone()
    if row:
        return row[0]
    successor = _id(mission, STEP)
    if not db.execute("SELECT 1 FROM attempts WHERE id=? AND state='completed'", (successor,)).fetchone():
        return None
    if config is None:
        config = json.loads((_state(db) / "contract.json").read_bytes())
    _, packet, facts = _retry(db, mission, config)
    receipt, _ = _verified(db, facts)
    _, vote, _ = _terminal(db, mission, successor)
    if (receipt.get("status") != "completed"
            or goal_result(dict(receipt, wire_format="json-or-single-fence"), "hermes") != vote):
        raise ValueError("replacement native return disagrees with its ledger vote")
    if (vote.get("revision") == packet["revision"] and vote.get("verdict") in ("PASS", "HOLD")
            and isinstance(vote.get("reason"), str) and vote["reason"].strip()):
        return successor
    return None


def verify_vote_source(db, mission, attempt):
    if attempt == _id(mission, STEP) and effective_review(db, mission) != attempt:
        raise ValueError("replacement has no independently verified vote")


def blocked_result(db, mission):
    config = json.loads((_state(db) / "contract.json").read_bytes())
    auth, packet, facts = _retry(db, mission, config)
    proofs = [auth["original"]]
    if facts and facts[0]["state"] == "unknown":
        from private_review_receipt_wait import proof
        unconfirmed = proof(db, mission, facts)
        if unconfirmed is None:
            raise ValueError("review receipt reconciliation is incomplete")
        proofs.append(unconfirmed)
        reason = "retry_unconfirmed"
    elif facts:
        row = facts[0]
        receipt, proof = _verified(db, facts)
        if row["state"] == "completed":
            if effective_review(db, mission, config):
                raise ValueError("completed retry contains a valid native vote")
            reason = "retry_failed"
        elif row["state"] != "failed" or row["terminal_fingerprint"] != digest(["failed", None, None]):
            raise ValueError("empty review retry has no confirmed failure")
        elif definitive_empty(receipt):
            reason = "retry_empty"
        elif receipt["status"] == "failed" and NativeTurnFailed(receipt).native_id:
            reason = "retry_failed"
        elif receipt["status"] == "completed":
            try:
                goal_result(dict(receipt, wire_format="json-or-single-fence"), "hermes")
            except Rejected:
                reason = "retry_failed"
            else:
                raise ValueError("failed retry contains a completed native vote")
        else:
            raise ValueError("retry transport remains unresolved")
        proofs.append(proof)
    else:
        budget = exhausted(db, mission)
        if _event(db, mission, _id(mission, STEP), "empty_review_retry_budget") != {"slots": budget["slots"]}:
            raise ValueError("no verified empty review retry budget denial")
        reason = "no_remaining_slot"
    if any(db.execute("SELECT 1 FROM " + table + " WHERE mission=?", (mission,)).fetchone()
           for table in ("native_review_decisions", "native_development_attempts", "release_candidates")):
        raise ValueError("review failure conflicts with admission or development")
    return dict(mission=mission, revision=packet["revision"], proposal=packet["proposal"]["proposal"],
                criteria=packet["proposal"]["criteria"], sources=packet["sources"], development_starts=0,
                release_blocked=BLOCKED, review_failure=dict(reviewer=auth["reviewer"], attempts=proofs, reason=reason))


def retry(run, mission):
    with run.kernel.store.transaction() as db:
        auth, original = _authority(db, mission, run.config)
        _pin(db, mission, _id(mission, STEP), "empty_review_retry_authorized", auth)
    try:
        outcome = run.turn(mission, STEP, auth["reviewer"], {k: v for k, v in original.items() if k != "messages"})
    except NativeTurnFailed as error:
        if not (definitive_empty(error.receipt) or error.native_id):
            raise
    except Rejected as error:
        if error.code == "budget_exceeded":
            with run.kernel.store.transaction() as db:
                budget = exhausted(db, mission)
                _pin(db, mission, _id(mission, STEP), "empty_review_retry_budget", dict(slots=budget["slots"]))
        elif error.code != "invalid_native_result":
            raise
    else:
        with run.kernel.store.transaction(write=False) as db:
            if effective_review(db, mission, run.config) == outcome[0].attempt_id:
                return outcome
    with run.kernel.store.transaction(write=False) as db:
        return blocked_result(db, mission)
