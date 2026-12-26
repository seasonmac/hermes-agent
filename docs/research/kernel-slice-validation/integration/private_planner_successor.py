"""Resume a conclusively failed first planning attempt with a single pinned successor campaign."""

import argparse
from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3

from collab_runtime.kernel import Kernel
from collab_runtime.store import digest, record
from private_mission_portfolio import execute, frozen, load, locked
from private_mission_transport import NativeTurnFailed, Route
from private_proposal_recovery import deployed_pins


def evidence(receipt):
    turns, wire = receipt["turns"], receipt["provider_requests"]
    if (
        receipt.get("status") != "failed"
        or receipt.get("error") != "ValueError"
        or not receipt.get("detail", "").startswith(
            "native response contract: read_public requires"
        )
        or receipt.get("mode") != "public_research"
        or receipt.get("native_completed") is not True
        or receipt.get("native_exit_reason") != "text_response(finish_reason=stop)"
        or receipt.get("captures") != []
        or not turns
        or len(turns) != len(wire)
        or turns[-1]["turn_id"] != receipt["native_id"]
    ):
        raise ValueError("no confirmed terminal planning protocol rejection")
    for index, (turn, req) in enumerate(zip(turns, wire), 1):
        if (
            turn.get("native_completed") is not True
            or turn.get("native_exit_reason") != receipt["native_exit_reason"]
            or req.get("round") != index
            or req.get("finish_reason") != "stop"
            or req.get("http_status") != 200
            or not req.get("body_sent")
            or sha256(turn["response"].encode()).hexdigest()
            != req.get("visible_sha256")
        ):
            raise ValueError(
                "provider response does not substantiate the original native turn"
            )
    action = json.loads(turns[-1]["response"])
    if (
        not isinstance(action, dict)
        or set(action) != {"action", "rationale", "urls"}
        or action["action"] != "read_public"
        or not isinstance(action["rationale"], str)
        or not isinstance(action["urls"], list)
        or not 1 <= len(action["urls"]) <= 2
        or not all(
            isinstance(u, str) and u.startswith("https://") for u in action["urls"]
        )
    ):
        raise ValueError("the prior lead did not return an eligible read request")
    return {
        "last_requested_action": action,
        "original_turns": [t["turn_id"] for t in turns],
        "failure": receipt["detail"],
        "original_successful_reads": 0,
    }


def prepare(previous, destination, routes):
    if (
        previous == destination
        or previous.is_relative_to(destination)
        or destination.is_relative_to(previous)
    ):
        raise ValueError("the successor needs a separate directory")
    old = load(previous / "portfolio-contract.json")
    if (
        not old.get("planner_research")
        or "prior_planning_failure" in old
        or (previous / "round-2").exists()
    ):
        raise ValueError(
            "only the original failed first research plan supports one successor"
        )
    round_state = previous / "round-1"
    cfg = load(round_state / "contract.json")
    pins = deployed_pins(routes, cfg, version=5)
    with locked(round_state / "runner.lock", True):
        if (
            cfg["mission"] != old["observation_id"] + ".r1"
            or not cfg["planner_research"]
        ):
            raise ValueError("planning contract differs from predecessor")
        with closing(
            sqlite3.connect(
                (round_state / "mission.sqlite").as_uri() + "?mode=ro", uri=True
            )
        ) as db:
            db.row_factory = sqlite3.Row
            rows = db.execute("""SELECT a.*,b.node,b.agent,b.authority,b.native_target FROM attempts a
                               JOIN bindings b ON a.binding=b.id""").fetchall()
        if len(rows) != 1:
            raise ValueError("another attempt has started in the predecessor")
        row = rows[0]
        payload = json.loads(row["payload"])
        if (
            row["state"] not in {"unknown", "running", "failed"}
            or row["step"] != "plan"
            or row["mission"] != cfg["mission"]
            or row["node"] != row["agent"]
            or row["node"] != cfg["lead"]
            or payload["goal"] != cfg["goal"]
            or row["disposed"]
            or row["cancel_requested"]
            or row["payload_hash"] != digest(payload)
        ):
            raise ValueError(
                "original lead, stage, goal or ledger state does not match"
            )
        route = Route(cfg["nodes"][cfg["lead"]])
        packet = {
            "mission": cfg["mission"],
            "attempt": row["id"],
            "binding": row["binding"],
            "payload": payload,
        }
        try:
            route.query_terminal(packet, mode="public_research")
        except NativeTurnFailed as exc:
            remote = exc.receipt
        else:
            raise ValueError("original worker has a completed plan")
        local_file = round_state / "receipts" / (digest(row["id"]) + ".json")
        local = load(local_file)
        if (
            {k: v for k, v in local.items() if k != "receipt_replay"}
            != {k: v for k, v in remote.items() if k != "receipt_replay"}
            or row["authority"] != remote["hostname"]
            or row["native_target"] != remote["session_id"]
        ):
            raise ValueError("worker and local planning evidence disagree")
        context = {
            **evidence(local),
            "prior_observation_id": old["observation_id"],
            "prior_mission": cfg["mission"],
            "prior_attempt": row["id"],
            "lead": cfg["lead"],
            "prior_receipt_sha256": sha256(local_file.read_bytes()).hexdigest(),
            "read_behavior": "In the preceding pilot Ubuntu GitHub HTML search returned HTTP 200 without result records, "
            "Reddit returned 403, and the Mac received entries from public GitHub API JSON. These are prior access "
            "observations only. Choose first-hand records yourself. You may retain or change your earlier hypotheses "
            "and URLs; their attempted reads yielded zero captures.",
        }
        token = {
            "successor_state": str(destination),
            "routes_sha256": digest(pins),
            "context": context,
            "round_limit": old["additional_round_limit"],
        }
        frozen(previous / "planner-successor.json", token)
        kernel = Kernel(round_state / "mission.sqlite")
        kernel.accept(row["id"], remote["native_id"])
        kernel.finish(row["id"], remote["native_id"], "failed")
        with kernel.store.transaction() as db:
            if not db.execute(
                "SELECT 1 FROM journal WHERE mission=? AND subject=? AND event='planning_successor_authorized'",
                (cfg["mission"], row["id"]),
            ).fetchone():
                record(
                    db,
                    cfg["mission"],
                    "planning_successor_authorized",
                    row["id"],
                    successor_sha256=digest(token),
                    original_receipt_sha256=context["prior_receipt_sha256"],
                )
    return old, context, pins


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--previous", type=Path, required=True, help="parent planner-research portfolio"
    )
    parser.add_argument(
        "--state",
        type=Path,
        required=True,
        help="separate one-time successor portfolio",
    )
    parser.add_argument(
        "--routes",
        type=Path,
        required=True,
        help="pinned v5 worker paths and SHA on both nodes",
    )
    args = parser.parse_args()
    os.umask(0o077)
    previous, destination = args.previous.resolve(), args.state.resolve()
    routes = load(args.routes)
    with locked(previous / "portfolio.lock", True):
        old, context, pins = prepare(previous, destination, routes)
    result = execute(
        Path(old["initial_state"]),
        destination,
        pins,
        old["additional_round_limit"],
        planner_research=True,
        predecessor=context,
    )
    print(
        json.dumps(
            {k: v for k, v in result.items() if k != "rounds"},
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
