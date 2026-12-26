"""Continue a pinned private release HOLD under a new, bounded mission."""

import argparse
from contextlib import closing
import fcntl
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import sqlite3
from zipfile import ZipFile

from collab_runtime.native_review import (
    _raw_source,
    _terminal,
    run_admitted_development,
)
from collab_runtime.repair import RepairGate
from collab_runtime.store import canonical, digest, one, record
import private_browser_replay
from private_mission import (
    DEVELOP,
    RELEASE,
    REVIEW,
    Development,
    Run,
    smoke_evidence,
    store,
)
from private_peer_browser import peer_browser
from private_mission_transport import Route


def pinned(path, checksum):
    data = path.read_bytes()
    if sha256(data).hexdigest() != checksum:
        raise ValueError(f"changed pinned file {path.name}")
    return data


def read_parent(archive, origin):
    """Read one completed parent without opening its kernel or accepting a summary as a vote."""
    path = archive.resolve() / "ledger.sqlite"
    pinned(path, origin["ledger_sha256"])
    mission, checksum = origin["mission"], origin["package_sha256"]
    with closing(
        sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)
    ) as db:
        db.row_factory = sqlite3.Row
        row = one(
            db,
            """SELECT c.*,r.packet,v.decision,v.attempt AS review_attempt,
                       a.native_id AS developer_native,a.terminal_fingerprint,t.result
                       FROM release_candidates c JOIN native_review_revisions r
                       ON r.revision=c.revision AND r.mission=c.mission
                       JOIN release_acceptance v ON v.candidate=c.sha256
                       JOIN attempts a ON a.id=c.attempt AND a.mission=c.mission
                       JOIN steps t ON t.result_attempt=a.id AND t.mission=a.mission
                       WHERE c.mission=? AND c.sha256=? AND a.state='completed'""",
            (mission, checksum),
        )
        frozen, hold, result = [
            json.loads(row[k]) for k in ("packet", "decision", "result")
        ]
        reviewer, vote, payload = _terminal(db, mission, row["review_attempt"])
        author, proposal, _ = _terminal(db, mission, frozen["proposal_attempt"])
        if (
            frozen["author"] != author
            or frozen["proposal"] != proposal
            or digest({k: v for k, v in frozen.items() if k != "revision"})
            != row["revision"]
            or frozen["revision"] != row["revision"]
            or author["agent"] != row["developer"]
        ):
            raise ValueError("parent frozen proposal differs from native author")
        if (
            hold
            != {**vote, "reviewer": reviewer, "review_attempt": row["review_attempt"]}
            or reviewer["native_id"] != origin["hold_native_id"]
            or vote["verdict"] != "HOLD"
            or reviewer["agent"] == row["developer"]
            or vote["candidate_sha256"] != checksum
            or payload["release_candidate"] != checksum
        ):
            raise ValueError("parent needs exact independent native HOLD")
        if (
            digest(["completed", result, None]) != row["terminal_fingerprint"]
            or result["native_turn"] != row["developer_native"]
        ):
            raise ValueError("parent build terminal mismatch")
        bundle = (archive / "delivery/candidate.zip").read_bytes()
        if bundle != row["bundle"] or sha256(bundle).hexdigest() != checksum:
            raise ValueError("parent package mismatch")
        with ZipFile(BytesIO(bundle)) as package:
            html = package.read(row["filename"])
        if (
            sha256(html).hexdigest() != result["sha256"]
            or html.decode() != payload["implementation"]
        ):
            raise ValueError("parent document differs from reviewed build")
        sources = {s["sha256"]: _raw_source(db, s) for s in frozen["sources"]}
        hold_hash = one(
            db, "SELECT payload_hash FROM attempts WHERE id=?", (row["review_attempt"],)
        )[0]
        if digest(payload) != hold_hash:
            raise ValueError("parent review evidence pointer changed")
        return dict(
            origin=origin,
            frozen=frozen,
            hold=hold,
            developer=row["developer"],
            developer_native=row["developer_native"],
            build_attempt=row["attempt"],
            implementation=html.decode(),
            artifact_sha256=result["sha256"],
            original_steps=result["steps"],
            evidence=payload["input_evidence_sha256"],
            findings=payload["independent_findings"],
            sources=sources,
            hold_payload_sha256=hold_hash,
        )


def inherit(run, mission, parent):
    """Create a new reviewable revision retaining the earlier native author's identity and bytes."""
    if mission == parent["origin"]["mission"]:
        raise ValueError("new mission required")
    run.kernel.bootstrap(
        mission, "pair:" + digest(mission), ["mac", "ubuntu"], run.config["slots"]
    )
    if "qa_followup" in run.config.get("authorization", {}):
        from private_correction_followup import seal_grant

        seal_grant(run, mission)
    original = parent["frozen"]
    provenance = dict(
        mission=original["mission"],
        revision=original["revision"],
        candidate_sha256=parent["origin"]["package_sha256"],
        ledger_sha256=parent["origin"]["ledger_sha256"],
        review_attempt=parent["hold"]["review_attempt"],
        hold_payload_sha256=parent["hold_payload_sha256"],
        native_hold_id=parent["origin"]["hold_native_id"],
        evidence=parent["evidence"],
    )
    packet = {
        **original,
        "mission": mission,
        "version": 1,
        "inherited_from": provenance,
    }
    del packet["revision"]
    packet["revision"] = digest(packet)
    with run.kernel.store.transaction() as db:
        previous = db.execute(
            "SELECT packet FROM native_review_revisions WHERE mission=? AND version=1",
            (mission,),
        ).fetchone()
        if previous:
            if json.loads(previous[0]) != packet:
                raise ValueError("correction parent changed")
            return packet
        for source in packet["sources"]:
            db.execute(
                "INSERT OR IGNORE INTO native_review_sources VALUES(?,?)",
                (source["sha256"], parent["sources"][source["sha256"]]),
            )
            _raw_source(db, source)
        db.execute(
            "INSERT INTO native_review_revisions VALUES(?,?,?,?)",
            (mission, 1, packet["revision"], canonical(packet)),
        )
        record(
            db,
            mission,
            "native_revision_inherited",
            original["proposal_attempt"],
            parent=provenance,
        )
    return packet


class CorrectionRoute(Route):
    def __init__(self, route, evidence):
        super().__init__(route.config)
        self.route, self.evidence = route, evidence

    def receipt(self, packet, *, submit):
        # The full parent packet, including its data, participates in the native worker fingerprint.
        payload = packet["payload"]
        if payload.get("response_contract") == DEVELOP:
            approved = dict(payload["approved_input"])
            if "rework" in approved:
                approved["rework"] = {
                    k: v
                    for k, v in approved["rework"].items()
                    if k != "original_drafts"
                }
            packet = {
                **packet,
                "payload": {
                    **payload,
                    "approved_input": approved,
                    "verified_original": self.evidence,
                    "worker_limits": {
                        "max_reads": 0,
                        "max_turns": 2,
                        "final_shapes": [
                            [
                                "content",
                                "filename",
                                "announcement",
                                "release_notes",
                                "steps",
                            ]
                        ],
                    },
                },
            }
        return self.route.receipt(packet, submit=submit)


CORRECTIVE_PROPOSAL = """This is a planning turn for the original author, after an independent technical HOLD.
Inspect the supplied prior HTML and observed failures. Propose a substantive, falsifiable correction to the unchanged
work item. Identify the actual affected behavior in the source and expected test observation for each proposed
change. Use the exact hashes in failure_receipts. Do not implement the product. You may stop with
{"stop_reason":"..."}. Otherwise return {"prior_revision":"copy digest","work_item_sha256":"copy digest",
"changes":[{"receipt_sha256":"copy one relevant digest","source_observation":"...","proposed_change":"...",
"expected_observation":"..."}],"disqualifier":"..."}. Keep the plan concise; the original release HOLD remains final
for those bytes. No publication or QA decision is requested."""


def corrective_revision(run, parent, packet, decision, review_request):
    mission = packet["mission"]
    work = packet["proposal"]["work_item"]
    fields = ["prior_revision", "work_item_sha256", "changes", "disqualifier"]
    request = dict(
        response_contract=CORRECTIVE_PROPOSAL,
        work_item=work,
        work_item_sha256=digest(work),
        prior_revision=packet["revision"],
        prior_technical_hold=decision["reason"],
        failure_receipts=parent["evidence"],
        evidence=review_request["prior_release_evidence"],
        implementation=parent["implementation"],
        original_criteria=packet["proposal"]["criteria"],
        worker_limits=dict(
            max_reads=0, max_turns=2, final_shapes=[fields, ["stop_reason"]]
        ),
    )
    attempt, _, delta = run.turn(
        mission, "author-corrective-proposal", parent["developer"], request
    )
    if (
        set(delta) == {"stop_reason"}
        and isinstance(delta["stop_reason"], str)
        and delta["stop_reason"].strip()
    ):
        return None
    changes = delta.get("changes")
    if (
        set(delta) != set(fields)
        or delta["prior_revision"] != packet["revision"]
        or delta["work_item_sha256"] != digest(work)
        or not isinstance(changes, list)
        or not changes
        or not isinstance(delta["disqualifier"], str)
        or not delta["disqualifier"].strip()
    ):
        return None
    components = {"source_observation", "proposed_change", "expected_observation"}
    for change in changes:
        if (
            not isinstance(change, dict)
            or set(change) != components | {"receipt_sha256"}
            or change["receipt_sha256"] not in parent["evidence"].values()
            or not all(
                isinstance(change[k], str) and change[k].strip() for k in components
            )
        ):
            return None
    with run.kernel.store.transaction() as db:
        author, reply, _ = _terminal(db, mission, attempt.attempt_id)
        if reply != delta or author["agent"] != parent["developer"]:
            raise ValueError(
                "new correction proposal differs from original author's native return"
            )
        updated = {
            **packet,
            "version": 2,
            "prior_revision": packet["revision"],
            "corrective_proposal": delta,
            "corrective_author": author,
            "corrective_attempt": attempt.attempt_id,
        }
        del updated["revision"]
        updated["revision"] = digest(updated)
        old = db.execute(
            "SELECT packet FROM native_review_revisions WHERE mission=? AND version=2",
            (mission,),
        ).fetchone()
        if old:
            if json.loads(old[0]) != updated:
                raise ValueError("conflicting corrective proposal")
        else:
            db.execute(
                "INSERT INTO native_review_revisions VALUES(?,?,?,?)",
                (mission, 2, updated["revision"], canonical(updated)),
            )
            record(
                db,
                mission,
                "native_correction_proposed",
                attempt.attempt_id,
                prior=packet["revision"],
                previous_decision=decision["decision_id"],
                revision=updated["revision"],
            )
    return updated


def prior_decision(run, packet, reviewer_attempt):
    with run.kernel.store.transaction(write=False) as db:
        old = db.execute(
            "SELECT body FROM native_review_decisions WHERE revision=?",
            (packet["revision"],),
        ).fetchone()
        if old:
            vote = json.loads(old[0])
            if vote["review_attempt"] != reviewer_attempt:
                raise ValueError("prior decision belongs to another reviewer turn")
            return vote
    return run.gate.decide(packet["mission"], reviewer_attempt)


def reconcile_development(run, build, adapter):
    """A transient receipt loss can be queried again on the original, already claimed attempt."""
    if build["state"] != "unknown":
        return build
    claim = run.kernel.attempt(build["attempt_id"])
    if claim.state != "unknown":
        raise ValueError("ambiguous attempt changed during reconciliation")
    return run_admitted_development(run.kernel, claim, adapter)


def start_build(run, parent):
    mission, owner = run.config["mission"], parent["developer"]
    peer = parent["hold"]["reviewer"]["agent"]
    packet = inherit(run, mission, parent)
    evidence = dict(
        parent_package_sha256=parent["origin"]["package_sha256"],
        prior_native_disposition={
            k: parent["hold"][k] for k in ("candidate_sha256", "verdict", "reason")
        },
        independent_observations={
            k: v for k, v in parent["findings"].items() if k != "peer_native_id"
        },
        receipt_sha256=parent["evidence"],
    )
    if "frozen_qa" in run.config:
        evidence["frozen_qa"] = run.config["frozen_qa"]
    review_packet = {k: packet[k] for k in ("revision", "proposal", "sources")}
    request = dict(
        response_contract=REVIEW,
        review_packet=review_packet,
        prior_release_evidence=evidence,
        operator_evidence_scope="Decide independently whether the inherited, unchanged engineering work item and the previous HOLD justify a bounded private correction. A new independent QA disposition is required for any new bytes.",
        source_prefixes=[
            dict(
                **s,
                excerpt=parent["sources"][s["sha256"]][:6500].decode(errors="replace"),
            )
            for s in packet["sources"]
        ],
    )
    request["worker_limits"] = dict(
        max_reads=0, max_turns=2, final_shapes=[["revision", "verdict", "reason"]]
    )
    attempt, _, _ = run.turn(mission, "correction-technical-review", peer, request)
    decision = prior_decision(run, packet, attempt.attempt_id)
    if decision["verdict"] == "HOLD":
        updated = corrective_revision(run, parent, packet, decision, request)
        if updated is None:
            return decision, None, None
        revised_packet = {
            k: updated[k]
            for k in ("revision", "sources", "proposal", "corrective_proposal")
        }
        retry_request = dict(
            request,
            review_packet=revised_packet,
            prior_technical_hold=decision["reason"],
            decision_object="Permission to implement the author’s newly proposed bounded change under the unchanged work item.",
            operator_evidence_scope="Independently judge whether the new diagnosis, linked observations, proposed changes and falsifiable checks are substantive and sufficient to permit private development. HOLD if insufficient. This decision concerns the author’s plan only. The release decision concerns the future exact bytes and will undergo separate independent browser and regression review; the previously held bytes remain held.",
        )
        review, _, _ = run.turn(
            mission, "corrective-plan-technical-review", peer, retry_request
        )
        decision = prior_decision(run, updated, review.attempt_id)
        if decision["verdict"] != "PASS":
            return decision, None, None
        evidence["approved_corrective_proposal"] = updated["corrective_proposal"]
    binding = "build:" + digest(mission)
    run.kernel.bind(mission, binding, owner, "reviewed-local", owner)
    baseline = dict(
        **evidence,
        original_content=parent["implementation"],
        artifact_sha256=parent["artifact_sha256"],
        original_steps=parent["original_steps"],
        criteria=parent["frozen"]["proposal"]["criteria"],
        instruction="Correct the verified failures in the supplied private candidate. Preserve the entire original work item, prior successful behavior and review standard. Decide the implementation yourself.",
    )
    adapter = Development(
        run.state,
        CorrectionRoute(run.closed_routes[owner], baseline),
        run=run,
        owner=owner,
    )
    build = run.gate.execute(
        mission, decision["decision_id"], binding=binding, reserve=1, adapter=adapter
    )
    return decision, reconcile_development(run, build, adapter), adapter


def review_evidence(smoke, regression, peer):
    """Give the native reviewer the observed outcomes and content pins, excluding host paths."""
    checks = [
        {k: v for k, v in check.items() if k != "receipt_path"}
        for check in regression["checks"]
    ]
    history = {
        k: v
        for k, v in regression.get("peer", {}).items()
        if k not in ("segments", "native_id")
    }
    history["segments"] = [
        {k: v for k, v in segment.items() if k != "receipt_path"}
        for segment in regression.get("peer", {}).get("segments", [])
    ]
    cases = []
    for case in peer.get("cases", []):
        proof = case["browser_evidence"]
        cases.append(
            dict(
                steps=case["steps"],
                observed=proof["steps"],
                status=proof["status"],
                receipt_sha256=proof["receipt_sha256"],
            )
        )
    return dict(
        author_smoke=dict(
            status=smoke["status"],
            steps=smoke["steps"],
            receipt_sha256=smoke["receipt_sha256"],
        ),
        frozen_replay=dict(
            passed=regression["passed"],
            checks=checks,
            prior_peer=history,
            suite_sha256=regression["suite_sha256"],
            receipt_sha256=regression["receipt_sha256"],
        ),
        independent_peer={k: peer[k] for k in ("status", "reason")} | {"cases": cases},
    )


def assess_candidate(run, parent, decision, build, ordinal, regression_runner):
    mission, peer = run.config["mission"], parent["hold"]["reviewer"]["agent"]
    aid, result = build["attempt_id"], build["result"]
    candidate = run.release.package(
        mission, aid, artifact_root=run.state, output_dir=run.state / "packages"
    )
    key, artifact_sha = candidate["sha256"], candidate["artifact_sha256"]
    html = run.state / result["artifact"]
    script, pin = private_browser_replay.prepare(run, mission, build, html)
    smoke = smoke_evidence(
        run.config["browser_python"], html, result, script=script, receipt_sha=pin
    )
    if pin is None:
        private_browser_replay.seal(run, mission, build, smoke)
        store(html.parent / "smoke.json", smoke)
    work_item = parent["frozen"]["proposal"]["work_item"]
    regression = regression_runner(html, artifact_sha, run.state / "regression" / key)
    if regression["artifact_sha256"] != artifact_sha:
        raise ValueError("regression report artifact mismatch")
    peer_result = peer_browser(
        run, mission, aid, peer, candidate, work_item, html.read_text()
    )
    evidence = review_evidence(smoke, regression, peer_result)
    request = dict(
        response_contract=RELEASE,
        release_candidate=key,
        work_item=work_item,
        implementation=html.read_text(),
        browser_evidence=evidence,
        frozen_criteria=parent["frozen"]["proposal"]["criteria"],
        parent_hold={
            k: parent["hold"][k] for k in ("candidate_sha256", "verdict", "reason")
        },
        required_acceptance=run.config["peer_browser_revision_v1"][
            "required_acceptance"
        ],
        worker_limits=dict(
            max_reads=0,
            max_turns=2,
            final_shapes=[["candidate_sha256", "verdict", "reason"]],
        ),
    )
    review, receipt, reply = run.turn(
        mission, "correction-release-" + key, peer, request
    )
    if (
        reply.get("candidate_sha256") != key
        or reply.get("verdict") not in ("HOLD", "PASS")
        or not isinstance(reply.get("reason"), str)
        or not reply["reason"].strip()
    ):
        raise ValueError("independent release vote does not satisfy its contract")
    blocked = next(
        (
            reason
            for passed, reason in [
                (smoke["status"] == "passed", "browser_smoke_failed"),
                (regression["passed"], "frozen_regression_failed"),
                (
                    peer_result["status"] == "passed",
                    "independent_browser_" + peer_result["status"],
                ),
                (reply["verdict"] == "PASS", "native_release_hold"),
            ]
            if not passed
        ),
        None,
    )
    accepted = None
    if not blocked or reply["verdict"] == "HOLD":
        accepted = run.release.accept(mission, key, review.attempt_id)
    return dict(
        mission=mission,
        development_starts=ordinal,
        build_attempt=aid,
        decision=decision,
        candidate=candidate,
        private_ready=not blocked,
        release_blocked=blocked,
        smoke=smoke,
        frozen_regression=regression,
        independent_peer=peer_result,
        native_release=dict(
            **reply, attempt=review.attempt_id, native_id=receipt["native_id"]
        ),
        release_acceptance=accepted,
    )


def sealed_regression(run, suite, html, artifact_sha, directory):
    from private_regression_replay import replay

    mission = run.config["mission"]
    subject = directory.name
    with run.kernel.store.transaction(write=False) as db:
        old = db.execute(
            "SELECT details FROM journal WHERE mission=? AND subject=? AND event='frozen_regression_sealed'",
            (mission, subject),
        ).fetchone()
    if old:
        ref = json.loads(old[0])

        def load_evidence(leaf):
            path = Path(leaf["receipt_path"]).resolve(strict=True)
            if (
                not path.is_relative_to(directory.resolve())
                or path.name != leaf["receipt_sha256"] + ".json"
            ):
                raise ValueError("regression receipt path mismatch")
            return json.loads(pinned(path, leaf["receipt_sha256"]))

        report = load_evidence(ref)
        if (
            report["artifact_sha256"] != artifact_sha
            or report["suite_sha256"] != suite["suite_sha256"]
        ):
            raise ValueError("stored frozen regression has another artifact or suite")
        for leaf in report["checks"] + report["peer"]["segments"]:
            if "receipt_sha256" in leaf:
                load_evidence(leaf)
        return {**report, **ref}
    report = replay(suite, html, artifact_sha, directory)
    ref = {k: report[k] for k in ("receipt_path", "receipt_sha256")}
    with run.kernel.store.transaction() as db:
        record(db, mission, "frozen_regression_sealed", subject, **ref)
    return report


def finish_stage(run, parent, suite, decision, build, adapter):
    def regression(html, sha, directory):
        return sealed_regression(run, suite, html, sha, directory)

    first = assess_candidate(run, parent, decision, build, 1, regression)
    store(run.state / "candidate-1.json", first)
    final = first
    if (
        first["native_release"]["verdict"] == "HOLD"
        or first["smoke"]["status"] == "failed"
    ):
        adapter.route.evidence = {
            **adapter.route.evidence,
            "new_candidate_feedback": review_evidence(
                first["smoke"], first["frozen_regression"], first["independent_peer"]
            ),
        }
        revised = RepairGate(run.kernel).execute(
            run.config["mission"],
            decision["decision_id"],
            original_attempt=build["attempt_id"],
            reserve=1,
            adapter=adapter,
            artifact_root=run.state,
            browser_runner=private_browser_replay.driver_file(
                run.state, first["smoke"]["source_sha256"]
            ),
            browser_failure_sha256=first["smoke"]["receipt_sha256"],
        )
        revised = reconcile_development(run, revised, adapter)
        if revised["state"] == "completed":
            final = assess_candidate(run, parent, decision, revised, 2, regression)
        else:
            final = dict(
                mission=run.config["mission"],
                development_starts=2,
                build_attempt=revised["attempt_id"],
                private_ready=False,
                release_blocked="development_" + revised["state"],
            )
        final["prior_candidate"] = first["candidate"]["sha256"]
    store(run.state / "engineering-result.json", final)
    return final


def configure(archive, authorization):
    base = json.loads(
        pinned(archive / "contract.json", authorization["contract_sha256"])
    )
    if base["mission"] != authorization["parent"]["mission"]:
        raise ValueError("route contract does not belong to parent mission")
    return {k: base[k] for k in ("nodes", "closed_nodes", "browser_python")} | {
        "mission": authorization["mission"],
        "slots": 9,
        "authorization": authorization,
    }


def report_followup(state, config):
    if "qa_followup" not in config["authorization"]:
        return
    from private_correction_followup import dispatch_followup

    result = dispatch_followup(state)
    print(
        "separate QA preflight",
        result.get("private_preflight") or result["reason"],
        flush=True,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--authorization", required=True, type=Path)
    parser.add_argument("--archive", required=True, type=Path)
    parser.add_argument("--state", required=True, type=Path)
    parser.add_argument(
        "--through", choices=["prepare", "build", "release"], default="release"
    )
    args = parser.parse_args()
    os.umask(0o077)
    state, archive = args.state.resolve(), args.archive.resolve(strict=True)
    if state == archive or state.is_relative_to(archive):
        raise ValueError("new stage requires separate state")
    auth = json.loads(args.authorization.read_bytes())
    parent = read_parent(archive, auth["parent"])
    from private_regression_replay import freeze

    suite = freeze(
        archive, auth["parent"]["package_sha256"], parent["hold_payload_sha256"]
    )
    cfg = configure(archive, auth)
    criteria = parent["frozen"]["proposal"]["work_item"]["acceptance_conditions"]
    cfg.update(
        peer_browser_revision_v1={"required_acceptance": criteria},
        frozen_qa=dict(suite_sha256=suite["suite_sha256"], sources=suite["sources"]),
    )
    result_file = state / "engineering-result.json"
    if (
        args.through == "release"
        and result_file.is_file()
        and json.loads(result_file.read_bytes()).get("candidate")
    ):
        from private_correction_archive import audit

        if (
            json.loads((state / "contract.json").read_bytes()) != cfg
            or json.loads((state / "frozen-qa.json").read_bytes()) != suite
        ):
            raise ValueError("terminal stage does not belong to this frozen contract")
        terminal, _ = audit(state)
        print(
            "terminal verification",
            terminal["candidates"][-1]["release_blocked"] or "passed",
            "native attempts",
            terminal["native_attempts"],
            flush=True,
        )
        report_followup(state, cfg)
        return
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (state / "runner.lock").open("a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        path = state / "contract.json"
        if path.exists() and json.loads(path.read_bytes()) != cfg:
            raise ValueError("new stage contract changed")
        if not path.exists():
            if (state / "mission.sqlite").exists():
                raise ValueError("state contains another mission")
            store(path, cfg)
        suite_file = state / "frozen-qa.json"
        if suite_file.exists() and json.loads(suite_file.read_bytes()) != suite:
            raise ValueError("persisted QA suite changed")
        if not suite_file.exists():
            store(suite_file, suite)
        if args.through == "prepare":
            print(
                "verified parent",
                auth["parent"]["package_sha256"],
                "suite",
                suite["suite_sha256"],
            )
            return
        run = Run(state, cfg)
        decision, build, adapter = start_build(run, parent)
        summary = dict(
            mission=cfg["mission"],
            parent=auth["parent"],
            decision=decision,
            build=build,
        )
        store(state / "development.json", summary)
        if args.through == "release" and build and build["state"] == "completed":
            final = finish_stage(run, parent, suite, decision, build, adapter)
            report_followup(state, cfg)
            print(
                "private acceptance",
                "passed" if final["private_ready"] else final["release_blocked"],
                flush=True,
            )
        print(
            "technical review",
            decision["verdict"],
            "development",
            build["state"] if build else "not admitted",
            flush=True,
        )


if __name__ == "__main__":
    main()
