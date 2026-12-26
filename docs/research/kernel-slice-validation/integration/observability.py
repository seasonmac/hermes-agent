"""Audit elapsed O1 windows and linked billing artifacts from an offline archive."""
import argparse
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from itertools import pairwise
import json
from pathlib import Path
import re

from private_provider_statement import reconcile_statement_bytes


GATES = {"72h": 72 * 3600, "7d": 7 * 86400, "30d": 30 * 86400}
DIGEST = re.compile(r"[0-9a-f]{64}")
NODE_READBACK_SCHEMA = "hermes-o1-node-readback-v1"
NODE_SERVICE_STATES = ("healthy", "degraded", "unavailable")
BILLING_EVIDENCE_SCHEMA = "hermes-o1-billing-evidence-v1"
WINDOW_BILLING_SCHEMA = "hermes-o1-window-billing-v1"
BILLING_COVERAGE_SCHEMA = "hermes-o1-billing-coverage-v1"


def _utc(value):
    try:
        parsed = datetime.fromisoformat(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("expected a UTC timestamp") from exc
    if parsed.utcoffset() != timedelta(0):
        raise ValueError("expected a UTC timestamp")
    return parsed.astimezone(UTC)


def _artifact(directory, reference):
    if not isinstance(reference, dict) or not isinstance(reference.get("path"), str):
        raise ValueError("expected archive artifact reference")
    relative = Path(reference["path"])
    target = (directory / relative).resolve()
    if relative.is_absolute() or not target.is_relative_to(directory):
        raise ValueError("artifact is outside the observation archive")
    raw = target.read_bytes()
    if sha256(raw).hexdigest() != reference.get("sha256"):
        raise ValueError("artifact digest mismatch")
    return raw


def _observation_plan(directory, reference, expected, scope, identity):
    if reference is None and expected is None:
        return None
    if (not isinstance(expected, str) or not DIGEST.fullmatch(expected)
            or not isinstance(reference, dict) or reference.get("sha256") != expected):
        raise ValueError("expected observation plan digest does not match the archive reference")
    plan = json.loads(_artifact(directory, reference))
    if (not isinstance(plan, dict) or plan.get("schema") != "hermes-o1-observation-plan-v1"
            or plan.get("scope") != scope
            or any(plan.get(key) != value for key, value in identity.items())):
        raise ValueError("observation plan identity does not match the archived scope")
    nodes, cadence = plan.get("node_identities"), plan.get("maximum_gap_seconds")
    if (not isinstance(nodes, dict) or set(nodes) != set(identity["node_versions"])
            or not all(isinstance(value, str) and DIGEST.fullmatch(value) for value in nodes.values())
            or len(set(nodes.values())) != len(nodes)):
        raise ValueError("observation plan requires distinct identities for all frozen nodes")
    if (not isinstance(cadence, dict) or not cadence or not set(cadence) <= set(GATES)
            or not all(type(gap) is int and gap > 0 for gap in cadence.values())):
        raise ValueError("observation plan requires a frozen checkpoint cadence for each authorized gate")
    if "node_readback_receipts" in plan and plan["node_readback_receipts"] != NODE_READBACK_SCHEMA:
        raise ValueError("unknown node readback schema in the frozen observation plan")
    return plan


def _terminal_disposition(value, gate):
    if isinstance(value, dict) and value.get("gate") == gate:
        if value.get("status") == "completed" and set(value) == {"gate", "status"}:
            return value
        reason = value.get("exit_reason")
        if (value.get("status") == "terminated" and set(value) == {"gate", "status", "exit_reason"}
                and isinstance(reason, str) and reason.strip()):
            return value
    raise ValueError("invalid sealed checkpoint terminal disposition for the observation gate")


def validate_node_readback(raw, *, node, gate, identity, started, ended):
    """Check a trusted producer's archived readback against the frozen tick scope."""
    receipt = json.loads(raw)
    expected = {key: identity[key] for key in ("scope", "mission", "contract_sha256", "controller_sha256",
                                                "observation_plan_sha256")}
    expected.update(schema=NODE_READBACK_SCHEMA, node=node, gate=gate,
                    node_identity_sha256=identity["node_identities"][node], node_version=identity["node_versions"][node])
    if (not isinstance(receipt, dict) or receipt.get("authenticated") is not True
            or receipt.get("service_state") not in NODE_SERVICE_STATES
            or any(receipt.get(key) != value for key, value in expected.items())):
        raise ValueError("node readback identity or authenticated state does not match the frozen observation")
    observed = _utc(receipt.get("observed_at"))
    if not started <= observed <= ended:
        raise ValueError("node readback timestamp is outside the checkpoint capture interval")
    return receipt, observed


def _checkpoint_readbacks(directory, checkpoint, gate, identity, instant, terminal, readbacks):
    started, ended = (_utc(checkpoint.get(key)) for key in ("capture_started_at", "capture_ended_at"))
    bounds, seen = readbacks["bounds"], readbacks["seen"]
    references = checkpoint.get("node_receipts")
    if not bounds[0] <= started <= instant <= ended <= bounds[1]:
        raise ValueError("node readback capture interval is outside the authorized observation interval")
    if readbacks["previous_end"] is not None and started < readbacks["previous_end"]:
        raise ValueError("node readback capture interval overlaps the prior checkpoint")
    if not isinstance(references, dict) or references.keys() != identity["node_versions"].keys():
        raise ValueError("one archived node readback is required for each frozen node")
    times, states = [], []
    for node, reference in references.items():
        raw = _artifact(directory, reference)
        pin = reference["sha256"]
        if pin in seen:
            raise ValueError("node readback was reused in more than one checkpoint")
        receipt, observed = validate_node_readback(raw, node=node, gate=gate, identity=identity,
                                                   started=started, ended=ended)
        times.append(observed)
        states.append(receipt["service_state"])
        seen.add(pin)
    if max(times) != instant:
        raise ValueError("checkpoint timestamp does not match its latest node readback")
    if terminal is not None and terminal["status"] == "completed" and set(states) != {"healthy"}:
        raise ValueError("completed checkpoint requires a healthy node readback from each frozen node")
    readbacks["previous_end"] = ended


def _checkpoints(window, directory, identity, as_of, *, read_terminal, readbacks=None):
    references = window.get("checkpoints")
    if not isinstance(references, list) or not references:
        raise ValueError("each observation window needs at least one sealed checkpoint")
    observed, terminal = [], None
    for index, reference in enumerate(references):
        checkpoint = json.loads(_artifact(directory, reference))
        if any(checkpoint.get(key) != value for key, value in identity.items()):
            raise ValueError("checkpoint identity does not match the frozen observation scope")
        instant = _utc(checkpoint.get("observed_at"))
        if instant > as_of:
            raise ValueError("checkpoint is in the future")
        if observed and instant <= observed[-1]:
            raise ValueError("checkpoint timestamps must strictly increase")
        observed.append(instant)
        if read_terminal and "terminal" in checkpoint:
            if index != len(references) - 1:
                raise ValueError("a sealed terminal disposition must be on the last checkpoint")
            terminal = _terminal_disposition(checkpoint["terminal"], window["gate"])
        if readbacks is not None:
            _checkpoint_readbacks(directory, checkpoint, window["gate"], identity, instant, terminal, readbacks)
    return observed, terminal


def _duration_status(scope, exit_reason, elapsed, largest_gap, limit, gate, prior):
    if scope == "fixture":
        return "fixture"
    if elapsed < GATES[gate]:
        return "below_duration"
    if largest_gap > limit:
        return "checkpoint_gap"
    if exit_reason:
        return "terminated"
    if set(prior) != set(list(GATES)[:list(GATES).index(gate)]):
        return "prior_gate_uncovered"
    return "covered"


def _statement_amounts(amounts):
    if not isinstance(amounts, dict):
        raise ValueError("missing statement amounts by currency")
    for currency, amount in amounts.items():
        if not re.fullmatch(r"[A-Z]{3}", currency) or not isinstance(amount, str):
            raise ValueError("expected a statement amount as a decimal string and a currency code")
        try:
            finite = Decimal(amount).is_finite()
        except InvalidOperation as exc:
            raise ValueError("invalid decimal statement amount") from exc
        if not finite:
            raise ValueError("invalid decimal statement amount")
    return amounts


def _awaiting_billing():
    return {"statement_status": "awaiting_statement", "statement_amounts": None, "paid_amounts": None}


def _payment_evidence(directory, record):
    payment_refs = record.get("payment_evidence", [])
    if not isinstance(payment_refs, list):
        raise ValueError("expected sealed payment evidence references")
    proof_pins = [sha256(_artifact(directory, item)).hexdigest() for item in payment_refs]
    if len(set(proof_pins)) != len(proof_pins):
        raise ValueError("duplicate payment evidence")
    return {
        "artifact_sha256": proof_pins,
        "status": "requires_independent_review" if proof_pins else "requires_independent_payment_proof",
    }


def _billing(directory, window, mission, contract_sha256, started, ended):
    summary = _awaiting_billing()
    reference = window.get("billing")
    if reference is None:
        return summary
    record = json.loads(_artifact(directory, reference))
    if (record.get("mission"), record.get("contract_sha256")) != (mission, contract_sha256):
        raise ValueError("billing report has a different Mission or contract")
    if (_utc(record.get("observed_from")), _utc(record.get("observed_until"))) != (started, ended):
        raise ValueError("billing period does not match the observed window")
    report = record["reconciliation"]
    status = report.get("status")
    if status not in {"reconciled", "partial", "awaiting_statement"}:
        raise ValueError("unknown statement reconciliation status")
    if status == "reconciled":
        counts = [report.get(key) for key in ("identifiable_requests", "matched_requests")]
        if (
            not all(type(value) is int and value >= 0 for value in counts)
            or counts[0] != counts[1]
            or any(report.get(key) != 0 for key in ("unmatched_requests", "unkeyed_requests", "ambiguous_response_ids"))
            or report.get("incomplete_submission_log") is not False
            or not DIGEST.fullmatch(str(report.get("statement_sha256")))
        ):
            raise ValueError("inconsistent reconciled statement")
        summary["statement_amounts"] = _statement_amounts(report.get("amounts"))
    summary["statement_status"] = status
    summary["settlement_evidence"] = _payment_evidence(directory, record)
    return summary


def _verified_response_id(request, started, sent, finished):
    status, response_id = request.get("http_status"), request.get("provider_response_id")
    if (type(status) is not int or not 200 <= status < 300
            or not isinstance(response_id, str) or not response_id or response_id.strip() != response_id):
        return None
    try:
        entered, headers_sent, headers_received = (
            _utc(request.get(key)) for key in ("transport_entered", "headers_sent", "headers_received")
        )
    except ValueError:
        return None
    if started <= entered <= headers_sent <= sent <= headers_received <= finished:
        return response_id
    return None


def _receipt_requests(directory, reference, attempt):
    projection = attempt["native"]
    receipt = json.loads(_artifact(directory, reference))
    scope = [receipt[key] for key in ("mission", "attempt", "binding")]
    session = "hm-" + sha256(json.dumps(scope, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
    fields = ("session_id", "source_sha256", "native_id", "status", "started_at", "finished_at")
    if (scope[:2] != [attempt["mission"], attempt["attempt_id"]]
            or not isinstance(scope[2], str) or not scope[2].strip()
            or receipt["session_id"] != session or receipt["status"] not in {"completed", "failed"}
            or any(receipt[key] != projection[key] for key in fields)):
        raise ValueError("worker receipt identity differs from the original observation")
    requests, provider = receipt["provider_requests"], receipt["provider"]
    if (not isinstance(requests, list) or type(projection["provider_request_count"]) is not int
            or len(requests) != projection["provider_request_count"]
            or not isinstance(provider, str) or not provider or provider.strip() != provider):
        raise ValueError("worker receipt has incomplete provider request evidence")
    started, finished = (_utc(receipt[key]) for key in ("started_at", "finished_at"))
    if started > finished:
        raise ValueError("worker receipt has an invalid time interval")
    for request in requests:
        if request.get("body_sent") is None:
            if "transport_entered" not in request or any(request.get(key) is not None for key in (
                "transport_entered", "headers_sent", "headers_received", "http_status", "provider_response_id",
            )):
                raise ValueError("an entered transport has no verifiable body send time")
            continue
        sent = _utc(request["body_sent"])
        if not started <= sent <= finished:
            raise ValueError("provider send is outside the original worker receipt interval")
        yield (provider, _verified_response_id(request, started, sent, finished)), sent


def _billing_coverage(directory, evidence, plan_pin, as_of):
    reference = evidence["coverage"]
    proof = json.loads(_artifact(directory, reference))
    fields = ("schema", "observation_sha256", "observation_plan_sha256")
    if tuple(proof[key] for key in fields) != (BILLING_COVERAGE_SCHEMA, evidence["observation"]["sha256"], plan_pin):
        raise ValueError("billing coverage does not bind the original observation and plan")
    cutoff, observed, signed = (_utc(proof[key]) for key in ("complete_through", "observed_at", "signed_off_at"))
    if not cutoff <= observed <= signed <= as_of:
        raise ValueError("billing coverage exceeds the observed and signed interval")
    return cutoff, reference["sha256"]


def _billing_inputs(directory, reference, expected, scope, mission, contract, controller, plan_pin, as_of):
    if (not plan_pin or not isinstance(expected, str) or not DIGEST.fullmatch(expected)
            or not isinstance(reference, dict) or reference.get("sha256") != expected):
        raise ValueError("independently retained billing evidence digest required")
    evidence = json.loads(_artifact(directory, reference))
    identity = (BILLING_EVIDENCE_SCHEMA, scope, mission, contract, controller, plan_pin)
    if tuple(evidence[key] for key in ("schema", "scope", "mission", "contract_sha256", "controller_sha256",
                                       "observation_plan_sha256")) != identity:
        raise ValueError("billing evidence is not for this frozen observation plan")
    coverage = _billing_coverage(directory, evidence, plan_pin, as_of)
    report = json.loads(_artifact(directory, evidence["observation"]))
    if (tuple(report[key] for key in ("format", "mission", "contract_sha256"))
            != ("private-mission-observation-v1", mission, contract)
            or report["provider_submission_coverage"] != "complete" or report["runner_active"] is not False):
        raise ValueError("billing requires a complete original cold observation")
    receipts = evidence["receipts"]
    by_pin = {ref["sha256"]: ref for ref in receipts}
    if len(by_pin) != len(receipts) or not report["attempts"]:
        raise ValueError("missing or repeated original worker receipt references")
    requests, seen = [], set()
    for attempt in report["attempts"]:
        child, aid = attempt["mission"], attempt["attempt_id"]
        if ((child, aid) in seen or not isinstance(aid, str) or not aid.strip()
                or not (child == mission or re.fullmatch(re.escape(mission) + r"\.\d+", child))):
            raise ValueError("worker attempts do not belong to one original observation")
        seen.add((child, aid))
        requests.extend(_receipt_requests(directory, by_pin.pop(attempt["native"]["receipt_sha256"]), attempt))
    if by_pin or not isinstance(evidence["windows"], dict) or not evidence["windows"].keys() <= GATES.keys():
        raise ValueError("billing evidence contains unbound artifacts")
    return requests, evidence["windows"], coverage


def _window_amounts(directory, window, row, reference, plan_pin, mission, contract, requests, incomplete):
    if window.get("billing") != reference or reference is None or row["terminal_status"] is None:
        raise ValueError("window statement is not independently bound to this gate")
    record = json.loads(_artifact(directory, reference))
    if (tuple(record[key] for key in ("schema", "gate", "mission", "contract_sha256", "observation_plan_sha256"))
            != (WINDOW_BILLING_SCHEMA, row["gate"], mission, contract, plan_pin)
            or (_utc(record["observed_from"]), _utc(record["observed_until"]))
            != (_utc(row["started_at"]), _utc(row["ended_at"]))):
        raise ValueError("provider statement is not for this frozen window")
    sources = record["provider_statement_evidence"]
    if not isinstance(sources, list) or not sources:
        raise ValueError("missing original supplier statement artifacts")
    source_pins = [sha256(_artifact(directory, item)).hexdigest() for item in sources]
    if len(set(source_pins)) != len(source_pins):
        raise ValueError("repeated original supplier statement artifacts")
    statement = _artifact(directory, record["statement"])
    result = reconcile_statement_bytes(requests, statement, incomplete=incomplete)
    return dict(_awaiting_billing(), statement_status=result["status"], statement_amounts=result["amounts"],
                response_attribution="verified" if result["status"] == "reconciled" else "unresolved",
                statement_sha256=result["statement_sha256"], original_statement_sha256=source_pins,
                matched_requests=result["matched_requests"], identifiable_requests=result["identifiable_requests"],
                settlement_evidence=_payment_evidence(directory, record))


def _assign_billing(requests, rows):
    submissions = {row["gate"]: [] for row in rows}
    bounds = [(row["gate"], _utc(row["started_at"]), _utc(row["ended_at"])) for row in rows]
    known, conflicts = {}, set()
    for key, sent in requests:
        provider, response_id = key
        gate = next((name for name, first, last in bounds if first <= sent < last), None)
        if response_id is not None:
            if key in known:
                conflicts.update((gate, known[key]))
            known[key] = gate
        if gate is not None:
            submissions[gate].append(dict(provider=provider, provider_requests=[
                dict(body_sent=sent.isoformat(), provider_response_id=response_id),
            ]))
    return submissions, conflicts


def _attribute_billing(manifest, directory, rows, plan_pin, expected, as_of):
    mission, contract = manifest["mission"], manifest["contract_sha256"]
    initial = "unverified" if expected is None else "unresolved"
    for row in rows:
        row["billing"] = dict(_awaiting_billing(), response_attribution=initial)
    if expected is None:
        return
    try:
        requests, references, coverage = _billing_inputs(
            directory, manifest.get("billing_evidence"), expected, manifest["scope"],
            mission, contract, manifest["controller_sha256"], plan_pin, as_of,
        )
    except (AttributeError, KeyError, OSError, TypeError, ValueError):
        return
    submissions, conflicts = _assign_billing(requests, rows)
    cutoff, coverage_pin = coverage
    for window, row in zip(manifest["windows"], rows, strict=True):
        gate = row["gate"]
        if _utc(row["ended_at"]) > cutoff:
            continue
        try:
            row["billing"] = _window_amounts(directory, window, row, references.get(gate), plan_pin,
                                             mission, contract, submissions[gate], gate in conflicts)
            row["billing"].update(coverage_sha256=coverage_pin, complete_through=cutoff.isoformat())
        except (AttributeError, KeyError, OSError, TypeError, ValueError):
            continue  # The affected window remains unresolved without obscuring its duration readback.


def audit(manifest, directory, *, as_of, expected_plan_sha256=None, readback_pins=None,
          expected_billing_evidence_sha256=None):
    """Validate an archive; optionally return verified node receipts through an output set."""
    scope = manifest.get("scope")
    mission = manifest.get("mission")
    contract = manifest.get("contract_sha256")
    controller = manifest.get("controller_sha256")
    nodes = manifest.get("node_versions")
    if (
        scope not in {"field", "fixture"}
        or not isinstance(mission, str) or not mission.strip()
        or not DIGEST.fullmatch(str(contract)) or not DIGEST.fullmatch(str(controller))
        or not isinstance(nodes, dict) or len(nodes) < 2
        or not all(key.strip() and isinstance(version, str) and version.strip() for key, version in nodes.items())
    ):
        raise ValueError("incomplete frozen observation scope")
    directory = directory.resolve()
    identity = {"mission": mission, "contract_sha256": contract,
                "controller_sha256": controller, "node_versions": nodes}
    plan = _observation_plan(directory, manifest.get("observation_plan"), expected_plan_sha256, scope, identity)
    checkpoint_identity = identity
    readbacks = None
    if plan is not None:
        frozen_at, approved_until = (_utc(plan.get(key)) for key in ("frozen_at", "authorized_until"))
        if frozen_at > as_of or frozen_at >= approved_until:
            raise ValueError("invalid authorized observation interval")
        checkpoint_identity = dict(identity, scope=scope, node_identities=plan["node_identities"],
                                   observation_plan_sha256=expected_plan_sha256)
        if plan.get("node_readback_receipts") == NODE_READBACK_SCHEMA:
            readbacks = {"bounds": (frozen_at, min(approved_until, as_of)), "seen": set(), "previous_end": None}
    rows, covered, field_eligible = [], [], []
    exact_billing = (scope == "field" and plan is not None
                     or "billing_evidence" in manifest or expected_billing_evidence_sha256 is not None)
    for window in manifest["windows"]:
        gate, limit, reason = window.get("gate"), window.get("max_gap_seconds"), window.get("exit_reason")
        if gate not in GATES or type(limit) is not int or limit <= 0:
            raise ValueError("expected an observation gate and predeclared positive checkpoint interval")
        if reason is not None and (not isinstance(reason, str) or not reason.strip()):
            raise ValueError("expected non-empty reason for early termination")
        if plan is not None and limit != plan["maximum_gap_seconds"].get(gate):
            raise ValueError("window does not match the frozen checkpoint cadence")
        observed, terminal = _checkpoints(window, directory, checkpoint_identity, as_of,
                                          read_terminal=plan is not None, readbacks=readbacks)
        disposition = terminal["status"] if terminal else None
        if disposition == "terminated":
            reason = terminal["exit_reason"]
        started, ended = observed[0], observed[-1]
        if plan is not None and not frozen_at <= started <= ended <= approved_until:
            raise ValueError("observed checkpoints are outside the authorized observation interval")
        if rows and (started < _utc(rows[-1]["ended_at"]) or GATES[gate] <= GATES[rows[-1]["gate"]]):
            raise ValueError("windows must be sequential and advance the gate")
        elapsed = (ended - started).total_seconds()
        largest_gap = max(((later - earlier).total_seconds() for earlier, later in pairwise(observed)), default=0)
        status = _duration_status(scope, reason, elapsed, largest_gap, limit, gate, covered)
        if status == "covered":
            if disposition == "completed" and field_eligible == covered:
                field_eligible.append(gate)
            covered.append(gate)
        rows.append({
            "gate": gate, "started_at": started.isoformat(), "ended_at": ended.isoformat(),
            "required_seconds": GATES[gate], "elapsed_seconds": elapsed, "checkpoint_count": len(observed),
            "max_checkpoint_gap_seconds": largest_gap, "declared_max_gap_seconds": limit,
            "duration_status": status, "terminal_status": disposition, "exit_reason": reason,
            "billing": None if exact_billing else _billing(directory, window, mission, contract, started, ended),
        })
        if readbacks is not None:
            rows[-1]["capture_ended_at"] = readbacks["previous_end"].isoformat()
    if readbacks is not None and readback_pins is not None:
        readback_pins.update(readbacks["seen"])
    if exact_billing:
        _attribute_billing(manifest, directory, rows, expected_plan_sha256, expected_billing_evidence_sha256, as_of)
    return {
        **identity, "scope": scope, "windows": rows,
        "uncovered_duration_gates": [gate for gate in GATES if gate not in covered],
        "observation_plan_sha256": expected_plan_sha256,
        "field_duration_eligible_gates": field_eligible,
        "field_provenance": "not_verified_from_artifact_contents",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--expected-plan-sha256", help="digest recorded by the operator before observation")
    parser.add_argument("--expected-billing-evidence-sha256", help="independently retained billing evidence digest")
    args = parser.parse_args()
    raw = args.manifest.read_bytes()
    result = audit(json.loads(raw), args.manifest.parent, as_of=datetime.now(UTC),
                   expected_plan_sha256=args.expected_plan_sha256,
                   expected_billing_evidence_sha256=args.expected_billing_evidence_sha256)
    print(json.dumps({"manifest_sha256": sha256(raw).hexdigest(), **result}, indent=2))


if __name__ == "__main__":
    main()
