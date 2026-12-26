"""Export a redacted single-goal Feishu receipt and replay the authenticated event on a private copy."""

import argparse
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import sqlite3
from tempfile import NamedTemporaryFile, TemporaryDirectory
from unittest.mock import patch

from collab_runtime.feishu_bridge import START
from collab_runtime.store import digest
from private_feishu_service import PrivateBridge, private_json
from private_mission import development_payload
from private_mission_transport import Route, validate_receipt


def readonly(path):
    db = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    return db


def require(condition, message):
    if not condition:
        raise ValueError(message)


def verify_human_start(packet, envelope, node, mission, goal, *, single_goal_grant=False):
    """Correlate the admitted human command with its original Feishu SDK fields."""
    event = envelope["event"]
    sender = event.get("sender", {})
    sender_ids = sender.get("sender_id", {})
    sender_id = sender_ids.get("open_id") or sender_ids.get("user_id")
    message = event["message"]
    text = json.loads(message.get("content", "{}")).get("text")
    require(isinstance(text, str), "missing text in original human group start")
    mentions = []
    for mention in message.get("mentions") or []:
        ids = mention["id"]
        identifier = ids.get("open_id") or ids.get("user_id")
        if identifier:
            mentions.append(identifier)
        key = mention.get("key")
        if key and text.lstrip().startswith(key):
            text = text.lstrip()[len(key):].lstrip()
    text = text.strip()
    command = START.fullmatch(text)
    require(
        sender.get("sender_type") == packet["sender_type"] == "user"
        and sender_id == packet["sender_id"]
        and (single_goal_grant or sender_id in node["operator_ids"])
        and envelope["header"]["app_id"] == node["app_id"]
        and message["chat_id"] == node["chat_id"]
        and (message.get("chat_type"), message.get("message_type")) == ("group", "text")
        and mentions == packet["mentions"] and set(mentions).intersection(node["self_ids"])
        and command and command.groups() == (mission, goal) and text == packet["text"]
        and message.get("parent_id") == packet.get("parent_id"),
        "original human group start differs from the authorized command",
    )


def revision_links(db):
    from collab_runtime.native_review import _terminal
    from private_group_rounds import native_novelty

    expected = []
    tables = {
        row[0]
        for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    if "private_novelty_checks" in tables:
        for check in db.execute(
            "SELECT * FROM private_novelty_checks WHERE outcome='verified' ORDER BY revision"
        ):
            mission, attempt, revision = (
                check["mission"],
                check["attempt"],
                check["revision"],
            )
            _, vote, payload = _terminal(db, mission, attempt)
            if (
                vote.get("verdict") != "PASS"
                or vote.get("novelty") != "material_revision"
            ):
                continue
            require(
                native_novelty(db, mission, revision, attempt) is None,
                "unverified cross-group revision",
            )
            group = payload["group_opportunity_history"]["previous_group"]
            expected.append(
                dict(
                    revision=revision,
                    previous_revision=vote["prior_revision"],
                    group_conclusion=group["conclusion_sha256"],
                    review_attempt=attempt,
                    rationale_sha256=digest(vote["difference"]),
                )
            )
    recorded = (
        [
            dict(row)
            for row in db.execute(
                "SELECT * FROM private_group_revision_lineage ORDER BY revision"
            )
        ]
        if ("private_group_revision_lineage" in tables)
        else []
    )
    require(
        expected == recorded,
        "cross-group revision lineage differs from independent vote",
    )
    return recorded


def native_evidence_trace(attempt_id, payload, receipt):
    """Expose comparable source identities without publishing request URLs or response bodies."""
    from private_mission_transport import submission_receipt_digest

    trace = dict(attempt_id=attempt_id, submission_sha256=submission_receipt_digest(receipt),
                 successful_reads=[])
    for cap in receipt["captures"]:
        if (not cap.get("error") and 200 <= (cap.get("status") or 0) < 300 and cap.get("url")
                and re.fullmatch(r"[0-9a-f]{64}", cap.get("sha256") or "")):
            trace["successful_reads"].append(dict(
                url_sha256=digest(cap["url"]), content_sha256=cap["sha256"],
                bytes=cap["bytes"], truncated=cap["truncated"]))
    if parent := payload.get("parent_source_evidence"):
        trace["parent_plan"] = dict(attempt_id=parent["plan_attempt"], submission_sha256=parent["receipt_sha256"])
    return trace


def audited_review_handoff(db, state, mission, payload):
    """Recompute the evidence sent to the reviewer from the original two worker receipts."""
    from collab_runtime.native_review import _raw_source, _terminal
    from private_evidence_handoff import capture_set, verify

    evidence = payload["proposer_evidence_handoff"]
    frozen = payload["review_packet"]
    original = frozen["proposal_attempt"]
    supplement = evidence["recheck_attempt"]
    link = db.execute("SELECT previous,successor,reason FROM private_proposal_revisions WHERE mission=?", (mission,)).fetchone()
    require(link and tuple(link) == (original, supplement, "missing_proposer_captures"), "unbound evidence handoff")
    author, proposal, _ = _terminal(db, mission, original)
    peer, answer, request = _terminal(db, mission, supplement)
    require(author["agent"] == peer["agent"] and proposal == frozen["proposal"] == request["original_proposal"],
            "evidence handoff changed the originating proposal or author")
    frozen_sources = {s["url"]: s for s in frozen["sources"]}

    def read(cap):
        return _raw_source(db, frozen_sources[cap["url"]])

    def receipt(attempt):
        return json.loads((state / "receipts" / (digest(attempt) + ".json")).read_bytes())

    missing = request["numbered_index_urls"]
    prior = [url for url in proposal["sources"] if url not in missing]
    final_receipt = receipt(supplement)
    verified = capture_set(prior, receipt(original), read)
    verified.update(capture_set(missing, final_receipt, read, only_listed=True))
    if request.get("group_citation_handoff_v1") is True:
        from private_citation_handoff import resolve as verify
    repair = {}
    if "citation_repair_attempt" in evidence:
        from private_proposer_citation_repair import audit
        checked = audit(db, state, mission, original, supplement, verified)
        repair = {k: checked[k] for k in ("citation_repair_attempt", "citation_repair_receipt_sha256")}
    else:
        checked = verify(proposal, answer, verified, final_receipt)
    require(evidence == checked, "independent review evidence handoff differs from native evidence")
    return dict(original_proposal_attempt=original, supplement_attempt=supplement,
                proposal_sha256=digest(proposal), supplement_receipt_sha256=evidence["recheck_receipt_sha256"],
                observations=len(evidence["observations"]), counterevidence=len(evidence["counterevidence"]),
                unresolved=len(evidence["unresolved"]), **repair)


def native_counts(state, mid):
    config = json.loads((state / "contract.json").read_bytes())
    require(
        config["mission"] == mid,
        "private ledger does not belong to the accepted mission",
    )
    attempts = []
    totals = dict(provider_requests=0, reported_tokens=0, native_gets=0)
    with closing(readonly(state / "mission.sqlite")) as db:
        for row in db.execute("""SELECT a.*,b.node,b.native_target FROM attempts a JOIN bindings b ON b.id=a.binding
                                 ORDER BY a.rowid"""):
            require(
                row["mission"] == mid
                or re.fullmatch(re.escape(mid) + r"\.\d+", row["mission"]),
                "unbound child",
            )
            if (config.get("group_empty_review_retry_v1") is True and row["step"] == "independent-review-empty-retry"
                    and row["state"] == "unknown"):
                from private_empty_review_retry import blocked_result
                failure = blocked_result(db, row["mission"])["review_failure"]
                require(failure["reason"] == "retry_unconfirmed", "unknown review lacks a bounded reconciliation stop")
                attempts.append(dict(node=row["node"], step=row["step"], state="unknown", receipt_sha256=None,
                                     reported_tokens=None, provider_requests=None, native_gets=None,
                                     evidence_trace=failure["attempts"][-1]))
                totals["unreported_usage_attempts"] = totals.get("unreported_usage_attempts", 0) + 1
                totals["unconfirmed_transport_attempts"] = totals.get("unconfirmed_transport_attempts", 0) + 1
                continue
            path = state / "receipts" / (digest(row["id"]) + ".json")
            raw = path.read_bytes()
            receipt = json.loads(raw)
            routes = config["nodes"]
            node = row["node"]
            route = routes[node]
            values = json.loads(row["payload"])
            public = (
                row["step"] == "proposal"
                or row["step"] == "plan"
                and config.get("planner_research") is True
                or row["step"] == "proposal-revision"
                and values.get("revision_reason") == "missing_proposer_captures"
            )
            mode = "public_research" if public else "closed"
            if mode == "closed":
                route = {**route, **config.get("closed_nodes", {}).get(node, {})}
            if receipt.get("mode") is not None:
                require(
                    receipt["mode"] == mode, "worker mode differs from frozen attempt"
                )

            packet = dict(
                mission=row["mission"],
                attempt=row["id"],
                binding=row["binding"],
                payload=json.loads(row["payload"]),
            )
            build = db.execute(
                "SELECT 1 FROM native_development_attempts WHERE attempt=?",
                (row["id"],),
            ).fetchone()
            if build:
                packet["payload"] = development_payload(packet["payload"], config)
            validate_receipt(route, packet, receipt)
            require(
                row["native_id"] == receipt["native_id"]
                and (bool(build) or receipt["session_id"] == row["native_target"]),
                "private worker receipt does not match the original native identity",
            )
            requests = len(receipt["provider_requests"])
            gets = len(receipt["captures"])
            usage = receipt["usage"]
            tokens = usage["total_tokens"] if usage is not None else None
            totals["provider_requests"] += requests
            totals["native_gets"] += gets
            if tokens is None:
                totals["unreported_usage_attempts"] = totals.get("unreported_usage_attempts", 0) + 1
            else:
                totals["reported_tokens"] += tokens
            trace = native_evidence_trace(row["id"], values, receipt)
            review_step = row["step"] in {"independent-review", "independent-review-empty-retry"}
            if config.get("group_evidence_handoff_v1") and review_step and "proposer_evidence_handoff" in values:
                trace["reviewed_supplement"] = audited_review_handoff(db, state, row["mission"], values)
            if config.get("group_review_quote_repair_v1") and review_step and row["state"] == "completed":
                from private_review_quote_repair import audit_proof
                correction = audit_proof(db, row["mission"], values["review_packet"]["revision"], row["id"])
                if correction is not None:
                    trace["review_quote_correction"] = correction
            attempts.append(
                dict(
                    node=node,
                    step=row["step"],
                    state=row["state"],
                    receipt_sha256=hashlib.sha256(raw).hexdigest(),
                    provider_requests=requests,
                    reported_tokens=tokens,
                    native_gets=gets,
                    evidence_trace=trace,
                )
            )
        revised = revision_links(db) if "previous_group_ref" in config else None
        resumed = None
        if config.get("group_development_recovery_v1"):
            from private_group_build_recovery import audit_resumes
            resumed = audit_resumes(db)
        totals["development_starts"] = db.execute(
            "SELECT count(*) FROM native_development_attempts"
        ).fetchone()[0]
        totals["private_packages"] = db.execute(
            "SELECT count(*) FROM release_candidates"
        ).fetchone()[0]
        totals["external_delivery_intents"] = db.execute(
            "SELECT count(*) FROM release_intents"
        ).fetchone()[0]
    return dict(
        mission=mid,
        ledger_role="independent_stop_review"
        if "challenge_stop" in config
        else "parent",
        attempts=attempts,
        totals=totals,
        **({"audited_revision_links": revised} if revised is not None else {}),
        **({"resumed_development": resumed} if resumed is not None else {}),
    )


def export(config, private, gateway, mid):
    with TemporaryDirectory(prefix="hermes-cold-group-") as temp:
        base = Path(temp)
        replica = base / "shared.sqlite"
        with (
            closing(readonly(config["database"])) as source,
            closing(sqlite3.connect(replica)) as destination,
        ):
            source.backup(destination)
        with closing(readonly(replica)) as shared:
            job = shared.execute(
                "SELECT * FROM private_group_jobs WHERE mission=?", (mid,)
            ).fetchone()
            require(
                job is not None and job["reply_id"] and job["completion"],
                "awaiting original group reply receipt",
            )
            root = Path(
                shared.execute(
                    "SELECT directory FROM private_group_storage WHERE mission=?",
                    (mid,),
                ).fetchone()[0]
            )
            contract = json.loads(job["contract"])
            require(
                contract == json.loads((root / "contract.json").read_bytes()),
                "private contract differs from shared admission",
            )
            if contract.get("group_demand_alignment_v1") is True:
                from private_prior_demand import audit_snapshot
                audit_snapshot(shared, contract)
            previous_group = None
            if "previous_group_ref" in contract:
                from private_group_reference import resolve
                from private_group_build_recovery import enabled as recovery_enabled

                history = resolve(shared, contract["previous_group_ref"], compare_records=contract.get("public_record_identity_v1") is True, recover_build=recovery_enabled(contract), ledger_summary=contract.get("group_ledger_summary_v1") is True)
                require(
                    history == contract["group_opportunity_history_v1"],
                    "imported group history changed",
                )
                previous_group = dict(
                    history["previous_group"],
                    previous_revisions=[
                        c["revision"]
                        for r in history["previous_rounds"]
                        for c in r["proposals"]
                        if c.get("revision")
                    ],
                )
            trigger = job["trigger"]
            turns = shared.execute(
                "SELECT * FROM feishu_turns WHERE mission=?", (mid,)
            ).fetchall()
            require(
                len(turns) == 1
                and turns[0]["attempt"] == job["attempt"]
                and turns[0]["trigger"] == trigger
                and turns[0]["result_hash"],
                "shared terminal attempt differs from original input",
            )
            claim = shared.execute(
                "SELECT * FROM feishu_claims WHERE attempt=?", (job["attempt"],)
            ).fetchone()
            require(
                claim is not None
                and json.loads(claim["decision"])["body"] == contract["goal"],
                "unbound group goal",
            )
            entries = [
                dict(e)
                for e in shared.execute(
                    "SELECT event,subject,details FROM journal WHERE mission=? ORDER BY seq",
                    (mid,),
                )
            ]
            events = {}
            for kind in (
                "private_work_queued",
                "private_work_returned",
                "private_group_reply_delivered",
            ):
                rows = [entry for entry in entries if entry["event"] == kind]
                require(
                    len(rows) == 1 and rows[0]["subject"] == job["attempt"],
                    "missing or duplicate group transition",
                )
                events[kind] = json.loads(rows[0]["details"])
            completed = json.loads(job["completion"])
            if any(key in completed for key in ("planner_failure", "review_failure", "summary_failure")):
                native = [json.loads(e["details"]) for e in entries
                          if e["subject"] == job["attempt"] and e["event"] == "feishu_native_result"]
                require(native == [dict(action="failed", trigger=trigger,
                                       native_turn_id=completed["native_turn_id"],
                                       native_session_id=completed["native_session_id"])],
                        "shared failure differs from the native group result")
            require(
                events["private_work_queued"]["trigger"] == trigger
                and events["private_work_queued"]["contract_sha256"] == digest(contract)
                and events["private_work_returned"]["evidence_sha256"]
                == completed["evidence_sha256"]
                and events["private_group_reply_delivered"]
                == {"trigger": trigger, "message_id": job["reply_id"]},
                "terminal result or native reply differs from shared journal",
            )
            with closing(readonly(gateway)) as original:
                observed = original.execute(
                    "SELECT * FROM observed WHERE trigger=?", (trigger,)
                ).fetchone()
            require(
                observed is not None
                and observed["ready"]
                and observed["nonce"] == claim["nonce"],
                "missing original gateway claim",
            )
            packet, env = (
                json.loads(observed["packet"]),
                json.loads(observed["envelope"]),
            )
            msg = env["event"]["message"]
            require(
                packet["message_id"] == trigger == msg["message_id"]
                and msg["chat_id"] == packet["chat_id"]
                and env["header"]["app_id"] == packet["receiving_app_id"]
                and env["header"]["event_type"] == "im.message.receive_v1",
                "raw SDK callback binding differs",
            )
            starts = shared.execute(
                "SELECT * FROM feishu_projections WHERE mission=? AND kind='start'",
                (mid,),
            ).fetchall()
            human_authorization = None
            if packet["sender_type"] in ("app", "bot"):
                require(
                    len(starts) == 1
                    and starts[0]["received"]
                    == starts[0]["platform_message"]
                    == trigger
                    and starts[0]["target"] == config["lead"]
                    and starts[0]["body"] == contract["goal"],
                    "unconfirmed prepared group start",
                )
            else:
                require(not starts, "human group start has a prepared peer projection")
                import private_human_grant

                single_goal = private_human_grant.audit(shared, mid, packet, config["lead"], contract, job)
                verify_human_start(
                    packet, env, config["nodes"][config["lead"]], mid, contract["goal"],
                    single_goal_grant=single_goal,
                )
                human_authorization = "single_goal_grant" if single_goal else "allowlisted_operator"
        # Redirect all per-job storage in the copy before allowing the cold dispatcher to take its lock.
        with closing(sqlite3.connect(replica)) as dest, dest:
            dest.execute(
                "UPDATE private_group_storage SET directory=? WHERE mission=?",
                (str(base / "private-copy"), mid),
            )
        sealed_template = base / "contract.json"
        with open(
            sealed_template, "x", encoding="utf-8",
            opener=lambda p, flags: os.open(p, flags, 0o600),
        ) as stream:
            json.dump(contract, stream)
        copied = PrivateBridge(
            dict(config, database=str(replica)),
            dict(
                private, state_root=str(base / "queue"), template=str(sealed_template)
            ),
        )

        def state_hash():
            with closing(readonly(replica)) as db:
                return hashlib.sha256("\n".join(db.iterdump()).encode()).hexdigest()

        def disabled(*args, **kwargs):
            raise AssertionError(
                "offline duplicate attempted to dispatch native work or deliver a group message"
            )

        before = state_hash()
        with (
            patch.object(Route, "invoke", disabled),
            patch.object(socket.socket, "connect", disabled),
        ):
            replay = copied.inbound(
                config["lead"],
                dict(
                    packet, delivery_nonce=observed["nonce"], directed_output_safe=True
                ),
            )
            redelivery = copied.inbound(
                config["lead"],
                dict(
                    packet,
                    delivery_nonce=digest(["fresh-redelivery", mid, trigger]),
                    directed_output_safe=True,
                ),
            )
            if starts:
                seed = starts[0]
                ack = copied.project(
                    seed["source"],
                    dict(
                        projection_id=seed["id"],
                        chat_id=config["nodes"][seed["source"]]["chat_id"],
                        message_id=seed["platform_message"],
                    ),
                )
                require(ack == {"action": "recorded"}, "sender receipt replay failed")
            copied.process(mid, disabled, disabled)
        require(
            replay == redelivery == {"action": "ignore"} and before == state_hash(),
            "cold duplicate mutated the original Mission",
        )
    from private_mission_portfolio import audit
    from private_feishu_service import project_status

    chain = None
    states = [(root, mid)]
    if "group_opportunity_rounds_v1" in contract:
        from private_group_rounds import verified_rounds

        chain, states = verified_rounds(root, contract, completed)
    ledgers, projects, round_summaries = [], [], []
    selector_links = []
    for state, name in states:
        ledgers.append(native_counts(state, name))
        active_config = json.loads((state / "contract.json").read_bytes())
        if name == states[-1][1] and "planner_failure" in completed:
            if chain is None:
                from private_feishu_service import planning_failure_result
                require(completed == planning_failure_result(state, active_config, completed["planner_failure"]["reason"]),
                        "group reply differs from the audited planning failure")
            continue
        from private_group_selector import enabled as selector_enabled
        if selector_enabled(active_config):
            from private_group_selector import audit as audit_selectors
            audited = audit_selectors(
                state, active_config,
                allow_unstarted=name == states[-1][1] and "summary_failure" in completed,
            )
            if chain is None:
                from private_group_rounds import round_history
                round_history(state, completed)
            from private_group_selector import stage_path
            for link in audited:
                staged = stage_path(state, link["child"], link["candidate"])
                scope = json.loads((staged / "contract.json").read_bytes())
                measured = native_counts(staged, scope["mission"])
                measured["ledger_role"] = "independent_selector_preflight"
                ledgers.append(measured)
            selector_links.extend(audited)
        peer = state.with_name(state.name + ".stop-review")
        if peer.is_dir():
            ledgers.append(
                native_counts(
                    peer, json.loads((peer / "contract.json").read_bytes())["mission"]
                )
            )
        observed = json.loads((state / "observation.json").read_bytes())
        checked = audit(state)
        if name == states[-1][1]:
            require((checked or {}).get("summary_failure") == completed.get("summary_failure"),
                    "group reply differs from the audited original summary failure")
        if chain is not None and active_config.get("group_ledger_summary_v1") is True:
            from private_ledger_summary import describe
            # verified_rounds has already reconstructed and authenticated each round result.
            round_record = json.loads((state / "group-round-result.json").read_bytes())
            if "ledger_facts" in round_record:
                facts = round_record["ledger_facts"]
                if "summary_failure" in round_record:
                    require(round_record["summary"] == "" and
                            round_record["summary_failure"]["ledger_facts_sha256"] == digest(facts),
                            "summary failure differs from its ledger figures")
                else:
                    require(round_record["summary"] == describe(facts), "round summary differs from its ledger figures")
                    round_summaries.append(dict(mission=name, summary=round_record["summary"],
                                                ledger_facts_sha256=digest(facts)))
        if checked:
            outcomes = {project["mission"]: project for project in observed["projects"]}
            for child in checked["children"]:
                outcome = outcomes[child["child"]]
                projects.append(
                    dict(
                        mission=child["child"],
                        reviewer=child.get("reviewer"),
                        author=child["owner"],
                        verdict=child.get("verdict"),
                        revision=child.get("revision"),
                        source_hashes=[s["sha256"] for s in child["sources"]],
                        development_starts=child["starts"],
                        build_state=outcome.get("build_state"),
                        release_blocked=outcome.get("release_blocked"),
                        private_preflight=child["release_pass"],
                        verified_status=project_status(child, outcome, evidence_handoff=active_config.get("group_evidence_handoff_v1") is True),
                    )
                )
    if not chain and ("review_failure" in completed or "summary_failure" in completed):
        from private_group_rounds import round_history
        round_history(root, completed)
    final_state, final_name = states[-1]
    with closing(readonly(final_state / "mission.sqlite")) as db:
        receipt = db.execute(
            "SELECT 1 FROM attempts WHERE mission=? AND native_id=?",
            (final_name, completed["native_turn_id"]),
        ).fetchone()
        require(
            receipt is not None,
            "shared final result is missing its private native turn",
        )
    summary_failure = completed.get("summary_failure")
    return dict(
        mission=mid,
        seed_origin="prepared_peer" if starts else "human_operator",
        **({"human_authorization": human_authorization, "human_sender_sha256": digest(packet["sender_id"])}
           if human_authorization else {}),
        sender_node=starts[0]["source"] if starts else None,
        receiver_node=config["lead"],
        authenticated_seed_count=1,
        private_plan_admissions=1,
        final_group_reply_count=1,
        group_trigger_sha256=digest(trigger),
        final_group_reply_sha256=digest(job["reply_id"]),
        native_callback_sha256=digest(env),
        group_goal_sha256=digest(contract["goal"]),
        contract_sha256=digest(contract),
        result_evidence_sha256=completed["evidence_sha256"],
        verified_group_result=completed["body"],
        independently_audited_projects=projects,
        **({"planner_failure": completed["planner_failure"]} if "planner_failure" in completed else {}),
        **({"review_failure": completed["review_failure"]} if "review_failure" in completed else {}),
        **({"summary_failure": {key: value for key, value in summary_failure.items()
                                if key not in ("native_id", "native_session_id")}} if summary_failure else {}),
        **({"group_rounds": chain} if chain else {}),
        **({"audited_round_summaries": round_summaries} if round_summaries else {}),
        **({"independent_selector_preflights": selector_links} if selector_links else {}),
        **({"previous_group": previous_group} if previous_group else {}),
        ledgers=ledgers,
        controller_failures=job["failures"],
        operator_redrives=[
            json.loads(entry["details"])
            for entry in entries
            if entry["event"] == "private_operator_redrive"
        ],
        blocked_events=[
            json.loads(entry["details"]).get("reason")
            for entry in entries
            if entry["event"] == "private_work_blocked"
        ],
        cold_replay={
            "scope": "private copy of full shared SQLite with relocated lock directory",
            "result": replay["action"],
            "redelivery_fresh_nonce": redelivery["action"],
            "same_sender_ack_replayed": bool(starts),
            "same_sql_dump": True,
            "new_private_dispatches": 0,
            "new_group_sends": 0,
            "new_native_or_provider_requests": 0,
        },
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("config", "private-config", "gateway", "output"):
        parser.add_argument("--" + name, required=True, type=Path)
    parser.add_argument("--mission", required=True)
    args = parser.parse_args()
    config, policy = private_json(args.config), private_json(args.private_config)
    destination = args.output.absolute()
    protected = (
        args.config.parent,
        args.private_config.parent,
        args.gateway.parent,
        Path(config["database"]).parent,
        Path(policy["state_root"]),
        Path(policy["template"]).parent,
    )
    if destination.is_symlink() or any(
        destination.resolve().is_relative_to(p.resolve()) for p in protected
    ):
        parser.error(
            "export must be outside the original configuration, journals and private state"
        )
    data = export(config, policy, args.gateway, args.mission)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=destination.parent, delete=False) as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(handle.name, destination)


if __name__ == "__main__":
    main()
