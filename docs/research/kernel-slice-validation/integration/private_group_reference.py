"""Resolve a settled group reference into verified, attributed inputs for a new private decision."""

from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3

from collab_runtime.native_review import _terminal
from collab_runtime.store import digest
from private_group_rounds import file_json, limit, round_history, verified_rounds
from private_proposal_recovery import excerpt


def source_db(state):
    db = sqlite3.connect((state / "mission.sqlite").as_uri() + "?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    return db


def candidate_record(folder, candidate, result, *, compare_records=False, recover_build=False):
    if result.get("mission") != candidate["child"] or (
        candidate.get("result_sha256") and candidate["result_sha256"] != digest(result)
    ):
        raise ValueError("referenced prior candidate differs from its returned result")
    if not result.get("revision"):
        return candidate
    with closing(source_db(folder)) as db:
        row = db.execute(
            "SELECT packet FROM native_review_revisions WHERE mission=? AND revision=?",
            (candidate["child"], result["revision"]),
        ).fetchone()
        if not row:
            raise ValueError("missing original candidate revision")
        packet = json.loads(row[0])
        work = packet["proposal"]["work_item"]
        if digest(work) != candidate["work_sha256"]:
            raise ValueError("prior work differs from its native revision")
        sources = []
        for source in packet["sources"]:
            raw = db.execute(
                "SELECT bytes FROM native_review_sources WHERE sha256=?",
                (source["sha256"],),
            ).fetchone()
            if (
                not raw
                or sha256(raw[0]).hexdigest() != source["sha256"]
                or len(raw[0]) != source["length"]
            ):
                raise ValueError("original candidate public evidence changed")
            enriched = dict(source, excerpt=excerpt(raw[0], "application/json", limit=650))
            if compare_records:
                from private_public_record_identity import record_digest
                identity = record_digest(source["url"], raw[0])
                if identity:
                    enriched["public_record_sha256"] = identity
            sources.append(enriched)
        attempt = result.get("decision", {}).get("review_attempt") or result.get(
            "raw_review", {}
        ).get("attempt")
        if not attempt:
            return dict(
                candidate, revision=packet["revision"], work_item=work, sources=sources
            )
        who, vote, payload = _terminal(db, candidate["child"], attempt)
        if (
            payload.get("review_packet") != packet
            or vote.get("revision") != packet["revision"]
            or who["agent"] == packet["author"]["agent"]
        ):
            raise ValueError(
                "prior independent opinion differs from its frozen proposal"
            )
        evidence = None
        if recover_build:
            from private_group_build_recovery import old_failure
            evidence = old_failure(db, folder, result)
        return dict(
            candidate,
            **({"development_recovery": evidence, "verdict": "PASS"} if evidence else {}),
            revision=packet["revision"],
            work_item=work,
            sources=sources,
            independent_opinion={
                k: vote[k] for k in ("verdict", "reason", "coverage") if k in vote
            },
            reviewer=who["agent"],
            review_attempt=attempt,
        )


def imported_round(folder, record, *, compare_records=False, recover_build=False):
    with closing(source_db(folder)) as db:
        children = {
            r[0]: json.loads(r[1])
            for r in db.execute(
                "SELECT child,result FROM private_child_assignments WHERE parent=? AND result IS NOT NULL",
                (record["mission"],),
            )
        }
    candidates = []
    for entry in record["proposals"]:
        if entry["child"] in children:
            candidates.append(candidate_record(folder, entry, children[entry["child"]], compare_records=compare_records, recover_build=recover_build))
        else:
            peer = folder.with_name(folder.name + ".stop-review")
            candidates.append(
                candidate_record(peer, entry, file_json(peer / "challenge-result.json"), compare_records=compare_records, recover_build=recover_build)
            )
    return dict(record, proposals=candidates)


def resolve(db, reference, *, compare_records=False, recover_build=False, ledger_summary=False):
    if (
        not isinstance(reference, dict)
        or set(reference) != {"state", "conclusion_sha256"}
        or not (
            isinstance(reference["state"], str)
            and Path(reference["state"]).is_absolute()
            and isinstance(reference["conclusion_sha256"], str)
            and re.fullmatch("[a-f0-9]{64}", reference["conclusion_sha256"])
        )
    ):
        raise ValueError(
            "previous_group_ref requires absolute state and conclusion_sha256"
        )
    state = Path(reference["state"]).resolve()
    rows = db.execute(
        """SELECT j.* FROM private_group_jobs j JOIN private_group_storage s USING(mission)
                         WHERE s.directory=? AND j.reply_id IS NOT NULL AND j.completion IS NOT NULL""",
        (str(state),),
    ).fetchall()
    if len(rows) != 1:
        raise ValueError("prior group lacks a settled registered group reply")
    job = rows[0]
    cfg, completed = json.loads(job["contract"]), json.loads(job["completion"])
    pin = reference["conclusion_sha256"]
    if (
        cfg != file_json(state / "contract.json")
        or job["mission"] != cfg["mission"]
        or pin != completed["evidence_sha256"]
    ):
        raise ValueError("previous group reference differs from settled conclusion")
    for event, expected in (
        (
            "private_work_queued",
            {"trigger": job["trigger"], "contract_sha256": digest(cfg)},
        ),
        ("private_work_returned", {"evidence_sha256": pin}),
        (
            "private_group_reply_delivered",
            {"trigger": job["trigger"], "message_id": job["reply_id"]},
        ),
    ):
        entries = db.execute(
            "SELECT subject,details FROM journal WHERE mission=? AND event=?",
            (cfg["mission"], event),
        ).fetchall()
        if (
            len(entries) != 1
            or entries[0]["subject"] != job["attempt"]
            or not expected.items() <= json.loads(entries[0]["details"]).items()
        ):
            raise ValueError(
                "previous group reference lacks its original shared transitions"
            )
    if limit(cfg):
        _, ledgers = verified_rounds(state, cfg, completed)
        rounds = [
            imported_round(folder, file_json(folder / "group-round-result.json"), compare_records=compare_records, recover_build=recover_build)
            for folder, _ in ledgers
        ]
    else:
        rounds = [imported_round(state, round_history(state, completed), compare_records=compare_records, recover_build=recover_build)]
    if ledger_summary:
        from private_ledger_summary import project_history
        folders = [folder for folder, _ in ledgers] if limit(cfg) else [state]
        rounds = [project_history(folder, record) if "planner_failure" not in record else record
                  for folder, record in zip(folders, rounds, strict=True)]
    return dict(
        previous_group=dict(mission=cfg["mission"], conclusion_sha256=pin),
        previous_rounds=rounds,
    )


def examples(work):
    return {
        digest({k: item[k] for k in ("input", "inputs", "expected") if k in item})
        for item in work.get("acceptance_conditions", [])
        if isinstance(item, dict)
    }


def verify_revision(prior, packet, vote, current_records=None):
    from private_acceptance_coverage import assess_admission

    originals = [
        c
        for c in prior
        if c.get("revision") and c["revision"] == vote.get("prior_revision")
    ]
    work = packet["proposal"]["work_item"]
    if (
        len(originals) != 1
        or not isinstance(vote.get("difference"), str)
        or not vote["difference"].strip()
    ):
        raise ValueError(
            "material revision lacks attributed prior revision and independent rationale"
        )
    original = originals[0]
    if digest(work) in {c.get("work_sha256") for c in prior} or examples(
        work
    ) == examples(original["work_item"]):
        raise ValueError(
            "material revision repeats a prior work item or unchanged executable examples"
        )
    cited = {(r["url"], r["sha256"]) for r in packet["sources"]}
    same_question = any(
        source.get("public_record_sha256") and (current_records or {}).get(source["url"]) == source["public_record_sha256"]
        for source in original["sources"]
    )
    if not same_question and not any((s["url"], s["sha256"]) in cited for s in original["sources"]):
        raise ValueError(
            "material revision does not cite its original verified public record"
        )
    if assess_admission(
        work, vote, literal_examples=True, text_alias=True, ordered_inputs=True
    )["missing"]:
        raise ValueError(
            "material revision lacks complete independently executable examples"
        )
