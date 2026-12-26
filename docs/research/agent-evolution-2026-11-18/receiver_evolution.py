"""Exercise receiver-only adoption and withdrawal in a separate fixture ledger."""

from hashlib import sha256
import json
from pathlib import Path
import re
from uuid import uuid4

import offline_experiment as experiment


ACTIONS = tuple(
    f"receiver-{name}"
    for name in ("evaluate", "adopt", "bind", "withdraw", "settle", "status")
)
MISSION = "evolution-receiver-fixture"
DATABASE = "receiver.sqlite"
EVALUATION = "receiver-held-out-evaluation"
EVALUATION_RESERVE = 128
SLOTS = ("in-flight", "new")
PRINCIPAL = "receiver-operator"
DECISION_EVENT = "fixture_receiver_decision"


def add_options(command, action):
    if action == "receiver-evaluate":
        command.add_argument("--holdout", required=True, type=Path)
    if action in ("receiver-adopt", "receiver-withdraw"):
        command.add_argument("--principal", required=True)
        command.add_argument("--expect-artifact-sha256", required=True)
    if action in ("receiver-bind", "receiver-settle"):
        command.add_argument("--slot", choices=SLOTS, required=True)
    if action == "receiver-bind":
        command.add_argument("--bundle", choices=("baseline", "candidate"))


def _unordered_inputs(cases):
    return experiment.task_inputs(
        [
            {
                **case,
                "rows": sorted(
                    case["rows"],
                    key=lambda row: experiment.content_hash(
                        {key: value for key, value in row.items() if key != "id"}
                    ),
                ),
            }
            for case in cases
        ]
    )


def commitment(holdout_sha256, fixture):
    if not re.fullmatch("[a-f0-9]{64}", holdout_sha256):
        raise ValueError("expected a receiver holdout SHA-256")
    development = json.loads((fixture / "development.json").read_bytes())
    historical = json.loads((fixture / "holdout.json").read_bytes())
    previous = _unordered_inputs(
        development + historical["source"] + historical["receiver"]
    )
    return {
        "holdout_sha256": holdout_sha256,
        "prior_inputs": previous,
        "source_run_id": uuid4().hex,
    }


def _receiver_cases(path, frozen):
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != frozen["holdout_sha256"]:
        raise ValueError("receiver holdout differs from its pre-evaluation commitment")
    cases = json.loads(raw)
    if not isinstance(cases, list):
        raise ValueError("expected a receiver-only list of holdout cases")
    current = _unordered_inputs(cases)
    prior = frozen["prior_inputs"]
    if current.keys() & prior.keys() or set(current.values()) & set(prior.values()):
        raise ValueError("receiver holdout overlaps previously evaluated inputs")
    return cases


def _evaluation_input(plan, source_attempt, source, frozen):
    return {
        "scope": plan["scopes"]["receiver"],
        "holdout_sha256": frozen["holdout_sha256"],
        "source_attempt": {
            "mission": source_attempt.mission,
            "id": source_attempt.attempt_id,
            "payload_sha256": source_attempt.payload_hash,
        },
        "source_promotion_artifact_sha256": source["artifact_sha256"],
        "frozen_sha256": plan["freeze_sha256"],
        "baseline_sha256": plan["baseline"]["sha256"],
        "candidate_sha256": plan["selected"]["sha256"],
    }


def _record_evaluation(kernel, plan, payload, cases):
    scope = payload["scope"]
    kernel.bootstrap(
        MISSION, "offline-receiver", ("receiver-evaluator", "receiver-executor"), 256
    )
    kernel.bind(
        MISSION, EVALUATION, "receiver-evaluator", scope["harness"], scope["profile"]
    )
    kernel.add_step(MISSION, EVALUATION, "receiver-evaluator")
    for slot in SLOTS:
        binding = f"receiver-{slot}"
        kernel.bind(
            MISSION, binding, "receiver-executor", scope["harness"], scope["profile"]
        )
        kernel.add_step(MISSION, slot, "receiver-executor")
    kernel.admit(
        MISSION, EVALUATION, EVALUATION, EVALUATION, payload, reserve=EVALUATION_RESERVE
    )
    claimed = kernel.claim(EVALUATION)
    if claimed is None:
        raise ValueError("receiver fixture evaluation could not claim its Attempt")
    native_id = f"receiver-evaluator:{payload['holdout_sha256']}"
    kernel.accept(EVALUATION, native_id)
    result = experiment.holdout_result(cases, scope, plan)
    kernel.finish(
        EVALUATION,
        native_id,
        "completed",
        result={
            "scope": scope,
            "payload_sha256": claimed.payload_hash,
            "comparison": result,
        },
    )
    kernel.usage(
        EVALUATION,
        "receiver-held-out-work",
        sum(result["cost"].values()),
        complete=True,
    )


def _terminal(kernel, attempt):
    return next(
        (
            event["details"]["result"]
            for event in kernel.events(MISSION)
            if event["event"] == "terminal" and event["subject"] == attempt
        ),
        None,
    )


def _phase(db):
    row = db.execute(
        "SELECT details FROM journal WHERE mission=? AND event=? ORDER BY seq DESC LIMIT 1",
        (MISSION, DECISION_EVENT),
    ).fetchone()
    return json.loads(row["details"])["decision"] if row else "pending"


def _cancel_unclaimed_candidate(db, candidate, evaluation_pin):
    from collab_runtime.store import record

    rows = db.execute(
        """SELECT id,step,payload_hash FROM attempts a
           WHERE mission=? AND state='pending' AND native_id IS NULL
             AND json_extract(payload,'$.bundle_sha256')=?
             AND json_extract(payload,'$.receiver_evaluation_sha256')=?
             AND NOT EXISTS(SELECT 1 FROM journal j
                            WHERE j.mission=a.mission AND j.subject=a.id AND j.event='claimed')
             AND NOT EXISTS(SELECT 1 FROM usage u WHERE u.attempt=a.id)""",
        (MISSION, candidate, evaluation_pin),
    ).fetchall()
    for row in rows:
        db.execute("DELETE FROM consumptions WHERE attempt=?", (row["id"],))
        db.execute(
            "UPDATE attempts SET state='cancelled',coverage_complete=1 WHERE id=?",
            (row["id"],),
        )
        db.execute(
            "UPDATE steps SET state='ready' WHERE mission=? AND id=? AND state='running'",
            (MISSION, row["step"]),
        )
        record(
            db,
            MISSION,
            "unclaimed_cancelled",
            row["id"],
            submitted=False,
            reason="receiver_candidate_withdrawn",
            payload_sha256=row["payload_hash"],
        )


def _decide(kernel, decision, principal, expected, evidence, payload):
    from collab_runtime.store import record

    if principal != PRINCIPAL:
        raise ValueError("receiver principal must authorize its own fixture Decision")
    if expected != experiment.content_hash(evidence):
        raise ValueError("receiver Decision must pin its own evaluation artifact")
    if evidence["comparison"]["status"] != "eligible":
        raise ValueError("receiver evaluation is not eligible for adoption")
    with kernel.store.transaction() as db:
        phase = _phase(db)
        if phase == decision:
            return
        if (phase, decision) not in (("pending", "adopted"), ("adopted", "withdrawn")):
            raise ValueError(
                f"receiver Decision cannot advance from {phase} to {decision}"
            )
        record(
            db,
            MISSION,
            DECISION_EVENT,
            EVALUATION,
            decision=decision,
            principal=principal,
            scope=payload["scope"],
            artifact_sha256=expected,
            candidate_sha256=payload["candidate_sha256"],
            baseline_sha256=payload["baseline_sha256"],
        )
        if decision == "withdrawn":
            _cancel_unclaimed_candidate(db, payload["candidate_sha256"], expected)


def _bind(kernel, slot, requested, evidence, evaluation, *, native_input=None):
    attempt_id = f"receiver-work-{slot}"
    binding = f"receiver-{slot}"
    with kernel.store.transaction() as db:
        phase = _phase(db)
        bundle = requested or ("candidate" if phase == "adopted" else "baseline")
        if bundle == "candidate" and phase != "adopted":
            raise ValueError(f"receiver candidate {phase}")
        payload = {
            "scope": evaluation["scope"],
            "bundle_sha256": evaluation[f"{bundle}_sha256"],
            "receiver_evaluation_sha256": experiment.content_hash(evidence),
        }
        reserve = experiment.ENVIRONMENT["budget_per_attempt"]
        if native_input is not None:
            from collab_runtime.nodes import bind

            skill = native_input["skills"][bundle]
            if skill["bundle_sha256"] != payload["bundle_sha256"]:
                raise ValueError("native skill differs from the receiver decision")
            text = native_input["text"]
            payload.update(native_skill=skill, native_input={
                "text": text, "sha256": sha256(text.encode("utf-8")).hexdigest(),
                "input_id": attempt_id, "create_id": native_input["create_id"],
            })
            binding = f"receiver-native-{slot}"
            bind(db, MISSION, binding, "receiver-executor", "hermes", "receiver-native-loopback")
            reserve = native_input["reserve"]
        # Read the receiver Decision in the same transaction that admits the Attempt.
        attempt = kernel._admit(db, MISSION, slot, attempt_id, binding, payload, reserve=reserve)
    if native_input is not None:
        return attempt
    if kernel.claim(attempt_id) is None:
        raise ValueError("receiver fixture binding could not claim its Attempt")
    kernel.accept(attempt_id, f"local-fixture:{attempt_id}")


def _settle(kernel, slot, plan):
    attempt_id = f"receiver-work-{slot}"
    attempt = kernel.attempt(attempt_id)
    if attempt.state not in ("running", "completed") or not attempt.native_id:
        raise ValueError("receiver Attempt was not accepted for execution")
    expected = attempt.payload["bundle_sha256"]
    bundle = next(
        (
            plan[key]
            for key in ("baseline", "selected")
            if plan[key]["sha256"] == expected
        ),
        None,
    )
    if bundle is None:
        raise ValueError("receiver Attempt's pinned bundle is unavailable")
    rows = [
        {"id": "fixture-a", "source": "a", "period": "2025", "unit": "USD", "value": 2},
        {"id": "fixture-b", "source": "b", "period": "2025", "unit": "USD", "value": 5},
    ]
    _, receipt = experiment.run_attempt(
        rows,
        {
            "environment": experiment.ENVIRONMENT,
            "scope": attempt.payload["scope"],
            "rows": rows,
        },
        bundle,
    )
    if receipt["loaded_bundle_sha256"] != expected:
        raise ValueError("receiver executor did not load the exact Attempt bundle")
    kernel.finish(attempt_id, attempt.native_id, "completed", result=receipt)
    kernel.usage(attempt_id, "receiver-fixture-work", receipt["cost"], complete=True)


def _report(kernel, payload, evidence):
    decisions = [
        event["details"]
        for event in kernel.events(MISSION)
        if event["event"] == DECISION_EVENT
    ]
    phase = decisions[-1]["decision"] if decisions else "pending"
    attempts = {item["id"] for item in kernel.status(MISSION)["attempts"]}
    bindings = {}
    for slot in SLOTS:
        attempt_id = f"receiver-work-{slot}"
        if attempt_id in attempts:
            attempt = kernel.attempt(attempt_id)
            terminal = _terminal(kernel, attempt_id)
            bindings[slot] = {
                "bundle_sha256": attempt.payload["bundle_sha256"],
                "payload_sha256": attempt.payload_hash,
                "state": attempt.state,
                "loaded_bundle_sha256": terminal["loaded_bundle_sha256"]
                if terminal
                else None,
            }
    return {
        "evidence_type": experiment.EVIDENCE_TYPE,
        "real_model_calls": 0,
        "receiver_scope": payload["scope"],
        "receiver_decision": phase,
        "receiver_decisions": decisions,
        "baseline_sha256": payload["baseline_sha256"],
        "candidate_sha256": payload["candidate_sha256"],
        "current_bundle_sha256": payload[
            "candidate_sha256" if phase == "adopted" else "baseline_sha256"
        ],
        "receiver_evaluation": {
            "verdict": evidence["comparison"]["status"],
            "pair_count": len(evidence["comparison"]["pairs"]),
            "artifact_sha256": experiment.content_hash(evidence),
            "holdout_sha256": payload["holdout_sha256"],
            "pairs": evidence["comparison"]["pairs"],
        },
        "bindings": bindings,
    }


def dispatch(args, kernel_type, source_attempt, source, frozen_path, *, native_input=None):
    path = args.work / DATABASE
    plan = json.loads(frozen_path.read_bytes())
    harness_sha256 = sha256(Path(experiment.__file__).read_bytes()).hexdigest()
    if harness_sha256 != plan["harness_sha256"]:
        raise ValueError("receiver executor differs from the frozen harness")
    if source["decision"] != "fixture_promotion_accepted":
        raise ValueError("receiver actions require recorded source promotion")
    frozen = source_attempt.payload.get("receiver_fixture")
    if frozen is None:
        raise ValueError("receiver holdout must be committed before source evaluation")
    if experiment.content_hash(source_attempt.payload) != source_attempt.payload_hash:
        raise ValueError("invalid frozen source Attempt input digest")
    expected_input = _evaluation_input(plan, source_attempt, source, frozen)
    action = args.action
    if action == "receiver-evaluate":
        cases = _receiver_cases(args.holdout, frozen)
        if (
            len(cases) * 2 * experiment.ENVIRONMENT["budget_per_attempt"]
            > EVALUATION_RESERVE
        ):
            raise ValueError("receiver evaluation exceeds its fixture budget")
        with path.open("xb"):
            pass
        kernel = kernel_type(path)
        _record_evaluation(kernel, plan, expected_input, cases)
    else:
        if not path.is_file():
            raise ValueError("receiver evaluation ledger does not exist")
        kernel = kernel_type(path)
    evaluation = kernel.attempt(EVALUATION)
    evidence = _terminal(kernel, EVALUATION)
    if (
        evaluation.payload != {**expected_input, "messages": []}
        or experiment.content_hash(evaluation.payload) != evaluation.payload_hash
    ):
        raise ValueError(
            "receiver ledger differs from the frozen source Attempt or receiver holdout"
        )
    if not evidence or evidence["payload_sha256"] != evaluation.payload_hash:
        raise ValueError(
            "receiver evaluation artifact is missing or does not match its Attempt"
        )
    if action in ("receiver-adopt", "receiver-withdraw"):
        decision = "adopted" if action == "receiver-adopt" else "withdrawn"
        _decide(
            kernel,
            decision,
            args.principal,
            args.expect_artifact_sha256,
            evidence,
            evaluation.payload,
        )
    elif action == "receiver-bind":
        attempt = _bind(kernel, args.slot, args.bundle, evidence, evaluation.payload, native_input=native_input)
        if native_input is not None:
            return attempt
    elif action == "receiver-settle":
        _settle(kernel, args.slot, plan)
    return _report(kernel, evaluation.payload, evidence)
