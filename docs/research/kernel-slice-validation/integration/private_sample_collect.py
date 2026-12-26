"""Complete a frozen Software Recommendations sample in a separate source-material archive."""
import argparse
from datetime import datetime, timezone
from hashlib import sha256
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import time

from native_mission_worker import public_page, save, store
from private_fixed_sample import coverage, eligible_url, evidence_inputs
from private_mission_observation import digest
from private_mission_portfolio import locked

FORMAT = "stackexchange-fixed-sample-supplement-v1"
MAX_PAGES = 8
MAX_GETS = 32
WAIT_SECONDS = 1
META = ("requested_url", "url", "sha256", "bytes", "at", "status", "mime", "truncated", "declared_bytes")


def now():
    return datetime.now(timezone.utc).isoformat()


def parse_capture(root, entry):
    pin = entry["sha256"]
    if not re.fullmatch(r"[0-9a-f]{64}", pin) or entry["artifact"] != "captures/" + pin:
        raise ValueError("invalid sample artifact identity")
    blob = root / entry["artifact"]
    if blob.is_symlink() or blob.parent.is_symlink():
        raise ValueError("unexpected sample capture symlink")
    raw = blob.read_bytes()
    if sha256(raw).hexdigest() != pin or len(raw) != entry["bytes"]:
        raise ValueError("source material checksum or length mismatch")
    if (entry["status"] != 200 or entry["truncated"] is not False or entry["mime"] != "application/json"
            or entry["requested_url"] != entry["url"]):
        raise ValueError("incomplete or redirected capture")
    return dict(**entry, ok=True, document=json.loads(raw))


def reuse(root, originals, native):
    rejected = {(r["node"], r["requested_url"], r["sha256"]) for r in native["rejected_reads"]}
    entries = []
    for c in originals:
        if not c["ok"] or (c["node"], c["requested_url"], c.get("sha256")) in rejected:
            continue
        pin = c["sha256"]
        source = Path(c["ledger"]) / "market-sources" / pin
        raw = source.read_bytes()
        if sha256(raw).hexdigest() != pin or len(raw) != c["bytes"]:
            raise ValueError("original source bytes changed")
        entry = {k:c[k] for k in (*META, "native_turn", "attempt", "receipt_sha256", "node", "original_plan") if k in c}
        entry.update(provenance="native_archive", artifact="captures/" + pin)
        target = root / entry["artifact"]
        if not target.exists():
            save(target, raw)
        parse_capture(root, entry)
        entries.append(entry)
    return entries


def materialize(state, root, *, allow_get=False, fetch=public_page, sleep=time.sleep):
    state, root = state.resolve(), root.resolve()
    cfg, channels, originals = evidence_inputs(state)
    for old in {state, *(Path(c["ledger"]) for c in originals)}:
        if root.is_relative_to(old) or old.is_relative_to(root):
            raise ValueError("source material needs a separate output directory")
    native = coverage(channels, originals)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    captures_dir = root / "captures"
    if captures_dir.is_symlink():
        raise ValueError("unexpected captures symlink")
    captures_dir.mkdir(mode=0o700, exist_ok=True)
    with locked(root / "collector.lock", True):
        reused = reuse(root, originals, native)
        contract = dict(format=FORMAT, origin_mission=cfg["mission"], channels=channels,
                        native_coverage_sha256=digest(native), original_captures_sha256=digest(reused),
                        max_answer_pages=MAX_PAGES, max_gets=MAX_GETS)
        log_path = root / "requests.json"
        log = json.loads(log_path.read_bytes()) if log_path.exists() else {"contract":contract,"requests":[]}
        if contract != log["contract"]:
            raise ValueError("immutable source-material contract changed")
        if not log_path.exists():
            store(log_path, log)
        return complete(root, channels, native, reused, log, allow_get, fetch, sleep)


def complete(root, channels, native, reused, log, allow_get, fetch, sleep):
    history = log["requests"]
    previous_count = len(history)
    allowed_ids = sorted(r["question_id"] for r in native["records"])
    urls = {eligible_url(qid) for qid in allowed_ids}
    for qid in allowed_ids:
        answers = eligible_url(qid, True)
        urls.update(answers if p == 1 else f"{answers}&page={p}" for p in range(1,MAX_PAGES+1))
    if any(r["requested_url"] not in urls for r in history) or len(history) > MAX_GETS:
        raise ValueError("collection log exceeds frozen scope")
    entries = list(reused)
    available = {e["url"]:parse_capture(root,e) for e in entries}
    for req in history:
        if req.get("result") == "captured":
            e = req["capture"]
            if (e["url"] != req["requested_url"] or e["provenance"] != "deterministic_get"
                    or e["original_plan"] is not False or e["node"] != "collector"):
                raise ValueError("invalid supplement provenance")
            capture = parse_capture(root,e)
            if e["url"] in available:
                raise ValueError("duplicate successful request")
            available[e["url"]] = capture
            entries.append(e)
    # Each invocation gets at most one attempt per URL. A second invocation may retry a failed URL once.
    def obtain(url):
        if url in available:
            return available[url]
        if (not allow_get or len(history) >= MAX_GETS or any(r["requested_url"] == url for r in history[previous_count:])
                or sum(r["requested_url"] == url for r in history) >= 2):
            return None
        wait = max((r.get("next_allowed", 0) for r in history), default=0) - time.time()
        if wait > 60:
            return None
        if wait > 0:
            sleep(wait)
        req = {"requested_url":url,"started_at":now(),"result":"started","next_allowed":time.time()+WAIT_SECONDS}
        history.append(req)
        store(root / "requests.json",log)
        try:
            page = fetch(url, root, follow_redirects=False)
            entry = {k:page[k] for k in META if k in page}
            entry.update(provenance="deterministic_get", artifact="captures/"+page["sha256"],
                         original_plan=False, node="collector")
            req["capture"] = entry
            if entry.get("status") == 429:
                req["next_allowed"] = time.time()+60
            raw = (root / entry["artifact"]).read_bytes()
            if sha256(raw).hexdigest() != entry["sha256"]:
                raise ValueError("new capture checksum mismatch")
            obj = json.loads(raw) if entry.get("mime") == "application/json" and not entry["truncated"] else {}
            if not isinstance(obj, dict):
                raise ValueError("expected a Stack Exchange JSON object")
            delay = obj.get("backoff", 0)
            if type(delay) is not int or delay < 0:
                raise ValueError("invalid API backoff")
            if obj.get("quota_remaining") == 0:
                delay = max(delay, 86400)
            if entry.get("status") == 429:
                delay = max(delay, 60)
            req["next_allowed"] = time.time() + max(WAIT_SECONDS,delay)
            capture = parse_capture(root, entry)
            if capture["url"] != url:
                raise ValueError("source redirected")
            check = coverage(channels,[*available.values(),capture])
            if check["rejected_reads"]:
                raise ValueError(check["rejected_reads"][-1]["reason"])
            available[url] = capture
            entries.append(entry)
            req["result"] = "captured"
        except (OSError, ValueError, KeyError, HTTPException) as exc:
            req.update(result="failed", error=type(exc).__name__, detail=str(exc)[:300])
            req["next_allowed"] = max(req["next_allowed"], time.time()+2)
        store(root / "requests.json",log)
        return available.get(url)

    for qid in allowed_ids:
        if obtain(eligible_url(qid)) is None:
            continue
        answers = eligible_url(qid, True)
        for page in range(1,MAX_PAGES+1):
            cap = obtain(answers if page == 1 else f"{answers}&page={page}")
            if not cap or not cap["document"]["has_more"]:
                break
    result = coverage(channels,list(available.values()))
    snapshot = dict(format=FORMAT, origin_mission=log["contract"]["origin_mission"],
                    collection_contract_sha256=digest(log["contract"]), index_members=result["index_members"],
                    source_material_complete=result["claim_admitted"], records=result["records"], captures=entries,
                    native_claim_admitted=native["claim_admitted"], native_rejected_reads=native["rejected_reads"],
                    collection_issues=result["rejected_reads"], requests_sha256=digest(history))
    target = root/"snapshot.json"
    if not target.exists() or json.loads(target.read_bytes()) != snapshot:
        store(target, snapshot)
    return snapshot, len(history)-previous_count


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--snapshot-dir", type=Path, required=True)
    parser.add_argument("--collect", action="store_true", help="allow missing frozen record and answer requests; default offline")
    args = parser.parse_args()
    os.umask(0o077)
    snapshot, calls = materialize(args.state, args.snapshot_dir, allow_get=args.collect)
    print(json.dumps(dict(snapshot=str(args.snapshot_dir.resolve()/"snapshot.json"), new_gets=calls,
                          captured=len(snapshot["captures"]), complete=snapshot["source_material_complete"])))
    return 0 if snapshot["source_material_complete"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
