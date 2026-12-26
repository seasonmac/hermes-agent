"""Re-evaluate frozen Window B native receipts without redispatch or mutation."""
import argparse
from collections import Counter
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import sys

_SEALED = ()
MISSION = "season-private-test-26a430c167afc408"


def read(path):
    return json.loads(path.read_bytes())


def files(root):
    return {str(p.relative_to(root)): sha256(p.read_bytes()).hexdigest()
            for p in root.rglob("*") if p.is_file()}


def no_external(event, args):
    if event == "open" and args[0] is not None and _SEALED and isinstance(args[0], (str, bytes)):
        path = Path(args[0].decode() if isinstance(args[0], bytes) else args[0]).absolute()
        mode, flags = args[1:3]
        if any(path.is_relative_to(root) for root in _SEALED) and (flags & 3 or mode and any(c in mode for c in "wax+")):
            raise RuntimeError("write to sealed evidence during replay")
    if event.startswith(("socket.", "subprocess.", "os.spawn", "os.exec", "os.system", "os.fork", "os.posix_spawn")):
        raise RuntimeError("external action during archived replay: " + event)


def native(db, folder, step):
    from collab_runtime.native_review import _terminal
    from collab_runtime.store import digest
    from private_mission_transport import validate_receipt

    attempt, mission, payload_hash = db.execute("select id,mission,payload_hash from attempts where step=?", (step,)).fetchone()
    actor, body, packet = _terminal(db, mission, attempt)
    receipt = read(folder / "receipts" / (digest(attempt) + ".json"))
    assert digest(packet) == payload_hash and actor["native_id"] == receipt["native_id"]
    cfg = read(folder / "contract.json")
    node = "nodes" if step in ("plan", "proposal", "proposal-revision") else "closed_nodes"
    validate_receipt(cfg[node][actor["agent"]], dict(mission=mission, attempt=attempt, binding=actor["binding"], payload=packet), receipt)
    return actor, body, packet, receipt


def resolve_recheck(folder, db, candidate):
    from collab_runtime.store import digest
    from private_citation_handoff import resolve
    from private_evidence_handoff import EvidenceGap, capture_set
    from private_mission_transport import submission_receipt_digest
    _, proposal, _, _ = native(db, folder, "proposal")
    actor, response, packet, receipt = native(db, folder, "proposal-revision")
    assert actor["agent"] == "ubuntu" and packet["original_proposal"] == proposal
    assert packet["proposal_sha256"] == response["proposal_sha256"] == digest(proposal)
    captures = capture_set(proposal["sources"], receipt,
                           lambda cap: (folder / "investigation-sources" / cap["sha256"]).read_bytes(), only_listed=True)
    result, = db.execute("select result from private_child_assignments where child=?", (receipt["mission"],)).fetchone()
    recorded = json.loads(result)
    assert recorded["recheck_receipt_sha256"] == submission_receipt_digest(receipt)
    try:
        resolve(proposal, response, captures, receipt)
    except EvidenceGap as error:
        assert str(error) == recorded["reason"]
    else:
        raise AssertionError("invalid original reply approved")
    out = dict(owner=actor["agent"], original_recheck_sha256=submission_receipt_digest(receipt),
               original_citation_counts=[Counter(r["url"] for r in response["observations"])[u] for u in proposal["sources"]],
               original_rejection=recorded["release_blocked"])
    if candidate:
        out.update(replay_correction(proposal, response, captures, receipt, packet))
    return out


def replay_correction(proposal, response, captures, receipt, packet):
    from private_citation_handoff import repair_payload, resolve
    from private_evidence_handoff import _read_view
    from private_primary_evidence_identity import verified

    repair = repair_payload(proposal, response, captures, receipt, objective=packet["objective"], parent_goal=packet["parent_goal"])
    assert repair["worker_limits"]["max_reads"] == 0 and repair["worker_limits"]["max_turns"] == 1
    assert repair["original_proposal"] == proposal and repair["proposal_sha256"] == response["proposal_sha256"]
    raw = {url: pair[0] for url, pair in captures.items()}
    frozen = [dict(url=url, sha256=cap["sha256"], length=cap["bytes"]) for url, (_,cap) in captures.items()]
    primary_url = verified(proposal,raw,frozen_sources=frozen,stack_question=True)["source_url"]
    primary_title = json.loads(raw[primary_url])["items"][0]["title"]
    # This test-only correction selects text from the actual displayed values.
    # It asserts source structure and visibility, without simulating a native vote.
    rows = [dict(url=url, select={"literal":primary_title}, interpretation="Recorded title")
            for url in proposal["sources"]]
    assert all(primary_title in _read_view(*captures[url])[1] for url in proposal["sources"])
    checked = resolve(proposal, dict(response, observations=rows), captures, receipt)
    assert [r["url"] for r in checked["observations"]] == proposal["sources"]
    assert [r["received"] for r in repair["citation_errors"]] == ([2,1] if len(rows)==2 else [3])
    return dict(repair_packet_prepared=True,
                per_citation_received=[r["received"] for r in repair["citation_errors"]],
                invalid_singleton_detected=any("error" in r for r in repair["citation_errors"] if r["received"]==1),
                counterfactual_aligned_selections=len(rows), counterfactual_stage="verified_source_selection_only")


def replay_repeat(plan, packet, receipt, folder, db):
    from private_repeat_replan import guidance, repeat_candidate, _decision
    history = packet["group_opportunity_history"]
    result = repeat_candidate(plan, history)
    assert result and result["primary_record"]=="se:softwarerecs:95026"
    assert guidance(history)
    original = read(folder/"contract.json")
    evidence = _decision(folder, db, original, receipt["attempt"], plan, history, result)
    assert evidence and evidence["reason"]=="repeated_primary_without_new_evidence"
    return dict(prior_rounds=len(history["previous_rounds"]), flagged_repeated_subject=True,
                pre_dispatch_reason=evidence["reason"], archived_planner="mac", lead_guidance_present=True)


def main():
    global _SEALED
    if not __debug__:
        raise RuntimeError("replay requires assertion checks enabled")
    parser = argparse.ArgumentParser(description=__doc__)
    for x in ("archive", "bundle", "output"):
        parser.add_argument("--"+x, required=True, type=Path)
    parser.add_argument("--candidate", action="store_true")
    args = parser.parse_args()
    args.bundle = args.bundle.resolve()
    archive = args.archive.resolve()
    state_tree = archive / "states" if (archive / "states").is_dir() else archive / "private-runs"
    state = state_tree / MISSION
    original = files(state)
    release = files(args.bundle)
    digest = sha256(b"".join(k.encode()+b"\0"+bytes.fromhex(v) for k,v in sorted(release.items()))).hexdigest()
    assert digest == args.bundle.name
    sys.path.insert(0, str(args.bundle))
    _SEALED = (state, args.bundle)
    sys.addaudithook(no_external)
    rounds = []
    pins = []
    for i, folder in enumerate((state, state/"opportunity-round-1", state/"opportunity-round-2")):
        conn = sqlite3.connect((folder/"mission.sqlite").as_uri()+"?mode=ro&immutable=1", uri=True)
        with closing(conn) as db:
            db.row_factory = sqlite3.Row
            _, plan, packet, receipt = native(db, folder, "plan")
            report = dict(round=i+1, development_starts=json.loads(db.execute("select result from private_child_assignments").fetchone()[0])["development_starts"])
            stored = read(folder/"group-round-result.json")["proposals"][0]
            info = stored["investigation"]
            for c in info["captures"]:
                if c["record"] == info["primary_record"]:
                    pins.append(c["material_sha256"])
            if i < 2:
                report.update(resolve_recheck(folder, db, args.candidate))
            else:
                reviewer, vote, _, _ = native(db, folder, "independent-review")
                assert reviewer["agent"] == "mac" and vote["verdict"] == "PASS"
                assert stored["ledger"]["admission"] == "not_admitted" and not stored["ledger"]["package_sha256"]
                report.update(original_independent_vote=vote["verdict"], effective_admission=stored["ledger"]["admission"],
                              rejection=stored["release_blocked"])
            if i and args.candidate:
                report["repeat"] = replay_repeat(plan, packet, receipt, folder, db)
            rounds.append(report)
    assert len(pins)==3 and len(set(pins))==1
    assert files(state) == original and files(args.bundle) == release
    assert all(Path(m.__file__).is_relative_to(args.bundle) for k,m in sys.modules.items()
               if k.startswith(("private_", "collab_runtime")))
    args.output.write_text(json.dumps(dict(mission=MISSION, candidate_release=digest, rounds=rounds,
        all_original_request_material_matches=True, original_state_files=len(original),
        verified=True, network_or_process_calls=0), indent=2)+"\n")


if __name__ == "__main__":
    main()
