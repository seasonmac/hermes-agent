"""Bound a new native review to a concluded sample and its separately captured source bytes."""
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3

from collab_runtime.store import digest
from private_parent_sources import collector_snapshot


def previous_stop(state):
    from private_mission_portfolio import audit
    from private_stop_challenge import adjudicate

    state = state.resolve()
    cfg = json.loads((state/"contract.json").read_bytes())
    outcome = audit(state)
    if not outcome or not outcome.get("summary_turn") or outcome["children"]:
        raise ValueError("a concluded source parent with zero assigned children is required")
    with closing(sqlite3.connect((state/"mission.sqlite").as_uri()+"?mode=ro", uri=True)) as db:
        authority, result = db.execute("SELECT contract,result FROM private_stop_challenges WHERE parent=?",
                                      (cfg["mission"],)).fetchone()
    authority, result = json.loads(authority), json.loads(result)
    peer = Path(authority["state"])
    peer_cfg = json.loads((peer/"contract.json").read_bytes())
    old = json.loads((peer/"challenge-result.json").read_bytes())
    if (peer_cfg["challenge_stop"] != authority or authority["parent"] != cfg["mission"]
            or result["status"] != "independent_challenger_upheld_stop" or result["result_sha256"] != digest(old)
            or result["status"] != adjudicate(peer, peer_cfg, old)):
        raise ValueError("previous stop result differs from the original ledgers")
    return dict(origin_mission=cfg["mission"], contract_sha256=digest(cfg), parent_summary_turn=outcome["summary_turn"],
                original_plan_turn=result["parent_stop_turn"], peer_result_sha256=result["result_sha256"],
                return_sha256=digest(result))


def verify_snapshot_origin(config, snapshot):
    """Bind the collector's sample and native captures to the concluded original ledgers."""
    from private_fixed_sample import coverage, evidence_inputs
    from private_sample_collect import META

    ref = config["snapshot_reassessment_v1"]
    origin = Path(ref["original_state"])
    pointer = config["public_sample_snapshot"]
    if previous_stop(origin) != {k:v for k,v in ref.items() if k != "original_state"}:
        raise ValueError("previous terminal stop differs from the frozen authority")
    if (config["mission"] == ref["origin_mission"] or not snapshot["source_material_complete"]
            or snapshot != collector_snapshot(pointer)):
        raise ValueError("admitted sample differs from the verified original source archive")
    original, channels, reads = evidence_inputs(origin)
    checked = coverage(channels, reads)
    if (digest(original) != ref["contract_sha256"] or original["mission"] != ref["origin_mission"]
            or snapshot["origin_mission"] != original["mission"]
            or snapshot["index_members"] != checked["index_members"]):
        raise ValueError("supplement differs from the original frozen index URLs or ordered members")
    if snapshot["native_claim_admitted"] is not checked["claim_admitted"]:
        raise ValueError("reported native reading coverage differs from the original receipts")

    raw = Path(pointer["index_path"]).read_bytes()
    if sha256(raw).hexdigest() != pointer["index_sha256"]:
        raise ValueError("collector index changed during original source verification")
    captures = json.loads(raw)["captures"]
    if any(c["url"] in checked["index_members"] and c["provenance"] != "native_archive" for c in captures):
        raise ValueError("sample indexes must come from the original native archive")
    # Reused responses carry the native turn/receipt binding; supplemental GETs have their own provenance.
    fields = (*META, "native_turn", "attempt", "receipt_sha256", "node", "original_plan")
    def signature(capture):
        return digest({k:capture[k] for k in fields if k in capture})
    rejected = {(r["node"], r["requested_url"], r["sha256"]) for r in checked["rejected_reads"]}
    expected = sorted(signature(c) for c in reads if c["ok"] and (c["node"], c["requested_url"], c["sha256"]) not in rejected)
    included = sorted(signature(c) for c in captures if c["provenance"] == "native_archive")
    if expected != included:
        raise ValueError("collector capture bytes or receipts differ from the original native archive")


def prepare(config, step, payload):
    ref = config["snapshot_reassessment_v1"]
    snapshot = (payload["collector_snapshot"] if step == "plan"
                else payload["parent_source_evidence"]["collector_snapshot"])
    if (snapshot["index_sha256"] != config["public_sample_snapshot"]["index_sha256"]
            or not snapshot["source_material_complete"] or snapshot["origin_mission"] != ref["origin_mission"]
            or ref["origin_mission"] == config["mission"]):
        raise ValueError("complete source snapshot from a separate frozen original mission required")
    if step == "plan":
        verify_snapshot_origin(config, snapshot)
    response = ("Use only the supplied complete collector_snapshot. Every frozen question body and every answer is "
                "already supplied as untrusted public material. No reads are available or needed. Assess actual "
                "firsthand tasks, answers, counterevidence and private offline feasibility. No candidate is preferred. ")
    if step == "plan":
        response += ("Write assignments FIRST: zero or one {owner,objective} for a peer to investigate. Then rationale "
                     "(one short plain sentence). If assigning, identify the chosen original record and open question. "
                     "Research and development require separate decisions. Return just this JSON object.")
    else:
        response += ("Choose stop_reason, or proposal, criteria, work_item and sources. For sources copy the exact URL "
                     "field of each selected question/answers capture (never the HTML link or index URL). Your "
                     "independent analysis can cite source bytes from the supplied archive. Do not claim live fetching. "
                     "Use a testable bounded offline use case and falsifiable criteria. Return one compact JSON object.")
    return dict(payload, reassessment_origin={k:v for k,v in ref.items() if k != "original_state"},
                response_contract=response, worker_limits={**payload["worker_limits"],"max_reads":0,"max_turns":2})


def cited_bytes(pointer, session_payload, urls):
    supplied = session_payload["parent_source_evidence"]["collector_snapshot"]
    checked = collector_snapshot(pointer)
    if checked != supplied:
        raise ValueError("supplied records differ from the verified collector snapshot")
    allowed = {s["url"]:s["sha256"] for s in checked["sources"] if "items" in s}
    if not isinstance(urls,list) or not urls or not all(isinstance(u,str) and u in allowed for u in urls):
        raise ValueError("proposal must cite exact question or answers URLs from its supplied sample")
    result = {}
    for url in urls:
        raw = (Path(pointer["index_path"]).parent/"captures"/allowed[url]).read_bytes()
        if sha256(raw).hexdigest() != allowed[url]:
            raise ValueError("snapshot citation bytes changed")
        result[url] = raw
    return result
