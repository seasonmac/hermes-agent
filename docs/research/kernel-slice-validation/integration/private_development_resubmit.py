"""One preauthorized, charged resubmission of a verified output-truncated private build."""

import json
import re

from collab_runtime.kernel import _attempt
from collab_runtime.native_review import (
    _raw_source,
    _writable,
    run_admitted_development,
)
from collab_runtime.store import Rejected, canonical, digest, one, record
from private_mission_transport import (
    NativeTurnFailed,
    submission_receipt_digest,
    validate_receipt,
)


OPTION = "private_development_resubmit_v1"


def check_config(cfg):
    if OPTION in cfg and (
        cfg[OPTION] is not True
        or not (
            cfg.get("independent_browser_qa") is True
            or "peer_browser_revision_v1" in cfg
        )
    ):
        raise ValueError(
            "private_development_resubmit_v1 requires independent browser QA"
        )


def _route(run, claim, owner):
    route = run.closed_routes[owner]
    if run.recovery_routes:
        from private_proposal_recovery import select_route

        route, _ = select_route(
            run,
            claim.mission,
            claim.attempt_id,
            owner,
            "closed",
            route,
            run.recovery_closed_routes[owner],
            new_admission=False,
        )
    return route.config


def _proof(run, claim, receipt, owner):
    from private_mission import development_payload, packet_of

    packet = packet_of(claim)
    packet["payload"] = development_payload(claim.payload, run.config)
    validate_receipt(_route(run, claim, owner), packet, receipt)
    return length_receipt(receipt)


def length_receipt(receipt):
    turns = receipt.get("turns") or []
    wire = receipt.get("provider_requests") or []
    if not (
        receipt.get("status") == "failed"
        and NativeTurnFailed(receipt).native_id
        and receipt.get("native_completed") is False
        and not receipt.get("final_response")
        and len(turns) == len(wire)
        and turns
        and not turns[-1].get("response")
        and turns[-1].get("native_completed") is False
        and turns[-1].get("native_exit_reason") == receipt.get("native_exit_reason")
        and receipt["native_exit_reason"]
        in ("provider_output_limit", "interrupted_during_api_call")
        and wire[-1].get("round") == len(turns)
        and wire[-1].get("http_status") == 200
        and wire[-1].get("finish_reason") == "length"
        and isinstance(wire[-1].get("provider_response_id"), str)
        and wire[-1]["provider_response_id"].strip()
        and re.fullmatch(r"[0-9a-f]{64}", wire[-1].get("visible_sha256") or "")
    ):
        return None
    return dict(
        kind="provider_output_limit",
        original_attempt=receipt["attempt"],
        receipt_sha256=submission_receipt_digest(receipt),
        native_id=receipt["native_id"],
    )


def preserve_receipt(run, claim, receipt, owner, path):
    """Seal the first query observation before the kernel marks the build failed."""
    cause = _proof(run, claim, receipt, owner)
    with run.kernel.store.transaction() as db:
        old = _pinned(db, claim.mission, claim.attempt_id)
        if old is None and cause is None:
            return False
        if old is None:
            record(
                db,
                claim.mission,
                "development_length_observed",
                claim.attempt_id,
                **cause,
            )
        elif old != cause:
            raise ValueError("original length receipt changed")
        if path.exists():
            if (
                submission_receipt_digest(json.loads(path.read_bytes()))
                != cause["receipt_sha256"]
            ):
                raise ValueError("first output-limited receipt changed")
            return True
        return False


def _pinned(db, mission, aid):
    row = db.execute(
        "SELECT details FROM journal WHERE mission=? AND subject=? AND event='development_length_observed'",
        (mission, aid),
    ).fetchone()
    return json.loads(row[0]) if row else None


def resubmit(run, mission, decision, build, owner, adapter):
    aid = build["attempt_id"]
    claim = run.kernel.attempt(aid)
    receipt = json.loads(
        (run.state / "receipts" / (digest(aid) + ".json")).read_bytes()
    )
    cause = _proof(run, claim, receipt, owner)
    with run.kernel.store.transaction() as db:
        pinned = _pinned(db, mission, aid)
        if pinned != cause:
            raise ValueError("original length evidence mismatch")
        if cause is None:
            return None
        frozen = json.loads((run.state / "contract.json").read_bytes())
        if frozen != run.config or frozen.get(OPTION) is not True:
            raise Rejected("resubmission_not_authorized")
        check_config(frozen)
        authority = _writable(db, mission)
        row = one(
            db,
            """SELECT a.*,s.result,s.result_attempt,b.agent,b.harness,d.body,r.packet
            FROM native_review_starts origin JOIN attempts a ON a.id=origin.attempt
            JOIN steps s ON s.mission=a.mission AND s.id=a.step
            JOIN bindings b ON b.id=a.binding JOIN native_review_decisions d ON d.decision_id=origin.decision_id
            JOIN native_review_revisions r ON r.revision=d.revision
            WHERE origin.mission=? AND origin.decision_id=? AND a.id=?""",
            (mission, decision, aid),
        )
        proposal = json.loads(row["packet"])
        latest = one(
            db,
            "SELECT revision FROM native_review_revisions WHERE mission=? ORDER BY version DESC LIMIT 1",
            (mission,),
        )[0]
        if (
            proposal["revision"] != latest
            or json.loads(row["body"])["verdict"] != "PASS"
            or row["state"] != "failed"
            or row["disposed"]
            or row["cancel_requested"]
            or row["result"] is not None
            or row["result_attempt"] is not None
            or row["agent"] != owner
            or row["harness"] != "reviewed-local"
            or row["native_id"] != cause["native_id"]
            or row["terminal_fingerprint"] != digest(["failed", None, None])
            or db.execute(
                "SELECT 1 FROM release_candidates WHERE attempt=?", (aid,)
            ).fetchone()
            or (run.state / "artifacts" / digest(aid) / "index.html").exists()
        ):
            raise Rejected("verified_artifactless_length_required")
        for source in proposal["sources"]:
            _raw_source(db, source)
        successor = "resubmit:" + digest([mission, decision, aid, cause])
        old = db.execute(
            "SELECT a.*,r.cause FROM native_review_repairs r JOIN attempts a ON a.id=r.attempt WHERE r.mission=?",
            (mission,),
        ).fetchone()
        if old:
            if old["id"] != successor or json.loads(old["cause"]) != cause:
                raise Rejected("resubmission_conflict")
            attempt = _attempt(old)
        else:
            run.kernel._add_step(
                db,
                mission,
                successor,
                owner,
                authority["collaboration_version"],
                development=True,
            )
            attempt = run.kernel._admit(
                db,
                mission,
                successor,
                successor,
                claim.binding,
                {
                    "decision_id": decision,
                    "revision": latest,
                    "sources": proposal["sources"],
                    "work_item": proposal["proposal"]["work_item"],
                    "resubmission": cause,
                },
                reserve=1,
                reviewed_development=True,
            )
            db.execute(
                "INSERT INTO native_review_repairs VALUES(?,?,?,?,?)",
                (mission, decision, aid, successor, canonical(cause)),
            )
            record(
                db,
                mission,
                "development_resubmission_admitted",
                successor,
                **cause,
                decision_id=decision,
            )
    revised = run_admitted_development(run.kernel, attempt, adapter)
    return revised, cause


def decline(run, build, owner):
    from private_mission import development_payload, goal_result, packet_of

    aid = build["attempt_id"]
    receipt = json.loads(
        (run.state / "receipts" / (digest(aid) + ".json")).read_bytes()
    )
    if receipt["status"] != "completed":
        return None
    claim = run.kernel.attempt(aid)
    packet = packet_of(claim)
    packet["payload"] = development_payload(claim.payload, run.config)
    validate_receipt(_route(run, claim, owner), packet, receipt)
    if claim.native_id != receipt["native_id"]:
        raise ValueError("resubmission native author mismatch")
    result = goal_result({**receipt, "wire_format": "json-or-single-fence"}, "hermes")
    reason = result.get("stop_reason")
    if set(result) == {"stop_reason"} and isinstance(reason, str) and reason.strip():
        return reason
    return None


def verify_return(state, db, mission, result):
    cause = result["resubmission"]
    original = result["prior_development"]["build_attempt"]
    repair = one(
        db,
        """SELECT r.original_attempt,r.cause,a.id,a.binding,a.payload FROM native_review_repairs r
                        JOIN attempts a ON a.id=r.attempt WHERE r.mission=?""",
        (mission,),
    )
    source = one(
        db,
        "SELECT state,binding,native_id FROM attempts WHERE mission=? AND id=?",
        (mission, original),
    )
    first = json.loads((state / "receipts" / (digest(original) + ".json")).read_bytes())
    if (
        source["state"] != "failed"
        or source["native_id"] != first.get("native_id")
        or source["binding"] != repair["binding"]
        or result["build_attempt"] != repair["id"]
        or original != repair["original_attempt"]
        or cause != _pinned(db, mission, original)
        or cause != json.loads(repair["cause"])
        or cause != json.loads(repair["payload"])["resubmission"]
        or cause["receipt_sha256"] != submission_receipt_digest(first)
        or result["prior_development"]["release_blocked"] != "development_failed"
    ):
        raise ValueError("resubmission return differs from sealed original failure")
