"""Export read-only, redacted evidence from private_mission.py.

python3 private_mission_observation.py --state /private/ledger --output report.json
python3 private_mission_observation.py --state /private/ledger --baseline report.json
"""

import argparse
from contextlib import closing
import fcntl
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
from tempfile import NamedTemporaryFile
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from private_provider_statement import reconcile_statement


FORMAT = "private-mission-observation-v1"
TOKEN_FIELDS = ("prompt_tokens", "completion_tokens", "total_tokens")
DIGEST = re.compile(r"[0-9a-f]{64}")
URL = re.compile(r"https?://[^\s<>\"'，。；）]+", re.I)
SAFE_QUERY = {"q", "query", "page", "per_page", "limit", "sort", "order", "state",
              "since", "until", "tag", "tags", "site", "filter", "pagesize", "tab"}


def sha(data):
    return hashlib.sha256(data).hexdigest()


def digest(value):
    return sha(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode())


def fields(mapping, names):
    return {k: mapping[k] for k in names if k in mapping}


class Redact:
    def __init__(self, private_names):
        self.names = [value for value in private_names if isinstance(value, str) and value and value not in {"mac","ubuntu"}]

    def url(self, value):
        if not isinstance(value, str):
            return None
        try:
            parsed = urlsplit(value)
            host = parsed.hostname or ""
            if (parsed.scheme != "https" or parsed.username or parsed.password or parsed.port not in {None, 443}
                    or "." not in host or host.endswith((".local", ".internal", ".localhost"))
                    or host in self.names):
                return "[redacted-url]"
            try:
                if not ipaddress.ip_address(host).is_global:
                    return "[redacted-url]"
            except ValueError:
                pass
            parts = [(key, self.plain(val)) for key, val in parse_qsl(parsed.query) if key in SAFE_QUERY]
            return urlunsplit(("https", host, self.plain(parsed.path), urlencode(parts), ""))
        except ValueError:
            return "[redacted-url]"

    def plain(self, value):
        for item in self.names:
            value = value.replace(item, "[redacted-node]")
        value = re.sub(r"(?i)(?:\bBearer\s+|\b(?:api[_-]?key|access[_-]?token|password|secret)\s*[:=]\s*)[^\s&,;\]\)]+",
                       "[redacted-secret]", value)
        value = re.sub(r"\b(?:sk-|gh[pousr]_|github_pat_)[\w-]{12,}", "[redacted-secret]", value)
        value = re.sub(r"(?<![\w/])(?:/(?:Users|home|private|tmp|var|root)/|~/)[^\s,;\]\)]+", "[redacted-path]", value)
        return re.sub(r"[\w.+-]+@[\w.-]+\.[a-zA-Z]{2,}", "[redacted-email]", value)

    def text(self, value):
        if not isinstance(value, str):
            return None
        parts, last = [], 0
        for match in URL.finditer(value):
            parts.extend((self.plain(value[last:match.start()]), self.url(match[0])))
            last = match.end()
        parts.append(self.plain(value[last:]))
        return "".join(parts)


def terminal_usage(receipt):
    turns = receipt.get("turns") or []
    if receipt.get("status") not in {"completed", "failed"} or not turns or receipt.get("usage_status") == "unknown":
        return None
    counters = turns[-1].get("usage_cumulative")
    if not isinstance(counters, dict) or any(type(counters.get(k)) is not int or counters[k] < 0 for k in TOKEN_FIELDS):
        return None
    if counters["total_tokens"] <= 0 or counters["total_tokens"] != counters["prompt_tokens"] + counters["completion_tokens"]:
        return None
    if any((receipt.get("usage") or {}).get(k) != counters[k] for k in TOKEN_FIELDS):
        return None
    requests = receipt.get("provider_requests")
    if requests is not None:
        wire = [(r.get("provider_usage") or {}) for r in requests]
        if not wire or any(
                any(type(m.get(k)) is not int or m[k] < 0 for k in TOKEN_FIELDS)
                or m["total_tokens"] == 0 for m in wire):
            return None
        if any(sum(m[k] for m in wire) != counters[k] for k in TOKEN_FIELDS):
            return None
    return fields(counters, TOKEN_FIELDS)


def usage_summary(receipts):
    sessions = {}
    for receipt in receipts:
        sid = receipt["session_id"]
        counters = terminal_usage(receipt)
        if sid in sessions and sessions[sid] != counters:
            raise ValueError("conflicting cumulative counters in the same native session")
        sessions[sid] = counters
    known = [v for v in sessions.values() if v is not None]
    subtotal = {k: sum(v[k] for v in known) for k in TOKEN_FIELDS}
    measured = bool(sessions) and len(known) == len(sessions)
    return {"status": "reported" if measured else "unknown", "measured_sessions": len(known),
            "unknown_sessions": len(sessions)-len(known), "known_session_subtotal": subtotal,
            **{k: subtotal[k] if measured else None for k in TOKEN_FIELDS}, "cost": None}


def compare(current, previous):
    if (previous.get("format") != FORMAT or previous.get("mission") != current["mission"]
            or previous.get("contract_sha256") != current.get("contract_sha256")):
        raise ValueError("baseline must be an export of this mission")
    after, before = current["execution_ids"], previous["execution_ids"]
    if set(after) != set(before):
        raise ValueError("incompatible baseline counters")
    return {label: {key: (None if key == "provider_submissions" and
                          (current.get("provider_submission_coverage") != "complete"
                           or previous.get("provider_submission_coverage") != "complete")
                          else len(set(a[key])-set(b[key]))) for key in a}
            for label, a, b in (("additional", after, before), ("missing", before, after))}


def file_digest(path):
    return sha(path.read_bytes()) if path.is_file() and not path.is_symlink() else None


def receipt_evidence(path, row, route, redact, source_blobs):
    receipt = json.loads(path.read_bytes())
    mission, aid, binding = (row[k] for k in ("mission", "id", "binding"))
    expected = {"mission": mission, "attempt": aid, "binding": binding,
                "session_id": "hm-"+digest([mission, aid, binding]), "hostname": route["hostname"],
                "source_sha256": route["sha256"]}
    if any(receipt.get(k) != v for k, v in expected.items()):
        raise ValueError("worker identity or route fingerprint mismatch")
    if row["native_id"] and row["native_id"] != receipt.get("native_id"):
        raise ValueError("worker and ledger disagree about the native turn")
    turns = receipt.get("turns") or []
    if receipt.get("status") == "completed" and (not turns or not receipt.get("native_id")
            or turns[-1]["turn_id"] != receipt["native_id"]
            or turns[-1]["response"] != receipt.get("final_response")):
        raise ValueError("missing terminal native response")
    public = []
    for capture in receipt.get("captures", []):
        status = capture.get("status")
        succeeded = isinstance(status, int) and 200 <= status < 300 and not capture.get("error")
        fingerprint = capture.get("sha256")
        public.append({"requested_url": redact.url(capture.get("requested_url")), "url": redact.url(capture.get("url")),
                       "outcome": "success" if succeeded else "failed", "at": capture.get("at"),
                       "http_status": status, "error": redact.text(capture.get("error")),
                       "sha256": fingerprint, "bytes": capture.get("bytes"), "truncated": capture.get("truncated"),
                       "matches_frozen_bytes": fingerprint in source_blobs if fingerprint else None})
    observed = []
    for t in turns:
        answer = t.get("response")
        observed.append({**fields(t, ("turn_id", "at", "native_completed", "native_exit_reason")),
                         "response_sha256": sha(answer.encode()) if isinstance(answer,str) else None})
    entry = {**fields(receipt, ("session_id", "native_id", "native_entry", "status", "model", "source_sha256",
                               "started_at", "finished_at", "mode", "receipt_replay", "model_mode")),
             "receipt_sha256": file_digest(path), "provider_request_count": (
                 len(receipt["provider_requests"]) if isinstance(receipt.get("provider_requests"), list) else None),
             "turns": observed, "public_reads": public, "terminal_usage": terminal_usage(receipt),
             "terminal_error": redact.text(receipt.get("error")), "terminal_detail": redact.text(receipt.get("detail"))}
    return receipt, entry


def safe_proof(state, attempt, info):
    artifact = state/"artifacts"/digest(attempt)/"index.html"
    artifacts = {"artifact_sha256": file_digest(artifact)}
    smoke = artifact.parent/"smoke.json"
    if not smoke.exists():
        return artifacts
    receipt = json.loads(smoke.read_bytes())
    ref = receipt["receipt_sha256"]
    if not DIGEST.fullmatch(ref):
        raise ValueError("invalid browser receipt digest")
    raw = artifact.parent/"browser"/(ref+".json")
    if file_digest(raw) != ref:
        raise ValueError("browser receipt bytes do not match")
    original = json.loads(raw.read_bytes())
    if any(original.get(k) != receipt.get(k) for k in original) or original["artifact_sha256"] != artifacts["artifact_sha256"]:
        raise ValueError("browser proof differs from artifact or cached receipt")
    shots = []
    for shot in original.get("screenshots", []):
        image_hash = shot["sha256"]
        if not DIGEST.fullmatch(image_hash) or file_digest(raw.parent/(image_hash+".png")) != image_hash:
            raise ValueError("browser screenshot digest mismatch")
        shots.append(fields(shot, ("label", "bytes", "sha256")))
    artifacts["browser"] = {**fields(original, ("status", "started_at", "finished_at", "artifact_sha256",
                                                 "source_sha256", "plan_sha256")), "receipt_sha256": ref,
                            "steps": [{"op": step.get("step", {}).get("op"), "passed": step.get("passed")}
                                      for step in original.get("steps", [])], "screenshots": shots}
    if info.get("smoke") and info["smoke"].get("receipt_sha256") != ref:
        raise ValueError("runner and browser receipts disagree")
    return artifacts


def native_object(value):
    if isinstance(value, str) and value.strip().startswith(("```json\n","```\n")) and value.strip().endswith("```"):
        value = value.strip().partition("\n")[2][:-3].strip()
    return json.loads(value)


def inspect(state, db, contract, observation, active, statement=None):
    root = contract["mission"]
    if observation and observation.get("mission") != root:
        raise ValueError("runner observation references another mission")
    routes = contract["nodes"]
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type IN ('table','view')")}
    # Migrated ledgers expose original and repaired builds through the same view.
    starts_source = "native_development_attempts" if "native_development_attempts" in tables else "native_review_starts"
    start_rows = list(db.execute(f"SELECT mission,attempt,decision_id FROM {starts_source}"))
    development_ids = {row["attempt"] for row in start_rows}
    pins = ({r["attempt"]: dict(r) for r in db.execute("SELECT * FROM private_attempt_routes")}
            if "private_attempt_routes" in tables else {})
    revisions_by_mission = ({r["mission"]: dict(r) for r in db.execute("SELECT * FROM private_proposal_revisions")}
                            if "private_proposal_revisions" in tables else {})
    recovery_file = state / "recovery-contract.json"
    recovery = json.loads(recovery_file.read_bytes()) if recovery_file.is_file() else {}
    redact = Redact([r.get("hostname") for r in routes.values()])
    info = {v["mission"]: v for v in observation.get("projects", [])}
    ids = {"sessions": set(), "native_turns": set(), "development_starts": set(), "provider_submissions": set()}
    wire_coverage = True
    receipts, attempts, project_notes = [], [], {}
    planner = None
    registered_plan = (db.execute("SELECT attempt FROM private_parent_plans WHERE parent=?", (root,)).fetchone()
                       if "private_parent_plans" in tables else None)
    blobs = set()
    for blob in db.execute("SELECT sha256,bytes FROM native_review_sources"):
        if sha(blob["bytes"]) != blob["sha256"]:
            raise ValueError("frozen public source digest mismatch")
        blobs.add(blob["sha256"])
    for r in db.execute("""SELECT a.*, s.owner, b.node FROM attempts a JOIN steps s ON s.mission=a.mission AND s.id=a.step
                         JOIN bindings b ON b.id=a.binding ORDER BY a.rowid"""):
        if r["mission"] != root and not re.fullmatch(re.escape(root)+r"\.\d+", r["mission"]):
            continue
        node, aid, mission = r["node"], r["id"], r["mission"]
        is_build = aid in development_ids
        role = "development" if is_build else r["step"]
        attempt = {"mission": mission, "role": role, "owner": r["owner"], "node": node,
                   "attempt_id": aid, "state": r["state"], "native": None}
        attempts.append(attempt)
        if is_build:
            ids["development_starts"].add(aid)
        path = state/"receipts"/(digest(aid)+".json")
        if not path.is_file():
            continue
        route = routes[node]
        pin = pins.get(aid)
        researches = role == "proposal" or (role == "plan" and contract.get("planner_research") is True) or (
            role == "proposal-revision" and json.loads(r["payload"]).get("revision_reason") == "missing_proposer_captures")
        mode = pin["mode"] if pin else ("public_research" if researches else "closed")
        if mode == "closed":
            route = {**route, **contract.get("closed_nodes", {}).get(node, {})}
        if pin:
            if pin["version"] == 4:
                group = "closed_nodes" if mode == "closed" else "nodes"
                route = {**route, **recovery[group][node]}
            if pin["sha256"] != route["sha256"] or pin["owner"] != node or pin["mission"] != mission:
                raise ValueError("attempt route pin differs from frozen authority")
            attempt["worker_route"] = fields(pin, ("version","mode","sha256"))
        receipt, native = receipt_evidence(path, r, route, redact, blobs)
        if not is_build and receipt.get("payload_hash") != r["payload_hash"]:
            raise ValueError("worker input differs from ledger")
        requests = receipt.get("provider_requests")
        if not isinstance(requests, list):
            wire_coverage = False
        else:
            ids["provider_submissions"].update(digest([receipt["session_id"], i, req.get("body_sent")])
                for i,req in enumerate(requests) if req.get("body_sent"))
        if (role == "independent-review" or role.startswith("release-review")) and receipt.get("status") == "completed":
            try:
                vote = native_object(receipt["final_response"])
            except ValueError:
                vote = {}
            if isinstance(vote, dict):
                native["review"] = {"verdict": vote.get("verdict"), "reason": redact.text(vote.get("reason"))}
        receipts.append(receipt)
        attempt["native"] = native
        if native["turns"] or requests:
            ids["sessions"].add(native["session_id"])
        ids["native_turns"].update(t["turn_id"] for t in native["turns"] if t.get("turn_id"))
        if role in {"plan", "plan-revision", "plan-owner-revision", "proposal", "proposal-revision"} and receipt["status"] == "completed":
            try:
                out = native_object(receipt["final_response"])
            except ValueError:
                continue
            if role in ("plan", "plan-revision", "plan-owner-revision"):
                if contract.get("group_plan_owner_repair_v1") is True and (not registered_plan or aid != registered_plan[0]):
                    continue
                if role == "plan-owner-revision":
                    from private_plan_owner_repair import verified_revision
                    from private_mission_lineage import _plan
                    verified_revision(db, state, contract)
                    if _plan(db, root, aid, contract["lead"], contract["goal"]) != out:
                        raise ValueError("registered owner correction differs from native plan")
                if contract.get("group_ledger_summary_v1") is True:
                    from private_ledger_summary import projected_plan
                    out = projected_plan(out)
                if observation.get("plan") is not None and out != observation["plan"]:
                    raise ValueError("runner plan differs from native terminal plan")
                planner = {"attempt_id": aid, "native_turn": native["native_id"], "rationale": redact.text(out.get("rationale")),
                           "research_mode": mode, "public_reads": native["public_reads"],
                           "assignments": [{"owner": a["owner"], "objective": redact.text(a["objective"])}
                                           for a in out.get("assignments", [])]}
                if role in ("plan-revision", "plan-owner-revision"):
                    prior_id = json.loads(r["payload"])["revision_of"]
                    prior_state = "failed" if role == "plan-revision" else "completed"
                    original = next(a for a in attempts if a["attempt_id"] == prior_id and a["role"] == "plan" and a["state"] == prior_state)
                    planner.update(revision_of=prior_id, public_reads=original["native"]["public_reads"])
            else:
                project_notes[mission] = {k: redact.text(out[k]) for k in ("proposal","criteria","stop_reason") if k in out}
                if contract.get("group_ledger_summary_v1") is True and "stop_reason" in out:
                    from private_group_stop_reason import describe
                    finding = describe({"archive_reason": out["stop_reason"]},
                                       citation_handoff=contract.get("group_citation_handoff_v1") is True)
                    project_notes[mission].update(stop_reason=finding or "调查者选择停止",
                                                  native_stop_sha256=digest(out["stop_reason"]))
    projects = []
    standalone = {root} if db.execute("SELECT 1 FROM native_review_revisions WHERE mission=? LIMIT 1", (root,)).fetchone() else set()
    missions = sorted({a["mission"] for a in attempts if a["mission"] != root} | set(info) | standalone)
    for mission in missions:
        meta = info.get(mission, {})
        starts = [fields(dict(r), ("attempt", "decision_id")) for r in start_rows if r["mission"] == mission]
        decisions = []
        for row in db.execute("SELECT * FROM native_review_decisions WHERE mission=? ORDER BY version", (mission,)):
            vote = json.loads(row["body"])
            decisions.append({**fields(vote, ("verdict", "review_attempt")), "decision_id": row["decision_id"],
                              "revision": row["revision"], "reason": redact.text(vote.get("reason"))})
        revisions = []
        for rev in db.execute("SELECT revision,version,packet FROM native_review_revisions WHERE mission=? ORDER BY version", (mission,)):
            frozen = json.loads(rev["packet"])
            revisions.append({"revision": rev["revision"], "version": rev["version"],
                              "sources": [{"url":redact.url(src["url"]), "sha256":src["sha256"], "bytes":src["length"],
                                           "verified":src["sha256"] in blobs} for src in frozen["sources"]]})
        builds = []
        for start in starts:
            matching_summary = meta if meta.get("build_attempt") == start["attempt"] else {}
            data = safe_proof(state, start["attempt"], matching_summary)
            recorded = db.execute("SELECT result FROM steps WHERE result_attempt=?", (start["attempt"],)).fetchone()
            if recorded and recorded["result"]:
                development = json.loads(recorded["result"])
                if development.get("sha256") != data["artifact_sha256"]:
                    raise ValueError("development receipt and on-disk artifact differ")
                if data.get("browser") and data["browser"]["plan_sha256"] != digest({"steps": development["steps"]}):
                    raise ValueError("development contract and executed browser steps differ")
            candidate = db.execute("SELECT * FROM release_candidates WHERE attempt=?", (start["attempt"],)).fetchone()
            if candidate:
                checksum = candidate["sha256"]
                if sha(candidate["bundle"]) != checksum or file_digest(state/"packages"/(checksum+".zip")) != checksum:
                    raise ValueError("private release bundle digest mismatch")
                data["candidate_sha256"] = checksum
                acceptance = db.execute("SELECT decision FROM release_acceptance WHERE candidate=?", (checksum,)).fetchone()
                if acceptance:
                    acceptance = json.loads(acceptance[0])
                    data["release_review"] = {**fields(acceptance, ("verdict", "review_attempt")),
                                              "reason": redact.text(acceptance.get("reason"))}
                    data["current_release_state"] = acceptance["verdict"]
                    if revisions and candidate["revision"] != revisions[-1]["revision"]:
                        data["current_release_state"] = "superseded"
                    if "release_qa_failures" in tables:
                        invalidations = [r[0] for r in db.execute(
                            "SELECT receipt_sha256 FROM release_qa_failures WHERE candidate=? ORDER BY receipt_sha256", (checksum,))]
                        if invalidations:
                            data.update(current_release_state="invalidated_by_qa", invalidation_receipts=invalidations)
                data["external_intents"] = [dict(r) for r in db.execute(
                    "SELECT action,state FROM release_intents WHERE candidate=? ORDER BY action", (checksum,))]
            builds.append({**start, **data})
        link = revisions_by_mission.get(mission)
        failure = None
        if meta.get("release_blocked") == "independent_review_unavailable":
            from private_empty_review_retry import blocked_result
            if meta != blocked_result(db, mission):
                raise ValueError("observed independent review failure differs from its native evidence")
            failure = dict(mission=mission, **meta["review_failure"])
        projects.append({"mission": mission, **project_notes.get(mission, {}),
                         **({"review_failure": failure} if failure else {}), "proposal_revision": (
                            fields(link, ("previous","successor","reason","receipt_hash","inputs_hash")) if link else None), "frozen_revisions": revisions, "reviews": decisions,
                         "development_starts": len(starts), "builds": builds,
                         "runner_outcome": {k: redact.text(meta[k]) for k in ("admission", "archive_reason", "release_blocked",
                                                                            "error", "reason") if k in meta},
                         "external_delivery": {k: {key:redact.text(value) for key,value in v.items() if key in {"state","reason"}}
                                               for k,v in meta.get("external", {}).items() if k in {"publish","promote"}}})
    usage = usage_summary(receipts)
    missing = sum(a["native"] is None for a in attempts)
    if missing:
        usage.update(status="unknown", **dict.fromkeys(TOKEN_FIELDS))
    usage["attempts_without_receipts"] = missing
    usage["billing"] = reconcile_statement(receipts, statement, incomplete=bool(missing or active or not attempts))
    usage["cost"] = usage["billing"]["amounts"]
    parent_summary = None
    if "private_parent_summaries" in tables:
        persisted = db.execute("SELECT receipt FROM private_parent_summaries WHERE parent=?", (root,)).fetchone()
        if persisted:
            final = json.loads(persisted[0])
            parent_summary = {**fields(final, ("attempt","native_id","lead","plan_attempt","input_hash")),
                              "summary":redact.text(final.get("summary"))}
    parent_exit = None
    exit_row = db.execute("SELECT details FROM journal WHERE mission=? AND event='parent_budget_exhausted'",
                          (root,)).fetchone()
    if exit_row:
        marker = json.loads(exit_row[0])
        parent_exit = marker["result"]
        if digest(parent_exit) != marker["result_sha256"]:
            raise ValueError("parent budget exit does not match its journal fingerprint")
    return {"format": FORMAT, "parent_exit": parent_exit, "mission": root, "contract_sha256": digest(contract), "goal": redact.text(contract.get("goal")), "planning": planner, "parent_summary":parent_summary,
            "runner_active": active, "runner_observation_present": bool(observation), "attempts": attempts,
            "projects": projects, "provider_submission_coverage": "complete" if wire_coverage and attempts and not missing else "partial",
            "execution_ids": {k: sorted(v) for k,v in ids.items()}, "usage": usage}


def report(state, baseline=None, *, statement=None):
    state = state.resolve()
    with (state/"runner.lock").open("rb") as lock, closing(sqlite3.connect((state/"mission.sqlite").as_uri()+"?mode=ro", uri=True)) as db:
        try:
            fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
            active = False
        except BlockingIOError:
            active = True
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        path = state/"observation.json"
        observation = json.loads(path.read_bytes()) if path.is_file() else {}
        result = inspect(state, db, json.loads((state/"contract.json").read_bytes()), observation, active, statement)
        result["replay_comparison"] = compare(result, baseline) if baseline else None
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--statement", type=Path, help="normalized provider statement CSV for per-response billing reconciliation")
    parser.add_argument("--baseline", type=Path, help="previous export for the same mission")
    parser.add_argument("--require-fixed-sample", action="store_true",
                        help="verify complete fixed Stack Exchange sample coverage, exit 2 on partial or out-of-scope reads")
    parser.add_argument("--output", type=Path, help="output outside the private runner state (default stdout)")
    args = parser.parse_args()
    if args.output and args.output.resolve().is_relative_to(args.state.resolve()):
        parser.error("write the export outside the private runner state")
    result = report(args.state, json.loads(args.baseline.read_bytes()) if args.baseline else None, statement=args.statement)
    if args.require_fixed_sample:
        from private_fixed_sample import audit
        result["fixed_sample_coverage"] = audit(args.state)
    content = json.dumps(result, ensure_ascii=False, indent=2)+"\n"
    if args.output:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=args.output.parent, delete=False) as temp:
            temp.write(content)
            temp.flush()
            os.fsync(temp.fileno())
        os.replace(temp.name, args.output)
    else:
        sys.stdout.write(content)
    if args.require_fixed_sample and not result["fixed_sample_coverage"]["claim_admitted"]:
        raise SystemExit(2)


if __name__ == "__main__":
    main()
