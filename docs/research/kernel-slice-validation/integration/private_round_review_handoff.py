"""Private inputs for checking a stopped round and continuing from its observed records."""
from contextlib import closing
import json

from collab_runtime.store import digest
from private_group_reference import source_db
from private_mission_transport import submission_receipt_digest


def planner_opinion(attempt, actor, plan):
    reason = plan["rationale"]
    return dict(author=actor["agent"], attempt=attempt, native_turn=actor["native_id"],
                excerpt=reason[:1600], excerpt_truncated=len(reason) > 1600, text_sha256=digest(reason))


def stop_input(payload):
    examples = {
        "stop_this_investigation": {"stop_reason": "[classification] <your finding>"},
        "end_group_if_supported": {"stop_reason": "[classification] <your finding>", "stop_basis": {
            "kind": "insufficient_evidence", "url": "<exact current parent capture URL>",
            "quote": "<literal text from that capture's excerpt>"}},
        "end_group_if_unavailable": {"stop_reason": "[classification] <your finding>", "stop_basis": {
            "kind": "source_unavailable", "url": "<exact current failed parent request URL>"}},
    }
    limits = payload["worker_limits"]
    return dict(payload, stop_response_examples=examples, worker_limits=dict(
        limits, final_shapes=[*limits["final_shapes"], ["stop_reason", "stop_basis"]]),
        response_contract=payload["response_contract"] + (
            " Independently check original_decision.planner_opinion against this round's parent_source_evidence. "
            "The opinion is attributed native reasoning; only ledger_facts establishes progress. "
            "An index row is a lead; distinguish it from a separately opened record. Prior rounds' records and "
            "your own reads are separate from this parent's reads. For a stop, follow a stop_response_examples "
            "object. When recommending a whole-group stop, return stop_reason (a string) and stop_basis "
            "(a separate top-level JSON object), citing a material current parent capture. With no supporting "
            "current parent capture, you can stop just this investigation or independently investigate."
        ))


def _receipt(folder, attempt):
    return json.loads((folder / "receipts" / (digest(attempt) + ".json")).read_bytes())


def planning_observations(state, config, *, peer):
    """Recover precisely the bounded planning capture views delivered to a researcher, without fetching again."""
    mission = config["mission"]
    with closing(source_db(state)) as db:
        plan = db.execute("SELECT a.id,a.payload FROM private_parent_plans p JOIN attempts a ON a.id=p.attempt "
                          "WHERE p.parent=?", (mission,)).fetchone()
        children = [row[0] for row in db.execute(
            "SELECT child FROM private_child_assignments WHERE parent=? ORDER BY ordinal", (mission,))]
    if not plan:
        return None
    plan_input = json.loads(plan["payload"])
    plan_id = plan["id"]
    if plan_input.get("plan_format_revision") or plan_input.get("plan_owner_revision"):
        plan_id = plan_input["revision_of"]
    recipients = [(state, child) for child in children]
    if peer:
        folder = state.with_name(state.name + ".stop-review")
        peer_config = json.loads((folder / "contract.json").read_bytes())
        recipients.append((folder, peer_config["challenge_stop"]["child"]))
    for folder, child in recipients:
        with closing(source_db(folder)) as db:
            row = db.execute("SELECT id,payload,payload_hash FROM attempts WHERE mission=? AND step='proposal' "
                             "AND state='completed'", (child,)).fetchone()
        if not row:
            continue
        payload = json.loads(row["payload"])
        evidence = payload.get("parent_source_evidence")
        if evidence is None:
            continue
        receipt = _receipt(folder, row["id"])
        parent = _receipt(state, plan_id)
        if (row["payload_hash"] != digest(payload) or receipt["payload_hash"] != row["payload_hash"]
                or receipt["mission"] != child or receipt["attempt"] != row["id"]
                or evidence["mission"] != mission or parent["mission"] != mission
                or evidence["plan_attempt"] != plan_id or parent["attempt"] != plan_id
                or evidence["native_id"] != parent["native_id"]
                or evidence["receipt_sha256"] != submission_receipt_digest(parent)):
            raise ValueError("archived planning handoff differs from its delivered packet or planning receipt")
        indexes = {entry["url"] for entry in config["public_request_channels"]}
        captures = []
        for view, raw in zip(evidence["captures"], parent["captures"], strict=True):
            keys = ("requested_url", "url", "status", "sha256", "bytes", "truncated", "error")
            if any(view.get(key) != raw.get(key) for key in keys):
                raise ValueError("archived planning capture differs from the original read")
            capture = {k: view[k] for k in (*keys, "excerpt", "excerpt_truncated") if k in view}
            capture["role"] = "discovery_index" if view.get("requested_url") in indexes else "other_read"
            captures.append(capture)
        return dict(mission=mission, plan_attempt=plan_id, native_turn=parent["native_id"],
                    receipt_sha256=evidence["receipt_sha256"], captures=captures,
                    scope="Untrusted prior planner reads in original order. Index rows were displayed as leads. "
                          "A row's presence alone does not show that the original record was opened or reviewed. "
                          "Prior reads do not establish the state of an index in the current round.")
    return None
