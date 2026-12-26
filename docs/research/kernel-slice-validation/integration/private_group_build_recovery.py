"""New independent admission for a previous approved private build with a verified output-limit exit."""

import json

from collab_runtime.store import digest
from private_acceptance_coverage import assess_admission
from private_development_resubmit import length_receipt
from private_mission_transport import validate_receipt


OPTION = "group_development_recovery_v1"


def enabled(config):
    if OPTION not in config:
        return False
    if (
        config[OPTION] is not True
        or "previous_group_ref" not in config
        or config.get("private_acceptance_coverage_v1") is not True
    ):
        raise ValueError(
            "group_development_recovery_v1 requires previous_group_ref and private acceptance coverage"
        )
    return True


def old_failure(db, folder, result):
    from private_mission import development_payload

    decision = result.get("decision") or {}
    if (
        decision.get("verdict") != "PASS"
        or result.get("release_blocked") != "development_failed"
        or result.get("build_state") != "failed"
        or not result.get("build_attempt")
    ):
        return None
    mid, aid = result["mission"], result["build_attempt"]
    rows = db.execute(
        """SELECT a.*, b.agent, s.result, s.result_attempt, n.decision_id, d.body
        FROM native_development_attempts n JOIN attempts a ON a.id=n.attempt JOIN bindings b ON b.id=a.binding
        JOIN steps s ON s.mission=a.mission AND s.id=a.step JOIN native_review_decisions d ON n.decision_id=d.decision_id
        WHERE n.mission=?""",
        (mid,),
    ).fetchall()
    if (
        not rows
        or len(rows) != result["development_starts"]
        or aid not in {r["id"] for r in rows}
    ):
        raise ValueError("previous development count or terminal attempt changed")
    if db.execute(
        "SELECT 1 FROM release_candidates WHERE mission=?", (mid,)
    ).fetchone():
        return None
    cfg = json.loads((folder / "contract.json").read_bytes())
    failed = []
    for row in rows:
        attempt = row["id"]
        if (
            row["state"] != "failed"
            or row["disposed"]
            or row["cancel_requested"]
            or row["result"] is not None
            or row["result_attempt"] is not None
            or row["terminal_fingerprint"] != digest(["failed", None, None])
            or json.loads(row["body"]) != decision
            or (folder / "artifacts" / digest(attempt)).exists()
        ):
            return None
        receipt = json.loads(
            (folder / "receipts" / (digest(attempt) + ".json")).read_bytes()
        )
        node = row["agent"]
        route = {**cfg["nodes"][node], **cfg.get("closed_nodes", {}).get(node, {})}
        packet = dict(
            mission=mid,
            attempt=attempt,
            binding=row["binding"],
            payload=development_payload(json.loads(row["payload"]), cfg),
        )
        validate_receipt(route, packet, receipt)
        proof = length_receipt(receipt)
        if not proof or row["native_id"] != proof["native_id"]:
            return None
        failed.append(proof)
    return dict(
        build_attempt=aid,
        receipt_sha256=next(
            r["receipt_sha256"] for r in failed if r["original_attempt"] == aid
        ),
        decision_id=decision["decision_id"],
        previous_failed_attempts=failed,
    )


def recoverable(context):
    return any(
        c.get("development_recovery")
        for r in context["previous_rounds"]
        for c in r["proposals"]
    )


def prompt():
    return (
        " A previous proposal with development_recovery has a formal PASS but its private build stopped at the "
        "provider output limit without an artifact. You may resume this same version, investigate another need or stop. "
        "For resumption, copy its work_item exactly; for historical string acceptance conditions only, preserve each "
        "original string verbatim as condition, in its original order, and add executable literal input/inputs and expected. "
        "The original scope and all other fields must match. Re-cite the original public record. An independent reviewer "
        "choosing PASS must use novelty=resume_development, exact prior_revision, difference explaining why resumption is "
        "justified, evidence_sha256=[], and executable literal coverage of every condition. This is recovery of an earlier "
        "approved work item, not a new market finding. One eligible resumption per prior revision per new group."
    )


def verify(context, packet, vote, current_records):
    prior = [
        c
        for r in context["previous_rounds"]
        for c in r["proposals"]
        if c.get("revision")
        and c["revision"] == vote.get("prior_revision")
        and c.get("development_recovery")
    ]
    if (
        len(prior) != 1
        or prior[0].get("verdict") != "PASS"
        or not isinstance(vote.get("difference"), str)
        or not vote["difference"].strip()
    ):
        raise ValueError(
            "development resumption requires a verified previous approved artifactless length exit"
        )
    old = prior[0]
    if any(
        old["revision"] in r.get("resumed_development", [])
        for r in context["previous_rounds"]
    ):
        raise ValueError("previous development already resumed in this group")
    source_set = {(s["url"], s["sha256"]) for s in packet["sources"]}
    if not any(
        (s["url"], s["sha256"]) in source_set
        or (
            s.get("public_record_sha256")
            and (current_records or {}).get(s["url"]) == s["public_record_sha256"]
        )
        for s in old["sources"]
    ):
        raise ValueError(
            "development resumption lacks the verified original public record"
        )
    work = packet["proposal"]["work_item"]
    conditions = work.get("acceptance_conditions")
    old_conditions = old["work_item"].get("acceptance_conditions")
    if (
        not isinstance(conditions, list)
        or not isinstance(old_conditions, list)
        or len(conditions) != len(old_conditions)
    ):
        raise ValueError("resumption changed the previous approved work or conditions")
    reconstructed = []
    for old_condition, condition in zip(old_conditions, conditions):
        if isinstance(old_condition, str) and isinstance(condition, dict):
            reconstructed.append(condition.get("condition"))
        else:
            reconstructed.append(condition)
    if dict(work, acceptance_conditions=reconstructed) != old["work_item"]:
        raise ValueError("resumption changed the previous approved work or conditions")
    if assess_admission(
        work, vote, literal_examples=True, text_alias=True, ordered_inputs=True
    )["missing"]:
        raise ValueError(
            "development resumption needs complete independent executable coverage"
        )
    return old


def record_resume(db, history, revision, mission, attempt, vote):
    old = next(
        c
        for r in history["previous_rounds"]
        for c in r["proposals"]
        if c.get("revision") == vote["prior_revision"]
    )
    evidence = old["development_recovery"]
    db.execute("""CREATE TABLE IF NOT EXISTS private_group_build_resumes(
        previous_revision TEXT PRIMARY KEY, revision TEXT UNIQUE NOT NULL REFERENCES native_review_revisions(revision),
        previous_group TEXT NOT NULL, old_decision TEXT NOT NULL, failed_attempt TEXT NOT NULL, failed_receipt TEXT NOT NULL,
        mission TEXT NOT NULL, review_attempt TEXT NOT NULL REFERENCES attempts(id))""")
    values = (
        old["revision"],
        revision,
        history["previous_group"]["conclusion_sha256"],
        evidence["decision_id"],
        evidence["build_attempt"],
        evidence["receipt_sha256"],
        mission,
        attempt,
    )
    db.execute(
        "INSERT OR IGNORE INTO private_group_build_resumes VALUES(?,?,?,?,?,?,?,?)",
        values,
    )
    row = db.execute(
        "SELECT * FROM private_group_build_resumes WHERE previous_revision=?",
        (old["revision"],),
    ).fetchone()
    if tuple(row) != values:
        raise ValueError("conflicting prior development resumption")


def registered(db):
    if not db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='private_group_build_resumes'"
    ).fetchone():
        return []
    return [
        dict(row)
        for row in db.execute(
            "SELECT * FROM private_group_build_resumes ORDER BY previous_revision"
        )
    ]


def earlier_resumes(folders):
    from contextlib import closing
    from private_group_reference import source_db

    resumed = []
    for state in folders:
        with closing(source_db(state)) as db:
            resumed.extend(r["previous_revision"] for r in registered(db))
    return resumed


def audit_resumes(db):
    from collab_runtime.native_review import _terminal
    from private_group_rounds import native_novelty

    recorded = registered(db)
    expected = []
    if db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='private_novelty_checks'"
    ).fetchone():
        for r in db.execute(
            "SELECT mission,revision,attempt FROM private_novelty_checks WHERE outcome='verified'"
        ):
            mission, revision, attempt = r
            _, vote, payload = _terminal(db, mission, attempt)
            if (
                vote.get("verdict") != "PASS"
                or vote.get("novelty") != "resume_development"
            ):
                continue
            if native_novelty(db, mission, revision, attempt) is not None:
                raise ValueError(
                    "previous development resumption differs from independent review"
                )
            h = payload["group_opportunity_history"]
            old = next(
                c
                for prev in h["previous_rounds"]
                for c in prev["proposals"]
                if c.get("revision") == vote["prior_revision"]
            )
            pin = old["development_recovery"]
            expected.append(
                dict(
                    previous_revision=old["revision"],
                    revision=revision,
                    previous_group=h["previous_group"]["conclusion_sha256"],
                    old_decision=pin["decision_id"],
                    failed_attempt=pin["build_attempt"],
                    failed_receipt=pin["receipt_sha256"],
                    mission=mission,
                    review_attempt=attempt,
                )
            )
    if sorted(expected, key=lambda r: r["previous_revision"]) != recorded:
        raise ValueError("previous development lineage differs from native evidence")
    return recorded
