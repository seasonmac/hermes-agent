"""Run or reverify a two-turn, QA-only private preflight for a terminal correction candidate."""
import argparse
from contextlib import closing
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
from types import SimpleNamespace

from collab_runtime.store import digest, record
from private_correction_archive import audit
from private_correction_stage import sealed_regression
from private_mission import Run, save, store
from private_mission_transport import Route, submission_receipt_digest
from private_peer_expectation import _original, review_expectation


def read(path):
    return json.loads(path.read_bytes())


def source_view(path):
    root = Path(path).resolve(strict=True)
    cfg = read(root / "contract.json")
    closed = {name:Route(spec | cfg.get("closed_nodes",{}).get(name,{})) for name,spec in cfg["nodes"].items()}
    return SimpleNamespace(state=root, config=cfg, closed_routes=closed, recovery_closed_routes={})


def inspect_origin(source_state, candidate_sha, peer_attempt):
    source = source_view(source_state)
    return _original(source, source.config["mission"], candidate_sha, peer_attempt)[:4]


def current(root, origin):
    with closing(sqlite3.connect((root/"mission.sqlite").as_uri()+"?mode=ro", uri=True)) as db:
        row = db.execute("""SELECT c.bundle,c.attempt,c.revision,(SELECT revision FROM native_review_revisions
                     WHERE mission=c.mission ORDER BY version DESC LIMIT 1),
                     (SELECT count(*) FROM release_qa_failures WHERE candidate=c.sha256)
                     FROM release_candidates c WHERE c.mission=? AND c.sha256=?""",
                         (origin["mission"], origin["candidate_sha256"])).fetchone()
    if (not row or sha256(row[0]).hexdigest() != origin["candidate_sha256"] or row[1] != origin["build_attempt"]
            or row[2] != row[3] or row[4] != 0):
        raise ValueError("candidate is missing, superseded or invalidated")


def preflight_passed(verdict, peer_status, regression, suite):
    checks = [(i,c["name"],True) for i,c in enumerate(suite["cases"])]
    segments = [(s["start"],s["end"],"invalid_native_plan" if s["status"] == "invalid_native_plan" else "passed")
                for s in suite["peer"]["segments"]]
    return (verdict == "PASS" and peer_status == "passed" and regression["passed"] is True and bool(checks)
            and [(c["index"],c["name"],c["passed"]) for c in regression["checks"]] == checks
            and [(s["start"],s["end"],s["status"]) for s in regression["peer"]["segments"]] == segments)


def _new_stage(source, root, mission, origin, suite, original, live):
    cfg = {k:source.config[k] for k in ("nodes","closed_nodes","browser_python")}
    source_pins = dict(contract_sha256=digest(source.config), terminal_sha256=digest(original),
                       suite_sha256=suite["suite_sha256"], source=str(source.state), live_state=str(live))
    cfg.update(mission=mission, scope="peer_expectation_review", slots=2, development_slots=0, external_routes={},
               peer_expectation_v1=origin, source=source_pins)
    path = root/"contract.json"
    if path.exists():
        if read(path) != cfg:
            raise ValueError("frozen QA-only stage changed")
    elif (root/"mission.sqlite").exists():
        raise ValueError("pre-existing mission without a QA contract")
    else:
        store(path,cfg)
    return Run(root,cfg)


def run_preflight(source_state, state, mission, candidate_sha, peer_attempt, *, live_state=None):
    source = source_view(source_state)
    root = Path(state).resolve()
    live = Path(live_state or source_state).resolve(strict=True)
    if (root.is_relative_to(source.state) or source.state.is_relative_to(root) or root.is_relative_to(live)
            or live.is_relative_to(root) or mission == source.config["mission"]):
        raise ValueError("QA-only review requires a separate state and mission")
    original = read(source.state/"engineering-result.json")
    audit(source.state)
    if (original["candidate"]["sha256"] != candidate_sha or original["independent_peer"]["attempt"] != peer_attempt
            or original["release_blocked"] != "independent_browser_failed" or original["release_acceptance"] is not None
            or original["native_release"]["verdict"] != "PASS" or original["smoke"]["status"] != "passed"):
        raise ValueError("source candidate lacks the required original terminal record")
    origin, work, _, _, html = _original(source, source.config["mission"],candidate_sha,peer_attempt)
    current(live,origin)
    suite = read(source.state/"frozen-qa.json")
    if (digest({k:v for k,v in suite.items() if k != "suite_sha256"}) != suite["suite_sha256"]
            or suite["suite_sha256"] != source.config["frozen_qa"]["suite_sha256"]
            or original["frozen_regression"]["suite_sha256"] != suite["suite_sha256"]
            or not preflight_passed("PASS","passed",original["frozen_regression"],suite)):
        raise ValueError("original complete frozen-suite pass required")
    root.mkdir(mode=0o700,parents=True,exist_ok=True)
    with (root/"runner.lock").open("a+b") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        qa = _new_stage(source,root,mission,origin,suite,original,live)
        review = review_expectation(qa, mission, source, origin)
        path = root/"candidate"/"index.html"
        if not path.exists():
            save(path,html)
        regression = sealed_regression(qa,suite,path,origin["artifact_sha256"],root/"regression"/candidate_sha)
        observed = []
        for i,c in enumerate(review.get("cases",[]),1):
            proof = c["browser_evidence"]
            observed.append(dict(case=i, status=proof["status"], receipt_sha256=proof["receipt_sha256"],
                                 steps=[{"step":t["step"],"passed":t["passed"],
                                         "observed_text":t["observed"].get("text","")[:160]} for t in proof["steps"]]))
        frozen = {k:regression[k] for k in ("artifact_sha256","suite_sha256","receipt_sha256","passed")}
        frozen.update(checks=len(regression["checks"]), passed_checks=sum(c["passed"] for c in regression["checks"]),
                      historical_segments=[{k:s[k] for k in ("start","end","status")} for s in regression["peer"]["segments"]])
        final_input = dict(response_contract="Independently judge this QA-only private preflight from the observed corrected "
                        "and original tests, unchanged suffix, frozen work item and exact-package regression. An unresolved "
                        "failure requires HOLD. Return only candidate_sha256, verdict PASS or HOLD, and reason. This is "
                        "a private test assessment; it grants no external or original release authority.",
                        candidate_sha256=candidate_sha, work_item=work, frozen_regression=frozen,
                        original_failed_assertions=review["original_failed_assertions"], edits=review.get("edits",[]),
                        corrected_peer_status=review["status"], actual_peer_cases=observed,
                        native_correction_receipt=review["receipt_digest"],
                        worker_limits=dict(max_turns=1,max_reads=0,final_shapes=[["candidate_sha256","verdict","reason"]]))
        reviewer = origin["reviewer"]
        a,r,vote = qa.turn(mission,"private-preflight-final",reviewer,final_input,route=qa.closed_routes[reviewer])
        valid = (set(vote) == {"candidate_sha256","verdict","reason"} and vote["candidate_sha256"] == candidate_sha
                 and vote["verdict"] in ("PASS","HOLD") and isinstance(vote["reason"],str) and vote["reason"].strip())
        current(live,origin)
        passed = valid and preflight_passed(vote["verdict"],review["status"],regression,suite)
        result = dict(mission=mission,scope="peer_expectation_review", candidate_sha256=candidate_sha,
                      artifact_sha256=origin["artifact_sha256"], private_preflight="PASS" if passed else "HOLD",
                      original_release_blocked=original["release_blocked"], original_release_acceptance=original["release_acceptance"],
                      development_starts=0, source=qa.config["source"], expectation_review=review, regression=frozen,
                      native_final=dict(reply=vote, native_id=r["native_id"], attempt=a.attempt_id, receipt_digest=submission_receipt_digest(r)))
        with qa.kernel.store.transaction() as db:
            row = db.execute("SELECT details FROM journal WHERE mission=? AND event='private_preflight_recorded' AND subject=?",
                             (mission,candidate_sha)).fetchone()
            pin = digest(result)
            if row and json.loads(row[0])["result_sha256"] != pin:
                raise ValueError("recorded private preflight changed")
            if not row:
                record(db,mission,"private_preflight_recorded",candidate_sha,result_sha256=pin,
                       private_preflight=result["private_preflight"])
        output = root/"private-preflight.json"
        if output.exists() and read(output) != result:
            raise ValueError("private preflight export mismatches the journal")
        if not output.exists():
            store(output,result)
        return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True,type=Path)
    parser.add_argument("--live-state",type=Path)
    parser.add_argument("--state", required=True,type=Path)
    parser.add_argument("--mission",required=True)
    parser.add_argument("--candidate",required=True)
    parser.add_argument("--peer-attempt",required=True)
    args=parser.parse_args()
    os.umask(0o077)
    result=run_preflight(args.source,args.state,args.mission,args.candidate,args.peer_attempt,live_state=args.live_state)
    print(result["mission"],result["private_preflight"],result["candidate_sha256"],flush=True)
