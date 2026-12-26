"""Dispatch a preauthorized two-turn QA review when the original oracle contradicts the frozen work item."""

import base64
from contextlib import closing
import json
from pathlib import Path
import sqlite3

from collab_runtime.native_review import _terminal
from collab_runtime.store import digest, record
from private_correction_archive import audit
from private_peer_expectation import LATIN, verify_edits
from private_peer_preflight import inspect_origin, run_preflight


def _blocked(reason):
    return {"status": "blocked", "reason": reason}


def _grant_event(db, mission):
    return db.execute(
        "SELECT seq,details FROM journal WHERE mission=? AND event='correction_qa_preauthorized'",
        (mission,),
    ).fetchone()


def seal_grant(run, mission):
    """Only a contract already present before the first native admission can fund this successor."""
    with run.kernel.store.transaction() as db:
        old = _grant_event(db, mission)
        if old:
            if json.loads(old["details"])["contract_sha256"] != digest(run.config):
                raise ValueError("parent QA authority changed")
            return
        if not db.execute(
            "SELECT 1 FROM attempts WHERE mission=?", (mission,)
        ).fetchone():
            record(
                db,
                mission,
                "correction_qa_preauthorized",
                mission,
                contract_sha256=digest(run.config),
                live_state=str(run.state.resolve()),
            )


def _authorized_source(state, config):
    with closing(
        sqlite3.connect((state / "mission.sqlite").as_uri() + "?mode=ro", uri=True)
    ) as db:
        db.row_factory = sqlite3.Row
        grant = _grant_event(db, config["mission"])
        first = db.execute(
            "SELECT min(seq) FROM journal WHERE mission=? AND event='attempt_registered'",
            (config["mission"],),
        ).fetchone()[0]
        if not grant or not first or grant["seq"] >= first:
            return None
        details = json.loads(grant["details"])
        if details["contract_sha256"] != digest(config):
            return None
        return Path(details["live_state"]).resolve()


def _current_peer(state, mission, result):
    """An unfinished or newer development attempt supersedes even a previously valid package."""
    with closing(
        sqlite3.connect((state / "mission.sqlite").as_uri() + "?mode=ro", uri=True)
    ) as db:
        db.row_factory = sqlite3.Row
        current = db.execute(
            """SELECT a.state,c.sha256,c.revision,c.developer,
                              (SELECT revision FROM native_review_revisions WHERE mission=a.mission
                               ORDER BY version DESC LIMIT 1) AS current_revision
                              FROM native_development_attempts d JOIN attempts a ON a.id=d.attempt
                              LEFT JOIN release_candidates c ON c.attempt=a.id AND c.mission=a.mission
                              WHERE d.mission=? ORDER BY a.rowid DESC LIMIT 1""",
            (mission,),
        ).fetchone()
        if (
            not current
            or current["state"] != "completed"
            or current["sha256"] != result["candidate"]["sha256"]
            or current["revision"] != current["current_revision"]
        ):
            return None
        key = current["sha256"]
        review = db.execute(
            "SELECT id FROM attempts WHERE mission=? AND step=? ORDER BY rowid DESC LIMIT 1",
            (mission, "correction-release-" + key),
        ).fetchone()
        if not review or review[0] != result["native_release"]["attempt"]:
            return None
        reviewer, vote, request = _terminal(db, mission, review[0])
        if (
            vote["verdict"] != "PASS"
            or vote["candidate_sha256"] != key
            or reviewer["agent"] == current["developer"]
        ):
            return None
        peer = db.execute(
            """SELECT a.id,b.agent FROM attempts a JOIN bindings b ON b.id=a.binding
                             WHERE a.mission=? AND a.step IN (?,?) ORDER BY a.rowid DESC LIMIT 1""",
            (mission, "peer-browser-" + key, "peer-browser-" + key + "-revision-1"),
        ).fetchone()
        if (
            not peer
            or peer["agent"] != reviewer["agent"]
            or peer["id"] != result["independent_peer"]["attempt"]
            or db.execute(
                "SELECT 1 FROM release_qa_failures WHERE candidate=?", (key,)
            ).fetchone()
        ):
            return None
        return key, peer["id"], request["browser_evidence"]["independent_peer"]["cases"]


def reference_conflict(work, cases, failures, actual_text):
    """Check eligibility locally. The native reviewer independently decides whether to change its plan."""
    if len(failures) != 1:
        return False
    failure = failures[0]
    i, j = failure["case"], failure["step"]
    if not failure["ready_mismatch"] or j < 3:
        return False
    steps = cases[i - 1]["steps"]
    sample = steps[j - 3].get("value")
    if not isinstance(sample, str):
        return False
    try:
        value = base64.b64encode(sample.encode("latin-1")).decode("ascii")
        old = steps[j - 1]
        verify_edits(
            [
                dict(
                    case=i,
                    step=j,
                    original=old,
                    replacement={**old, "value": value},
                    clause=LATIN,
                    reason="Local reference eligibility check",
                )
            ],
            failures,
            cases,
            work,
        )
    except ValueError:
        return False
    return actual_text == value


def execute_qa(state, target, mission, checksum, peer):
    return run_preflight(state, target, mission, checksum, peer)


def dispatch_followup(state):
    state = state.resolve(strict=True)
    cfg = json.loads((state / "contract.json").read_bytes())
    grant = cfg["authorization"].get("qa_followup")
    if grant is None:
        return _blocked("missing_qa_authorization")
    if (
        not isinstance(grant, dict)
        or set(grant) != {"scope", "slots", "state"}
        or grant["scope"] != "peer_expectation_review"
        or type(grant["slots"]) is not int
        or grant["slots"] != 2
        or not isinstance(grant["state"], str)
        or not Path(grant["state"]).is_absolute()
    ):
        return _blocked("invalid_qa_authorization")
    live = _authorized_source(state, cfg)
    if live is None:
        return _blocked("qa_authorization_not_preexisting")
    target = Path(grant["state"]).resolve()
    if any(
        target.is_relative_to(path) or path.is_relative_to(target)
        for path in (state, live)
    ):
        return _blocked("separate_qa_state_required")
    source_result = json.loads((state / "engineering-result.json").read_bytes())
    if (
        source_result.get("release_blocked") != "independent_browser_failed"
        or source_result.get("private_ready") is not False
        or source_result.get("release_acceptance") is not None
        or source_result["mission"] != cfg["mission"]
    ):
        return _blocked("source_not_eligible")
    audit(state)
    if not (live / "mission.sqlite").is_file() or _authorized_source(live, cfg) != live:
        return _blocked("source_no_longer_current")
    selected = _current_peer(live, cfg["mission"], source_result)
    if selected is None:
        return _blocked("source_no_longer_current")
    checksum, peer, sealed = selected
    origin, work, cases, failures = inspect_origin(live, checksum, peer)
    if len(failures) != 1 or [c["receipt_sha256"] for c in sealed] != [
        c["receipt_sha256"] for c in origin["browser_receipts"]
    ]:
        return _blocked("no_unique_reference_conflict")
    err = failures[0]
    seen = sealed[err["case"] - 1]["observed"]
    actual = (
        seen[-1]["observed"].get("text")
        if err["ready_mismatch"] and len(seen) == err["step"]
        else None
    )
    if not reference_conflict(work, cases, failures, actual):
        return _blocked("no_unique_reference_conflict")
    mission = "qa-expectation-" + digest([cfg["mission"], grant, origin])
    return execute_qa(live, target, mission, checksum, peer)
