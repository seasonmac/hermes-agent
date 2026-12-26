"""Read-only progress facts for private group reports, planning history and stop challenges."""
from contextlib import closing
from hashlib import sha256
import json

from collab_runtime.native_review import _terminal
from collab_runtime.store import digest

FLAG = "group_ledger_summary_v1"
STOP_CONTRACT = (
    "A prior native opinion is a research decision. Only ledger_facts establishes builds, packages or acceptance. "
    "To recommend ending all remaining research rounds for lack of supported demand, include stop_basis in "
    "your stop_reason object: {kind:'insufficient_evidence',url:'...',quote:'...'} with a literal passage "
    "from a current parent_source_evidence capture, or {kind:'source_unavailable',url:'...'} for a failed "
    "current parent read. Cite only evidence material to your independent conclusion. You may stop this "
    "investigation without a whole-group stop_basis."
)


def _read(path):
    return json.loads(path.read_bytes())


def _project(state, db, cfg, child, result):
    from private_browser_replay import audit as browser_audit
    from private_mission_portfolio import bundle_check

    opinion = None
    if cfg.get("group_empty_review_retry_v1") is True:
        from private_empty_review_retry import effective_review
        review_id = effective_review(db, child, cfg)
    else:
        review = db.execute("SELECT id FROM attempts WHERE mission=? AND step='independent-review' "
                            "AND state='completed'", (child,)).fetchone()
        review_id = review[0] if review else None
    if review_id:
        actor, vote, packet = _terminal(db, child, review_id)
        frozen = packet["review_packet"]
        if actor["agent"] == frozen["author"]["agent"] or vote.get("revision") != frozen["revision"]:
            raise ValueError("independent opinion does not bind its proposal")
        opinion = dict(attempt=review_id, native_turn=actor["native_id"], reviewer=actor["agent"],
                       verdict=vote.get("verdict"), response_sha256=digest(vote))
    decision = db.execute("SELECT body FROM native_review_decisions WHERE mission=? ORDER BY version DESC LIMIT 1",
                          (child,)).fetchone()
    decision = json.loads(decision[0]) if decision else None
    if result.get("error") != "stop_review_budget_exhausted" and result.get("decision") != decision:
        raise ValueError("effective admission differs from the returned ledger decision")
    if decision:
        actor, final_vote, _ = _terminal(db, child, decision["review_attempt"])
        if (not opinion or actor["agent"] != opinion["reviewer"] or final_vote.get("revision") != decision["revision"]
                or final_vote.get("verdict") != decision["verdict"] or final_vote.get("reason") != decision["reason"]):
            raise ValueError("effective admission differs from its native decision")
    starts = db.execute("SELECT count(*) FROM native_development_attempts WHERE mission=?", (child,)).fetchone()[0]
    if starts != result["development_starts"]:
        raise ValueError("development starts disagree with ledger")
    packages = []
    for pin, bundle in db.execute("SELECT sha256,bundle FROM release_candidates WHERE mission=? ORDER BY rowid", (child,)):
        if sha256(bundle).hexdigest() != pin or sha256((state / "packages" / (pin + ".zip")).read_bytes()).hexdigest() != pin:
            raise ValueError("packaged candidate differs from ledger")
        packages.append(pin)
    passed = bundle_check(state, db, child, result, require_peer=bool(cfg.get("independent_browser_qa")
                          or "peer_browser_revision_v1" in cfg), require_coverage=cfg.get("private_acceptance_coverage_v1") is True)
    checks = browser_audit(state, child) if starts else []
    preflight = "not_run"
    if passed:
        if not starts or not decision or decision["verdict"] != "PASS":
            raise ValueError("private acceptance lacks admitted development")
        preflight = "passed"
    elif result.get("release_acceptance", {}).get("verdict") == "HOLD" or (
            any(c.get("status") == "failed" for c in checks) or result.get("release_blocked") == "independent_browser_failed"):
        preflight = "failed"
    elif any(c.get("verification") == "anchored" for c in checks) or packages:
        preflight = "incomplete"
    from private_group_stop_reason import describe as stop_finding
    finding = stop_finding(result, citation_handoff=cfg.get("group_citation_handoff_v1") is True)
    if result.get("release_blocked") == "independent_review_unavailable":
        from private_empty_review_retry import blocked_result
        if result != blocked_result(db, child):
            raise ValueError("independent review stop differs from native failure evidence")
    if cfg.get("group_review_evidence_handoff_v2") is True and result.get("release_blocked") == "unverified_development_conditions":
        from private_acceptance_coverage import blocked_admission
        coverage_block = blocked_admission(db, child, result["revision"])
        if result != coverage_block:
            raise ValueError("reported coverage block differs from the frozen review")
        missing = "、".join(map(str, coverage_block["admission_coverage"]["missing"]))
        finding = f"独立评审未提供可核验的验收依据（条件 {missing}）"
        alignment = coverage_block["admission_coverage"].get("demand_alignment", {})
        if alignment.get("verified") is False:
            finding = alignment["reason"]
    if cfg.get("group_demand_alignment_v1") is True and result.get("release_blocked") == "unverified_release_conditions":
        alignment = result.get("release_coverage", {}).get("demand_alignment", {})
        if alignment.get("verified") is False:
            finding = alignment["reason"]
    return dict(mission=child, independent_opinion=opinion, admission_attempt=decision["review_attempt"] if decision else None,
                finding=finding, admission=decision["verdict"] if decision else "not_admitted",
                development_starts=starts, package_sha256=packages, private_preflight=preflight,
                release_blocked=result.get("release_blocked"))


def _facts(mission, projects):
    return dict(mission=mission, projects=projects, development_starts=sum(p["development_starts"] for p in projects),
                packages=sum(len(p["package_sha256"]) for p in projects),
                private_preflight_passes=sum(p["private_preflight"] == "passed" for p in projects))


def ledger_facts(state, config=None):
    """Read one ordinary or stop-review ledger. Never invokes a worker, browser or external source."""
    from private_group_reference import source_db

    cfg = _read(state / "contract.json") if config is None else config
    mission = cfg["mission"]
    with closing(source_db(state)) as db:
        if cfg.get("challenge_stop"):
            child = cfg["challenge_stop"]["child"]
            result = _read(state / "challenge-result.json")
            from private_stop_challenge import adjudicate
            adjudicate(state, cfg, result)
            return _facts(mission, [_project(state, db, cfg, child, result)])
        rows = db.execute("SELECT child,result,evidence FROM private_child_assignments WHERE parent=? ORDER BY ordinal",
                          (mission,)).fetchall()
        projects = []
        review_exit = None
        if cfg.get("group_empty_review_retry_v1") is True and any(r["result"] is None for r in rows):
            from private_review_failure_terminal import child_exit
            review_exit = child_exit(db, cfg)
        for child, result, evidence in rows:
            if result is None and review_exit:
                continue
            result = json.loads(result)
            if digest(result) != json.loads(evidence)["result_sha256"]:
                raise ValueError("project differs from its returned evidence")
            projects.append(_project(state, db, cfg, child, result))
        return _facts(mission, projects)


def describe(facts):
    items = []
    preflights = {"not_run": "未运行", "incomplete": "未完成", "failed": "未通过", "passed": "通过"}
    for project in facts["projects"]:
        opinion = project["independent_opinion"]
        items.append(f"{project['mission']}：独立原生意见 {opinion['verdict'] if opinion else '无'}，"
                     f"有效准入 {project['admission'] if project['admission'] != 'not_admitted' else '未获准入'}，"
                     f"私有预检{preflights[project['private_preflight']]}。" +
                     ((project["finding"] + "。") if project["finding"] else ""))
    return ("".join(items) + f"研发启动 {facts['development_starts']} 次，已打包 {facts['packages']} 个，"
            f"私有预检通过 {facts['private_preflight_passes']} 个。")


def projected_plan(plan):
    assignments = plan["assignments"]
    return dict(assignments=assignments, rationale=f"规划者登记了 {len(assignments)} 项调查分派。",
                native_rationale_sha256=digest(plan.get("rationale")),
                **({"stop_further_rounds": plan["stop_further_rounds"]} if "stop_further_rounds" in plan else {}))


def summary_input(state, cfg, payload):
    facts = ledger_facts(state, cfg)
    return dict(payload, ledger_facts=facts, plan={"assignments_count": len(facts["projects"])},
                children=facts["projects"], response_contract=payload["response_contract"] +
                " Count only ledger_facts. A raw PASS without effective admission does not start development.")


def stop_basis(state, config, result):
    """A whole-goal stop outside the round cap needs a peer-cited record from the bound parent handoff."""
    from private_group_reference import source_db

    if not result.get("archive_reason"):
        return None
    child = config["challenge_stop"]["child"]
    with closing(source_db(state)) as db:
        original = db.execute("SELECT id,payload_hash FROM attempts WHERE mission=? AND step='proposal' AND state='completed'",
                              (child,)).fetchone()
        if not original:
            return None
        actor, answer, payload = _terminal(db, child, original[0])
    proof = answer.get("stop_basis")
    if (digest(payload) != original["payload_hash"] or actor["agent"] != config["challenge_stop"]["challenger"] or answer.get("stop_reason") != result["archive_reason"]
            or not isinstance(proof, dict) or not isinstance(proof.get("url"), str)):
        return None
    return current_basis(payload, proof, original[0])


def current_basis(payload, proof, attempt):
    for cap in payload.get("parent_source_evidence", {}).get("captures", []):
        if cap.get("requested_url") != proof["url"]:
            continue
        if proof.get("kind") == "source_unavailable" and (cap.get("error") or (isinstance(cap.get("status"), int) and cap["status"] >= 400)):
            return dict(kind="source_unavailable", url=proof["url"], attempt=attempt, status=cap.get("status"))
        quote = proof.get("quote")
        if (proof.get("kind") == "insufficient_evidence" and cap.get("url") == proof["url"] and cap.get("status") == 200
                and cap.get("truncated") is False and cap.get("sha256") and isinstance(quote, str) and quote.strip()
                and quote in cap.get("excerpt", "")):
            return dict(kind="insufficient_evidence", url=proof["url"], attempt=attempt, sha256=cap["sha256"],
                        quote_sha256=digest(quote))
    return None


def _candidate(entry, native_reasons):
    clean = {k: v for k, v in entry.items() if k not in ("reason", "archive_reason", "independent_opinion")}
    investigation = clean.get("investigation")
    if investigation:
        clean["investigation"] = dict(investigation, gaps=[g for g in investigation["gaps"] if g not in native_reasons])
    return clean


def project_history(state, record):
    """Project a verified current or historical round, without rewriting its frozen record."""
    from private_group_reference import source_db

    cfg = _read(state / "contract.json")
    facts = ledger_facts(state, cfg)
    peer = record.get("peer")
    reasons = set()
    references = {}
    with closing(source_db(state)) as db:
        for kind, sql, field in [
            ("planner", "SELECT attempt FROM private_parent_plans WHERE parent=?", "rationale"),
            ("summary", "SELECT attempt FROM private_parent_summaries WHERE parent=?", "summary"),
        ]:
            row = db.execute(sql, (facts["mission"],)).fetchone()
            if row:
                actor, native, _ = _terminal(db, facts["mission"], row[0])
                references[kind] = dict(attempt=row[0], native_turn=actor["native_id"], text_sha256=digest(native[field]))
        for row in db.execute("SELECT result FROM private_child_assignments WHERE parent=? AND result IS NOT NULL", (facts["mission"],)):
            item = json.loads(row[0])
            reasons.update([item.get("archive_reason"), item.get("decision", {}).get("reason")])
    if peer:
        archive = state.with_name(state.name + ".stop-review")
        peer_cfg = _read(archive / "contract.json")
        result = _read(archive / "challenge-result.json")
        if digest(result) != peer["result_sha256"]:
            raise ValueError("stop result differs from linked round")
        facts = _facts(facts["mission"], facts["projects"] + ledger_facts(archive, peer_cfg)["projects"])
        reasons.update([result.get("archive_reason"), result.get("decision", {}).get("reason")])
        peer = {k: v for k, v in peer.items() if k != "reason"}
        peer["stop_basis"] = stop_basis(archive, peer_cfg, result)
        if result.get("archive_reason"):
            with closing(source_db(archive)) as db:
                child = result["mission"]
                for row in db.execute("SELECT id FROM attempts WHERE mission=? AND step IN ('proposal','proposal-revision') "
                                      "AND state='completed' ORDER BY rowid DESC", (child,)):
                    actor, native, _ = _terminal(db, child, row[0])
                    if native.get("stop_reason") == result["archive_reason"]:
                        references["peer_stop"] = dict(attempt=row[0], native_turn=actor["native_id"],
                                                       text_sha256=digest(native["stop_reason"]))
                        break
    if cfg.get("group_citation_handoff_v1") is True and "peer_stop" in references:
        from private_challenger_handoff import observations
        observed = observations(archive, peer_cfg, result, references["peer_stop"])
        if observed["out_of_scope_reads"]:
            scoped = {(c.get("url"), c.get("sha256")) for c in observed["captures"]}
            record = dict(record, sources=[s for s in record["sources"] if s["node"] != observed["author"]
                          or s["role"] not in ("proposal", "proposal-revision") or (s["url"], s["sha256"]) in scoped])
        record = dict(record, challenger_observations=observed)
    projects = {p["mission"]: p for p in facts["projects"]}
    proposals = [dict(_candidate(entry, reasons), ledger=projects[entry["child"]]) for entry in record["proposals"]]
    summary = "" if "summary_failure" in record else describe(facts)
    group_outcome = (record["group_outcome"]
                     if "repeat_planning_stop" in record or "summary_failure" in record else summary)
    if peer and peer["status"] == "independent_challenger_upheld_stop":
        group_outcome += ("同伴以当前来源为据，独立复核后维持停止。" if peer["stop_basis"] else
                          "同伴停止了本次调查；现有回执未证实可提前结束其余轮次。")
    if cfg.get("group_review_evidence_handoff_v2") is True:
        from private_round_review_handoff import planning_observations
        observed = planning_observations(state, cfg, peer=peer)
        if observed is not None:
            record = dict(record, planning_observations=observed)
    return dict(record, summary=summary, ledger_facts=facts, group_outcome=group_outcome,
                native_narrative_refs=references, lead_rationale="",
                proposals=proposals, peer=peer, private_ready=facts["private_preflight_passes"] > 0)
