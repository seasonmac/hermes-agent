"""Join the precommitted population, authenticated native reads and settled Mission ledgers, read-only."""
import argparse
from collections import Counter
import json
from pathlib import Path
import re

from freeze import HERE, identity, members, pin


def read(path):
    return json.loads(path.read_bytes())


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def project_key(project):
    key = (project.get("investigation") or {}).get("primary_record")
    if key and key.startswith(("gh:", "se:")):
        return key, "primary_record"
    keys = set()
    for url in re.findall(r"https://[^\s<>）)]+", project.get("objective", "")):
        key = identity(url.rstrip(".,;:，。"))
        if key:
            keys.add(key)
    if len(keys) == 1:
        return keys.pop(), "assignment_objective"
    return None, None


def projected(cap):
    try:
        view = json.loads(cap.get("excerpt", ""))
    except ValueError:
        return set()
    if not isinstance(view, dict):
        return set()
    rows = [dict(zip(view.get("columns", []), row)) for row in view.get("rows", [])]
    rows.extend(view.get("records_in_source_order", []))
    keys = {identity(r.get(k)) for r in rows for k in ("link", "url", "html_url", "api_url", "question_url")}
    return {pin(k.encode()) for k in keys if k}


def audit(args):
    if not __debug__:
        raise RuntimeError("audit requires assertion checks enabled")
    protocol = read(HERE / "protocol.json")
    population = read(HERE / "membership.json")
    plan = read(args.ops / "plan.json")
    label = args.window
    entry = next(w for w in plan["windows"] if w["id"] == label)
    index = next(w["index"] for w in protocol["windows"] if w["id"] == label)
    mid = entry["mission"]
    run = args.ops / label
    state = args.state / mid
    contract = read(state / "contract.json")
    admitted = read(run / "admission.json")
    assert contract["goal"] == protocol["goal"] and [r["url"] for r in contract["public_request_channels"]] == [index]
    assert plan["protocol_sha256"] == population["protocol_sha256"] == pin((HERE / "protocol.json").read_bytes())
    assert plan["release"] == protocol["release"] and admitted["mission"] == mid
    assert admitted["prior_rounds"] == admitted["prior_entries"] == 0
    cold = read(run / ("cold-" + mid + ".json"))
    assert cold["mission"] == mid and cold["contract_sha256"] == admitted["contract_sha256"]
    assert cold["authenticated_seed_count"] == cold["final_group_reply_count"] == cold["private_plan_admissions"] == 1
    assert not cold["operator_redrives"] and cold["cold_replay"]["same_sql_dump"]
    assert all(cold["cold_replay"][k] == 0 for k in ("new_group_sends","new_private_dispatches","new_native_or_provider_requests"))
    eligible = set(population["windows"][label]["members_sha256"])
    native = set()
    native_pins = set()
    membership = read(run / "membership-proof.json")
    assert membership["mission"] == mid
    for cap in membership["native_exact_url_reads"]:
        if cap["status"] != 200 or cap["truncated"]:
            continue
        raw = (run / ("native-index-" + cap["sha256"] + ".json")).read_bytes()
        assert pin(raw) == cap["sha256"]
        keys = [pin(k.encode()) for k in members(label, json.loads(raw))]
        assert keys == cap["members_sha256"]
        native.update(keys)
        native_pins.add(cap["sha256"])
    rounds = []
    refs = {r["mission"]: r for r in cold["audited_round_summaries"]}
    sealed = {r["mission"]:r["sha256"] for r in cold["group_rounds"]["results"]}
    by_child = {p["mission"]:p for p in cold["independently_audited_projects"]}
    for file in sorted(state.rglob("group-round-result.json")):
        r = read(file)
        assert pin(canonical(r)) == sealed[r["mission"]]
        facts = r["ledger_facts"]
        assert pin(canonical(facts)) == refs[r["mission"]]["ledger_facts_sha256"]
        view = set()
        for cap in (r.get("planning_observations") or {}).get("captures", []):
            if cap.get("requested_url") == index and cap.get("sha256") in native_pins:
                view.update(projected(cap))
        projects = []
        for c in r["proposals"]:
            key, role = project_key(c)
            h = pin(key.encode()) if key else None
            ledger = c["ledger"]
            child = by_child[c["child"]]
            assert child["development_starts"] == ledger["development_starts"]
            projects.append(dict(child=c["child"], owner=c["owner"], request_key=key,
                identification=role, in_precommit_and_native=h in eligible & native if h else None,
                in_this_planner_projection=h in view if h else None,
                previously_proposed=h in population["prior_primary_sha256"] if h else None,
                work_sha256=c.get("work_sha256"), raw_vote=(ledger.get("independent_opinion") or {}).get("verdict"),
                effective_admission=ledger["admission"], finding=ledger["finding"],
                package_sha256=ledger["package_sha256"], development_starts=ledger["development_starts"],
                private_preflight=ledger["private_preflight"]))
        peer = r.get("peer") or {}
        rounds.append(dict(mission=r["mission"], verified_result_sha256=sealed[r["mission"]],
                           stop_peer=peer.get("status"), stop_further_rounds=r["stop_further_rounds"],
                           projects=projects))
    assert set(sealed) == {r["mission"] for r in rounds}
    totals = Counter()
    for ledger in cold["ledgers"]:
        totals.update(ledger["totals"])
    events = read(run / "shared-mission-rows.json")["journal"]
    times = {row["event"]:row["recorded_at_ns"] for row in events if row["mission"] == mid}
    raw_population = (args.ops / "sealed-indexes" / (label + ".json")).read_bytes()
    assert pin(raw_population) == population["windows"][label]["body_sha256"]
    assert [pin(k.encode()) for k in members(label, json.loads(raw_population))] == population["windows"][label]["members_sha256"]
    original = read(run / ("feishu-proof-" + mid + ".json"))
    assert original["native_parent_matches"] and original["exact_test_goal_verified"] and original["exact_reply_body_verified"]
    assert original["trigger_sha256"] == cold["group_trigger_sha256"] and original["reply_sha256"] == cold["final_group_reply_sha256"]
    return dict(window=label, mission=mid, release=protocol["release"], trigger_sha256=cold["group_trigger_sha256"],
                reply_sha256=cold["final_group_reply_sha256"], registered_members=len(eligible),
                in_authenticated_native_capture=len(eligible & native), rounds=rounds,
                authenticated_seed_count=cold["authenticated_seed_count"], original_reply_count=cold["final_group_reply_count"],
                operator_redrives=len(cold["operator_redrives"]), cold_replay=cold["cold_replay"],
                elapsed_seconds=round((times["private_group_reply_delivered"]-times["private_work_queued"])/1e9, 3),
                native_private_preflight_passes=sum(p["private_preflight"] is True for p in by_child.values()),
                original_task_verification="no_artifact_for_unseen_input" if not totals["private_packages"]
                                           else "requires_artifact_and_unseen_input_review",
                totals=dict(totals), invoice_amount=None)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("window", choices=["A","B"])
    p.add_argument("--ops", type=Path, required=True)
    p.add_argument("--state", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    args = p.parse_args()
    result = audit(args)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2)+"\n")
