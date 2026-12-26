"""Recover one terminal planning shape failure using the same lead and its original captures."""
import argparse
import json
import os
from pathlib import Path

from collab_runtime.store import digest, record
from private_mission import Run, packet_of
from private_mission_portfolio import locked
from private_mission_transport import NativeTurnFailed, submission_receipt_digest
from private_parent_sources import planning_evidence


def repair(run):
    cfg = run.config
    mission, owner = cfg["mission"], cfg["lead"]
    if not cfg.get("planner_research") or not cfg.get("public_request_channels"):
        raise ValueError("fresh public-research contract required")
    aid = "turn:" + digest([mission, "plan"])
    original = run.kernel.attempt(aid)
    packet = packet_of(original)
    if original.state != "failed" or original.payload.get("goal") != cfg["goal"]:
        raise ValueError("original planning attempt has no terminal failure")
    local = json.loads((run.state / "receipts" / (digest(aid) + ".json")).read_bytes())
    try:
        run.routes[owner].query_terminal(packet, mode="public_research")
    except NativeTurnFailed as exc:
        if submission_receipt_digest(exc.receipt) != submission_receipt_digest(local):
            raise ValueError("original source receipt differs")
    else:
        raise ValueError("original plan was successful")
    if (not local["captures"] or local.get("native_completed") is not True or
            local.get("detail") != "native response contract: final object lacks required fields in the frozen response contract"):
        raise ValueError("only a demonstrated final-shape failure with captured records is eligible")
    evidence = planning_evidence(run, original, owner, packet, expected_status="failed")
    payload = dict(goal=cfg["goal"], source_first=True, plan_format_revision=True, revision_of=aid,
                   failed_receipt_sha256=submission_receipt_digest(local), parent_source_evidence=evidence,
                   your_original_responses=[t["response"] for t in local["turns"] if t.get("format_error")],
                   worker_limits={"max_turns":2,"max_reads":0,"final_shapes":[["assignments","rationale"]]},
                   response_contract="Repair the shape of your own planning decision based on the same records. "
                   "No new reads or topics. Write the assignments field FIRST, even when empty. Choose zero or one "
                   "research assignment. If you delegate use owner and objective. Then add rationale, a SHORT plain "
                   "sentence (at most 45 words, English OK). Avoid quoting text inside a string. Return exactly one JSON object.")
    if "investigating_peer" in original.payload:
        payload["investigating_peer"] = original.payload["investigating_peer"]
        payload["response_contract"] += " If assigning, the owner must be " + payload["investigating_peer"] + "."
    with run.kernel.store.transaction() as db:
        row = db.execute("SELECT details FROM journal WHERE mission=? AND event='plan_format_revision_authorized' AND subject=?",
                         (mission,aid)).fetchone()
        if row:
            if json.loads(row[0])["input_sha256"] != digest(payload):
                raise ValueError("repair inputs changed after authorization")
        else:
            record(db, mission, "plan_format_revision_authorized", aid, owner=owner, input_sha256=digest(payload))
    run.turn(mission, "plan-revision", owner, payload)
    return run.run()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, required=True)
    state = parser.parse_args().state.resolve()
    os.umask(0o077)
    with locked(state / "runner.lock", True):
        repair(Run(state, json.loads((state/"contract.json").read_bytes())))
