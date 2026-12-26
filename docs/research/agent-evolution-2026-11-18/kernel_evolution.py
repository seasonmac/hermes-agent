"""Attach the deterministic evolution evaluation and a fixture Decision to the kernel ledger."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import sys

import offline_experiment
import receiver_evolution


FIXTURE = Path(__file__).resolve().parent / "fixture"
MISSION = "evolution-fixture"
EVALUATION = "evaluate-bundle"
PROMOTION = "accept-promotion-proposal"
EVALUATION_ATTEMPT = "offline-held-out-evaluation"
PROMOTION_ATTEMPT = "offline-promotion-proposal"
FROZEN = "frozen.json"
ARTIFACT = "evaluation.json"
DATABASE = "evolution.sqlite"


class FixtureError(RuntimeError):
    pass


def stage(kernel, work, *, receiver_holdout_sha256=None):
    frozen_path = work / FROZEN
    offline_experiment.prepare(
        FIXTURE / "protocol.json", FIXTURE / "development.json", frozen_path
    )
    frozen_bytes = frozen_path.read_bytes()
    frozen = json.loads(frozen_bytes)
    commitments = {
        "frozen_file_sha256": sha256(frozen_bytes).hexdigest(),
        "freeze_sha256": frozen["freeze_sha256"],
        "holdout_sha256": frozen["holdout_sha256"],
        "candidate_sha256": frozen["selected"]["sha256"],
        "source_scope": frozen["scopes"]["source"],
    }
    if receiver_holdout_sha256 is not None:
        commitments["receiver_fixture"] = receiver_evolution.commitment(
            receiver_holdout_sha256, FIXTURE
        )
    kernel.bootstrap(
        MISSION, "offline-evolution", ("evaluator", "proposal-author"), 512
    )
    kernel.bind(MISSION, "evaluation-fixture", "evaluator", "fixture", "local")
    kernel.bind(MISSION, "proposal-fixture", "proposal-author", "fixture", "local")
    kernel.add_step(MISSION, EVALUATION, "evaluator")
    kernel.add_step(MISSION, PROMOTION, "proposal-author")
    kernel.add_dependency(MISSION, PROMOTION, EVALUATION)
    kernel.admit(
        MISSION,
        EVALUATION,
        EVALUATION_ATTEMPT,
        "evaluation-fixture",
        commitments,
        reserve=256,
    )
    if kernel.claim(EVALUATION_ATTEMPT) is None:
        raise FixtureError("evaluation claim unavailable")
    native_id = "offline-evaluator:" + commitments["freeze_sha256"]
    kernel.accept(EVALUATION_ATTEMPT, native_id)
    report = offline_experiment.evaluate(frozen_path, FIXTURE / "holdout.json")
    data = (
        json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    ).encode()
    with (work / ARTIFACT).open("xb") as output:
        output.write(data)
    kernel.finish(
        EVALUATION_ATTEMPT,
        native_id,
        "completed",
        result={"artifact": ARTIFACT, "sha256": sha256(data).hexdigest()},
    )
    kernel.usage(
        EVALUATION_ATTEMPT,
        "synthetic-holdout-cost",
        report["economics"]["holdout_probe_cost"],
        complete=True,
    )


def evaluation_record(kernel, work):
    attempt = kernel.attempt(EVALUATION_ATTEMPT)
    frozen_digest = sha256((work / FROZEN).read_bytes()).hexdigest()
    if attempt.payload["frozen_file_sha256"] != frozen_digest:
        raise FixtureError("frozen input hash mismatch")
    terminal = next(
        (
            event["details"]["result"]
            for event in kernel.events(MISSION)
            if event["event"] == "terminal" and event["subject"] == EVALUATION_ATTEMPT
        ),
        None,
    )
    if terminal is None or terminal["artifact"] != ARTIFACT:
        raise FixtureError("evaluation artifact was not recorded")
    data = (work / ARTIFACT).read_bytes()
    if sha256(data).hexdigest() != terminal["sha256"]:
        raise FixtureError("artifact hash mismatch")
    report = json.loads(data)
    if any(
        report[key] != attempt.payload[key]
        for key in ("freeze_sha256", "holdout_sha256")
    ):
        raise FixtureError("artifact commitments do not match the evaluation input")
    return attempt, terminal["sha256"], report


def decide(kernel, evaluation, principal, expected_digest):
    if principal != "operator":
        raise FixtureError("unauthorized fixture Decision")
    attempt, artifact_digest, report = evaluation
    if expected_digest != artifact_digest:
        raise FixtureError("artifact approval hash mismatch")
    if (
        report["holdout"]["source"]["status"] != "eligible"
        or report["economics"]["lifecycle_status"] != "accounted"
    ):
        raise FixtureError("evaluation does not qualify for fixture promotion")
    proposal = {
        "decision_kind": "fixture_candidate_promotion",
        "evidence_attempt": attempt.attempt_id,
        "evidence_sha256": artifact_digest,
        "candidate_sha256": attempt.payload["candidate_sha256"],
        "scope": attempt.payload["source_scope"],
    }
    if kernel.step_state(MISSION, EVALUATION) != "verified":
        kernel.verify(MISSION, EVALUATION, principal)
    if not any(
        snapshot["id"] == PROMOTION_ATTEMPT
        for snapshot in kernel.status(MISSION)["attempts"]
    ):
        kernel.admit(
            MISSION,
            PROMOTION,
            PROMOTION_ATTEMPT,
            "proposal-fixture",
            proposal,
            reserve=1,
        )
    promotion = kernel.attempt(PROMOTION_ATTEMPT)
    if promotion.payload != {**proposal, "messages": []}:
        raise FixtureError("saved proposal does not match the pinned evaluation")
    if promotion.state == "pending" and kernel.claim(PROMOTION_ATTEMPT) is None:
        raise FixtureError("promotion proposal claim unavailable")
    # The fixture decision port only constructs a local record. There is no external write to replay.
    native_id = "fixture-decision:" + artifact_digest
    kernel.accept(PROMOTION_ATTEMPT, native_id)
    kernel.finish(PROMOTION_ATTEMPT, native_id, "completed", result=proposal)
    kernel.usage(PROMOTION_ATTEMPT, "fixture-decision-cost", 0, complete=True)
    if kernel.step_state(MISSION, PROMOTION) != "verified":
        kernel.verify(MISSION, PROMOTION, principal)


def audit(kernel, evaluation):
    attempt, artifact_digest, report = evaluation
    status = kernel.status(MISSION)
    acceptances = [
        event["details"]["principal"]
        for event in kernel.events(MISSION)
        if event["event"] == "result_accepted" and event["subject"] == PROMOTION
    ]
    if acceptances not in ([], ["operator"]):
        raise FixtureError("unexpected promotion acceptance history")
    return {
        "evidence_type": report["evidence_type"],
        "decision": "fixture_promotion_accepted"
        if acceptances
        else "awaiting_operator",
        "decision_principal": acceptances[0] if acceptances else None,
        "promotion_acceptance_count": len(acceptances),
        "artifact_sha256": artifact_digest,
        "frozen_input_sha256": attempt.payload_hash,
        "candidate_sha256": attempt.payload["candidate_sha256"],
        "attempts": len(status["attempts"]),
        "synthetic_holdout_work": status["used"],
        "real_model_calls": 0,
        "production_candidate_activation_tested": False,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    for name in ("stage", "decide", "status", *receiver_evolution.ACTIONS):
        command = actions.add_parser(name)
        command.add_argument("--runtime", type=Path, required=True)
        command.add_argument("--work", type=Path, required=True)
        if name == "stage":
            command.add_argument("--receiver-holdout-sha256")
        if name == "decide":
            command.add_argument(
                "--principal",
                required=True,
                help="trusted fixture role, not a production credential",
            )
            command.add_argument("--expect-artifact-sha256", required=True)
        receiver_evolution.add_options(command, name)
    args = parser.parse_args()
    sys.path.insert(0, str(args.runtime.resolve() / "src"))
    from collab_runtime.kernel import Kernel, Rejected

    try:
        if args.action == "stage":
            args.work.mkdir(mode=0o700)
        elif not (args.work / DATABASE).is_file():
            raise FixtureError("fixture ledger does not exist")
        kernel = Kernel(args.work / DATABASE)
        if args.action == "stage":
            stage(
                kernel, args.work, receiver_holdout_sha256=args.receiver_holdout_sha256
            )
        evaluation = evaluation_record(kernel, args.work)
        if args.action == "decide":
            decide(kernel, evaluation, args.principal, args.expect_artifact_sha256)
        result = audit(kernel, evaluation)
        if args.action in receiver_evolution.ACTIONS:
            result = receiver_evolution.dispatch(
                args, Kernel, evaluation[0], result, args.work / FROZEN
            )
    except (FixtureError, OSError, Rejected, ValueError) as error:
        parser.exit(1, f"kernel evolution fixture: {error}\n")
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
