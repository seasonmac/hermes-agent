"""Bound additional private investigations to their original group goal and frozen evidence."""

import json
from contextlib import closing
import sqlite3

from collab_runtime.store import digest
from private_mission_observation import report
from private_mission_portfolio import (
    audit,
    frozen,
    locked,
    short_history,
    validate_novelty,
)


def limit(config):
    policy = config.get("group_opportunity_rounds_v1")
    if policy is None:
        return 0
    if (
        not isinstance(policy, dict)
        or set(policy) != {"additional_rounds"}
        or type(policy["additional_rounds"]) is not int
        or policy["additional_rounds"] not in (1, 2)
        or "snapshot_reassessment_v1" in config
    ):
        raise ValueError(
            "group opportunity contract requires one or two additional discovery rounds"
        )
    return policy["additional_rounds"]


def novelty_review_input(payload, context):
    fields = ["revision", "verdict", "reason", "coverage", "novelty", "difference", "prior_revision", "evidence_sha256"]
    instruction = (
        " Return the following complete review object. All eight keys are required for both PASS and HOLD. "
        'HOLD shape: {"revision":"<current revision>","verdict":"HOLD","reason":"<your independent finding>",'
        '"coverage":[],"novelty":null,"difference":null,"prior_revision":null,"evidence_sha256":[]}. '
        "Fill coverage for every frozen condition using the required literal witnesses, also on HOLD. "
        "For PASS, write your independent distinction in difference. For different_need use null for prior_revision "
        "and [] for evidence_sha256. For changed_evidence list the newly cited frozen source hashes in evidence_sha256. "
        "Copy revision from review_packet.revision. Never infer an approval from a previous vote."
    )
    if context.get("previous_group"):
        instruction += (
            ' For a materially revised version of the same public need, use "novelty":"material_revision", '
            '"prior_revision":"<exact revision from the relevant previous_rounds proposal>", '
            '"difference":"<how this change addresses the previous finding>", and "evidence_sha256":[]; '
            "verify changed executable examples and retained public evidence. Return HOLD when the distinction "
            "or the proposed witnesses are unsupported."
        )
    return dict(payload, group_novelty_review_shape_v2=True,
                response_contract=payload["response_contract"] + instruction,
                worker_limits=dict(payload["worker_limits"], final_shapes=[fields]))


def native_input(stage, payload, context, *, review_shape_v2=False):
    if stage not in ("plan", "proposal", "independent-review"):
        return payload
    from private_group_build_recovery import recoverable, prompt
    if recoverable(context):
        payload = dict(payload, response_contract=payload["response_contract"] + prompt())
    payload = dict(payload, group_opportunity_history=context)
    if stage == "independent-review" and review_shape_v2:
        return novelty_review_input(payload, context)
    if stage == "independent-review":
        instruction = (
            " Compare this proposal with the preceding real records and votes. For a PASS, include novelty "
            "(different_need or changed_evidence), difference (explain the distinction), and evidence_sha256 "
            "(newly cited source hashes for changed evidence). The same approved-input work item or the same "
            "set of previously proposed source URLs cannot start a new build. You own your vote."
        )
    else:
        instruction = (
            " The group requested continuing discovery with a bounded extra allowance. Review preceding "
            "conclusions, primary URLs and stop reasons. Independently choose whether any different actual "
            "record deserves investigation. You may stop. On a zero-assignment plan, optionally include "
            "stop_further_rounds=true to end the entire group search. Do not submit the old frozen work item again. "
            "Earlier findings and votes remain attributed to their originating missions."
        )
    if context.get("previous_group"):
        instruction = (
            " You have the verified prior group records, including its independent opinions, coverage gaps and frozen "
            "work. Independently choose whether to stop, discover a different record, or propose a materially revised "
            "work item for the same public need. Preserve the prior decisions. A new independent PASS for an improved "
            "version may cite the same public record: include novelty=material_revision, prior_revision (exact old "
            "revision hash), difference (what changed and how it resolves the prior finding) and executable literal "
            "coverage for every new condition. A wording-only change or the same frozen work is insufficient. For a "
            "different public record include novelty=different_need or changed_evidence, difference and evidence_sha256. "
            "The planner may stop with assignments=[] and stop_further_rounds=true."
        )
    payload["response_contract"] += instruction
    return payload


def check_vote(context, packet, vote, current_records=None, *, source_bytes=None, prior_reader=None, review_payload=None):
    if vote.get("verdict") != "PASS":
        return
    submitted = dict(
        proposal=packet["proposal"]["proposal"],
        work_sha256=digest(packet["proposal"]["work_item"]),
        sources=packet["sources"],
    )
    prior = [
        candidate
        for history in context["previous_rounds"]
        for candidate in history["proposals"]
    ]
    old_sources = [source for candidate in prior for source in candidate["sources"]]
    old_urls = {source["url"] for source in old_sources}
    old_hashes = {source["sha256"] for source in old_sources}
    fresh_source = any(
        source["url"] not in old_urls and source["sha256"] not in old_hashes
        for source in submitted["sources"]
    )
    if context.get("group_evidence_handoff_v1") is True:
        from private_investigation_history import check_primary
        primary_source = check_primary(context, packet, vote, source_bytes or {}, review_payload=review_payload)
    if vote.get("novelty") == "resume_development":
        from private_group_build_recovery import verify
        if not context.get("previous_group"):
            raise ValueError("development resumption requires an attributed earlier group")
        verify(context, packet, vote, current_records)
        return
    if context.get("previous_group") and vote.get("novelty") == "material_revision":
        from private_group_reference import verify_revision

        verify_revision(prior, packet, vote, current_records)
        return
    if context.get("group_evidence_handoff_v1") is True:
        from private_investigation_history import check_evidence
        legacy = [c for c in prior if not c.get("investigation")]
        if legacy:
            check_vote({"previous_rounds": [{"proposals": legacy}]}, packet, vote)
        if not legacy or len(legacy) < len(prior):
            check_evidence(context, packet, vote, source_bytes or {}, prior_reader, primary_source=primary_source)
        return
    if (
        any(
            submitted["work_sha256"] == candidate.get("work_sha256")
            for candidate in prior
        )
        or not fresh_source
    ):
        raise ValueError(
            "additional opportunity repeats a frozen work item or its cited records"
        )
    validate_novelty(prior, submitted, vote)


def enroll_novelty(kernel, mission, revision, context):
    # A competing direct decision must wait for this exact independent review.
    with kernel.store.transaction() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS private_novelty_checks (
            revision TEXT PRIMARY KEY REFERENCES native_review_revisions(revision), mission TEXT NOT NULL,
            history_sha TEXT NOT NULL, attempt TEXT REFERENCES attempts(id), outcome TEXT NOT NULL)""")
        db.execute("""CREATE TRIGGER IF NOT EXISTS private_require_novel_group_pass BEFORE INSERT ON native_review_decisions
            WHEN json_extract(NEW.body,'$.verdict')='PASS' AND EXISTS (SELECT 1 FROM private_novelty_checks
               WHERE revision=NEW.revision AND (outcome!='verified' OR attempt IS NOT json_extract(NEW.body,'$.review_attempt')))
            BEGIN SELECT RAISE(ABORT,'private group opportunity requires new evidence'); END""")
        db.execute(
            "INSERT OR IGNORE INTO private_novelty_checks VALUES(?,?,?,NULL,'pending')",
            (revision, mission, digest(context)),
        )
        row = db.execute(
            "SELECT history_sha,mission FROM private_novelty_checks WHERE revision=?",
            (revision,),
        ).fetchone()
        if tuple(row) != (digest(context), mission):
            raise ValueError("frozen group history changed before admission")


def native_novelty(db, mission, revision, attempt):
    from collab_runtime.native_review import _terminal

    row = db.execute(
        """SELECT r.packet,c.history_sha FROM native_review_revisions r JOIN private_novelty_checks c
        ON c.revision=r.revision AND c.mission=r.mission WHERE r.mission=? AND r.revision=?
        AND r.version=(SELECT max(version) FROM native_review_revisions WHERE mission=?)""",
        (mission, revision, mission),
    ).fetchone()
    from private_empty_review_retry import verify_vote_source
    verify_vote_source(db, mission, attempt)
    actor, vote, payload = _terminal(db, mission, attempt)
    if not row:
        raise ValueError("no frozen group opportunity revision")
    packet = json.loads(row["packet"])
    history = payload.get("group_opportunity_history")
    if (
        digest(history) != row["history_sha"]
        or payload.get("review_packet") != packet
        or vote.get("revision") != revision
        or actor["agent"] == packet["author"]["agent"]
        or (actor["authority"], actor["session"])
        == (packet["author"]["authority"], packet["author"]["session"])
    ):
        raise ValueError("group opportunity vote differs from its original review")
    try:
        if payload.get("group_review_quote_repair_v1") is True or payload.get("original_review_attempt"):
            from private_review_quote_repair import effective_vote
            vote = effective_vote(db,mission,revision,attempt,vote)
        current_records = None
        if vote.get("novelty") in ("material_revision", "resume_development") and any(
            source.get("public_record_sha256") for r in history["previous_rounds"]
            for c in r["proposals"] for source in c["sources"]
        ):
            from private_public_record_identity import verified_record_digests

            current_records = verified_record_digests(db, packet["sources"])
        source_bytes = {}
        if history.get("group_evidence_handoff_v1") is True and vote.get("verdict") == "PASS":
            from collab_runtime.native_review import _raw_source
            source_bytes = {s["url"]: _raw_source(db, s) for s in packet["sources"]}
        prior_reader = None
        if source_bytes and vote.get("novelty") == "changed_evidence":
            from private_investigation_history import archived_material
            prior_reader = archived_material(db, history)
        check_vote(history, packet, vote, current_records, source_bytes=source_bytes,
                   prior_reader=prior_reader, review_payload=payload)
        if vote.get("verdict") == "PASS" and vote.get("novelty") == "resume_development":
            from private_group_build_recovery import registered
            if any(r["previous_revision"] == vote.get("prior_revision") and r["revision"] != revision for r in registered(db)):
                raise ValueError("previous development already resumed in this group")
    except ValueError as exc:
        return dict(
            mission=mission,
            proposal=packet["proposal"]["proposal"],
            criteria=packet["proposal"]["criteria"],
            revision=revision,
            sources=packet["sources"],
            development_starts=0,
            release_blocked="unverified_new_opportunity",
            raw_review=dict(verdict=vote["verdict"], attempt=attempt),
            reason=str(exc),
        )
    return None


def check_native_vote(kernel, mission, revision, attempt):
    with kernel.store.transaction() as db:
        blocked = native_novelty(db, mission, revision, attempt)
        db.execute(
            "UPDATE private_novelty_checks SET attempt=?,outcome=? WHERE revision=?",
            (attempt, "blocked" if blocked else "verified", revision),
        )
        if not blocked:
            from collab_runtime.native_review import _terminal

            _, vote, payload = _terminal(db, mission, attempt)
            history = payload.get("group_opportunity_history", {})
            if vote.get("novelty") == "resume_development" and vote.get("verdict") == "PASS":
                from private_group_build_recovery import record_resume
                record_resume(db, history, revision, mission, attempt, vote)
            if (
                history.get("previous_group")
                and vote.get("verdict") == "PASS"
                and vote.get("novelty") == "material_revision"
            ):
                db.execute("""CREATE TABLE IF NOT EXISTS private_group_revision_lineage (
                    revision TEXT PRIMARY KEY REFERENCES native_review_revisions(revision),
                    previous_revision TEXT NOT NULL, group_conclusion TEXT NOT NULL,
                    review_attempt TEXT NOT NULL REFERENCES attempts(id), rationale_sha256 TEXT NOT NULL)""")
                values = (
                    revision,
                    vote["prior_revision"],
                    history["previous_group"]["conclusion_sha256"],
                    attempt,
                    digest(vote["difference"]),
                )
                db.execute(
                    "INSERT OR IGNORE INTO private_group_revision_lineage VALUES(?,?,?,?,?)",
                    values,
                )
                stored = db.execute(
                    "SELECT * FROM private_group_revision_lineage WHERE revision=?",
                    (revision,),
                ).fetchone()
                if tuple(stored) != values:
                    raise ValueError(
                        "material revision review conflicts with its original lineage"
                    )
        return blocked


def blocked_novelty(db, mission, revision):
    row = db.execute(
        "SELECT attempt FROM private_novelty_checks WHERE mission=? AND revision=? AND outcome='blocked'",
        (mission, revision),
    ).fetchone()
    if (
        not row
        or db.execute(
            "SELECT 1 FROM native_review_decisions WHERE revision=?", (revision,)
        ).fetchone()
        or db.execute(
            "SELECT 1 FROM native_development_attempts WHERE mission=?", (mission,)
        ).fetchone()
    ):
        raise ValueError(
            "group opportunity stop conflicts with real decision or development records"
        )
    result = native_novelty(db, mission, revision, row["attempt"])
    if result is None:
        raise ValueError("group opportunity vote did not establish the recorded block")
    return result


def file_json(path):
    return json.loads(path.read_bytes())


def round_history(state, result):
    cfg = file_json(state / "contract.json")
    if "repeat_planning_stop" in result:
        from private_repeat_replan import stop_result
        if result != stop_result(state, cfg):
            raise ValueError("round differs from the verified repeat planning stop")
        stopped = dict(mission=cfg["mission"], contract_sha256=digest(cfg),
                       conclusion_sha256=result["evidence_sha256"], result_sha256=digest(result),
                       group_outcome=result["body"], repeat_planning_stop=result["repeat_planning_stop"],
                       private_ready=False, stop_further_rounds=False, proposals=[], sources=[], peer=None)
        if cfg.get("group_ledger_summary_v1") is True:
            from private_ledger_summary import project_history
            return project_history(state, stopped)
        return stopped
    if "planner_failure" in result:
        from private_feishu_service import planning_failure_result
        fail = result["planner_failure"]
        if result != planning_failure_result(state, cfg, fail["reason"]):
            raise ValueError("round planning failure differs from the verified native outcome")
        return dict(mission=cfg["mission"], contract_sha256=digest(cfg),
                    conclusion_sha256=result["evidence_sha256"], result_sha256=digest(result),
                    group_outcome=result["body"], planner_failure=fail, private_ready=False,
                    proposals=[], sources=[], peer=None)
    parent = audit(state)
    if parent is None:
        raise ValueError("cannot continue before the private round has concluded")
    proposals = short_history([parent])
    evidence_states = [state]
    peer = None
    review_failure = parent.get("review_failure")
    summary_failure = parent.get("summary_failure")
    observation = file_json(state / "observation.json")
    if summary_failure != observation.get("summary_failure") or summary_failure != result.get("summary_failure"):
        raise ValueError("private round differs from its verified original summary failure")
    if summary_failure:
        from private_empty_summary import group_result as summary_failure_result
        from private_group_selector import attach
        if (observation.get("stop_challenge") or observation.get("parent_summary")
                or result != attach(state, cfg, summary_failure_result(cfg, parent), technical_exit=True)):
            raise ValueError("private round changed the original summary failure settlement")
    if observation.get("stop_challenge"):
        from private_stop_challenge import adjudicate

        archive = state.with_name(state.name + ".stop-review")
        cfg_peer = file_json(archive / "contract.json")
        decision = file_json(archive / "challenge-result.json")
        returned = observation["stop_challenge"]
        if (
            digest(decision) != returned["result_sha256"]
            or adjudicate(archive, cfg_peer, decision) != returned["status"]
        ):
            raise ValueError("previous peer evidence differs from its original return")
        peer = dict(
            status=returned["status"],
            result_sha256=digest(decision),
            reason=decision.get("archive_reason")
            or decision.get("decision", {}).get("reason"),
        )
        if returned["status"] == "independent_review_unavailable":
            review_failure = dict(mission=decision["mission"], **decision["review_failure"])
        coverage_stop = returned["status"] == "unverified_development_conditions"
        if coverage_stop:
            peer["reason"] = decision["release_blocked"]
            peer["missing_conditions"] = decision["admission_coverage"]["missing"]
        if decision.get("decision") or coverage_stop:
            with closing(
                sqlite3.connect(
                    (archive / "mission.sqlite").resolve().as_uri() + "?mode=ro",
                    uri=True,
                )
            ) as db:
                row = db.execute(
                    "SELECT packet FROM native_review_revisions WHERE mission=? AND revision=?",
                    (decision["mission"], decision["revision"]),
                ).fetchone()
            packet = json.loads(row[0])
            proposals.append(
                dict(
                    child=decision["mission"],
                    proposal=packet["proposal"]["proposal"],
                    work_sha256=digest(packet["proposal"]["work_item"]),
                    sources=packet["sources"],
                    **(
                        {
                            "release_blocked": decision["release_blocked"],
                            "missing_conditions": peer["missing_conditions"],
                        }
                        if coverage_stop
                        else {
                            "verdict": decision["decision"]["verdict"],
                            "reason": decision["decision"]["reason"],
                        }
                    ),
                )
            )
        if cfg.get("group_evidence_handoff_v1") is True and not decision.get("error"):
            from private_group_reference import source_db
            from private_investigation_history import attach_investigation
            with closing(source_db(archive)) as db:
                attach_investigation(db, archive, decision["mission"], decision, proposals,
                                     stack_question=cfg.get("group_stack_question_identity_v1") is True)
        evidence_states.append(archive)
    if (observation.get("review_failure") != parent.get("review_failure")
            or result.get("review_failure") != review_failure):
        raise ValueError("private round differs from its verified independent review failure")
    if parent.get("parent_exit"):
        evidence_pin = digest(parent["parent_exit"])
    else:
        evidence_pin = digest(
            dict(parent=parent, stop_review=observation.get("stop_challenge"))
        )
    with closing(
        sqlite3.connect(
            (state / "mission.sqlite").resolve().as_uri() + "?mode=ro", uri=True
        )
    ) as db:
        if cfg.get("group_evidence_handoff_v1") is True:
            from private_investigation_history import attach_investigation
            db.row_factory = sqlite3.Row
            for child, raw in db.execute("SELECT child,result FROM private_child_assignments WHERE parent=? AND result IS NOT NULL",
                                         (cfg["mission"],)):
                attach_investigation(db, state, child, json.loads(raw), proposals,
                                     stack_question=cfg.get("group_stack_question_identity_v1") is True)
        if cfg.get("group_source_supplement_v1") is True or cfg.get("group_ledger_summary_v1") is True:
            from private_mission_lineage import _plan

            db.row_factory = sqlite3.Row
            registered = db.execute("SELECT attempt FROM private_parent_plans WHERE parent=?", (cfg["mission"],)).fetchone()
            if registered:
                plan = _plan(db, cfg["mission"], registered[0], cfg["lead"], cfg["goal"])
                if cfg.get("group_ledger_summary_v1") is True:
                    from private_ledger_summary import projected_plan
                    plan = projected_plan(plan)
                if plan != observation.get("plan"):
                    raise ValueError("group stop or assignment differs from the lead's registered native plan")
        terminal = (summary_failure["native_id"], summary_failure["native_session_id"]) if summary_failure else db.execute(
            """SELECT a.native_id,b.native_target FROM attempts a JOIN bindings b ON b.id=a.binding
            WHERE a.mission=? AND b.agent=? AND a.state='completed' ORDER BY a.rowid DESC LIMIT 1""",
            (cfg["mission"], cfg.get("lead", "mac")),
        ).fetchone()
    from private_group_selector import enabled as selector_enabled
    if selector_enabled(cfg):
        from private_group_selector import audit as audit_selectors, evidence
        links = audit_selectors(state, cfg, allow_unstarted=bool(summary_failure))
        if links != result.get("selector_preflight", []):
            raise ValueError("round differs from its returned independent selector evidence")
        evidence_pin = evidence(evidence_pin, links)
    if (
        not terminal
        or tuple(terminal) != (result["native_turn_id"], result["native_session_id"])
        or result["evidence_sha256"] != evidence_pin
    ):
        raise ValueError(
            "private round receipt does not bind the originating native lead and verdict"
        )
    sources = []
    failed_reads = 0
    for folder in evidence_states:
        for attempt in report(folder)["attempts"]:
            native = attempt["native"]
            if not native:
                continue
            receipt = file_json(
                folder / "receipts" / (digest(attempt["attempt_id"]) + ".json")
            )
            for rec, captured in zip(
                native["public_reads"], receipt["captures"], strict=True
            ):
                if rec["outcome"] == "failed" and (rec["http_status"] or rec["error"]) and captured.get("requested_url"):
                    failed_reads += 1
                if rec["outcome"] == "success" and rec["sha256"]:
                    sources.append(
                        dict(
                            node=attempt["node"],
                            role=attempt["role"],
                            url=captured["url"],
                            sha256=rec["sha256"],
                        )
                    )
    from private_group_build_recovery import earlier_resumes
    record = dict(
        **({"resumed_development": earlier_resumes(evidence_states)} if cfg.get("group_development_recovery_v1") else {}),
        mission=cfg["mission"],
        **({"review_failure": review_failure} if review_failure else {}),
        **({"summary_failure": summary_failure} if summary_failure else {}),
        contract_sha256=digest(cfg),
        conclusion_sha256=digest(parent),
        result_sha256=digest(result),
        group_outcome=result["body"],
        stop_further_rounds=(
            observation.get("plan", {}).get("stop_further_rounds") is True
            and observation["plan"].get("assignments") == []
        ),
        summary=(parent.get("summary") or "")[:1600],
        lead_rationale=(observation.get("plan", {}).get("rationale") or "")[:1600],
        peer=peer,
        proposals=proposals,
        sources=sources,
        **({"failed_public_reads": failed_reads} if cfg.get("group_source_supplement_v1") is True else {}),
        private_ready=any(c["release_pass"] for c in parent["children"])
        or bool(peer and peer["status"] == "accepted_private_package"),
    )

    if cfg.get("group_ledger_summary_v1") is True:
        from private_ledger_summary import project_history
        return project_history(state, record)
    return record


def round_contract(original, previous):
    ordinal = len(previous)
    first = original["mission"]
    mission = first if ordinal == 0 else f"{first}.r{ordinal}"
    config = original
    if ordinal:
        context = dict(
            origin_mission=first,
            origin_contract_sha256=digest(original),
            round_number=ordinal + 1,
            remaining_additional_rounds=limit(original) - ordinal,
            previous_rounds=previous.copy(),
        )
        if "previous_group_ref" in original:
            imported = original["group_opportunity_history_v1"]
            context["previous_group"] = imported["previous_group"]
            context["previous_rounds"] = imported["previous_rounds"] + previous
        if original.get("group_evidence_handoff_v1") is True:
            context["group_evidence_handoff_v1"] = True
            context["discovery_indexes"] = [r["url"] for r in original["public_request_channels"]]
        config = {
            **original,
            "mission": mission,
            "group_opportunity_history_v1": context,
        }
    return config, dict(
        origin=first,
        ordinal=ordinal,
        mission=mission,
        contract_sha256=digest(config),
        predecessors=[digest(r) for r in previous],
    )


_TECHNICAL_EXITS = ("planner_failure", "review_failure", "summary_failure")


def _finished(config, records):
    last = records[-1]
    if any(key in last for key in _TECHNICAL_EXITS) or last["private_ready"]:
        return True
    if "repeat_planning_stop" in last:
        return any("repeat_planning_stop" in r for r in records[:-1])
    if not last["stop_further_rounds"]:
        return False
    if config.get("group_ledger_summary_v1") is True:
        peer = last.get("peer") or {}
        return peer.get("status") == "independent_challenger_upheld_stop" and bool(peer.get("stop_basis"))
    if config.get("group_source_supplement_v1") is True:
        observed = last["sources"] or last["failed_public_reads"]
        return bool(observed and last["peer"] and last["peer"]["status"] == "independent_challenger_upheld_stop")
    return len(records) > 1 or "previous_group_ref" in config


def verified_rounds(root, original, completed):
    chain = file_json(root / "group-rounds-completed.json")
    records, ledgers = [], []
    if (
        chain["origin"] != original["mission"]
        or chain["original_contract_sha256"] != digest(original)
        or chain["additional_round_limit"] != limit(original)
        or not 1 <= len(chain["results"]) <= 1 + limit(original)
        or digest(chain) != completed["evidence_sha256"]
    ):
        raise ValueError("group reply differs from its frozen additional-round chain")
    for i, ref in enumerate(chain["results"]):
        if records and any(key in records[-1] for key in _TECHNICAL_EXITS):
            raise ValueError("additional round after a terminal technical failure")
        if (records and "repeat_planning_stop" in records[-1] and _finished(original, records)):
            raise ValueError("additional round after the bounded repeat planning stop")
        state = root if i == 0 else root / f"opportunity-round-{i}"
        cfg, pointer = round_contract(original, records)
        if (
            file_json(state / "group-round-input.json") != pointer
            or file_json(state / "contract.json") != cfg
        ):
            raise ValueError(
                "additional round does not extend the original contracts and conclusions"
            )
        result = file_json(state / "group-round-completion.json")
        record = round_history(state, result)
        if file_json(state / "group-round-result.json") != record or ref != {
            "mission": cfg["mission"],
            "sha256": digest(record),
        }:
            raise ValueError(
                "private round differs from the verified underlying observations"
            )
        records.append(record)
        ledgers.append((state, cfg["mission"]))
    if any(completed[k] != result[k] for k in ("native_session_id", "native_turn_id")):
        raise ValueError("group completion does not bind the last authorized lead")
    if len(records) < limit(original) + 1 and not _finished(original, records):
        raise ValueError(
            "group discovery ended before the original authorization or native stop"
        )
    if (original.get("group_ledger_summary_v1") is True or original.get("group_repeat_replan_v1") is True
        or "planner_failure" in result or "planner_failure" in completed) and completed != group_result(
        original["mission"], records, chain, result
    ):
        raise ValueError("group reply differs from the verified terminal planning failure")
    return chain, ledgers


def group_result(first, rounds, chain, result):
    if "summary_failure" in result:
        status = f"第 {len(rounds)} 轮原生总结不可用，已按账本结算"
    elif "review_failure" in result:
        status = f"第 {len(rounds)} 轮独立评审中止，调查已结束"
    elif "planner_failure" in result:
        status = f"第 {len(rounds)} 轮规划中止"
    elif "repeat_planning_stop" in result:
        status = f"第 {len(rounds)} 轮缺少新证据，调查已结束"
    else:
        status = f"已完成 {len(rounds)} 轮调查"
    body = f"Mission {first}，{status}。\n" + "\n".join(
        f"第 {i} 轮　" + r["group_outcome"] for i, r in enumerate(rounds, 1)
    )
    return dict(result, body=body, evidence_sha256=digest(chain))


def drive(root, config, run):
    """Execute at most the original round plus its preauthorized additional rounds."""
    extra = limit(config)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    with locked(root / "group-opportunities.lock", True):
        rounds = []
        first = config["mission"]
        for n in range(extra + 1):
            state = root if n == 0 else root / f"opportunity-round-{n}"
            cfg, pointer = round_contract(config, rounds)
            state.mkdir(mode=0o700, parents=True, exist_ok=True)
            frozen(state / "group-round-input.json", pointer)
            completed = state / "group-round-completion.json"
            if completed.exists():
                result = file_json(completed)
            else:
                result = run(state, cfg)
                frozen(completed, result)
            record = round_history(state, result)
            frozen(state / "group-round-result.json", record)
            rounds.append(record)
            if _finished(config, rounds):
                break
        chain = dict(
            origin=first,
            original_contract_sha256=digest(config),
            additional_round_limit=extra,
            results=[dict(mission=r["mission"], sha256=digest(r)) for r in rounds],
        )
        frozen(root / "group-rounds-completed.json", chain)
        return group_result(first, rounds, chain, result)
