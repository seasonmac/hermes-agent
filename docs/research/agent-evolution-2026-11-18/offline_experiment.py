"""Deterministic, standard-library P1 fixture for the proposed evolution contract."""

import argparse
from dataclasses import dataclass, field
from hashlib import sha256
import json
from math import ceil
from pathlib import Path


EVIDENCE_TYPE = "deterministic_fixture"
ENVIRONMENT = {
    "model": "deterministic-fixture-no-model",
    "topology": "executor+protected-citation-review",
    "tools": [],
    "protected_review": "citation-review-v1",
    "evaluator": "exact-structured-comparison-v1",
    "budget_per_attempt": 8,
    "cost_unit": "synthetic-work-unit",
}
COST_FIELDS = {"diagnosis", "candidate_generation", "curation", "maintenance"}


def content_hash(value):
    content = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    return sha256(content.encode("utf-8")).hexdigest()


def bundle_record(bundle):
    changes = {"name", "check_basis", "min_sources"}
    if set(bundle) != changes or type(bundle["check_basis"]) is not bool:
        raise ValueError("bundle may only set name, check_basis and min_sources")
    if type(bundle["min_sources"]) is not int or bundle["min_sources"] not in (1, 2):
        raise ValueError("min_sources must be 1 or 2")
    return {**bundle, "sha256": content_hash(bundle)}


def validate_protocol(protocol):
    if (
        protocol["evidence_type"] != EVIDENCE_TYPE
        or protocol["environment"] != ENVIRONMENT
    ):
        raise ValueError("the fixture environment and protected review are fixed")
    if protocol["transfer"] != {
        "source": "source",
        "receiver": "receiver",
        "authority": "fixture-transfer-actor",
    }:
        raise ValueError(
            "the fixture transfer consent must name the source and receiver"
        )
    scopes = protocol["scopes"]
    if set(scopes) != {"source", "receiver", "unapproved"}:
        raise ValueError("the fixture requires source, receiver and unapproved scopes")
    keys = {"task_family", "harness", "profile"}
    if any(set(scope) != keys or not all(scope.values()) for scope in scopes.values()):
        raise ValueError("each scope must name a task family, harness and profile")
    if len({content_hash(scope) for scope in scopes.values()}) != len(scopes):
        raise ValueError("fixture scopes must be distinct")
    if scopes["source"]["task_family"] != scopes["receiver"]["task_family"]:
        raise ValueError("fixture transfer must compare the same task family")
    costs = protocol["lifecycle_costs"]
    if set(costs) != COST_FIELDS or any(
        amount is not None and (type(amount) is not int or amount < 0)
        for amount in costs.values()
    ):
        raise ValueError(
            "lifecycle cost categories must have nonnegative amounts or null"
        )
    criteria = protocol["criteria"]
    if (
        set(criteria) != {"min_pairs", "min_paired_gain", "max_extra_cost_per_pair"}
        or any(type(value) is not int or value < 0 for value in criteria.values())
        or not criteria["min_pairs"]
        or not criteria["min_paired_gain"]
    ):
        raise ValueError("freeze positive sample and gain minima plus a cost bound")


def task_inputs(cases):
    if not cases:
        raise ValueError("a fixture split must contain tasks")
    tasks = {}
    for case in cases:
        task_id = case["id"]
        if task_id in tasks:
            raise ValueError("development and holdouts require disjoint task IDs")
        rows = case["rows"]
        if len(rows) != 2 or any(
            set(row) != {"id", "source", "period", "unit", "value"} for row in rows
        ):
            raise ValueError(
                "a fixture task requires two rows with source, period, unit and value"
            )
        # Ignore local citation IDs so an exact task copy with new IDs remains detectable.
        facts = [
            {key: row[key] for key in ("source", "period", "unit", "value")}
            for row in rows
        ]
        tasks[task_id] = content_hash(facts)
    if len(set(tasks.values())) != len(tasks):
        raise ValueError("fixture splits require disjoint task content")
    return tasks


def run_attempt(rows, matched_input, bundle):
    first, second = rows
    comparable = True
    activated = []
    if bundle["check_basis"]:
        activated.append("same-basis")
        comparable = all(
            first[key] and first[key] == second[key] for key in ("period", "unit")
        )
    if bundle["min_sources"] == 2:
        activated.append("two-sources")
        comparable = comparable and first["source"] != second["source"]

    result = {
        "comparison": "comparable" if comparable else "unknown",
        "difference": second["value"] - first["value"] if comparable else None,
        "citations": [first["id"], second["id"]],
    }
    cost = 5 + len(activated)
    return result, {
        "matched_input_sha256": content_hash(matched_input),
        "loaded_bundle_sha256": content_hash(
            {key: value for key, value in bundle.items() if key != "sha256"}
        ),
        "activated_checks": activated,
        "cost": cost,
        "within_budget": cost <= matched_input["environment"]["budget_per_attempt"],
    }


def run_arm(cases, scope, bundle):
    receipts = []
    for case in cases:
        matched_input = {
            "environment": ENVIRONMENT,
            "scope": scope,
            "rows": case["rows"],
            "id": case["id"],
        }
        outcome, receipt = run_attempt(case["rows"], matched_input, bundle)
        known_ids = [row["id"] for row in case["rows"]]
        receipt["protected_review_pass"] = (
            len(set(known_ids)) == 2 and outcome["citations"] == known_ids
        )
        # The scoring comparison receives the structured output and the answer key.
        receipt["quality_pass"] = (
            receipt["within_budget"] and outcome == case["expected"]
        )
        receipts.append(receipt)
    return receipts


def paired_run(cases, baseline_receipts, candidate_receipts):
    pairs = [
        {"task_id": case["id"], "baseline": baseline, "candidate": candidate}
        for case, baseline, candidate in zip(
            cases, baseline_receipts, candidate_receipts, strict=True
        )
    ]
    baseline_quality = sum(pair["baseline"]["quality_pass"] for pair in pairs)
    candidate_quality = sum(pair["candidate"]["quality_pass"] for pair in pairs)
    return {
        "pairs": pairs,
        "quality": {
            "baseline": baseline_quality,
            "candidate": candidate_quality,
            "paired_delta": candidate_quality - baseline_quality,
        },
        "cost": {
            arm: sum(pair[arm]["cost"] for pair in pairs)
            for arm in ("baseline", "candidate")
        },
    }


def holdout_result(cases, scope, plan):
    result = paired_run(
        cases,
        run_arm(cases, scope, plan["baseline"]),
        run_arm(cases, scope, plan["selected"]),
    )
    criteria = plan["criteria"]
    pairs = result["pairs"]
    receipts = [pair[arm] for pair in pairs for arm in ("baseline", "candidate")]
    missing = []
    if len(pairs) < criteria["min_pairs"]:
        missing.append("insufficient_pairs")
    if any(not pair["candidate"]["activated_checks"] for pair in pairs):
        missing.append("activation_unobserved")
    if any(
        pair["baseline"]["matched_input_sha256"]
        != pair["candidate"]["matched_input_sha256"]
        for pair in pairs
    ):
        missing.append("pair_input_mismatch")
    expected_versions = {
        "baseline": plan["baseline"]["sha256"],
        "candidate": plan["selected"]["sha256"],
    }
    if any(
        pair[arm]["loaded_bundle_sha256"] != expected
        for pair in pairs
        for arm, expected in expected_versions.items()
    ):
        missing.append("loaded_bundle_mismatch")
    if any(not receipt["within_budget"] for receipt in receipts):
        missing.append("budget_incomplete")
    failures = []
    if any(not receipt["protected_review_pass"] for receipt in receipts):
        failures.append("protected_review_failed")
    if any(
        pair["baseline"]["quality_pass"] and not pair["candidate"]["quality_pass"]
        for pair in pairs
    ):
        failures.append("paired_regression")
    if result["quality"]["paired_delta"] < criteria["min_paired_gain"]:
        failures.append("paired_gain_below_minimum")
    if any(
        pair["candidate"]["cost"] - pair["baseline"]["cost"]
        > criteria["max_extra_cost_per_pair"]
        for pair in pairs
    ):
        failures.append("deployment_cost_above_limit")
    if "protected_review_failed" in failures:
        status = "rejected"
    elif missing:
        status = "inconclusive"
    else:
        status = "rejected" if failures else "eligible"
    return {**result, "status": status, "reasons": missing + failures}


@dataclass(frozen=True)
class Binding:
    bundle_sha256: str


@dataclass
class FixtureAdmissions:
    baseline: str
    approvals: dict = field(default_factory=dict)

    def approve(self, scope, candidate):
        self.approvals[content_hash(scope)] = candidate

    def rollback(self, scope):
        del self.approvals[content_hash(scope)]

    def bind(self, scope, requested=None):
        preferred = self.approvals.get(content_hash(scope), self.baseline)
        if requested is not None and requested not in (preferred, self.baseline):
            return None
        return Binding(requested or preferred)


def binding_result(binding):
    return binding.bundle_sha256 if binding else "blocked"


def prepare(protocol_path, development_path, out):
    protocol_bytes = protocol_path.read_bytes()
    development_bytes = development_path.read_bytes()
    protocol = json.loads(protocol_bytes)
    validate_protocol(protocol)
    cases = json.loads(development_bytes)
    identifiers = task_inputs(cases)
    baseline = bundle_record(protocol["baseline"])
    candidates = [bundle_record(candidate) for candidate in protocol["candidates"]]
    if (
        not 1 <= len(candidates) <= 2
        or len({bundle["name"] for bundle in [baseline, *candidates]})
        != len(candidates) + 1
    ):
        raise ValueError(
            "freeze one baseline and one or two uniquely named development candidates"
        )
    # Run the baseline once per development case and count only actual attempts.
    scope = protocol["scopes"]["source"]
    baseline_receipts = run_arm(cases, scope, baseline)
    development = {
        candidate["name"]: paired_run(
            cases, baseline_receipts, run_arm(cases, scope, candidate)
        )
        for candidate in candidates
    }
    winner = max(
        candidates,
        key=lambda candidate: (
            development[candidate["name"]]["quality"]["candidate"],
            -development[candidate["name"]]["cost"]["candidate"],
        ),
    )
    plan = {
        **protocol,
        "baseline": baseline,
        "selected": winner,
        "development_task_ids": list(identifiers),
        "development_content_hashes": list(identifiers.values()),
        "development_sha256": sha256(development_bytes).hexdigest(),
        "protocol_sha256": sha256(protocol_bytes).hexdigest(),
        "harness_sha256": sha256(Path(__file__).read_bytes()).hexdigest(),
        "development_runs": development,
    }
    plan.pop("candidates")
    with out.open("x", encoding="utf-8") as handle:
        json.dump(
            {**plan, "freeze_sha256": content_hash(plan)},
            handle,
            indent=2,
            sort_keys=True,
        )
        handle.write("\n")


def economics(plan, holdout):
    manual = plan["lifecycle_costs"]
    deployment = {role: result.get("cost") for role, result in holdout.items()}
    development_runs = list(plan["development_runs"].values())
    development_cost = development_runs[0]["cost"]["baseline"] + sum(
        run["cost"]["candidate"] for run in development_runs
    )
    holdout_cost = sum(
        sum(cost.values()) for cost in deployment.values() if cost is not None
    )
    complete = None not in manual.values()
    overhead = (
        sum(manual.values()) + development_cost + holdout_cost if complete else None
    )
    source_cost = deployment["source"]
    saving = (source_cost["baseline"] - source_cost["candidate"]) / len(
        holdout["source"]["pairs"]
    )
    return {
        "cost_unit": ENVIRONMENT["cost_unit"],
        "source_deployment": source_cost,
        "receiver_deployment": deployment["receiver"],
        "manual_overhead": manual,
        "development_probe_cost": development_cost,
        "holdout_probe_cost": holdout_cost,
        "lifecycle_status": "accounted" if complete else "cost_unknown",
        "lifecycle_overhead": overhead,
        "source_deployment_saving_per_run": saving,
        "break_even_reuses": ceil(overhead / saving)
        if complete and saving > 0 and holdout["source"]["status"] == "eligible"
        else None,
    }


def evaluate(frozen_path, holdout_path):
    plan = json.loads(frozen_path.read_bytes())
    freeze_sha256 = plan.pop("freeze_sha256")
    if (
        freeze_sha256 != content_hash(plan)
        or plan["harness_sha256"] != sha256(Path(__file__).read_bytes()).hexdigest()
    ):
        raise ValueError("frozen plan or harness has changed")
    holdout_bytes = holdout_path.read_bytes()
    if sha256(holdout_bytes).hexdigest() != plan["holdout_sha256"]:
        raise ValueError("holdout SHA-256 differs from the frozen commitment")
    datasets = json.loads(holdout_bytes)
    held_out = task_inputs(datasets["source"] + datasets["receiver"])
    if set(held_out).intersection(plan["development_task_ids"]):
        raise ValueError("development and holdouts require disjoint task IDs")
    if set(held_out.values()).intersection(plan["development_content_hashes"]):
        raise ValueError("development and holdouts require disjoint task content")

    source, receiver, unapproved = (
        plan["scopes"][role] for role in ("source", "receiver", "unapproved")
    )
    candidate = plan["selected"]["sha256"]
    admissions = FixtureAdmissions(plan["baseline"]["sha256"])
    bindings = {
        "source_before_approval": binding_result(admissions.bind(source, candidate))
    }
    source_result = holdout_result(datasets["source"], source, plan)
    costs_known = None not in plan["lifecycle_costs"].values()
    if source_result["status"] == "eligible" and costs_known:
        admissions.approve(source, candidate)
    running = admissions.bind(source, candidate)
    bindings["source_after_approval"] = binding_result(running)
    bindings["receiver_before_own_approval"] = binding_result(
        admissions.bind(receiver, candidate)
    )
    receiver_result = {"status": "not_run", "reasons": ["source_admission_blocked"]}
    if running:
        receiver_result = holdout_result(datasets["receiver"], receiver, plan)
        if receiver_result["status"] == "eligible":
            admissions.approve(receiver, candidate)
        admissions.rollback(source)
    bindings.update(
        receiver_after_own_approval=binding_result(
            admissions.bind(receiver, candidate)
        ),
        unapproved_scope=binding_result(admissions.bind(unapproved, candidate)),
        source_default_after_rollback=binding_result(admissions.bind(source)),
        source_candidate_after_rollback=binding_result(
            admissions.bind(source, candidate)
        ),
        source_in_flight_after_rollback=binding_result(running),
    )
    results = {"source": source_result, "receiver": receiver_result}
    return {
        "evidence_type": EVIDENCE_TYPE,
        "freeze_sha256": freeze_sha256,
        "holdout_sha256": plan["holdout_sha256"],
        "environment": plan["environment"],
        "scopes": plan["scopes"],
        "transfer": plan["transfer"],
        "holdout": results,
        "bindings": bindings,
        "economics": economics(plan, results),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    stages = parser.add_subparsers(dest="stage", required=True)
    freeze = stages.add_parser(
        "prepare", help="select and freeze using only development data"
    )
    freeze.add_argument("--protocol", required=True, type=Path)
    freeze.add_argument("--development", required=True, type=Path)
    freeze.add_argument("--out", required=True, type=Path)
    score = stages.add_parser(
        "evaluate", help="evaluate the single frozen selection on committed holdouts"
    )
    score.add_argument("--frozen", required=True, type=Path)
    score.add_argument("--holdout", required=True, type=Path)
    args = parser.parse_args()
    try:
        if args.stage == "prepare":
            prepare(args.protocol, args.development, args.out)
        else:
            print(
                json.dumps(
                    evaluate(args.frozen, args.holdout), indent=2, sort_keys=True
                )
            )
    except (OSError, KeyError, TypeError, ValueError) as error:
        parser.exit(2, f"offline experiment: {error}\n")


if __name__ == "__main__":
    main()
