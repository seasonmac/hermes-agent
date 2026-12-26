"""Exercise the offline G-D intake with synthetic evidence and no model or credentials."""

from datetime import UTC, datetime
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from zipfile import ZipFile

import pytest

from collaboration_comparison import MODES, compare
from collaboration_preflight import validate


STAMP = datetime(2026, 11, 24, 12, tzinfo=UTC)
FROZEN = "2026-11-24T11:00:00Z"
DEADLINE = "2026-11-25T12:00:00Z"
EXPIRY = "2026-11-26T12:00:00Z"


def raw(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def pin(data):
    return sha256(data).hexdigest()


@pytest.fixture
def inputs():
    sealed_path = Path(__file__).parents[1] / "project-evidence" / "collaboration-heldout-pilot.json"
    preregistration = json.loads(sealed_path.read_bytes())
    case_id = "offline-synthetic-intake"
    brief = b"Synthetic materials for the intake test.\n"
    manifest = raw({"case_id": case_id, "schema": "hermes-t1-execution-packet-v1", "encoding": "UTF-8 LF",
                    "members": [{"path": "TASK.md", "bytes": len(brief), "sha256": pin(brief)}]}) + b"\n"
    file = BytesIO()
    with ZipFile(file, "w") as bundle:
        bundle.writestr("TASK.md", brief)
        bundle.writestr("PACKET-MANIFEST.json", manifest)
    packet = file.getvalue()
    preregistration.update(case_id=case_id, task_sha256=pin(brief), execution_packet_sha256=pin(packet),
                           execution_packet_bytes=len(packet), execution_payload_bytes=len(brief) + len(manifest),
                           execution_manifest_sha256=pin(manifest), execution_input_count=1)
    preregistration["oracle_commitment"]["value"] = "a" * 64
    common = {"harness": "test-harness", "model": "fixture-model", "model_version": "snapshot-2026-11",
              "reasoning": "fixture-low", "tools_sha256": "b" * 64, "skills_sha256": "c" * 64,
              "permissions_sha256": "d" * 64, "new_isolated_sessions": True,
              "maximum_inflight_native_attempts": 1}
    configuration = pin(raw(common))
    custody = {"schema": "hermes-gd-custody-v1", "case_id": case_id,
               "preregistration_sha256": pin(raw(preregistration)), "execution_packet_sha256": pin(packet),
               "oracle_commitment": "a" * 64, "custodian": "independent-custodian", "grader": "independent-grader",
               "input_only_isolation_verified": True, "accepted_at_utc": FROZEN}
    quote = {"schema": "hermes-gd-quote-v1", "configuration_sha256": configuration, "currency": "USD",
             "source_sha256": "e" * 64, "issued_at_utc": FROZEN, "expires_at_utc": EXPIRY,
             "minimum_path_minor": {"solo": 12, "review": 27, "peer": 38}}
    preparation_paths = {
        "solo": [("lead", 1, 4_000, 5_000)],
        "review": [("lead", 1, 4_000, 5_000), ("peer", 2, 6_000, 8_000), ("lead", 1, 4_500, 5_500)],
        "peer": [("lead", 1, 4_000, 5_000), ("peer", 2, 7_000, 10_000), ("lead", 1, 5_000, 6_000)],
    }
    calibration = {
        "schema": "hermes-gd-calibration-v1", "preregistration_sha256": pin(raw(preregistration)),
        "execution_packet_sha256": pin(packet), "configuration_sha256": configuration,
        "native_calibration_evidence_sha256": "f" * 64, "measured_at_utc": FROZEN, "expires_at_utc": EXPIRY,
        "minimum_paths": {
            arm: [dict(zip(("actor", "provider_requests", "estimated_tokens", "reserved_tokens"), row, strict=True))
                  for row in steps] for arm, steps in preparation_paths.items()
        },
    }
    quote["calibration_basis_sha256"] = pin(raw(calibration))
    calibration["quote_sha256"] = pin(raw(quote))
    contract = {"schema": "hermes-gd-dispatch-contract-v1", "case_id": case_id,
                "preregistration_sha256": pin(raw(preregistration)), "execution_packet_sha256": pin(packet),
                "custody_sha256": pin(raw(custody)), "quote_sha256": pin(raw(quote)),
                "calibration_sha256": pin(raw(calibration)), "configuration": common,
                "configuration_sha256": configuration, "executor": "trial-operator",
                "frozen_at_utc": FROZEN, "dispatch_until_utc": DEADLINE,
                "arms": {arm: {"max_business_turns": limit, "max_reported_tokens": 50_000,
                               "configuration_sha256": configuration}
                         for arm, limit in zip(MODES, (2, 3, 4), strict=True)},
                "spend": {"currency": "USD", "approval_ref": "synthetic-approval-reference",
                          "approved_by": "fixture-approver", "approved_at_utc": FROZEN,
                          "expires_at_utc": EXPIRY, "tail_until_utc": "2026-11-27T12:00:00Z",
                          "amount_minor": 170, "per_arm_cap_minor": 50, "tail_reserve_minor": 20,
                          "incremental_cost_cap_minor": 25}}
    return dict(preregistration=preregistration, packet=packet, custody=custody, quote=quote,
                calibration=calibration, contract=contract)


def audit(bundle, *, as_of=STAMP, expected=None):
    encoded = {name: value if name == "packet" else raw(value) for name, value in bundle.items()}
    return validate(**encoded, expected_contract_sha256=expected or pin(encoded["contract"]), as_of=as_of)


def bind_receipt(bundle, name):
    bundle["contract"][name + "_sha256"] = pin(raw(bundle[name]))
    if name == "quote":
        bundle["calibration"]["quote_sha256"] = bundle["contract"]["quote_sha256"]
        bind_receipt(bundle, "calibration")


def reprice(bundle):
    basis = {key: value for key, value in bundle["calibration"].items() if key != "quote_sha256"}
    bundle["quote"]["calibration_basis_sha256"] = pin(raw(basis))
    bind_receipt(bundle, "quote")


def bind_configuration(bundle):
    configuration = pin(raw(bundle["contract"]["configuration"]))
    for item in (bundle["contract"], bundle["calibration"], bundle["quote"], *bundle["contract"]["arms"].values()):
        item["configuration_sha256"] = configuration
    reprice(bundle)


def test_synthetic_valid_contract_returns_exact_scorer_inputs(inputs):
    result = audit(inputs)
    config = result["scorer_configuration"]
    assert result["status"] == "validated_for_operator_review"
    assert result["contract_sha256"] == pin(raw(inputs["contract"]))
    assert config == {"configuration_sha256": inputs["contract"]["configuration_sha256"],
                      "max_reported_tokens": 50_000, "criteria": inputs["preregistration"]["criteria"]}
    assert result["minimum_paths"]["review"]["provider_requests"] == 4
    assert result["minimum_paths"]["peer"]["reserved_tokens"] == 21_000
    assert compare(config, {"solo": {"configuration_sha256": config["configuration_sha256"],
                                     "outcomes": []}})["status"] == "inconclusive"


def test_preregistration_with_null_dispatch_prerequisites_is_not_a_contract(inputs):
    inputs["contract"] = inputs["preregistration"]
    with pytest.raises(ValueError, match="dispatch contract"):
        audit(inputs)


@pytest.mark.parametrize(("section", "key", "value", "reason"), [
    ("contract", "preregistration_sha256", "0" * 64, "preregistration"),
    ("contract", "custody_sha256", "0" * 64, "custody"),
    ("custody", "grader", "trial-operator", "independent"),
    ("custody", "input_only_isolation_verified", False, "custody"),
    ("custody", "accepted_at_utc", "2026-11-24T11:00:01Z", "custody"),
    ("custody", "oracle_commitment", "0" * 64, "custody"),
    ("calibration", "execution_packet_sha256", "0" * 64, "calibration"),
    ("calibration", "quote_sha256", "0" * 64, "quote"),
    ("quote", "currency", "EUR", "currency"),
    ("quote", "issued_at_utc", "2026-11-24T10:59:59Z", "quote predates"),
    ("quote", "expires_at_utc", "2026-11-24T13:00:00Z", "expiry"),
    ("quote", "minimum_path_minor", {"solo": 12, "review": 27, "peer": 51}, "spend"),
])
def test_cross_linked_evidence_must_agree_even_when_rehashed(inputs, section, key, value, reason):
    inputs[section][key] = value
    if section != "contract":
        bind_receipt(inputs, section)
    with pytest.raises(ValueError, match=reason):
        audit(inputs)


def test_rejects_changed_input_and_untrusted_contract_hash(inputs):
    old_pin = pin(raw(inputs["contract"]))
    inputs["contract"]["executor"] = "someone-else"
    with pytest.raises(ValueError, match="recorded dispatch contract digest"):
        audit(inputs, expected=old_pin)
    inputs["packet"] += b"changed"
    with pytest.raises(ValueError, match="execution packet"):
        audit(inputs)


def test_unchanged_quote_cannot_price_rebound_calibration(inputs):
    inputs["calibration"]["minimum_paths"]["review"][1]["provider_requests"] += 1_000
    bind_receipt(inputs, "calibration")
    with pytest.raises(ValueError, match="quote.*calibration basis"):
        audit(inputs)


@pytest.mark.parametrize(("selector", "placeholder"), [
    ("harness", "auto"), ("model", "latest"), ("model", "provider/model:latest"),
    ("model_version", "unresolved"), ("reasoning", "default"),
])
def test_common_selector_must_be_resolved_even_with_exact_fresh_seals(inputs, selector, placeholder):
    inputs["contract"]["configuration"][selector] = placeholder
    bind_configuration(inputs)
    with pytest.raises(ValueError, match="resolved common configuration"):
        audit(inputs)


@pytest.mark.parametrize("cap", [2, True])
def test_t1_cannot_replace_one_inflight_attempt_in_preregistration_and_actual_roles(inputs, cap):
    inputs["preregistration"]["experiment"]["maximum_inflight_native_attempts"] = cap
    inputs["contract"]["configuration"]["maximum_inflight_native_attempts"] = 1 if cap is True else cap
    preregistration = pin(raw(inputs["preregistration"]))
    for item in (inputs["contract"], inputs["custody"], inputs["calibration"]):
        item["preregistration_sha256"] = preregistration
    bind_receipt(inputs, "custody")
    bind_configuration(inputs)
    with pytest.raises(ValueError, match="one in-flight native attempt"):
        audit(inputs)


@pytest.mark.parametrize(("section", "key", "value", "reason"), [
    ("configuration", "model_version", "changed", "configuration digest"),
    ("configuration", "permissions_sha256", None, "configuration"),
    ("spend", "tail_reserve_minor", 0, "spend"),
    ("spend", "tail_until_utc", "2026-11-25T01:00:00Z", "tail"),
    ("spend", "amount_minor", 90, "spend"),
    ("peer", "max_reported_tokens", 49_000, "common budget"),
    ("peer", "max_business_turns", 5, "frozen turn"),
    ("peer", "configuration_sha256", "0" * 64, "configuration"),
])
def test_same_config_budget_and_tail_are_mandatory(inputs, section, key, value, reason):
    subject = inputs["contract"]
    (subject["arms"][section] if section in MODES else subject[section])[key] = value
    with pytest.raises(ValueError, match=reason):
        audit(inputs)


def test_rejects_shortened_required_path_and_overcommit(inputs):
    paths = inputs["calibration"]["minimum_paths"]
    third = paths["review"].pop()
    reprice(inputs)
    with pytest.raises(ValueError, match="required path"):
        audit(inputs)
    paths["review"].append(third)
    paths["peer"][0]["reserved_tokens"] = 49_000
    reprice(inputs)
    with pytest.raises(ValueError, match="minimum path.*budget"):
        audit(inputs)


def test_approval_funds_equal_full_arms_and_tail_not_only_quoted_minima(inputs):
    assert sum(inputs["quote"]["minimum_path_minor"].values()) + inputs["contract"]["spend"]["tail_reserve_minor"] == 97
    inputs["contract"]["spend"]["amount_minor"] = 100
    with pytest.raises(ValueError, match="equal arm caps and tail"):
        audit(inputs)


def test_cannot_validate_at_dispatch_deadline(inputs):
    with pytest.raises(ValueError, match="expiry"):
        audit(inputs, as_of=datetime(2026, 11, 25, 12, tzinfo=UTC))
