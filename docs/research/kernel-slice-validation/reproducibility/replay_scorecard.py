"""Summarize original work, keeping private order QA and requester outcomes independent."""

from contextlib import closing
from pathlib import Path
import json
import sqlite3


def database(path):
    return sqlite3.connect(path.as_uri()+"?mode=ro", uri=True)


def original_cost(ledgers, scopes, missing):
    if ledgers is not None:
        totals = [ledger["totals"] for ledger in ledgers]
        return dict(provider_requests=sum(t["provider_requests"] for t in totals),
                    reported_tokens=sum(t["reported_tokens"] for t in totals),
                    native_gets=sum(t["native_gets"] for t in totals),
                    unreported_usage_attempts=sum(t.get("unreported_usage_attempts",0) for t in totals),
                    invoiced_currency_amount=None)
    requests = tokens = gets = 0
    unreported = set()
    seen = set()
    for path in scopes:
        for file in (path/"receipts").glob("*.json"):
            item = json.loads(file.read_bytes())
            attempt = item["attempt"]
            if attempt in seen:
                raise ValueError("duplicate native attempt in suspended cost audit")
            seen.add(attempt)
            requests += len(item["provider_requests"])
            gets += len(item["captures"])
            if item["usage"] is None:
                unreported.add(attempt)
            else:
                tokens += item["usage"]["total_tokens"]
    return dict(provider_requests=requests, reported_tokens=tokens, native_gets=gets,
                unreported_usage_attempts=len(unreported | (set(missing) - seen)),
                invoiced_currency_amount=None)


def summarize(shared, state_tree, mid, reference, exported=None):
    root = state_tree/mid
    paths = list(sorted(root.rglob("mission.sqlite")))
    peer = root.with_name(root.name+".stop-review")
    if peer.exists():
        paths.extend(sorted(peer.rglob("mission.sqlite")))
    scopes = [p.parent for p in paths]
    packages, missing, candidates = [], set(), {}
    starts = 0
    for path in paths:
        with closing(database(path)) as db:
            packages.extend(r[0] for r in db.execute("SELECT sha256 FROM release_candidates"))
            starts += db.execute("SELECT count(*) FROM native_development_attempts").fetchone()[0]
            missing.update(a[0] for a in db.execute("SELECT id FROM attempts WHERE state='unknown'"))
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='private_child_assignments'").fetchone():
                continue
            for child, raw in db.execute("SELECT child,result FROM private_child_assignments WHERE result IS NOT NULL"):
                value = json.loads(raw)
                opinion = (value.get("raw_review") or value.get("decision") or {}).get("verdict")
                candidates[child] = dict(mission=child, native_opinion=opinion,
                                         admission=(value.get("decision") or {}).get("verdict") or "not_admitted",
                                         blocked_reason=value.get("release_blocked") or value.get("archive_reason"))
    rows = shared.execute("SELECT event,recorded_at_ns FROM journal WHERE mission=? ORDER BY seq", (mid,)).fetchall()
    queued, = [ns for kind,ns in rows if kind == "private_work_queued"]
    finished = [ns for kind,ns in rows if kind in {"private_group_reply_delivered","private_work_blocked"}][-1]
    goal, failures = shared.execute("SELECT json_extract(contract,'$.goal'),failures FROM private_group_jobs WHERE mission=?", (mid,)).fetchone()
    import hashlib
    annotations = reference["assessments"][mid]
    projects = exported["independently_audited_projects"] if exported else []
    order_pass = sum(p["private_preflight"] is True for p in projects) if exported else None
    for p in projects:
        entry = candidates.setdefault(p["mission"], dict(mission=p["mission"], native_opinion=None))
        entry.update(admission=p["verdict"] or "not_admitted", development_starts=p["development_starts"],
                     order_preflight_passed=p["private_preflight"], verified_status=p["verified_status"])
    # Summarize every receipt-validated stop reason, excluding unconstrained native prose.
    for c in candidates.values():
        reason = c.get("blocked_reason")
        if not isinstance(reason,str) or not reason.isascii() or len(reason)>90:
            c.pop("blocked_reason",None)
    if exported:
        if starts != sum(l["totals"]["development_starts"] for l in exported["ledgers"]):
            raise ValueError("development count differs from audited worker ledger")
        if len(packages) != sum(l["totals"]["private_packages"] for l in exported["ledgers"]):
            raise ValueError("package count differs from audited worker ledger")
    return dict(mission_goal_sha256=hashlib.sha256(json.dumps(goal,ensure_ascii=False).encode()).hexdigest(),
                requester_task=annotations["requester_task"], task_outcome=annotations["task_outcome"],
                stop_class=annotations["stop_class"], stop_basis=annotations["stop_basis"],
                externally_confirmed_user_completions=0, gate_results=list(candidates.values()),
                development_starts=starts, package_sha256=sorted(packages), frozen_order_passes=order_pass,
                seed_origin=exported["seed_origin"] if exported else annotations["seed_origin"],
                operator_redrives=sum(kind=="private_operator_redrive" for kind,_ in rows),
                controller_failures=failures, unlogged_human_assistance=None,
                runtime_seconds=round((finished-queued)/1e9,3),
                cost=original_cost(exported["ledgers"] if exported else None, scopes, missing))
