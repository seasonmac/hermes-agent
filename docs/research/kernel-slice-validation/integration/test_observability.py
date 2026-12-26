"""Contracts for a read-only O1 evidence audit."""
from datetime import UTC, datetime, timedelta
from hashlib import sha256
import json

import pytest

from observability import audit


START = datetime(2026, 11, 1, tzinfo=UTC)
AS_OF = datetime(2026, 12, 31, tzinfo=UTC)
CONTRACT = "a" * 64
CONTROLLER = "b" * 64
VERSIONS = {"mac": "release1", "ubuntu": "release1"}
NODES = {"mac": "1" * 64, "ubuntu": "2" * 64}


def sealed(tmp_path, name, value):
    p = tmp_path / name
    p.write_text(json.dumps(value))
    return {"path": name, "sha256": sha256(p.read_bytes()).hexdigest()}


def manifest(tmp, hours, *, gap=24, scope="field", exit_reason=None, gate="72h"):
    checkpoints = []
    for i, hour in enumerate(hours):
        checkpoints.append(sealed(tmp, f"{gate}-checkpoint-{i}.json", {
            "observed_at": (START + timedelta(hours=hour)).isoformat(),
            "mission": "o1-field",
            "contract_sha256": CONTRACT,
            "controller_sha256": CONTROLLER,
            "node_versions": VERSIONS,
        }))
    return {"mission": "o1-field", "scope": scope, "contract_sha256": CONTRACT,
            "node_versions": VERSIONS, "controller_sha256": CONTROLLER,
            "windows": [{"gate": gate, "checkpoints": checkpoints, "max_gap_seconds": gap * 3600,
                         "exit_reason": exit_reason}]}


def freeze_plan(tmp, data, *, frozen=START, authorized_until=AS_OF, readbacks=False):
    plan = {key: data[key] for key in ("mission", "scope", "contract_sha256", "controller_sha256", "node_versions")}
    plan.update(schema="hermes-o1-observation-plan-v1", node_identities=NODES,
                frozen_at=frozen.isoformat(), authorized_until=authorized_until.isoformat(),
                maximum_gap_seconds={row["gate"]: row["max_gap_seconds"] for row in data["windows"]})
    if readbacks:
        plan["node_readback_receipts"] = "hermes-o1-node-readback-v1"
    reference = sealed(tmp, "observation-plan.json", plan)
    data["observation_plan"] = reference
    pin = reference["sha256"]
    for window in data["windows"]:
        for index, sample in enumerate(window["checkpoints"]):
            value = json.loads((tmp / sample["path"]).read_bytes())
            value.update(scope=data["scope"], node_identities=NODES, observation_plan_sha256=pin)
            if readbacks:
                value.update(capture_started_at=value["observed_at"], capture_ended_at=value["observed_at"])
                value["node_receipts"] = {
                    node: sealed(tmp, f"{window['gate']}-{index}-{node}.json", {
                        "schema": plan["node_readback_receipts"], "node": node, "authenticated": True,
                        "node_identity_sha256": NODES[node], "node_version": VERSIONS[node],
                        "gate": window["gate"], "mission": data["mission"], "contract_sha256": CONTRACT,
                        "controller_sha256": CONTROLLER, "observation_plan_sha256": pin,
                        "scope": data["scope"], "observed_at": value["observed_at"], "service_state": "healthy",
                    }) for node in NODES
                }
            if index == len(window["checkpoints"]) - 1:
                value["terminal"] = {"gate": window["gate"], "status": "completed"}
                if reason := window.get("exit_reason"):
                    value["terminal"].update(status="terminated", exit_reason=reason)
            window["checkpoints"][index] = sealed(tmp, sample["path"], value)
    return pin


@pytest.mark.parametrize("damage", [None, "missing", "body", "node", "clock", "degraded", "overlapping_tick"])
def test_bound_readbacks_verify_both_original_receipts_when_reopened(tmp_path, damage):
    data = manifest(tmp_path, [0, 24, 48, 72])
    pin = freeze_plan(tmp_path, data, readbacks=True)
    samples = data["windows"][0]["checkpoints"]
    sample = json.loads((tmp_path / samples[-1]["path"]).read_bytes())
    ref = sample["node_receipts"]["ubuntu"]
    receipt_path = tmp_path / ref["path"]
    receipt = json.loads(receipt_path.read_bytes())
    if damage == "missing":
        del sample["node_receipts"]["ubuntu"]
    elif damage == "body":
        receipt_path.write_text("{}")
    elif damage == "overlapping_tick":
        sample["capture_started_at"] = (START + timedelta(hours=47)).isoformat()
    elif damage is not None:
        field, value = {
            "node": ("node_identity_sha256", "0" * 64),
            "clock": ("observed_at", (START + timedelta(hours=71)).isoformat()),
            "degraded": ("service_state", "degraded"),
        }[damage]
        receipt[field] = value
        sample["node_receipts"]["ubuntu"] = sealed(tmp_path, ref["path"], receipt)
    samples[-1] = sealed(tmp_path, samples[-1]["path"], sample)
    if damage is not None:
        with pytest.raises(ValueError, match="node readback|digest mismatch"):
            audit(data, tmp_path, as_of=AS_OF, expected_plan_sha256=pin)
    else:
        result = audit(data, tmp_path, as_of=AS_OF, expected_plan_sha256=pin)
        assert result["field_duration_eligible_gates"] == ["72h"]
        assert result["field_provenance"] == "not_verified_from_artifact_contents"


def test_elapsed_history_without_a_frozen_plan_has_no_field_duration_eligibility(tmp_path):
    result = audit(manifest(tmp_path, [0, 24, 48, 72]), tmp_path, as_of=AS_OF)
    assert result["windows"][0]["duration_status"] == "covered"
    assert result["field_duration_eligible_gates"] == []


@pytest.mark.parametrize("scope", ["field", "fixture"])
def test_frozen_observation_plan_proves_only_eligible_field_duration(tmp_path, scope):
    data = manifest(tmp_path, [0, 24, 48, 72], scope=scope)
    pin = freeze_plan(tmp_path, data)
    result = audit(data, tmp_path, as_of=AS_OF, expected_plan_sha256=pin)
    assert result["observation_plan_sha256"] == pin
    assert result["field_duration_eligible_gates"] == (["72h"] if scope == "field" else [])
    assert result["windows"][0]["terminal_status"] == "completed"
    assert result["field_provenance"] == "not_verified_from_artifact_contents"


def test_removing_manifest_exit_reason_does_not_hide_sealed_termination(tmp_path):
    data = manifest(tmp_path, [0, 24, 48, 72], exit_reason="operator stop")
    pin = freeze_plan(tmp_path, data)
    assert audit(data, tmp_path, as_of=AS_OF, expected_plan_sha256=pin)["field_duration_eligible_gates"] == []
    del data["windows"][0]["exit_reason"]
    result = audit(data, tmp_path, as_of=AS_OF, expected_plan_sha256=pin)
    assert result["field_duration_eligible_gates"] == []
    assert result["windows"][0]["duration_status"] == "terminated"
    assert result["windows"][0]["terminal_status"] == "terminated"
    assert result["windows"][0]["exit_reason"] == "operator stop"


def test_missing_sealed_final_checkpoint_disposition_blocks_current_and_later_field_gates(tmp_path):
    data = manifest(tmp_path, [0, 24, 48, 72])
    data["windows"] += manifest(tmp_path, range(72, 241, 24), gate="7d")["windows"]
    pin = freeze_plan(tmp_path, data)
    first = data["windows"][0]["checkpoints"]
    last = first[-1]
    value = json.loads((tmp_path / last["path"]).read_bytes())
    del value["terminal"]
    first[-1] = sealed(tmp_path, last["path"], value)
    result = audit(data, tmp_path, as_of=AS_OF, expected_plan_sha256=pin)
    assert [row["duration_status"] for row in result["windows"]] == ["covered", "covered"]
    assert result["field_duration_eligible_gates"] == []


def test_three_ordered_windows_require_each_actual_elapsed_coverage(tmp_path):
    data = manifest(tmp_path, range(0, 73, 24))
    for gate, start, end in (("7d", 72, 240), ("30d", 240, 960)):
        data["windows"] += manifest(tmp_path, range(start, end + 1, 24), gate=gate)["windows"]
    pin = freeze_plan(tmp_path, data)
    result = audit(data, tmp_path, as_of=AS_OF, expected_plan_sha256=pin)
    assert result["field_duration_eligible_gates"] == ["72h", "7d", "30d"]
    assert sum(row["elapsed_seconds"] for row in result["windows"]) == 40 * 86400
    data["windows"][1]["checkpoints"].pop(1)
    result = audit(data, tmp_path, as_of=AS_OF, expected_plan_sha256=pin)
    assert result["field_duration_eligible_gates"] == ["72h"]
    assert [row["duration_status"] for row in result["windows"]] == ["covered", "checkpoint_gap", "prior_gate_uncovered"]


def test_late_increase_of_declared_gap_cannot_rescue_a_field_window(tmp_path):
    data = manifest(tmp_path, [0, 48, 72])
    pin = freeze_plan(tmp_path, data)
    result = audit(data, tmp_path, as_of=AS_OF, expected_plan_sha256=pin)
    assert result["windows"][0]["duration_status"] == "checkpoint_gap"
    assert result["field_duration_eligible_gates"] == []
    data["windows"][0]["max_gap_seconds"] = 48 * 3600
    with pytest.raises(ValueError, match="frozen checkpoint cadence"):
        audit(data, tmp_path, as_of=AS_OF, expected_plan_sha256=pin)


def test_matching_release_cannot_hide_a_different_observed_node(tmp_path):
    data = manifest(tmp_path, [0, 24, 48, 72])
    pin = freeze_plan(tmp_path, data)
    ref = data["windows"][0]["checkpoints"][2]
    value = json.loads((tmp_path / ref["path"]).read_bytes())
    value["node_identities"]["ubuntu"] = "3" * 64
    data["windows"][0]["checkpoints"][2] = sealed(tmp_path, ref["path"], value)
    with pytest.raises(ValueError, match="checkpoint identity"):
        audit(data, tmp_path, as_of=AS_OF, expected_plan_sha256=pin)


def test_resealed_plan_cannot_replace_external_pre_observation_pin(tmp_path):
    data = manifest(tmp_path, [0, 24, 48, 72])
    pin = freeze_plan(tmp_path, data)
    freeze_plan(tmp_path, data, authorized_until=AS_OF + timedelta(days=7))
    with pytest.raises(ValueError, match="expected observation plan digest"):
        audit(data, tmp_path, as_of=AS_OF, expected_plan_sha256=pin)
    with pytest.raises(ValueError, match="expected observation plan digest"):
        audit(data, tmp_path, as_of=AS_OF)


@pytest.mark.parametrize("bound", ["before_freeze", "after_authorization"])
def test_actual_samples_must_fit_authorized_plan_times(tmp_path, bound):
    data = manifest(tmp_path, [0, 24, 48, 72])
    if bound == "before_freeze":
        pin = freeze_plan(tmp_path, data, frozen=START + timedelta(seconds=1))
    else:
        pin = freeze_plan(tmp_path, data, authorized_until=START + timedelta(hours=71))
    with pytest.raises(ValueError, match="authorized observation interval"):
        audit(data, tmp_path, as_of=AS_OF, expected_plan_sha256=pin)


@pytest.mark.parametrize(
    ("hours", "scope", "reason", "expected"),
    [([0, 24, 48, 72], "field", None, "covered"),
     ([0, 72], "field", None, "checkpoint_gap"),
     ([0, 24, 48], "field", "operator stop", "below_duration"),
     ([0, 24, 48, 72], "fixture", None, "fixture")],
)
def test_duration_uses_checkpoint_coverage_and_distinguishes_fixture(tmp_path, hours, scope, reason, expected):
    result = audit(manifest(tmp_path, hours, scope=scope, exit_reason=reason), tmp_path, as_of=AS_OF)
    window = result["windows"][0]
    assert window["duration_status"] == expected
    assert window["elapsed_seconds"] == hours[-1] * 3600
    assert window["billing"]["paid_amounts"] is None


def test_rejects_tampered_identity_and_future_checkpoint(tmp_path):
    data = manifest(tmp_path, [0, 72])
    with pytest.raises(ValueError, match="future"):
        audit(data, tmp_path, as_of=START + timedelta(hours=48))
    data["node_versions"] = {"mac": "release2", "ubuntu": "release1"}
    with pytest.raises(ValueError, match="identity"):
        audit(data, tmp_path, as_of=AS_OF)
    p = tmp_path / data["windows"][0]["checkpoints"][0]["path"]
    p.write_bytes(p.read_bytes() + b" ")
    with pytest.raises(ValueError, match="digest"):
        audit(data, tmp_path, as_of=AS_OF)


def test_duration_requires_earlier_gate_coverage(tmp_path):
    data = manifest(tmp_path, range(0, 169, 24))
    data["windows"][0]["gate"] = "7d"
    result = audit(data, tmp_path, as_of=AS_OF)
    assert result["windows"][0]["duration_status"] == "prior_gate_uncovered"


def reported_billing(tmp_path, data):
    return sealed(tmp_path, "billing.json", {
        "mission": data["mission"], "contract_sha256": CONTRACT,
        "observed_from": START.isoformat(), "observed_until": (START + timedelta(hours=72)).isoformat(),
        "reconciliation": {
            "status": "reconciled", "identifiable_requests": 2, "matched_requests": 2, "unmatched_requests": 0,
            "ambiguous_response_ids": 0, "unkeyed_requests": 0, "incomplete_submission_log": False,
            "statement_sha256": "c" * 64, "amounts": {"USD": "0.03"},
        },
    })


def test_statement_match_does_not_infer_paid_amount(tmp_path):
    data = manifest(tmp_path, [0, 24, 48, 72])
    data["windows"][0]["billing"] = reported_billing(tmp_path, data)
    result = audit(data, tmp_path, as_of=AS_OF)["windows"][0]["billing"]
    assert result["statement_status"] == "reconciled"
    assert result["statement_amounts"] == {"USD": "0.03"}
    assert result["paid_amounts"] is None
    assert "response_attribution" not in result


def test_frozen_field_plan_cannot_use_reported_billing_without_original_evidence(tmp_path):
    data = manifest(tmp_path, [0, 24, 48, 72])
    plan = freeze_plan(tmp_path, data, readbacks=True)
    data["windows"][0]["billing"] = reported_billing(tmp_path, data)
    result = audit(data, tmp_path, as_of=AS_OF, expected_plan_sha256=plan)
    assert result["field_duration_eligible_gates"] == ["72h"]
    billing = result["windows"][0]["billing"]
    assert billing["response_attribution"] == "unverified"
    assert billing["statement_amounts"] is None
    assert billing["paid_amounts"] is None


def test_same_statement_with_wrong_period_is_a_conflict(tmp_path):
    data = manifest(tmp_path, [0, 24, 48, 72])
    window = data["windows"][0]
    window["billing"] = sealed(tmp_path, "billing.json", {
        "mission": data["mission"], "contract_sha256": CONTRACT,
        "observed_from": START.isoformat(), "observed_until": (START + timedelta(hours=48)).isoformat(),
        "reconciliation": {"status": "awaiting_statement", "amounts": None},
    })
    with pytest.raises(ValueError, match="billing period"):
        audit(data, tmp_path, as_of=AS_OF)


def test_rejects_escaping_checkpoint_path(tmp_path):
    data = manifest(tmp_path, [0, 24, 48, 72])
    outside = tmp_path.parent / "unrelated.json"
    outside.write_text("{}")
    data["windows"][0]["checkpoints"][0] = {
        "path": "../unrelated.json", "sha256": sha256(outside.read_bytes()).hexdigest(),
    }
    with pytest.raises(ValueError, match="archive"):
        audit(data, tmp_path, as_of=AS_OF)



def test_payment_artifact_is_pinned_for_review_without_inferring_paid_amount(tmp_path):
    data = manifest(tmp_path, [0, 24, 48, 72])
    doc = sealed(tmp_path, "private-payment.json", {"invoice": "sample"})
    data["windows"][0]["billing"] = sealed(tmp_path, "billing.json", {
        "mission": data["mission"], "contract_sha256": CONTRACT,
        "observed_from": START.isoformat(), "observed_until": (START + timedelta(hours=72)).isoformat(),
        "reconciliation": {"status": "awaiting_statement", "amounts": None},
        "payment_evidence": [doc],
    })
    report = audit(data, tmp_path, as_of=AS_OF)["windows"][0]["billing"]
    assert report["settlement_evidence"] == {
        "status": "requires_independent_review", "artifact_sha256": [doc["sha256"]],
    }
    assert report["paid_amounts"] is None
    (tmp_path / "private-payment.json").write_text("{}")
    with pytest.raises(ValueError, match="digest"):
        audit(data, tmp_path, as_of=AS_OF)


def billable_window_archive(tmp, damage=None):
    data = manifest(tmp, [0, 24, 48, 72], scope="fixture")
    data["windows"] += manifest(tmp, range(72, 241, 24), scope="fixture", gate="7d")["windows"]
    plan = freeze_plan(tmp, data)
    payment = sealed(tmp, "payment.json", {"fixture_payment": "for independent review"})
    source = sealed(tmp, "supplier-export.json", {"fixture_export": "original supplier bytes"})
    statement_path = tmp / "statement.csv"
    statement_path.write_text(
        "provider,provider_response_id,currency,amount\n"
        "provider-a,shared-id,USD,0.0051\nprovider-b,shared-id,CNY,0.0167\n"
        "provider-a,outside-period,USD,99\n"
    )
    statement = {"path": statement_path.name, "sha256": sha256(statement_path.read_bytes()).hexdigest()}
    attempts, receipts = [], []
    sends = [(1, "provider-a"), (72, "provider-b")]
    if damage == "early_cold_observation":
        sends.pop()
    for hour, provider in sends:
        attempt, binding = f"attempt-{hour}", "node-bound-fixture"
        session = "hm-" + sha256(json.dumps([data["mission"], attempt, binding], separators=(",", ":")).encode()).hexdigest()
        sent = START + timedelta(hours=hour)
        request = {
            "round": 1,
            "transport_entered": (sent - timedelta(milliseconds=300)).isoformat(),
            "headers_sent": (sent - timedelta(milliseconds=100)).isoformat(),
            "body_sent": sent.isoformat(),
            "headers_received": (sent + timedelta(milliseconds=400)).isoformat(),
            "http_status": 200,
            "provider_response_id": "shared-id",
        }
        if hour == 72:
            missing = {"missing_id": "provider_response_id", "incomplete_wire": "body_sent",
                       "no_transport_entered": "transport_entered", "no_headers_sent": "headers_sent",
                       "no_headers_received": "headers_received", "no_http_status": "http_status"}
            if damage in missing:
                del request[missing[damage]]
            elif damage == "sent_headers_after_body":
                request["headers_sent"] = (sent + timedelta(milliseconds=100)).isoformat()
            elif damage == "received_headers_before_body":
                request["headers_received"] = (sent - timedelta(milliseconds=50)).isoformat()
            elif damage == "non_success_http_status":
                request["http_status"] = 503
            elif damage == "malformed_body_time":
                request["body_sent"] = sent.replace(tzinfo=None).isoformat()
        receipt = {
            "mission": data["mission"], "attempt": attempt, "binding": binding, "session_id": session,
            "provider": "provider-a" if damage == "reused_response" else provider,
            "source_sha256": "d" * 64, "status": "completed", "native_id": f"turn-{hour}",
            "started_at": (sent - timedelta(seconds=1)).isoformat(),
            "finished_at": (sent + timedelta(seconds=1)).isoformat(), "provider_requests": [request],
        }
        ref = sealed(tmp, f"worker-{hour}.json", receipt)
        receipts.append(ref)
        attempts.append({"mission": data["mission"], "attempt_id": attempt, "native": {
            **{key: receipt[key] for key in ("session_id", "source_sha256", "native_id", "status", "started_at", "finished_at")},
            "receipt_sha256": ref["sha256"], "provider_request_count": 1,
        }})
    observation = sealed(tmp, "mission-observation.json", {
        "format": "private-mission-observation-v1", "mission": data["mission"], "contract_sha256": CONTRACT,
        "provider_submission_coverage": "complete", "runner_active": False, "attempts": attempts,
    })
    complete_through = START + timedelta(hours=72 if damage == "early_cold_observation" else 240)
    observed_at = complete_through + timedelta(minutes=5)
    signoff = observed_at + timedelta(minutes=5)
    coverage = sealed(tmp, "billing-coverage.json", {
        "schema": "hermes-o1-billing-coverage-v1", "observation_plan_sha256": plan,
        "observation_sha256": "e" * 64 if damage == "wrong_coverage_observation" else observation["sha256"],
        "complete_through": complete_through.isoformat(),
        "observed_at": (complete_through - timedelta(seconds=1) if damage == "coverage_past_observation"
                        else observed_at).isoformat(),
        "signed_off_at": (AS_OF + timedelta(seconds=1) if damage == "future_coverage_signoff" else signoff).isoformat(),
    })
    billing_windows = {}
    for window, (first, last) in zip(data["windows"], ((0, 72), (72, 240)), strict=True):
        gate = window["gate"]
        window["billing"] = sealed(tmp, f"{gate}-billing.json", {
            "schema": "hermes-o1-window-billing-v1", "gate": gate,
            "mission": data["mission"], "contract_sha256": CONTRACT, "observation_plan_sha256": plan,
            "observed_from": (START + timedelta(hours=first)).isoformat(),
            "observed_until": (START + timedelta(hours=last)).isoformat(),
            "statement": statement, "provider_statement_evidence": [source], "payment_evidence": [payment],
        })
        billing_windows[gate] = window["billing"]
    data["billing_evidence"] = sealed(tmp, "billing-evidence.json", {
        "schema": "hermes-o1-billing-evidence-v1", "scope": data["scope"], "mission": data["mission"],
        "contract_sha256": CONTRACT, "controller_sha256": CONTROLLER, "observation_plan_sha256": plan,
        "observation": observation, "coverage": coverage, "receipts": receipts, "windows": billing_windows,
    })
    if damage == "changed_csv":
        statement_path.write_text("provider,provider_response_id,currency,amount\nprovider-a,shared-id,USD,9\n")
    elif damage == "missing_receipt":
        (tmp / receipts[1]["path"]).unlink()
    elif damage == "missing_original_statement":
        (tmp / source["path"]).unlink()
    elif damage == "missing_coverage_proof":
        (tmp / coverage["path"]).unlink()
    elif damage == "open_window":
        last = data["windows"][-1]["checkpoints"][-1]
        checkpoint = json.loads((tmp / last["path"]).read_bytes())
        del checkpoint["terminal"]
        data["windows"][-1]["checkpoints"][-1] = sealed(tmp, last["path"], checkpoint)
    return data, plan, data["billing_evidence"]["sha256"]


def test_window_billing_reports_without_an_independent_pin_remain_unverified(tmp_path):
    data, plan, _ = billable_window_archive(tmp_path)
    result = audit(data, tmp_path, as_of=AS_OF, expected_plan_sha256=plan)
    assert [row["billing"]["response_attribution"] for row in result["windows"]] == ["unverified", "unverified"]
    assert all(row["billing"]["statement_amounts"] is None for row in result["windows"])


def test_exact_billing_statement_is_recomputed_for_each_half_open_window(tmp_path):
    data, plan, billing = billable_window_archive(tmp_path)
    result = audit(data, tmp_path, as_of=AS_OF, expected_plan_sha256=plan, expected_billing_evidence_sha256=billing)
    assert result["field_duration_eligible_gates"] == []
    first, second = [row["billing"] for row in result["windows"]]
    assert first["statement_amounts"] == {"USD": "0.0051"}
    assert second["statement_amounts"] == {"CNY": "0.0167"}
    for row in (first, second):
        assert row["statement_status"] == "reconciled"
        assert row["response_attribution"] == "verified"
        assert row["paid_amounts"] is None
        assert row["settlement_evidence"]["status"] == "requires_independent_review"
        assert "shared-id" not in json.dumps(row)


@pytest.mark.parametrize(("damage", "unresolved"), [
    ("reused_response", {"72h", "7d"}), ("missing_id", {"7d"}), ("incomplete_wire", {"72h", "7d"}),
    ("changed_csv", {"72h", "7d"}), ("missing_receipt", {"72h", "7d"}),
    ("missing_original_statement", {"72h", "7d"}), ("wrong_operator_pin", {"72h", "7d"}), ("open_window", {"7d"}),
])
def test_incomplete_or_conflicting_evidence_cannot_settle_window_billing(tmp_path, damage, unresolved):
    data, plan, billing = billable_window_archive(tmp_path, damage)
    result = audit(data, tmp_path, as_of=AS_OF, expected_plan_sha256=plan,
                   expected_billing_evidence_sha256="f" * 64 if damage == "wrong_operator_pin" else billing)
    assert {row["gate"] for row in result["windows"] if row["billing"]["response_attribution"] != "verified"} == unresolved
    for row in result["windows"]:
        assert row["billing"]["paid_amounts"] is None
        if row["gate"] in unresolved:
            assert row["billing"]["statement_amounts"] is None


@pytest.mark.parametrize("damage", [
    "no_transport_entered", "no_headers_sent", "no_headers_received", "no_http_status",
    "sent_headers_after_body", "received_headers_before_body", "non_success_http_status", "malformed_body_time",
])
def test_window_billing_requires_the_original_successful_http_trace(tmp_path, damage):
    data, plan, billing = billable_window_archive(tmp_path, damage)
    result = audit(data, tmp_path, as_of=AS_OF, expected_plan_sha256=plan, expected_billing_evidence_sha256=billing)
    first, second = [row["billing"] for row in result["windows"]]
    assert second["response_attribution"] == "unresolved"
    assert second["statement_amounts"] is None
    if damage == "malformed_body_time":
        assert first["response_attribution"] == "unresolved"
        assert first["statement_amounts"] is None
    else:
        assert first["response_attribution"] == "verified"
        assert first["statement_amounts"] == {"USD": "0.0051"}


@pytest.mark.parametrize(("damage", "first_verified"), [
    ("early_cold_observation", True), ("wrong_coverage_observation", False),
    ("coverage_past_observation", False), ("future_coverage_signoff", False), ("missing_coverage_proof", False),
])
def test_window_billing_requires_independently_bound_coverage_through_its_end(tmp_path, damage, first_verified):
    data, plan, billing = billable_window_archive(tmp_path, damage)
    result = audit(data, tmp_path, as_of=AS_OF, expected_plan_sha256=plan, expected_billing_evidence_sha256=billing)
    first, second = [row["billing"] for row in result["windows"]]
    assert first["statement_amounts"] == ({"USD": "0.0051"} if first_verified else None)
    assert second["response_attribution"] == "unresolved"
    assert second["statement_amounts"] is None
