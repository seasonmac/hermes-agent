"""Freeze same-group independent findings at admission and disclose them only after request selection."""
from contextlib import closing
from html import unescape
import json
from pathlib import Path
import sqlite3

from collab_runtime.native_results import goal_result
from collab_runtime.native_review import _raw_source, _terminal
from collab_runtime.store import canonical, digest
from private_group_reference import source_db
from private_group_rounds import file_json, limit, round_contract, round_history, verified_rounds
from private_investigation_history import material, record_key
from private_primary_evidence_identity import verified
from private_mission_transport import submission_receipt_digest
from private_review_quote_repair import _receipt

FLAG = "group_demand_alignment_v1"
SNAPSHOT = "prior_demand_snapshot_v1"
MAX_FINDINGS = 8


def _scope(db, mission, attempt):
    rows = db.execute("SELECT details FROM journal WHERE mission=? AND subject=? AND event='feishu_turn_dispatched'",
                      (mission, attempt)).fetchall()
    if len(rows) != 1:
        raise ValueError("prior demand scope lacks an authenticated group dispatch")
    event = json.loads(rows[0][0])
    return tuple(event[k] for k in ("chat", "receiving_app", "node"))


def _channels(config):
    return sorted({s["url"] for s in config.get("public_request_channels", [])})


def _job(db, mid):
    return db.execute("SELECT j.*,s.directory FROM private_group_jobs j JOIN private_group_storage s USING(mission) "
                      "WHERE mission=?", (mid,)).fetchone()


def _queued(db, job, config):
    marks = db.execute("SELECT details FROM journal WHERE mission=? AND subject=? AND event='private_work_queued'",
                       (job["mission"], job["attempt"])).fetchall()
    if (len(marks) != 1 or json.loads(marks[0][0]) != {"trigger": job["trigger"], "contract_sha256":digest(config)}
            or config["mission"] != job["mission"]):
        raise ValueError("prior demand job differs from the authenticated queue")


def _rounds(job, cfg, status, pinned_count=None):
    root = Path(job["directory"])
    # A group can exhaust its retries before any private round has committed a result.
    if status == "blocked" and (pinned_count == 0 or (pinned_count is None and not (root/"group-round-result.json").exists())):
        return []
    if file_json(root / "contract.json") != cfg:
        raise ValueError("prior demand contract differs from the admitted group")
    if status == "settled":
        completed = json.loads(job["completion"])
        if not limit(cfg):
            return [(root, round_history(root, completed))]
        _, ledgers = verified_rounds(root, cfg, completed)
        return [(folder, file_json(folder / "group-round-result.json")) for folder, _ in ledgers]
    rounds = []
    for i in range(pinned_count if pinned_count is not None else 1 + limit(cfg)):
        folder = root if i == 0 else root / f"opportunity-round-{i}"
        path = folder / "group-round-result.json"
        if not path.exists() and pinned_count is None:
            break
        expected, pointer = round_contract(cfg, [r for _, r in rounds])
        if file_json(folder/"contract.json") != expected or file_json(folder/"group-round-input.json") != pointer:
            raise ValueError("completed prior round differs from its authorized prefix")
        checked = round_history(folder, file_json(folder/"group-round-completion.json"))
        if file_json(path) != checked:
            raise ValueError("completed prior round differs from its native conclusion")
        rounds.append((folder, checked))
    return rounds


def _candidate(folder, result, origin, history, candidate):
    decision = result.get("decision") or {}
    review = decision.get("review_attempt") or (result.get("raw_review") or {}).get("attempt")
    if not review:
        return None
    child = candidate["child"]
    with closing(source_db(folder)) as db:
        actor, vote, payload = _terminal(db, child, review)
        review_receipt = _receipt(db, child, review)
        if goal_result(dict(review_receipt, wire_format="json-or-single-fence"), "hermes") != vote:
            raise ValueError("prior demand opinion differs from the native review receipt")
        row = db.execute("SELECT packet FROM native_review_revisions WHERE mission=? AND revision=?",
                         (child, result["revision"])).fetchone()
        packet = json.loads(row[0])
        proposal = packet["proposal"]
        if (payload.get("review_packet") != packet or vote.get("revision") != packet["revision"]
                or actor["agent"] == packet["author"]["agent"] or (actor["authority"], actor["session"]) ==
                (packet["author"]["authority"], packet["author"]["session"])):
            raise ValueError("prior demand review differs from the independent native decision")
        sources = {src["url"]: _raw_source(db, src) for src in packet["sources"]}
        author, original, _ = _terminal(db, child, packet["proposal_attempt"])
        author_receipt = _receipt(db, child, packet["proposal_attempt"])
        if (author != packet["author"] or original != proposal or
                goal_result(dict(author_receipt, wire_format="json-or-single-fence"), "hermes") != original):
            raise ValueError("prior demand source differs from its native proposal")
        handoff = payload.get("proposer_evidence_handoff", {})
        receipts = [author_receipt]
        if handoff:
            receipts.append(_receipt(db, child, handoff["recheck_attempt"]))
        primary = verified(proposal, sources, receipts=receipts, frozen_sources=packet["sources"], stack_question=True)
        if not primary:
            return None
        if primary != payload.get("primary_request_evidence"):
            raise ValueError("prior demand primary differs from the independent review")
        if handoff:
            from private_feishu_observation import audited_review_handoff
            audited_review_handoff(db, folder, child, payload)
    source = primary["source_url"]
    gap = proposal.get("evidence_gap", "")
    pin = digest(history)
    entry = dict(request_key=record_key(source, stack_question=True), origin_mission=origin,
                 round_mission=history["mission"], round_sha256=pin, child=child, revision=packet["revision"],
                 proposal_attempt=packet["proposal_attempt"], review_attempt=review, native_turn=actor["native_id"],
                 review_receipt_sha256=submission_receipt_digest(review_receipt),
                 proposal_receipt_sha256=submission_receipt_digest(author_receipt),
                 supplement_attempt=handoff.get("recheck_attempt"),
                 supplement_receipt_sha256=handoff.get("recheck_receipt_sha256"),
                 reviewer=actor["agent"], verdict=vote["verdict"], reason=vote["reason"][:1600],
                 reason_sha256=digest(vote["reason"]), evidence_gap=gap[:800], evidence_gap_sha256=digest(gap),
                 counterevidence=handoff.get("counterevidence", [])[:4], unresolved=handoff.get("unresolved", [])[:4],
                 work_sha256=digest(proposal["work_item"]), material_sha256=digest(material(source,sources[source])),
                 source_material_sha256=sorted({digest(material(url, raw)) for url, raw in sources.items()}),
                 primary_source_sha256=primary["sha256"], response_sha256=digest(vote),
                 result_sha256=digest(result), admission=decision.get("verdict"),
                 private_accepted=candidate.get("release_pass") is True, release_blocked=result.get("release_blocked"))
    return dict(finding=dict(entry, record_sha256=digest(entry)), state=str(folder), sources=packet["sources"])


def _entries(folder, history, origin):
    if not history["proposals"]:
        return
    with closing(source_db(folder)) as db:
        results = {r[0]:json.loads(r[1]) for r in db.execute(
            "SELECT child,result FROM private_child_assignments WHERE parent=? AND result IS NOT NULL", (history["mission"],))}
    for candidate in history["proposals"]:
        state = folder
        result = results.get(candidate["child"])
        if result is None:
            state = folder.with_name(folder.name+".stop-review")
            result = file_json(state/"challenge-result.json")
        if result["mission"] != candidate["child"] or candidate.get("result_sha256", digest(result)) != digest(result):
            raise ValueError("prior demand candidate differs from its returned child")
        if entry := _candidate(state, result, origin, history, candidate):
            yield entry


def _status(db, job, cutoff):
    events = db.execute("SELECT event,subject,details FROM journal WHERE mission=? AND seq<=? AND event IN "
                        "('private_work_blocked','private_group_reply_delivered') ORDER BY seq DESC LIMIT 1",
                        (job["mission"], cutoff)).fetchone()
    if events is None:
        return None
    if events["event"] == "private_work_blocked":
        if events["subject"] != job["mission"]:
            raise ValueError("unbound prior blocked group")
        return "blocked"
    returned = db.execute("SELECT details FROM journal WHERE mission=? AND seq<=? AND event='private_work_returned' "
                          "AND subject=?", (job["mission"], cutoff, job["attempt"])).fetchall()
    if (len(returned) != 1 or not job["completion"] or not job["reply_id"] or events["subject"] != job["attempt"]
            or json.loads(events["details"]) != dict(trigger=job["trigger"], message_id=job["reply_id"])
            or json.loads(returned[0][0])["evidence_sha256"] != json.loads(job["completion"])["evidence_sha256"]):
        raise ValueError("unbound prior settled group")
    return "settled"


def _collect(db, config, attempt, cutoff, counts=None):
    scope = _scope(db, config["mission"], attempt)
    channels = _channels(config)
    origins, entries = {}, []
    rows = db.execute("SELECT j.*,s.directory FROM private_group_jobs j JOIN private_group_storage s USING(mission) "
                      "JOIN journal q ON q.mission=j.mission AND q.subject=j.attempt AND q.event='private_work_queued' "
                      "WHERE q.seq<=? AND j.mission!=? ORDER BY q.seq", (cutoff, config["mission"]))
    for job in rows:
        mid = job["mission"]
        cfg = json.loads(job["contract"])
        if (cfg.get("group_goal_research_v1") is not True or cfg.get("group_primary_evidence_identity_v1") is not True
                or not channels or _channels(cfg) != channels or _scope(db, mid, job["attempt"]) != scope):
            continue
        status = _status(db, job, cutoff)
        if not status:
            continue
        _queued(db, job, cfg)
        rounds = _rounds(job, cfg, status, counts[mid] if counts is not None else None)
        origins[mid] = len(rounds)
        for folder, history in rounds:
            entries.extend(_entries(folder, history, mid))
    return dict(origin=config["mission"], cutoff=cutoff, round_counts=origins, entries=entries)


def freeze(db, config, attempt):
    if SNAPSHOT in config:
        raise ValueError("prior demand snapshot must originate at authenticated group admission")
    cutoff = db.execute("SELECT max(seq) FROM journal").fetchone()[0]
    catalog = _collect(db, config, attempt, cutoff)
    db.execute("CREATE TABLE IF NOT EXISTS private_demand_snapshots "
               "(mission TEXT PRIMARY KEY REFERENCES missions(id), sha256 TEXT NOT NULL, body TEXT NOT NULL)")
    pin = digest(catalog)
    db.execute("INSERT INTO private_demand_snapshots VALUES(?,?,?)", (config["mission"], pin, canonical(catalog)))
    return dict(config, **{SNAPSHOT:dict(origin=config["mission"], database=db.execute("PRAGMA database_list").fetchone()[2], sha256=pin)})


def _catalog(db, config):
    ref = config[SNAPSHOT]
    origin = config.get("group_opportunity_history_v1", {}).get("origin_mission", config["mission"])
    if ref["origin"] != origin:
        raise ValueError("prior demand snapshot belongs to another Mission")
    job = _job(db, origin)
    admitted = json.loads(job["contract"])
    _queued(db, job, admitted)
    row = db.execute("SELECT body FROM private_demand_snapshots WHERE mission=? AND sha256=?", (origin,ref["sha256"])).fetchone()
    if not row or admitted.get(SNAPSHOT) != ref or digest(catalog := json.loads(row[0])) != ref["sha256"]:
        raise ValueError("prior demand snapshot differs from original admission")
    return catalog


def audit_snapshot(db, config):
    if config.get(FLAG) is not True:
        return
    catalog = _catalog(db, config)
    job = _job(db, config["mission"])
    if _collect(db, config, job["attempt"], catalog["cutoff"], catalog["round_counts"]) != catalog:
        raise ValueError("prior demand snapshot differs from its original native evidence")


def _read(config):
    with closing(sqlite3.connect(Path(config[SNAPSHOT]["database"]).as_uri()+"?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        return _catalog(db, config)


def selected_history(config, packet, primary_evidence):
    if config.get(FLAG) is not True or SNAPSHOT not in config or not primary_evidence:
        return []
    if (packet["proposal"]["primary_request_url"] != primary_evidence["primary_request_url"]
            or not any(s["url"] == primary_evidence["source_url"] and s["sha256"] == primary_evidence["sha256"]
                       for s in packet["sources"])):
        return []
    key = record_key(primary_evidence["source_url"], stack_question=True)
    matches = [e["finding"] for e in _read(config)["entries"] if e["finding"]["request_key"] == key]
    if len(matches) > MAX_FINDINGS:
        summary = dict(total=len(matches), records_sha256=digest([r["record_sha256"] for r in matches]))
        matches = matches[-MAX_FINDINGS:]
        matches[0] = dict(matches[0], history_incomplete=summary)
    return matches


def previously_observed(config, finding, quote):
    entry = next((e for e in _read(config)["entries"] if e["finding"] == finding), None)
    if not entry:
        raise ValueError("prior demand finding is outside the original admission")
    from private_review_evidence_handoff import _QuestionBody
    with closing(source_db(Path(entry["state"]))) as db:
        for source in entry["sources"]:
            for field in material(source["url"], _raw_source(db, source)):
                if quote in field or quote in " ".join(unescape(field).split()):
                    return True
                view = _QuestionBody()
                view.feed(field)
                view.close()
                view.boundary()
                if any(quote in passage for passage in view.passages):
                    return True
    return False
