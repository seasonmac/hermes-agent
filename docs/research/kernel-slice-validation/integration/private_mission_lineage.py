"""Bind model-selected child missions and their returned evidence to one native parent plan."""

import json

from private_attempt_budget import child_result as exhausted_child
from private_proposal_recovery import SCHEMA as PROPOSAL_REVISION_SCHEMA
from collab_runtime.native_review import _terminal
from collab_runtime.store import Rejected, canonical, digest, one, record


SUMMARY = """Summarize the completed child assignments to the original mission lead. Use their recorded
evidence, decisions, development counts and browser results. Distinguish private candidate acceptance from
public release. Child outcomes are final for this observation. Return only {"summary":"..."} in the mission
goal's language. No new assignments, approvals, external actions or changes to child records."""

SCHEMA = (
    PROPOSAL_REVISION_SCHEMA,
    """CREATE TABLE IF NOT EXISTS private_parent_plans (
        parent TEXT PRIMARY KEY REFERENCES missions(id), attempt TEXT UNIQUE NOT NULL REFERENCES attempts(id),
        plan_hash TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS private_child_assignments (
        parent TEXT NOT NULL REFERENCES private_parent_plans(parent), ordinal INTEGER NOT NULL,
        child TEXT UNIQUE NOT NULL REFERENCES missions(id), assignment TEXT NOT NULL,
        result TEXT, evidence TEXT, PRIMARY KEY(parent,ordinal))""",
    """CREATE TABLE IF NOT EXISTS private_parent_summaries (
        parent TEXT PRIMARY KEY REFERENCES private_parent_plans(parent), attempt TEXT UNIQUE NOT NULL REFERENCES attempts(id),
        receipt TEXT NOT NULL)""",
)


def _plan(db, parent, plan_attempt, lead, goal):
    identity, result, payload = _terminal(db, parent, plan_attempt)
    step = one(db, "SELECT step FROM attempts WHERE id=?", (plan_attempt,))[0]
    if step == "plan-revision":
        previous = "turn:" + digest([parent, "plan"])
        admission = one(db, "SELECT details FROM journal WHERE mission=? AND subject=? AND event='plan_format_revision_authorized'",
                        (parent, previous))
        details = json.loads(admission["details"])
        failed = db.execute("SELECT 1 FROM attempts a JOIN bindings b ON b.id=a.binding WHERE "
                            "a.id=? AND a.step='plan' AND a.mission=? AND a.state='failed' AND b.agent=?",
                            (previous, parent, lead)).fetchone()
        if (not failed or payload.get("revision_of") != previous or details.get("owner") != lead or
                details.get("input_sha256") != digest({k:v for k,v in payload.items() if k not in ("messages","retry_of")})):
            raise Rejected("parent_planning_source_mismatch")
    if step == "plan-owner-revision":
        from private_plan_owner_repair import STEP, attempt_id, correction_error, verify_binding
        if plan_attempt != attempt_id(parent, STEP) or identity["node"] != lead:
            raise Rejected("plan_owner_revision_source_mismatch")
        original, peer = verify_binding(db, parent, lead, goal, payload)
        if correction_error(result, original, peer):
            raise Rejected("plan_owner_revision_invalid")
    if step not in ("plan","plan-revision","plan-owner-revision") or identity["agent"] != lead or payload.get("goal") != goal:
        raise Rejected("parent_planning_source_mismatch")
    if step == "plan" and payload.get("group_plan_owner_repair_v1") is True:
        from private_plan_owner_repair import ownerless
        if ownerless(result):
            raise Rejected("plan_owner_missing")
    if payload.get("source_first"):
        from private_source_first import distinct_investigators
        if not distinct_investigators(result.get("assignments")):
            raise Rejected("distinct_investigators_required")
    if payload.get("reassessment_origin"):
        assignments = result["assignments"]
        if len(assignments) > 1:
            raise Rejected("one_fixed_sample_candidate_only")
        if assignments and assignments[0]["owner"] == lead:
            raise Rejected("fixed_sample_peer_required")
    if "investigating_peer" in payload:
        assignments = result.get("assignments")
        peer = {"mac": "ubuntu", "ubuntu": "mac"}.get(lead)
        if (payload["investigating_peer"] != peer or not isinstance(assignments, list)
                or len(assignments) > 1 or any(a.get("owner") != peer for a in assignments)):
            raise Rejected("one_independent_peer_required")
    return result


def _check_delegation(db, row):
    # Also validates pre-lineage child projects when attaching an older ledger.
    proposal = db.execute(
        """SELECT a.id, b.agent, a.payload FROM attempts a JOIN bindings b ON b.id=a.binding
                             WHERE a.mission=? AND a.step='proposal'""",
        (row["child"],),
    ).fetchall()
    assignment = json.loads(row["assignment"])
    if (
        len(proposal) != 1
        or proposal[0]["agent"] != assignment["owner"]
        or (
            json.loads(proposal[0]["payload"]).get("objective")
            != assignment["objective"]
        )
    ):
        raise Rejected("child_proposal_source_mismatch")
    previous = proposal[0]["id"]
    link = db.execute("SELECT * FROM private_proposal_revisions WHERE mission=?", (row["child"],)).fetchone()
    revised = db.execute("""SELECT a.id,a.payload,b.agent FROM attempts a JOIN bindings b ON b.id=a.binding
                         WHERE a.mission=? AND a.step='proposal-revision'""", (row["child"],)).fetchall()
    if not link and not revised:
        return previous
    if not link or len(revised) != 1 or link["previous"] != previous or link["successor"] != revised[0]["id"]:
        raise Rejected("child_proposal_revision_mismatch")
    values = json.loads(revised[0]["payload"])
    inputs = {k:v for k,v in values.items() if k not in {"messages","retry_of"}}
    if (revised[0]["agent"] != assignment["owner"] or values.get("objective") != assignment["objective"]
            or values.get("revision_of") != previous or digest(inputs) != link["inputs_hash"]):
        raise Rejected("child_proposal_revision_mismatch")
    if link["reason"] == "missing_proposer_captures":
        status = one(db, "SELECT state FROM attempts WHERE id=?", (link["successor"],))[0]
        if status == "failed":
            from private_proposer_recheck import blocked_result
            blocked_result(db, row["child"])
            return previous
        if values.get("group_evidence_handoff_v1") is True:
            _, answer, _ = _terminal(db, row["child"], link["successor"])
            if not (set(answer) == {"stop_reason"} and isinstance(answer["stop_reason"], str) and answer["stop_reason"].strip()):
                return previous
    return link["successor"]


class MissionLineage:
    def __init__(self, kernel):
        self.kernel = kernel
        with kernel.store.transaction() as db:
            for statement in SCHEMA:
                db.execute(statement)

    def original(self, parent, lead, goal):
        with self.kernel.store.transaction(write=False) as db:
            row = db.execute(
                """SELECT a.id FROM attempts a JOIN steps s
                ON s.mission=a.mission AND s.id=a.step AND s.result_attempt=a.id
                WHERE a.mission=? AND a.step IN ('plan','plan-revision','plan-owner-revision') AND a.state='completed'
                ORDER BY (a.step='plan-owner-revision') DESC""",
                (parent,),
            ).fetchone()
            return (row[0], _plan(db, parent, row[0], lead, goal)) if row else None

    def assign(self, parent, plan_attempt, lead, goal):
        with self.kernel.store.transaction() as db:
            plan = _plan(db, parent, plan_attempt, lead, goal)
            contract = one(
                db, "SELECT budget,members FROM missions WHERE id=?", (parent,)
            )
            members = json.loads(contract["members"])
            assignments = plan.get("assignments")
            if (
                not isinstance(assignments, list)
                or len(assignments) > 2
                or any(
                    not isinstance(a, dict)
                    or a.get("owner") not in members
                    or not isinstance(a.get("objective"), str)
                    or not a["objective"].strip()
                    for a in assignments
                )
            ):
                raise Rejected("invalid_native_assignments")
            old = db.execute(
                "SELECT attempt,plan_hash FROM private_parent_plans WHERE parent=?",
                (parent,),
            ).fetchone()
            if old:
                if tuple(old) != (plan_attempt, digest(plan)):
                    raise Rejected("parent_plan_conflict")
                return
            db.execute(
                "INSERT INTO private_parent_plans VALUES(?,?,?)",
                (parent, plan_attempt, digest(plan)),
            )
            for ordinal, assignment in enumerate(assignments, 1):
                child = parent + "." + str(ordinal)
                existed = db.execute(
                    "SELECT seq FROM journal WHERE mission=? AND event='mission_created'",
                    (child,),
                ).fetchone()
                if (
                    existed
                    and existed[0]
                    <= one(
                        db,
                        "SELECT seq FROM journal WHERE mission=? AND event='terminal' AND subject=?",
                        (parent, plan_attempt),
                    )[0]
                ):
                    raise Rejected("child_predates_plan")
                self.kernel._bootstrap(
                    db, child, "pair:" + digest(child), members, contract["budget"]
                )
                db.execute(
                    "INSERT INTO private_child_assignments(parent,ordinal,child,assignment) VALUES(?,?,?,?)",
                    (parent, ordinal, child, canonical(assignment)),
                )
                if existed:
                    row = one(
                        db,
                        "SELECT * FROM private_child_assignments WHERE child=?",
                        (child,),
                    )
                    # Prior-only step creation is recoverable if no native child work has happened.
                    if db.execute(
                        "SELECT 1 FROM attempts WHERE mission=?", (child,)
                    ).fetchone():
                        _check_delegation(db, row)
                record(
                    db,
                    parent,
                    "child_assigned",
                    child,
                    ordinal=ordinal,
                    plan_attempt=plan_attempt,
                    assignment=assignment,
                )
                record(
                    db,
                    child,
                    "parent_assignment_received",
                    parent,
                    ordinal=ordinal,
                    plan_attempt=plan_attempt,
                )

    def children(self, parent):
        with self.kernel.store.transaction(write=False) as db:
            return [
                dict(
                    child=r["child"],
                    assignment=json.loads(r["assignment"]),
                    result=json.loads(r["result"]) if r["result"] else None,
                )
                for r in db.execute(
                    "SELECT * FROM private_child_assignments WHERE parent=? ORDER BY ordinal",
                    (parent,),
                )
            ]

    def observe_error(self, parent, child, error):
        with self.kernel.store.transaction() as db:
            one(
                db,
                "SELECT 1 FROM private_child_assignments WHERE parent=? AND child=?",
                (parent, child),
            )
            record(
                db,
                parent,
                "child_unresolved",
                child,
                error=type(error).__name__,
                reason=str(error)[:500],
            )

    def returned(self, parent, child, result):
        with self.kernel.store.transaction() as db:
            row = one(
                db,
                "SELECT * FROM private_child_assignments WHERE parent=? AND child=?",
                (parent, child),
            )
            if result.get("mission") != child or "error" in result:
                raise Rejected("unfinished_child")
            if row["result"]:
                if json.loads(row["result"]) != result:
                    raise Rejected("child_result_conflict")
                return
            proposal_attempt = _check_delegation(db, row)
            from private_proposer_recheck import terminal_proposal
            _, proposal, _ = terminal_proposal(db, child, proposal_attempt)
            pending = db.execute(
                """SELECT id FROM attempts WHERE mission=? AND disposed=0
                          AND state IN ('pending','claimed','running','unknown')""", (child,)
            ).fetchall()
            if pending:
                from private_empty_review_retry import STEP, blocked_result
                # The grant may close while a single read-only review's delivery remains uncertain.
                if (result.get("release_blocked") != "independent_review_unavailable"
                        or [r[0] for r in pending] != ["turn:" + digest([child, STEP])]
                        or result.get("review_failure", {}).get("reason") != "retry_unconfirmed"
                        or result != blocked_result(db, child)):
                    raise Rejected("unfinished_child")
            # Claims shown to the lead are anchored to the child ledger, never to observation.json.
            count = one(
                db,
                "SELECT count(*) FROM native_development_attempts WHERE mission=?",
                (child,),
            )[0]
            decision = db.execute(
                """SELECT d.body FROM native_review_decisions d JOIN native_review_revisions r
                                     ON r.revision=d.revision WHERE d.mission=? AND r.version=(
                                     SELECT max(version) FROM native_review_revisions WHERE mission=d.mission)""",
                (child,),
            ).fetchone()
            budget_stop = result.get("release_blocked") == "budget_exhausted"
            if budget_stop and result != exhausted_child(db, child):
                raise Rejected("child_budget_exit_mismatch")
            coverage_stop = result.get("release_blocked") == "unverified_development_conditions" and decision is None
            if coverage_stop:
                from private_acceptance_coverage import blocked_admission
                if result != blocked_admission(db, child, result["revision"]):
                    raise Rejected("child_admission_coverage_mismatch")
            file_stop = result.get("release_blocked") == "private_file_cases_unverified" and decision is None
            if file_stop:
                from private_file_acceptance import blocked_cases
                if result != blocked_cases(db, child, result["revision"]):
                    raise Rejected("child_file_case_stop_mismatch")
            novelty_stop = result.get("release_blocked") == "unverified_new_opportunity" and decision is None
            if novelty_stop:
                from private_group_rounds import blocked_novelty
                if result != blocked_novelty(db, child, result["revision"]):
                    raise Rejected("child_novelty_result_mismatch")
            recheck_stop = result.get("release_blocked") == "unverified_proposer_sources" and decision is None
            if recheck_stop:
                from private_proposer_recheck import blocked_result
                if result != blocked_result(db, child):
                    raise Rejected("child_source_recheck_mismatch")
            review_stop = result.get("release_blocked") == "independent_review_unavailable"
            if review_stop:
                from private_empty_review_retry import blocked_result
                if result != blocked_result(db, child):
                    raise Rejected("child_review_failure_mismatch")
            if decision is None and not proposal.get("stop_reason") and not any((
                budget_stop, coverage_stop, file_stop, novelty_stop, recheck_stop, review_stop
            )):
                raise Rejected("unfinished_child")
            acceptance = db.execute(
                """SELECT a.decision FROM release_acceptance a JOIN release_candidates c
                                       ON c.sha256=a.candidate WHERE c.mission=? AND c.attempt=?""",
                (child, result.get("build_attempt")),
            ).fetchone()
            if (
                result.get("development_starts") != count
                or result.get("decision")
                != (json.loads(decision[0]) if decision else None)
                or result.get("release_acceptance")
                != (json.loads(acceptance[0]) if acceptance else None)
                or result.get("archive_reason") != proposal.get("stop_reason")
            ):
                raise Rejected("child_evidence_mismatch")
            evidence = {
                k: result[k]
                for k in (
                    "mission",
                    "archive_reason",
                    "proposal",
                    "criteria",
                    "revision",
                    "decision",
                    "development_starts",
                    "build_attempt",
                    "build_state",
                    "release_blocked",
                    "attempt_budget",
                    "recheck_attempt",
                    "recheck_receipt_sha256",
                    "reason",
                    "raw_review",
                    "review_failure",
                    "file_case_failure",
                    "admission_coverage",
                    "repair_blocked",
                    "release_acceptance",
                    "external",
                )
                if k in result
            }
            evidence.update(
                proposal_attempt=proposal_attempt,
                assignment=json.loads(row["assignment"]),
                result_sha256=digest(result),
            )
            if "resubmission" in result:
                from private_development_resubmit import _pinned
                orig = result["prior_development"]["build_attempt"]
                repair = one(db, "SELECT original_attempt,attempt,cause FROM native_review_repairs WHERE mission=?", (child,))
                if (orig != repair["original_attempt"] or repair["attempt"] != result["build_attempt"]
                        or result["resubmission"] != json.loads(repair["cause"]) or result["resubmission"] != _pinned(db,child,orig)):
                    raise Rejected("child_resubmission_mismatch")
                evidence["initial_development"] = result["resubmission"]
            elif "prior_development" in result:
                previous = result["prior_development"]
                evidence["initial_development"] = {
                    "attempt": previous["build_attempt"],
                    "candidate_sha256": previous["candidate"]["sha256"],
                    "browser_status": previous["smoke"]["status"],
                    "browser_receipt": previous["smoke"]["receipt_sha256"],
                    "release_acceptance": previous.get("release_acceptance"),
                }
            if "candidate" in result:
                evidence["candidate_sha256"] = result["candidate"]["sha256"]
            if "smoke" in result:
                proof = result["smoke"]
                evidence["browser"] = {
                    k: proof[k]
                    for k in (
                        "status",
                        "receipt_sha256",
                        "artifact_sha256",
                        "plan_sha256",
                    )
                }
            db.execute(
                "UPDATE private_child_assignments SET result=?,evidence=? WHERE child=?",
                (canonical(result), canonical(evidence), child),
            )
            record(
                db,
                parent,
                "child_returned",
                child,
                proposal_attempt=proposal_attempt,
                result_sha256=digest(result),
            )
            record(
                db,
                child,
                "result_returned_to_parent",
                parent,
                result_sha256=digest(result),
            )

    def summary_input(self, parent, lead, goal):
        with self.kernel.store.transaction(write=False) as db:
            plan_attempt = one(
                db, "SELECT attempt FROM private_parent_plans WHERE parent=?", (parent,)
            )[0]
            rows = db.execute(
                "SELECT evidence FROM private_child_assignments WHERE parent=? ORDER BY ordinal",
                (parent,),
            ).fetchall()
            if any(not row[0] for row in rows):
                raise Rejected("children_unresolved")
            return dict(
                goal=goal,
                plan_attempt=plan_attempt,
                plan=_plan(db, parent, plan_attempt, lead, goal),
                children=[json.loads(row[0]) for row in rows],
                response_contract=SUMMARY,
            )

    def concluded(self, parent, lead, payload):
        with self.kernel.store.transaction() as db:
            row = db.execute(
                """SELECT a.id,a.step,a.payload_hash FROM attempts a JOIN steps s
                             ON s.mission=a.mission AND s.id=a.step AND s.result_attempt=a.id
                             WHERE a.mission=? AND a.step IN ('summary','summary-revision') AND a.state='completed'""",
                (parent,),
            ).fetchone()
            if not row:
                return None
            identity, native, actual = _terminal(db, parent, row["id"])
            expected=payload
            if row["step"]=="summary-revision":
                from private_source_first import summary_repair
                aid="turn:"+digest([parent,"summary"])
                reason=json.loads(one(db,"""SELECT j.details FROM journal j JOIN attempts a ON a.id=j.subject
                                      WHERE j.mission=? AND j.subject=? AND j.event='summary_repair_authorized'
                                      AND a.step='summary' AND a.state='failed'""",(parent,aid))[0])
                if reason["owner"]!=lead:
                    raise Rejected("summary_input_mismatch")
                expected=summary_repair(payload,aid,reason["failed_receipt_sha256"])
            if (
                identity["agent"] != lead
                or {
                    k: v for k, v in actual.items() if k not in ("messages", "retry_of")
                }
                != expected
            ):
                raise Rejected("summary_input_mismatch")
            if (
                not isinstance(native.get("summary"), str)
                or not native["summary"].strip()
            ):
                raise Rejected("invalid_native_summary")
            receipt = dict(
                attempt=row["id"],
                native_id=identity["native_id"],
                lead=lead,
                plan_attempt=payload["plan_attempt"],
                input_hash=row["payload_hash"],
                summary=native["summary"],
            )
            if "ledger_facts" in payload:
                from private_ledger_summary import describe
                receipt.update(summary=describe(payload["ledger_facts"]), ledger_facts=payload["ledger_facts"],
                               native_summary_sha256=digest(native["summary"]))
            old = db.execute(
                "SELECT receipt FROM private_parent_summaries WHERE parent=?", (parent,)
            ).fetchone()
            if old and json.loads(old[0]) != receipt:
                raise Rejected("summary_receipt_conflict")
            if not old:
                db.execute(
                    "INSERT INTO private_parent_summaries VALUES(?,?,?)",
                    (parent, row["id"], canonical(receipt)),
                )
                record(
                    db,
                    parent,
                    "children_summarized",
                    row["id"],
                    plan_attempt=payload["plan_attempt"],
                    input_hash=row["payload_hash"],
                    children=[c["mission"] for c in payload["children"]],
                )
            return receipt
