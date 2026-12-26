"""Bound private replanning from a concluded two-node pilot. See --help."""

import argparse
from contextlib import closing, contextmanager
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import unicodedata

from collab_runtime.native_review import _terminal
from collab_runtime.store import digest, one
from private_mission import PROPOSAL_RESEARCH_LIMITS, Run, smoke_evidence, store
from private_proposal_recovery import deployed_pins, validate_config
from private_source_first import discovery, prior_outcomes
from private_mission_transport import NativeTurnFailed
from private_peer_browser import verify_peer_pass
import private_browser_replay as browser_replay


def load(path):
    return json.loads(path.read_bytes())


def attained(rounds):
    children = [child for run in rounds for child in run["children"]]
    return {
        "independent_hold_zero_build": any(
            c.get("verdict") == "HOLD" and c["starts"] == 0 for c in children
        ),
        "accepted_private_package": any(
            c.get("release_pass") is True for c in children
        ),
    }


def bundle_check(state, db, child, result, *, require_peer=False, require_coverage=False):
    candidate = result.get("candidate") or {}
    acceptance = result.get("release_acceptance") or {}
    if result.get("release_blocked") == "unverified_release_conditions":
        from private_demand_alignment import enrolled
        if enrolled(db, child, candidate.get("revision")):
            from private_acceptance_coverage import incomplete, release_evidence
            row = db.execute("SELECT attempt,outcome FROM private_release_checks WHERE candidate=?",
                             (candidate["sha256"],)).fetchone()
            if not row or row[1] != "blocked" or acceptance:
                raise ValueError("missing recorded private release block")
            proof = release_evidence(state, db, child, candidate["sha256"], row[0])
            if not incomplete(proof) or proof != result.get("release_coverage"):
                raise ValueError("blocked release differs from the independently observed evidence")
    if (
        acceptance.get("verdict") != "PASS"
        or (result.get("smoke") or {}).get("status") != "passed"
    ):
        return False
    row = db.execute(
        """SELECT c.*, a.attempt AS reviewer_attempt,a.decision AS vote,t.payload_hash AS review_input_hash
               FROM release_candidates c JOIN release_acceptance a ON a.candidate=c.sha256
               JOIN attempts t ON t.id=a.attempt AND t.mission=c.mission WHERE c.mission=? AND c.attempt=?""",
        (child, result["build_attempt"]),
    ).fetchone()
    if (
        not row
        or candidate.get("sha256") != row["sha256"]
        or json.loads(row["vote"]) != acceptance
    ):
        raise ValueError("release ledger and child return differ")
    latest = db.execute("SELECT revision FROM native_review_revisions WHERE mission=? ORDER BY version DESC LIMIT 1",
                        (child,)).fetchone()
    if not latest or latest[0] != row["revision"]:
        return False
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='release_qa_failures'").fetchone():
        if db.execute("SELECT 1 FROM release_qa_failures WHERE candidate=?", (row["sha256"],)).fetchone():
            return False
    ident, vote, review_input = _terminal(db, child, row["reviewer_attempt"])
    if (
        digest(review_input) != row["review_input_hash"]
        or review_input.get("release_candidate") != row["sha256"]
        or vote.get("verdict") != "PASS"
        or vote.get("candidate_sha256") != row["sha256"]
        or ident["agent"] == row["developer"]
    ):
        raise ValueError(
            "private candidate lacks matching independent native acceptance"
        )
    if (
        sha256(row["bundle"]).hexdigest() != row["sha256"]
        or sha256(
            (state / "packages" / (row["sha256"] + ".zip")).read_bytes()
        ).hexdigest()
        != row["sha256"]
    ):
        raise ValueError("private package bytes do not match the approved candidate")
    build = json.loads(
        db.execute(
            "SELECT result FROM steps WHERE mission=? AND result_attempt=?",
            (child, row["attempt"]),
        ).fetchone()[0]
    )
    artifact = state / "artifacts" / digest(row["attempt"]) / "index.html"
    if (
        sha256(artifact.read_bytes()).hexdigest() != build["sha256"]
    ):
        raise ValueError(
            "completed development lacks the original artifact and browser receipt"
        )
    pin = browser_replay.receipt_pin(db,child,row["attempt"])
    if not pin:
        raise ValueError("legacy/unanchored browser evidence has no independent receipt pin")
    driver = browser_replay.bound_driver(db,state,child,row["attempt"],artifact.parent/"browser",pin)
    browser = smoke_evidence(None,artifact,build,script=driver,receipt_sha=pin)
    if browser["status"] != "passed" or browser["receipt_sha256"] != result[
        "smoke"
    ].get("receipt_sha256"):
        raise ValueError("wrong browser receipt in the release result")
    # Older child returns omitted passing peer checks. The final voter's immutable input retains them.
    peer = review_input.get("independent_browser")
    if "independent_browser" in result and result["independent_browser"] != peer:
        raise ValueError("returned independent browser evidence differs from release review")
    if peer is None:
        return not (require_peer or require_coverage)
    if browser != review_input["browser_evidence"]:
        raise ValueError("release reviewer received different browser evidence")
    verify_peer_pass(state, db, child, row, peer, build["sha256"])
    if require_coverage and "observed_peer_assertions" not in review_input:
        raise ValueError("required release coverage missing from the recorded final review")
    if "observed_peer_assertions" in review_input:
        from private_acceptance_coverage import assess_release, frozen_examples, incomplete, observed_assertions
        frozen = db.execute("SELECT packet FROM native_review_revisions WHERE mission=? AND revision=?",
                            (child, row["revision"])).fetchone()
        work = json.loads(frozen[0])["proposal"]["work_item"]
        examples = frozen_examples(db, child, row["revision"])
        catalog = observed_assertions(peer, examples)
        from private_demand_alignment import assess_native_release
        from private_file_acceptance import is_enrolled, verify_release

        file_enrolled = is_enrolled(db, child, row["revision"])
        file_qa = verify_release(db, child, row["sha256"], row["reviewer_attempt"]) if file_enrolled else None
        if file_enrolled and result.get("independent_file_qa") != file_qa:
            raise ValueError("returned private file evidence differs from the verified package")
        assessment = assess_release(work, vote, catalog, examples=examples, file_qa=file_qa, file_enabled=file_enrolled)
        if file_qa is not None:
            assessment["file_evidence"] = file_qa
        assess_native_release(db, child, row["revision"], row["reviewer_attempt"], review_input, vote, peer, assessment,
                              file_qa=file_qa)
        if (review_input.get("admission_examples") != examples or review_input["work_item"] != work or review_input["observed_peer_assertions"] != catalog
                or incomplete(assessment) or result.get("release_coverage") != assessment):
            raise ValueError("release coverage differs from frozen conditions or independently observed assertions")
    return True


@contextmanager
def locked(path, exclusive):
    with path.open("a+b" if exclusive else "rb") as f:
        fcntl.flock(f, (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | fcntl.LOCK_NB)
        yield


def audit(state):
    """Verify completed child returns and the native summary or attested parent budget exit."""
    if (
        not (state / "mission.sqlite").is_file()
        or not (state / "runner.lock").is_file()
    ):
        return None
    with (
        locked(state / "runner.lock", False),
        closing(
            sqlite3.connect((state / "mission.sqlite").as_uri() + "?mode=ro", uri=True)
        ) as db,
    ):
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        config = load(state / "contract.json")
        mission = config["mission"]
        if not db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='private_parent_summaries'"
        ).fetchone():
            return None
        end = db.execute(
            "SELECT * FROM private_parent_summaries WHERE parent=?", (mission,)
        ).fetchone()
        from private_attempt_budget import child_result as exhausted_child, read_parent_exit

        budget_exit = read_parent_exit(db, mission)
        review_exit = None
        from private_empty_summary import settled as settled_summary_failure
        summary_failure = settled_summary_failure(state, config, db)
        if end is None:
            if config.get("group_empty_review_retry_v1") is True:
                from private_review_failure_terminal import child_exit
                review_exit = child_exit(db, config)
            if budget_exit and review_exit:
                raise ValueError("parent budget and independent review both claimed the terminal exit")
            if summary_failure and (budget_exit or review_exit):
                raise ValueError("original summary failure conflicts with another terminal exit")
            if not (budget_exit or review_exit or summary_failure):
                return None
            summary_turn, summary = None, None
        else:
            who, answer, _ = _terminal(db, mission, end["attempt"])
            stored = json.loads(end["receipt"])
            expected_summary = answer.get("summary")
            if config.get("group_ledger_summary_v1") is True:
                from private_ledger_summary import describe, ledger_facts
                actual = ledger_facts(state, config)
                if stored.get("native_summary_sha256") != digest(expected_summary) or stored.get("ledger_facts") != actual:
                    raise ValueError("accepted summary differs from native receipt or measured progress")
                expected_summary = describe(actual)
            if (budget_exit or who["agent"] != config.get("lead", "mac")
                    or expected_summary != stored.get("summary")
                    or who["native_id"] != stored.get("native_id")):
                raise ValueError("unbound native lead summary")
            summary_turn, summary = who["native_id"], stored["summary"]
        if config.get("group_plan_owner_repair_v1") is True:
            from private_plan_owner_repair import STEP, attempt_id, verified_revision
            selected = one(db, "SELECT attempt FROM private_parent_plans WHERE parent=?", (mission,))[0]
            if selected == attempt_id(mission, STEP):
                verified_revision(db, state, config)
                from private_mission_lineage import _plan
                _plan(db, mission, selected, config["lead"], config["goal"])
        children = []
        for row in db.execute(
            "SELECT * FROM private_child_assignments WHERE parent=? ORDER BY ordinal",
            (mission,),
        ):
            if review_exit and row["result"] is None:
                continue
            if not row["evidence"] or not row["result"]:
                raise ValueError("summary references an unreturned assignment")
            ev, res = json.loads(row["evidence"]), json.loads(row["result"])
            child = row["child"]
            if budget_exit and config.get("group_empty_review_retry_v1") is True:
                from private_empty_review_retry import effective_review
                effective_review(db, child, config)
            if "resubmission" in res:
                from private_development_resubmit import verify_return
                verify_return(state, db, child, res)
            if digest(res) != ev["result_sha256"]:
                raise ValueError("child return fingerprint mismatch")
            from private_proposer_recheck import terminal_proposal
            author, proposal, _ = terminal_proposal(db, child, ev["proposal_attempt"])
            starts = db.execute(
                "SELECT count(*) FROM native_development_attempts WHERE mission=?",
                (child,),
            ).fetchone()[0]
            if res.get("development_starts") != starts:
                raise ValueError("development count differs from ledger")
            entry = {
                "child": child,
                "owner": author["agent"],
                "objective": json.loads(row["assignment"])["objective"],
                "proposal": proposal.get("proposal"),
                "work_sha256": digest(proposal["work_item"])
                if "work_item" in proposal
                else None,
                "archive_reason": proposal.get("stop_reason"),
                "starts": starts,
                "sources": [],
                "result_sha256": ev["result_sha256"],
            }
            if res.get("release_blocked") == "independent_review_unavailable":
                if not review_exit or review_exit["mission"] != child:
                    raise ValueError("independent review failure conflicts with the parent conclusion")
                entry.update(release_blocked=res["release_blocked"], revision=res["revision"], sources=res["sources"],
                             reviewer=res["review_failure"]["reviewer"], review_failure=review_exit)
            if res.get("release_blocked") == "unverified_proposer_sources":
                from private_proposer_recheck import blocked_result
                if res != blocked_result(db, child):
                    raise ValueError("unbound proposer source recheck")
                entry.update(release_blocked=res["release_blocked"], reason=res["reason"])
            if res.get("release_blocked") == "budget_exhausted":
                if res != exhausted_child(db, child):
                    raise ValueError("unbound exhausted child return")
                entry["release_blocked"] = "budget_exhausted"
            if res.get("release_blocked") == "unverified_development_conditions" and res.get("decision") is None:
                from private_acceptance_coverage import blocked_admission
                if res != blocked_admission(db, child, res["revision"]):
                    raise ValueError("unbound private coverage block")
                entry.update(release_blocked=res["release_blocked"], raw_review=res["raw_review"],
                             admission_coverage=res["admission_coverage"], sources=res["sources"])
            if res.get("release_blocked") == "private_file_cases_unverified":
                from private_file_acceptance import blocked_cases
                if config.get("private_file_acceptance_v1") is not True or res != blocked_cases(db, child, res["revision"]):
                    raise ValueError("unbound private file case stop")
                entry.update(release_blocked=res["release_blocked"], file_case_failure=res["file_case_failure"],
                             revision=res["revision"], sources=res["sources"])
            if res.get("release_blocked") == "unverified_new_opportunity":
                from private_group_rounds import blocked_novelty
                if res != blocked_novelty(db, child, res["revision"]):
                    raise ValueError("additional opportunity block differs from audited review")
                entry.update(release_blocked=res["release_blocked"],raw_review=res["raw_review"],sources=res["sources"])
            decision = res.get("decision")
            if decision:
                reviewed = db.execute(
                    """SELECT d.body,r.packet FROM native_review_decisions d JOIN native_review_revisions r
                                     ON r.revision=d.revision WHERE d.mission=? ORDER BY d.version DESC LIMIT 1""",
                    (child,),
                ).fetchone()
                if not reviewed or json.loads(reviewed["body"]) != decision:
                    raise ValueError(
                        "returned decision differs from current ledger decision"
                    )
                packet = json.loads(reviewed["packet"])
                if config.get("group_review_quote_repair_v1") is True:
                    from private_review_quote_repair import audit_decision
                    audit_decision(db, child, decision)
                reviewer, vote, _ = _terminal(db, child, decision["review_attempt"])
                if (
                    reviewer["agent"] == author["agent"]
                    or vote.get("revision") != decision["revision"]
                    or vote.get("verdict") != decision["verdict"]
                    or vote.get("reason") != decision["reason"]
                ):
                    raise ValueError("unbound independent native review")
                entry.update(
                    verdict=vote["verdict"],
                    reason=vote["reason"],
                    reviewer=reviewer["agent"],
                    revision=decision["revision"],
                    review_turn=reviewer["native_id"],
                )
                for src in packet["sources"]:
                    data = db.execute(
                        "SELECT bytes FROM native_review_sources WHERE sha256=?",
                        (src["sha256"],),
                    ).fetchone()
                    if not data or sha256(data[0]).hexdigest() != src["sha256"]:
                        raise ValueError("invalid frozen public source")
                    entry["sources"].append(
                        {"url": src["url"], "sha256": src["sha256"]}
                    )
            entry["release_pass"] = bundle_check(state, db, child, res, require_peer=bool(
                config.get("independent_browser_qa") or "peer_browser_revision_v1" in config),
                require_coverage=config.get("private_acceptance_coverage_v1") is True)
            if entry["release_pass"]:
                if entry.get("verdict") != "PASS" or not starts:
                    raise ValueError("approved release lacks approved development")
                entry["package_sha256"] = res["candidate"]["sha256"]
                entry["browser_receipt_sha256"] = res["smoke"]["receipt_sha256"]
                entry["release_reason"] = res["release_acceptance"]["reason"]
            children.append(entry)
        return {
            "mission": mission,
            "summary_turn": summary_turn,
            "summary": summary,
            **({"parent_exit": budget_exit} if budget_exit else {}),
            **({"review_failure": review_exit} if review_exit else {}),
            **({"summary_failure": summary_failure} if summary_failure else {}),
            "children": children,
        }


def normalized(value):
    return "".join(
        c for c in unicodedata.normalize("NFKC", value or "").casefold() if c.isalnum()
    )


def validate_novelty(previous, current, vote):
    if vote.get("verdict") != "PASS":
        return
    if not isinstance(vote.get("difference"), str) or not vote["difference"].strip():
        raise ValueError(
            "PASS lacks an independent account of how the need or evidence differs"
        )
    matches = [
        p
        for p in previous
        if (
            current.get("work_sha256")
            and p.get("work_sha256") == current["work_sha256"]
        )
        or (
            normalized(current.get("proposal"))
            and normalized(p.get("proposal")) == normalized(current["proposal"])
        )
    ]
    if vote.get("novelty") == "different_need" and not matches:
        return
    old = {s["sha256"] for p in previous for s in p["sources"]}
    fresh = {s["sha256"] for s in current["sources"]} - old
    cited = vote.get("evidence_sha256")
    if (
        vote.get("novelty") != "changed_evidence"
        or not isinstance(cited, list)
        or not cited
        or any(not isinstance(v, str) or v not in fresh for v in cited)
    ):
        raise ValueError(
            "repeated proposal requires independent verification of materially new frozen evidence"
        )


def short_history(rounds):
    result = []
    for run in rounds:
        for child in run["children"]:
            note = {
                k: child[k]
                for k in (
                    "child",
                    "owner",
                    "starts",
                    "release_pass",
                    "verdict",
                    "work_sha256",
                    "result_sha256",
                )
                if k in child
            }
            if child.get("release_blocked") == "unverified_development_conditions" and child.get("raw_review"):
                note["release_blocked"] = child["release_blocked"]
                note["missing_conditions"] = child["admission_coverage"]["missing"]
            for k, n in (
                ("objective", 320),
                ("proposal", 300),
                ("archive_reason", 400),
                ("reason", 600),
            ):
                if child.get(k):
                    note[k] = child[k][:n]
            if child.get("reason"):
                note["review_reason_sha256"] = sha256(
                    child["reason"].encode()
                ).hexdigest()
            note["sources"] = [
                {"url": s["url"][:240], "sha256": s["sha256"]} for s in child["sources"]
            ]
            result.append(note)
    return result


class PortfolioRun(Run):
    def __init__(self, state, config, rounds, remaining):
        super().__init__(state, config)
        self.history = short_history(rounds)
        self.context = {
            "previous_assignments": self.history,
            "latest_lead_summary": (rounds[-1]["summary"] or "")[:1000],
            "outcomes_still_unobserved": [
                k for k, v in attained(rounds).items() if not v
            ],
            "remaining_rounds_including_this_one": remaining,
            "max_assignments_this_round": 2,
            "slots_per_mission": config["slots"],
        }

    def turn(self, mission, step, owner, payload, **kwargs):
        predecessor = self.config.get("prior_planning_failure")
        if predecessor and step in ("plan", "proposal"):
            payload = {
                **payload,
                "observed_public_read_behavior": predecessor["read_behavior"],
            }
            if step == "plan" and self.config["mission"].endswith(".r1"):
                payload["your_former_planning_attempt"] = predecessor
        if step == "plan":
            payload = {
                **payload,
                "previous_outcomes": self.context,
                "replanning": "Review prior evidence and rejection reasons. Choose any new need or materially new first-hand evidence. "
                "Never revive a rejected project by relabeling it. The desired observations do not constrain votes. "
                "Choose sources and owners yourself; you may stop. Keep each assignment brief.",
            }
            if self.config.get("planner_research") is True:
                payload.update(
                    response_contract=(
                        "As lead, choose what to investigate. You can read public HTTPS records now using read_public. "
                        "runtime_limits describes your current planning session only. Each delegated proposal starts "
                        "a separate research session with its own full per_assignment_research budget on either node, "
                        "including your own. A zero remaining count for you still permits delegation. "
                        "Return one JSON object with rationale and assignments, an array of zero to two {owner,objective} "
                        "objects with owner mac or ubuntu. Choose the need, sources, and division of work yourself. "
                        "When a record you actually read informs an assignment, include its exact URL in that objective "
                        "so the worker can independently check it. Each objective is delivered verbatim. "
                        "You may stop; preserve independent review and private-only development."
                    ),
                    worker_limits={
                        "max_turns": 4,
                        "max_reads": 3,
                        "final_shapes": [["rationale", "assignments"]],
                    },
                    per_assignment_research=dict(PROPOSAL_RESEARCH_LIMITS),
                )
            if self.config.get("source_first"):
                payload = discovery(self.config, payload)
        if self.config.get("issue_discovery") and step in ("plan", "proposal"):
            from private_source_first import issue_capabilities

            payload["available_source_actions"] = issue_capabilities()
            payload["response_contract"] = (
                payload["response_contract"]
                .replace(
                    "Use read_public yourself before citing.",
                    "Use search_issues, read_issue or read_public yourself before citing.",
                )
                .replace(
                    "read_public; one request can name one or two URLs.",
                    "search_issues, read_issue or read_public.",
                )
            )
        if step == "independent-review":
            packet = payload["review_packet"]
            current = {
                "proposal": packet["proposal"].get("proposal"),
                "work_sha256": digest(packet["proposal"]["work_item"]),
                "sources": packet["sources"],
            }
            payload = {
                **payload,
                "previous_assignments": self.history,
                "response_contract": payload["response_contract"]
                + " Compare the underlying need and evidence against the prior assignments. A renamed or reformatted old "
                "idea is the same need. A new URL or date alone is not material demand evidence. If the submission repeats "
                "a prior unmet evidence bar without material new evidence, vote HOLD. You own the verdict. Include in the "
                "same JSON object novelty (different_need, changed_evidence, or repeat), difference (why), and evidence_sha256 "
                "(array of newly cited source hashes when relying on changed evidence).",
            }
            if self.config.get("issue_discovery"):
                from private_source_first import issue_capabilities

                payload["scope_of_independent_decision"] = issue_capabilities()[
                    "private_delivery"
                ]
        if step == "summary" and self.config.get("source_first"):
            aid = "turn:" + digest([mission, step])
            with self.kernel.store.transaction(write=False) as db:
                failed = db.execute(
                    "SELECT 1 FROM attempts WHERE id=? AND state='failed'", (aid,)
                ).fetchone()
            if failed:
                from private_source_first import authorize_summary_repair

                original = load(self.state / "receipts" / (digest(aid) + ".json"))
                revised = authorize_summary_repair(
                    self, mission, owner, payload, NativeTurnFailed(original)
                )
                return super().turn(mission, "summary-revision", owner, revised)
        try:
            result = super().turn(mission, step, owner, payload, **kwargs)
        except NativeTurnFailed as exc:
            if step != "summary" or not self.config.get("source_first"):
                raise
            from private_empty_summary import settled
            if settled(self.state, self.config):
                raise
            from private_source_first import authorize_summary_repair

            revised = authorize_summary_repair(self, mission, owner, payload, exc)
            return super().turn(mission, "summary-revision", owner, revised)
        if step == "independent-review":
            validate_novelty(self.history, current, result[2])
        return result


def frozen(path, value):
    if path.exists():
        if load(path) != value:
            raise ValueError("frozen portfolio configuration or checkpoint changed")
    else:
        store(path, value)


def execute(
    initial,
    state,
    routes,
    max_rounds,
    *,
    planner_research=False,
    predecessor=None,
    source_first=None,
    issue_discovery=False,
    inspect=False,
    runner=PortfolioRun,
):
    if max_rounds not in (1, 2):
        raise ValueError("additional round count must be one or two")
    initial, state = initial.resolve(), state.resolve()
    if (
        state == initial
        or initial.is_relative_to(state)
        or state.is_relative_to(initial)
    ):
        raise ValueError("portfolio requires a separate state directory")
    base = load(initial / "contract.json")
    if issue_discovery and not source_first:
        raise ValueError("issue discovery requires a source-first portfolio")
    if source_first:
        planner_research = True
        patch = deployed_pins(routes, base, version=7 if issue_discovery else 6)
    else:
        patch = validate_config(routes, base, version=5 if predecessor else 4)
    try:
        pilot = audit(initial)
    except BlockingIOError:
        pilot = None
    options = {"planner_research": True} if planner_research else {}
    if source_first:
        options.update(
            source_first=True,
            prior_planning=prior_outcomes(source_first, initial),
            source_first_routes_sha256=digest(patch),
        )
    if issue_discovery:
        options["issue_discovery"] = True
    if predecessor:
        if not planner_research:
            raise ValueError(
                "a planning successor requires the public research contract"
            )
        options.update(
            prior_planning_failure=predecessor, successor_routes_sha256=digest(patch)
        )
    observation_inputs = ["portfolio-v1", base["mission"], digest(base)]
    if options:
        observation_inputs.append(options)
    obs = "private-" + digest(observation_inputs)[:24]
    if not pilot:
        return {"observation_id": obs, "status": "awaiting_audited_pilot", "rounds": []}
    contract = {
        "observation_id": obs,
        "initial_state": str(initial),
        "initial_contract_sha256": digest(base),
        "initial_conclusion_sha256": digest(pilot),
        "additional_round_limit": max_rounds,
        "routes": patch,
        **options,
    }
    if not inspect:
        state.mkdir(parents=True, mode=0o700, exist_ok=True)

    def drive():
        if inspect:
            if (state / "portfolio-contract.json").exists() and load(
                state / "portfolio-contract.json"
            ) != contract:
                raise ValueError("frozen portfolio contract differs")
        else:
            frozen(state / "portfolio-contract.json", contract)
        rounds = [pilot]

        def checkpoint(status, **details):
            value = {
                "observation_id": obs,
                "status": status,
                "kpis": attained(rounds),
                "additional_rounds_concluded": len(rounds) - 1,
                "additional_round_limit": max_rounds,
                "rounds": rounds,
                **details,
            }
            if not inspect:
                store(state / "portfolio-observation.json", value)
            return value

        authorization = state / "planner-successor.json"
        if authorization.is_file():
            pointer = load(authorization)
            if pointer["context"]["prior_observation_id"] != obs:
                raise ValueError(
                    "successor authorization references a different observation"
                )
            return checkpoint(
                "superseded",
                successor_state=pointer["successor_state"],
                original_planner_receipt_sha256=pointer["context"][
                    "prior_receipt_sha256"
                ],
            )

        for number in range(1, max_rounds + 1):
            if all(attained(rounds).values()):
                return checkpoint("achieved")
            dest = state / f"round-{number}"
            cfg = {
                **base,
                **options,
                "mission": obs + f".r{number}",
                "private_research_v2": True,
                "nodes": {
                    k: {**v, **patch["nodes"][k]} for k, v in base["nodes"].items()
                },
                "closed_nodes": {
                    k: {
                        **base.get("closed_nodes", {}).get(k, {}),
                        **patch["closed_nodes"][k],
                    }
                    for k in base["nodes"]
                },
            }
            if (dest / "contract.json").exists() and load(
                dest / "contract.json"
            ) != cfg:
                raise ValueError("round contract differs from portfolio")
            previous = {
                "observation_id": obs,
                "round": number,
                "prior_conclusions": [digest(r) for r in rounds],
                "remaining": max_rounds - number + 1,
            }
            checkpoint_path = dest / "portfolio-input.json"
            if checkpoint_path.exists() and load(checkpoint_path) != previous:
                raise ValueError("portfolio round checkpoint differs")
            try:
                done = audit(dest)
            except BlockingIOError:
                if inspect:
                    return checkpoint("round_in_progress")
                raise
            if done is not None and not checkpoint_path.is_file():
                raise ValueError("concluded round lacks its portfolio input checkpoint")
            if done is None:
                if inspect:
                    return checkpoint(
                        "round_pending" if dest.exists() else "ready_to_replan"
                    )
                checkpoint("round_in_progress")
                dest.mkdir(mode=0o700, exist_ok=True)
                with locked(dest / "runner.lock", True):
                    frozen(dest / "contract.json", cfg)
                    frozen(checkpoint_path, previous)
                    runner(dest, cfg, rounds, max_rounds - number + 1).run()
                done = audit(dest)
                if done is None:
                    raise RuntimeError(
                        "additional round has no audited lead conclusion"
                    )
            rounds.append(done)
            checkpoint("round_concluded")
        return checkpoint(
            "achieved" if all(attained(rounds).values()) else "budget_exhausted"
        )

    if inspect:
        return drive()
    with locked(state / "portfolio.lock", True):
        return drive()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--initial-state",
        required=True,
        type=Path,
        help="concluded pilot private_mission ledger directory",
    )
    parser.add_argument(
        "--state",
        required=True,
        type=Path,
        help="separate private portfolio state directory",
    )
    parser.add_argument(
        "--routes",
        required=True,
        type=Path,
        help="operator-pinned v4 nodes and closed_nodes worker overrides",
    )
    parser.add_argument(
        "--max-rounds",
        type=int,
        choices=(1, 2),
        default=1,
        help="additional rounds, independent of pilot",
    )
    parser.add_argument(
        "--planner-research",
        action="store_true",
        help="create a distinct portfolio contract with up to three public reads per lead planning attempt",
    )
    parser.add_argument(
        "--source-first",
        action="store_true",
        help="let the lead discover requests from public records before choosing hypotheses",
    )
    parser.add_argument(
        "--prior-portfolio",
        type=Path,
        help="concluded portfolio supplying audited planning outcomes for source-first discovery",
    )
    parser.add_argument(
        "--issue-discovery",
        action="store_true",
        help="enable the v7 public issue discovery capabilities for source-first sessions",
    )
    parser.add_argument(
        "--inspect",
        action="store_true",
        help="audit and show remaining gates without dispatch or writes",
    )
    args = parser.parse_args()
    if args.source_first != bool(args.prior_portfolio):
        parser.error("--source-first and --prior-portfolio must be used together")
    os.umask(0o077)
    result = execute(
        args.initial_state,
        args.state,
        load(args.routes),
        args.max_rounds,
        planner_research=args.planner_research,
        source_first=args.prior_portfolio,
        issue_discovery=args.issue_discovery,
        inspect=args.inspect,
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
