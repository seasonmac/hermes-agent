"""One independent research challenge to a concluded parent lead's decision to stop."""

import argparse
from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3

from collab_runtime.kernel import Kernel, Rejected
from collab_runtime.native_review import _terminal
from collab_runtime.store import canonical, digest, record
from private_mission import Run, packet_of, store
from private_mission_transport import NativeTurnFailed
from private_mission_observation import report
from private_mission_portfolio import (
    PortfolioRun,
    audit,
    bundle_check,
    frozen,
    load,
    locked,
)
from private_proposal_recovery import deployed_pins


AUTOMATIC_QUESTION = ("Independently check the lead's reasons for stopping against its original records. "
                      "If the evidence is insufficient, you may investigate those records or agree to stop.")


def review_budget(config):
    policy = config.get("independent_stop_review_v1")
    if (not isinstance(policy, dict) or set(policy) != {"slots"} or type(policy["slots"]) is not int
            or not 1 <= policy["slots"] <= 8):
        raise ValueError("a frozen independent stop-review budget of 1–8 native attempts is required")
    nodes = config["nodes"]
    if (not config.get("public_request_channels") or config.get("planner_research") is not True
            or config.get("parent_source_handoff") is not True or config.get("private_research_v2") is not True
            or not (config.get("independent_browser_qa") is True or "peer_browser_revision_v1" in config)
            or set(nodes) != {"mac", "ubuntu"} or config.get("lead") not in nodes
            or not all(spec.get("hostname") for spec in nodes.values())
            or set(config.get("closed_nodes", {})) != set(nodes)
            or any(config["closed_nodes"][n].get("hostname", spec["hostname"]) != spec["hostname"]
                   for n, spec in nodes.items())
            or nodes["mac"]["hostname"] == nodes["ubuntu"]["hostname"]):
        raise ValueError("automatic stop review requires a private source-first parent and independent node routes")
    return policy["slots"]


def automatic_review(parent_state, config):
    state = parent_state.with_name(parent_state.name + ".stop-review")
    routes = {k:config[k] for k in ("nodes", "closed_nodes")}
    return run(parent_state, state, routes, AUTOMATIC_QUESTION, automatic=True)


def bind_stop_policy(db, config, *, new_parent=False):
    parent = config["mission"]
    expected = dict(contract_sha256=digest(config), slots=review_budget(config), maximum_reviews=1,
                    question=AUTOMATIC_QUESTION)
    pinned = db.execute("SELECT seq,details FROM journal WHERE mission=? AND event='private_stop_policy_frozen'",
                        (parent,)).fetchall()
    first = db.execute("SELECT min(seq) FROM journal WHERE mission=? AND event='attempt_registered'",
                       (parent,)).fetchone()[0]
    if not pinned and new_parent and first is None:
        record(db, parent, "private_stop_policy_frozen", parent, **expected)
    elif (len(pinned) != 1 or json.loads(pinned[0]["details"]) != expected
            or first is not None and pinned[0]["seq"] >= first):
        raise ValueError("the stop-review policy must be frozen before the original plan")


def authorize(kernel, parent, contract):
    with kernel.store.transaction() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS private_stop_challenges(
                   parent TEXT PRIMARY KEY REFERENCES missions(id), contract TEXT NOT NULL, result TEXT)""")
        previous = db.execute(
            "SELECT contract,result FROM private_stop_challenges WHERE parent=?", (parent,)
        ).fetchone()
        if previous:
            if json.loads(previous[0]) != contract:
                raise ValueError(
                    "parent already authorized a different independent stop challenge"
                )
            if "slots" in contract:
                state = Path(contract["state"])
                if not (state / "mission.sqlite").is_file() or (previous[1] and not (state / "challenge-result.json").is_file()):
                    raise ValueError("authorized stop-review ledger or terminal checkpoint missing")
            return
        if "slots" in contract:
            # The child ledger must exist before authorization is committed. Losing it on
            # restart cannot silently reset the bounded budget.
            child = contract["child"]
            Kernel(Path(contract["state"]) / "mission.sqlite").bootstrap(
                child, "pair:" + digest(child), ["mac", "ubuntu"], contract["slots"])
        db.execute(
            "INSERT INTO private_stop_challenges(parent,contract) VALUES(?,?)",
            (parent, canonical(contract)),
        )
        record(
            db,
            parent,
            "independent_stop_challenge_authorized",
            contract["child"],
            contract_sha256=digest(contract),
            challenger=contract["challenger"],
            original_lead=contract["lead"],
            original_summary=contract["prior_summary"],
        )


class ChallengeRun(PortfolioRun):
    def turn(self, mission, step, owner, payload, **kwargs):
        challenge = self.config["challenge_stop"]
        if "slots" in challenge:
            if step == "proposal":
                payload = dict(payload, original_decision=challenge["conclusion"], parent_goal=self.config["goal"],
                               question_for_independent_research=AUTOMATIC_QUESTION)
                if self.config.get("group_review_evidence_handoff_v2") is True:
                    from private_round_review_handoff import stop_input
                    payload = stop_input(payload)
                    if self.config.get("group_citation_handoff_v1") is True:
                        from private_challenger_handoff import stop_options
                        payload = stop_options(payload)
                elif self.config.get("group_ledger_summary_v1") is True:
                    from private_ledger_summary import STOP_CONTRACT
                    payload["response_contract"] += " " + STOP_CONTRACT
            # This is one review of the parent's sources under its original admission gates.
            return Run.turn(self, mission, step, owner, payload, **kwargs)
        if step == "proposal" and "review_note" in self.config["challenge_stop"]:
            challenge = self.config["challenge_stop"]
            payload = {**payload, "original_decision": challenge["conclusion"],
                       "question_for_independent_research": challenge["review_note"],
                       "instructions": "Check the original lead's evidence and assess the stop independently. "
                       "You may read the sources, agree and stop, or submit your own research proposal based on "
                       "your firsthand reads. Return just one requested JSON object without a preamble."}
        elif step == "proposal":
            payload = {
                **payload,
                "decision_being_checked": self.config["challenge_stop"]["conclusion"],
                "worker_limits": {**payload["worker_limits"], "discovery_first": True},
                "instructions": (
                    "As a different member, independently check the prior lead's stop decision. "
                    "You may agree and return stop_reason immediately. To investigate, start by browsing "
                    "actual public user requests before forming an app hypothesis. You choose a cross-repository "
                    "search_issues without product keywords or repo, and choose its open/activity/label filters. "
                    "After a successful index with candidates, use any authorized public action to examine the "
                    "problem you find, including the original issue and comments. Choose the quality bar yourself. "
                    "A private prototype can implement a single independently testable interaction. It need not "
                    "replace a complete existing product. Evaluate transfer to responsive mobile or desktop browsers "
                    "from actual user accounts and practical constraints. No code is authorized in this investigation. "
                    "You may propose or stop. Keep your final response short and use exact captured URLs when citing."
                ),
            }
        return super().turn(mission, step, owner, payload, **kwargs)


def check_parent(parent_state, *, standalone=False):
    campaign = parent_state.parent
    cfg = load(parent_state / "contract.json")
    observed = audit(parent_state)
    if standalone:
        if not cfg.get("parent_source_handoff") or not cfg.get("public_request_channels") or not cfg.get("planner_research"):
            raise ValueError("fresh source-first parent with a frozen public research contract required")
        outcome = {"rounds": [observed]}
    else:
        manifest = load(campaign / "portfolio-contract.json")
        outcome = load(campaign / "portfolio-observation.json")
        if (
            outcome["status"] != "budget_exhausted"
            or outcome["kpis"]["accepted_private_package"]
            or outcome["observation_id"] != manifest["observation_id"]
            or parent_state != campaign / f"round-{outcome['additional_rounds_concluded']}"
        ):
            raise ValueError("expected the last concluded round of an unfulfilled portfolio")
    parent = cfg["mission"]
    if (
        not observed
        or not observed.get("summary_turn")
        or observed != outcome["rounds"][-1]
        or observed["children"]
        or observed["mission"] != parent
    ):
        raise ValueError(
            "a stop challenge requires an audited native summary with zero assignments"
        )
    planning = report(parent_state)["planning"]
    if not planning or planning["assignments"] != [] or not planning["native_turn"]:
        raise ValueError("the original lead did not return a native stop")
    return (
        cfg,
        outcome,
        {
            "parent_plan_turn": planning["native_turn"],
            "summary_turn": observed["summary_turn"],
            "rationale": planning["rationale"][:1000],
            "summary": observed["summary"][:500],
            "public_reads": [
                {k: r.get(k) for k in ("url", "sha256", "http_status")}
                for r in planning["public_reads"]
            ],
        },
    )


def empty_correction(receipt):
    turns, wire = receipt.get("turns", []), receipt.get("provider_requests", [])
    if (
        receipt.get("status") != "failed"
        or receipt.get("detail") != "native turn unspecified"
        or receipt.get("native_completed") is not False
        or receipt.get("native_exit_reason") != "unspecified"
        or receipt.get("captures") != []
        or len(turns) != 2
        or len(wire) != 2
    ):
        return False
    first, last = turns
    if (
        not last.get("turn_id")
        or receipt.get("native_id") != last["turn_id"]
        or first.get("turn_id") == last["turn_id"]
        or first.get("native_completed") is not True
        or last.get("native_completed") is not False
        or last.get("native_exit_reason") != "unspecified"
        or last.get("response")
        or not first.get("response")
    ):
        return False
    if any(
        w.get("round") != i
        or w.get("http_status") != 200
        or w.get("finish_reason") != "stop"
        or not w.get("provider_response_id")
        or not w.get("body_sent")
        for i, w in enumerate(wire, 1)
    ):
        return False
    return (
        sha256(first["response"].encode()).hexdigest() == wire[0].get("visible_sha256")
        and wire[1].get("visible_bytes") == 0
        and wire[1].get("visible_sha256") in (None, sha256(b"").hexdigest())
    )


def reconcile_empty_correction(controller, child, challenger):
    aid = "turn:" + digest([child, "proposal"])
    path = controller.state / "receipts" / (digest(aid) + ".json")
    if not path.exists():
        return None
    raw = path.read_bytes()
    local = json.loads(raw)
    if not empty_correction(local):
        return None
    a = controller.kernel.attempt(aid)
    try:
        controller.routes[challenger].query_terminal(
            packet_of(a), mode="public_research"
        )
    except NativeTurnFailed as remote:
        if {k: v for k, v in remote.receipt.items() if k != "receipt_replay"} != {
            k: v for k, v in local.items() if k != "receipt_replay"
        }:
            raise ValueError("original node and controller failure proofs disagree")
    else:
        raise ValueError("the original worker has an unaccounted result")
    controller.kernel.accept(aid, local["native_id"])
    controller.kernel.finish(aid, local["native_id"], "failed")
    return {
        "mission": child,
        "error": "native_empty_correction",
        "reason": local["detail"],
        "native_id": local["native_id"],
        "receipt_sha256": sha256(raw).hexdigest(),
        "development_starts": 0,
    }


def exhausted_review(db, child, budget):
    rows = db.execute("SELECT id,state,native_id,reserve,terminal_fingerprint FROM attempts "
                      "WHERE mission=? ORDER BY rowid", (child,)).fetchall()
    if (len(rows) != budget or not all(r["reserve"] == 1 and r["native_id"] and r["terminal_fingerprint"]
            and r["state"] in {"completed", "failed", "cancelled"} for r in rows)):
        raise ValueError("stop-review budget does not match terminal native attempts")
    starts = db.execute("SELECT count(*) FROM native_development_attempts WHERE mission=?", (child,)).fetchone()[0]
    return dict(mission=child, error="stop_review_budget_exhausted", development_starts=starts,
                slots=budget, terminal_attempts_sha256=digest([dict(r) for r in rows]))


def challenge_proposal(db, cfg, child, aid):
    from private_proposer_recheck import terminal_proposal
    author, answer, inputs = terminal_proposal(db, child, aid)
    if author["agent"] != cfg["challenge_stop"]["challenger"]:
        raise ValueError("the original lead cannot provide its own second opinion")
    if cfg.get("group_source_supplement_v1") is not True:
        return answer
    revised = db.execute("SELECT subject,details FROM journal WHERE mission=? AND event='proposer_source_recheck_authorized'",
                         (child,)).fetchone()
    if not revised:
        return answer
    row = db.execute("SELECT a.state,r.previous,r.inputs_hash FROM private_proposal_revisions r "
                     "JOIN attempts a ON r.successor=a.id WHERE r.mission=? AND r.successor=?", (child, revised["subject"])).fetchone()
    if not row or row["previous"] != aid or row["inputs_hash"] != json.loads(revised["details"])["inputs_sha256"]:
        raise ValueError("stop challenger source supplement differs from its authorized attempt")
    if row["state"] == "failed":
        return answer
    peer, updated, packet = _terminal(db, child, revised["subject"])
    if (peer["agent"] != author["agent"] or packet.get("objective") != inputs.get("objective")
            or packet.get("revision_of") != aid or packet.get("original_proposal") != answer
            or digest({k:v for k,v in packet.items() if k not in {"messages", "retry_of"}}) != row["inputs_hash"]):
        raise ValueError("stop challenger source supplement differs from its original proposal")
    return updated


def adjudicate(state, cfg, result):
    child = cfg["challenge_stop"]["child"]
    with closing(
        sqlite3.connect((state / "mission.sqlite").as_uri() + "?mode=ro", uri=True)
    ) as db:
        db.row_factory = sqlite3.Row
        aid = "turn:" + digest([child, "proposal"])
        if result.get("error") == "stop_review_budget_exhausted":
            pin = db.execute("SELECT details FROM journal WHERE mission=? AND event='stop_review_budget_exhausted'",
                             (child,)).fetchone()
            if (not pin or json.loads(pin[0])["result_sha256"] != digest(result)
                    or result != exhausted_review(db, child, cfg["challenge_stop"]["slots"])):
                raise ValueError("stop-review budget return differs from the exhausted child ledger")
            return result["error"]
        if result.get("error") == "native_empty_correction":
            path = state / "receipts" / (digest(aid) + ".json")
            row = db.execute(
                "SELECT state,native_id FROM attempts WHERE mission=? AND id=?",
                (child, aid),
            ).fetchone()
            if (
                not row
                or tuple(row) != ("failed", result["native_id"])
                or not empty_correction(load(path))
                or sha256(path.read_bytes()).hexdigest() != result["receipt_sha256"]
                or db.execute(
                    "SELECT count(*) FROM attempts WHERE mission=?", (child,)
                ).fetchone()[0]
                != 1
            ):
                raise ValueError("the original challenge failure is not substantiated")
            return "independent_worker_failed_without_opinion"
        answer = challenge_proposal(db, cfg, child, aid)
        starts = db.execute(
            "SELECT count(*) FROM native_development_attempts WHERE mission=?", (child,)
        ).fetchone()[0]
        if starts != result["development_starts"]:
            raise ValueError("challenge result differs from actual starts")
        if answer.get("stop_reason"):
            if result.get("archive_reason") != answer["stop_reason"] or starts:
                raise ValueError("challenge stop did not match the child ledger")
            return "independent_challenger_upheld_stop"
        if result.get("release_blocked") == "unverified_development_conditions" and result.get("decision") is None:
            from private_acceptance_coverage import blocked_admission
            if not cfg.get("private_acceptance_coverage_v1") or result != blocked_admission(db, child, result["revision"]):
                raise ValueError("unbound private coverage block in independent challenge")
            return "unverified_development_conditions"
        if result.get("release_blocked") == "private_file_cases_unverified":
            from private_file_acceptance import blocked_cases
            if cfg.get("private_file_acceptance_v1") is not True or result != blocked_cases(db, child, result["revision"]):
                raise ValueError("unbound private file case stop in independent challenge")
            return "private_file_cases_unverified"
        if result.get("release_blocked") == "independent_review_unavailable":
            from private_empty_review_retry import blocked_result
            if cfg.get("group_empty_review_retry_v1") is not True or result != blocked_result(db, child):
                raise ValueError("unverified independent challenge review failure")
            return "independent_review_unavailable"
        if result.get("release_blocked") == "unverified_proposer_sources":
            from private_proposer_recheck import blocked_result
            if starts or result != blocked_result(db, child):
                raise ValueError("unbound challenge proposer citations")
            return "unverified_proposer_sources"
        if result.get("release_blocked") == "unverified_new_opportunity":
            from private_group_rounds import blocked_novelty
            from private_investigation_history import review_context
            if review_context(cfg) is None or result != blocked_novelty(db,child,result["revision"]):
                raise ValueError("unverified group opportunity stop")
            return "unverified_new_opportunity"
        vote = result["decision"]
        if cfg.get("group_review_quote_repair_v1") is True:
            from private_review_quote_repair import audit_decision
            audit_decision(db, child, vote)
        reviewer, native, _ = _terminal(db, child, vote["review_attempt"])
        if (
            reviewer["agent"] != cfg["lead"]
            or native["verdict"] != vote["verdict"]
            or native["reason"] != vote["reason"]
        ):
            raise ValueError("challenge review is not independently attested")
        if native["verdict"] == "HOLD":
            if starts:
                raise ValueError("a held challenge cannot start development")
            return "independent_review_held"
        return (
            "accepted_private_package"
            if bundle_check(state, db, child, result, require_peer=bool(
                cfg.get("independent_browser_qa") or "peer_browser_revision_v1" in cfg),
                require_coverage=cfg.get("private_acceptance_coverage_v1") is True)
            else "private_release_not_accepted"
        )


def run(parent_state, state, routes, review_note=None, *, automatic=False):
    parent_state, state = parent_state.resolve(), state.resolve()
    if (
        state == parent_state
        or state.is_relative_to(parent_state)
        or parent_state.is_relative_to(state)
    ):
        raise ValueError(
            "challenge uses a separate state directory with a link in the original parent journal"
        )
    base, outcome, prior = check_parent(parent_state, standalone=review_note is not None)
    if automatic:
        slots = review_budget(base)
        if review_note != AUTOMATIC_QUESTION or state != parent_state.with_name(parent_state.name + ".stop-review"):
            raise ValueError("automatic review must use the frozen question and child state")
        # The public report has redaction and excerpt limits. Send the actual native rationale.
        with closing(sqlite3.connect((parent_state / "mission.sqlite").as_uri() + "?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            bind_stop_policy(db, base)
            plan_attempt = db.execute("SELECT attempt FROM private_parent_plans WHERE parent=?",
                                      (base["mission"],)).fetchone()[0]
            actor, plan, _ = _terminal(db, base["mission"], plan_attempt)
            if actor["native_id"] != prior["parent_plan_turn"] or actor["agent"] != base["lead"] or plan["assignments"]:
                raise ValueError("automatic review requires the original lead's native stop")
            prior = dict(prior, rationale=plan["rationale"], summary=outcome["rounds"][-1]["summary"])
            if base.get("group_review_evidence_handoff_v2") is True:
                from private_round_review_handoff import planner_opinion
                prior["planner_opinion"] = planner_opinion(plan_attempt, actor, plan)
    elif "independent_stop_review_v1" in base:
        raise ValueError("the frozen parent already specifies its automatic stop review")
    if base.get("group_ledger_summary_v1") is True:
        from private_ledger_summary import describe, ledger_facts
        facts = ledger_facts(parent_state, base)
        prior = dict(prior, rationale="The registered parent plan returned zero assignments.",
                     summary=describe(facts), ledger_facts=facts,
                     previous_ledger_facts=[r["ledger_facts"] for r in
                         base.get("group_opportunity_history_v1", {}).get("previous_rounds", []) if "ledger_facts" in r])
    if review_note is None:
        pins = deployed_pins(routes, base, version=8)
    else:
        if not isinstance(review_note, str) or not 1 <= len(review_note.strip()) <= 2000:
            raise ValueError("bounded independent research question required")
        if routes != {key: base[key] for key in ("nodes", "closed_nodes")}:
            raise ValueError("standalone challenge must use the identical frozen parent routes")
        pins = routes
    lead = base["lead"]
    challenger = next(n for n in base["nodes"] if n != lead)
    parent = base["mission"]
    child = parent + ".1"
    contract = {
        "parent": parent,
        "prior_summary": prior["summary_turn"],
        "child": child,
        "lead": lead,
        "challenger": challenger,
        "state": str(state),
        "parent_state": str(parent_state),
        "conclusion": prior,
        "routes_sha256": digest(pins),
    }
    if review_note is not None:
        contract["review_note"] = review_note
    if automatic:
        contract["slots"] = slots
        contract["parent_contract_sha256"] = digest(base)
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    with locked(state / "runner.lock", True):
        source = Kernel(parent_state / "mission.sqlite")
        with locked(parent_state / "runner.lock", True):
            authorize(source, parent, contract)
        cfg = {
            **base,
            "challenge_stop": contract,
            "nodes": {n: {**v, **pins["nodes"][n]} for n, v in base["nodes"].items()},
            "closed_nodes": {
                n: {**base["closed_nodes"][n], **pins["closed_nodes"][n]}
                for n in base["nodes"]
            },
        }
        if automatic:
            cfg.pop("independent_stop_review_v1")
            cfg["slots"] = slots
        frozen(state / "contract.json", cfg)
        result_path = state / "challenge-result.json"
        if result_path.is_file():
            result = load(result_path)
        else:
            controller = ChallengeRun(state, cfg, outcome["rounds"], 1)
            controller.kernel.bootstrap(
                child, "pair:" + digest(child), ["mac", "ubuntu"], cfg["slots"]
            )
            with controller.kernel.store.transaction() as db:
                if not db.execute(
                    "SELECT 1 FROM journal WHERE mission=? AND event='stop_challenge_received'",
                    (child,),
                ).fetchone():
                    record(
                        db,
                        child,
                        "stop_challenge_received",
                        parent,
                        parent_contract_sha256=digest(contract),
                        original_summary=prior["summary_turn"],
                        challenger=challenger,
                    )
            result = reconcile_empty_correction(controller, child, challenger)
            if result is None:
                handoff = {}
                if review_note is not None:
                    from private_mission_lineage import MissionLineage
                    from private_parent_sources import planning_evidence
                    recovery_path = parent_state / "recovery-contract.json"
                    recovery = load(recovery_path) if automatic and recovery_path.exists() else None
                    parent_run = Run(parent_state, base, recovery)
                    aid, _ = MissionLineage(parent_run.kernel).original(parent, lead, base["goal"])
                    attempt = parent_run.kernel.attempt(aid)
                    handoff["parent_source_evidence"] = planning_evidence(parent_run, attempt, lead, packet_of(attempt))
                try:
                    objective = AUTOMATIC_QUESTION if automatic else (cfg["goal"]
                        + "\nIndependently check whether the lead should stop. Choose whether and what to investigate. The original goal, evidence and private-only gates apply.")
                    result = controller.project(
                        child,
                        {"owner": challenger, "objective": objective},
                        **handoff,
                    )
                except NativeTurnFailed:
                    result = reconcile_empty_correction(controller, child, challenger)
                    if result is None:
                        raise
                except Rejected as exc:
                    if not automatic or exc.code != "budget_exceeded":
                        raise
                    with controller.kernel.store.transaction() as db:
                        result = exhausted_review(db, child, slots)
                        if not db.execute("SELECT 1 FROM journal WHERE mission=? AND event='stop_review_budget_exhausted'",
                                          (child,)).fetchone():
                            record(db, child, "stop_review_budget_exhausted", child, result_sha256=digest(result))
            frozen(result_path, result)
        status = adjudicate(state, cfg, result)
        returned = {
            "status": status,
            "parent": parent,
            "child": child,
            "challenger": challenger,
            "parent_stop_turn": prior["parent_plan_turn"],
            "result_sha256": digest(result),
            "development_starts": result["development_starts"],
            "candidate": (result.get("candidate") or {}).get("sha256"),
        }
        store(
            state / "observation.json",
            {"mission": parent, "stop_challenge": returned, "projects": [result]},
        )
        with (
            locked(parent_state / "runner.lock", True),
            source.store.transaction() as db,
        ):
            saved = db.execute(
                "SELECT result FROM private_stop_challenges WHERE parent=?", (parent,)
            ).fetchone()[0]
            if saved and json.loads(saved) != returned:
                raise ValueError("challenge return fingerprint changed")
            if not saved:
                db.execute(
                    "UPDATE private_stop_challenges SET result=? WHERE parent=?",
                    (canonical(returned), parent),
                )
                record(
                    db,
                    parent,
                    "independent_stop_challenge_returned",
                    child,
                    **{
                        k: v
                        for k, v in returned.items()
                        if k not in ("parent", "child")
                    },
                )
        return returned


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--parent-state", required=True, type=Path)
    parser.add_argument("--state", required=True, type=Path)
    parser.add_argument("--routes", required=True, type=Path)
    parser.add_argument("--fresh-stop-question", type=Path, help="one independent question about a standalone parent's evidence")
    args = parser.parse_args()
    os.umask(0o077)
    print(
        json.dumps(
            run(args.parent_state, args.state, load(args.routes),
                args.fresh_stop_question.read_text().strip() if args.fresh_stop_question else None),
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
