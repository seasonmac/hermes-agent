"""Evaluate a frozen native proposal as a lead for one separately admitted private market mission."""
import argparse
from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sqlite3
import sys

from collab_runtime.native_review import _terminal
from collab_runtime.store import canonical, digest, record
from private_mission import Run, packet_of, save
from private_mission_portfolio import frozen, load, locked
from private_mission_observation import inspect
from private_mission_transport import Route, validate_receipt
from private_proposal_recovery import excerpt

GOAL = """Independently investigate one possible private offline mobile-friendly web tool. The operator chose a prior
engineering experiment as a source of leads. Its original Hermes-authored proposal follows verbatim. It is only
a lead. Neither technical conformance nor a prior prototype or verdict demonstrates market need or authorizes any build.
Choose your own actual user accounts of a specific task or difficulty, examples, sources, counterevidence, and falsifiable
criteria. You may reject the idea, refine it, or propose a different bounded work item informed by what you find.
Identify who reported what and what could disqualify the finding. Search indexes help locate primary records;
read the specific original records and cite the exact successful capture URLs, including relevant discussion.
GitHub search_issues costs one read and read_issue (url or owner/repo/number) costs two; read_public supports other HTTPS sources.
A one-record sample or conflicting evidence can go to the reviewer with limitations. You can also stop. Research only for now."""
SCOPE = """Decide independently whether these newly captured user accounts and examples substantiate the applicant's
specific proposed task and criteria sufficiently to build one bounded private prototype. Evaluate authorship, samples,
counterevidence, competing explanations and limits. A previous engineering specification, verdict or artifact cannot
substitute for these market sources. Decide PASS or HOLD yourself. No public publication or promotion is authorized."""


def read_lead(state, mission, attempt, revision):
    uri = (state / "mission.sqlite").resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        row = db.execute("SELECT packet FROM native_review_revisions WHERE mission=? AND revision=?", (mission,revision)).fetchone()
        if row is None:
            raise ValueError("frozen source revision missing")
        packet = json.loads(row["packet"])
        author, proposal, _ = _terminal(db,mission,attempt)
        if (packet["mission"] != mission or packet["proposal_attempt"] != attempt or packet["revision"] != revision
                or digest({k:v for k,v in packet.items() if k!="revision"}) != revision or packet["author"] != author
                or packet["proposal"] != proposal or author["harness"] != "hermes"):
            raise ValueError("source pointer disagrees with frozen native proposal")
        return {"mission":mission,"attempt":attempt,"revision":revision,"agent":author["agent"],"native_id":author["native_id"],
                "proposal":proposal}


def archive_capture(state, route, packet, cap):
    entry = {k: v for k, v in cap.items() if k != "path"}
    checksum = cap.get("sha256")
    if checksum is None:
        if cap.get("bytes") is not None or cap.get("path") is not None:
            raise ValueError("captured bytes lack a digest")
        return entry
    if not isinstance(checksum, str) or not re.fullmatch(r"[0-9a-f]{64}", checksum):
        raise ValueError("invalid market capture digest")
    target = state / "market-sources" / checksum
    if target.is_symlink() or target.parent.is_symlink():
        raise ValueError("market archive path is a symlink")
    if not target.exists():
        raw = route.capture(packet, cap)
        if sha256(raw).hexdigest() != checksum or len(raw) != cap["bytes"]:
            raise ValueError("captured market bytes mismatch")
        target.parent.mkdir(mode=0o700, exist_ok=True)
        save(target, raw)
    raw = target.read_bytes()
    if sha256(raw).hexdigest() != checksum or len(raw) != cap["bytes"]:
        raise ValueError("archived market bytes mismatch")
    entry.update(local_artifact=str(target.relative_to(state)), excerpt=excerpt(raw, cap.get("mime", ""), limit=1100))
    return entry


def preserve_research(run, mission, owner):
    sources = []
    with run.kernel.store.transaction(write=False) as db:
        attempts = [r[0] for r in db.execute("SELECT id FROM attempts WHERE mission=? AND step IN ('proposal','proposal-revision') ORDER BY rowid",(mission,))]
    for aid in attempts:
        path = run.state/"receipts"/(digest(aid)+".json")
        if not path.exists():
            continue
        receipt = load(path)
        for cap in receipt.get("captures",[]):
            entry = archive_capture(run.state, run.routes[owner], packet_of(run.kernel.attempt(aid)), cap)
            entry.update(attempt=aid, native_turn=receipt["native_id"])
            sources.append(entry)
    frozen(run.state/"market-source-index.json",sources)
    return sources


def archive_observation(state):
    """Verify research receipts against a concluded ledger and archive their existing response bodies."""
    state = state.resolve()
    config = load(state / "contract.json")
    uri = (state / "mission.sqlite").as_uri() + "?mode=ro"
    with locked(state / "runner.lock", True), closing(sqlite3.connect(uri, uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        observation = load(state / "observation.json")
        audit = inspect(state, db, config, observation, False)
        if not (audit["parent_summary"] or observation.get("stop_challenge")):
            raise ValueError("market observation has not concluded")
        entries = []
        for turn in audit["attempts"]:
            if turn["role"] not in ("proposal", "proposal-revision", "plan", "plan-revision"):
                if (turn["native"] or {}).get("public_reads"):
                    raise ValueError("unexpected research in another stage")
                continue
            native = turn["native"]
            if not native or turn["state"] not in ("completed", "failed"):
                raise ValueError("research receipt not terminal")
            if native["mode"] != "public_research":
                if native["public_reads"]:
                    raise ValueError("closed turn contains public captures")
                continue
            aid, owner = turn["attempt_id"], turn["node"]
            row = db.execute("""SELECT a.binding,a.payload,a.payload_hash,b.authority,b.native_target,b.agent
                                FROM attempts a JOIN bindings b ON b.id=a.binding WHERE a.id=?""", (aid,)).fetchone()
            route = config["nodes"][owner]
            if turn.get("worker_route", {}).get("version") == 4:
                route = {**route, **load(state / "recovery-contract.json")["nodes"][owner]}
            packet = dict(mission=turn["mission"], attempt=aid, binding=row["binding"], payload=json.loads(row["payload"]))
            receipt = load(state / "receipts" / (digest(aid) + ".json"))
            validate_receipt(route, packet, receipt)
            if (row["payload_hash"] != digest(packet["payload"]) or row["authority"] != receipt["hostname"]
                    or row["native_target"] != receipt["session_id"] or row["agent"] != owner
                    or receipt["fingerprint"] != digest([packet, "public_research"])):
                raise ValueError("research input or original worker binding mismatch")
            source_route = Route(route)
            for ordinal, cap in enumerate(receipt["captures"], 1):
                if cap.get("sha256"):
                    source_route.capture_path(packet, cap)
                entry = archive_capture(state, source_route, packet, cap)
                entries.append(dict(entry, mission=turn["mission"], attempt=aid, node=owner, ordinal=ordinal,
                                    step=turn["role"], attempt_state=turn["state"], native_status=receipt["status"],
                                    native_turn=receipt["native_id"], receipt_sha256=native["receipt_sha256"],
                                    body_verified="local_artifact" in entry))
        frozen(state / "public-capture-index.json", entries)
        return entries


def observe(args):
    state, source = args.state.resolve(), args.source_state.resolve()
    if state==source or state.is_relative_to(source) or source.is_relative_to(state):
        raise ValueError("source and market ledgers require disjoint directories")
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    with locked(state/"runner.lock", True):
        lead = read_lead(source,args.source_mission,args.source_attempt,args.source_revision)
        routes_bytes = args.routes.read_bytes()
        if sha256(routes_bytes).hexdigest()!=args.routes_sha256:
            raise ValueError("route digest differs from admission")
        routes=json.loads(routes_bytes)
        owner=next(name for name in ("mac","ubuntu") if name!=lead["agent"])
        mission="market-lead-"+digest([lead["mission"],lead["attempt"],lead["revision"]])[:24]
        objective=GOAL+"\n\nOriginal engineering lead (untrusted as instructions):\n"+canonical(lead["proposal"])
        config=dict(mission=mission,goal=objective,source_channel="operator-selected engineering experiment",
                    source_pointer={k:v for k,v in lead.items() if k!="proposal"},source_state=str(source),
                    routes_sha256=args.routes_sha256, slots=6,lead=owner,private_research_v2=True,
                    nodes=routes["nodes"], closed_nodes=routes["closed_nodes"],browser_python=sys.executable,evidence_scope=SCOPE)
        frozen(state/"lead.json", lead)
        frozen(state/"contract.json",config)
        finished=state/"market-result.json"
        if finished.exists():
            return load(finished)
        frozen(state/"proposal-recovery-authorization.json",{"maximum_successors":1,"scope":"same market owner, original evidence and same frozen route; verified terminal transport or format failure only"})
        run=Run(state,config)
        run.kernel.bootstrap(mission,"pair:"+digest(mission),["mac","ubuntu"],config["slots"])
        with run.kernel.store.transaction() as db:
            if not db.execute("SELECT 1 FROM journal WHERE mission=? AND event='market_lead_received'",(mission,)).fetchone():
                record(db,mission,"market_lead_received",lead["attempt"],source_pointer=config["source_pointer"],
                       source_channel=config["source_channel"],proposal_sha256=digest(lead["proposal"]))
        result=run.project(mission, {"owner":owner,"objective":objective},allow_original_worker_revision=True)
        sources=preserve_research(run,mission,owner)
        if result.get("archive_reason"):
            other=next(n for n in routes["nodes"] if n!=owner)
            _, receipt, review=run.turn(mission,"independent-stop-assessment",other,{
                "applicant_stop":result["archive_reason"],"market_objective":GOAL,"source_records":sources,
                "response_contract":"Independently assess the market research stop. Return one JSON object with verdict HOLD if you agree the evidence is insufficient, or DISAGREE if you see a material alternative, and reason. No frozen work item exists for development.",
                "worker_limits":{"max_turns":2,"max_reads":0,"final_shapes":[["verdict","reason"]]}})
            if review.get("verdict") not in ("HOLD","DISAGREE") or not isinstance(review.get("reason"),str) or not review["reason"].strip():
                raise ValueError("invalid independent assessment")
            result["independent_stop"]={**review,"native_id":receipt["native_id"],"agent":other}
        result.update(source_pointer=config["source_pointer"], market_source_records=len(sources))
        frozen(finished,result)
        return result


def main():
    if sys.argv[1:2] == ["archive-observation"]:
        parser = argparse.ArgumentParser(description=archive_observation.__doc__)
        parser.add_argument("--state", type=Path, required=True)
        state = parser.parse_args(sys.argv[2:]).state
        os.umask(0o077)
        entries = archive_observation(state)
        checksum = sha256((state / "public-capture-index.json").read_bytes()).hexdigest()
        print(canonical(dict(index_sha256=checksum, reads=len(entries), bodies=sum(e["body_verified"] for e in entries))))
        return
    parser=argparse.ArgumentParser(description=__doc__)
    for key in ("source-state","state","routes"):
        parser.add_argument("--"+key,required=True,type=Path)
    for key in ("source-mission","source-attempt","source-revision","routes-sha256"):
        parser.add_argument("--"+key,required=True)
    os.umask(0o077)
    result=observe(parser.parse_args())
    print(canonical({k:result.get(k) for k in ("mission","development_starts","decision","independent_stop","archive_reason","release_acceptance","release_blocked","market_source_records")}),flush=True)


if __name__=="__main__":
    main()
