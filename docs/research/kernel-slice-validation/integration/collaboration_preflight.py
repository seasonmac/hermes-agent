"""Validate frozen G-D pre-dispatch evidence offline and project the scorer configuration."""

import argparse
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path, PurePosixPath
import re
import stat
from zipfile import BadZipFile, ZipFile

from collaboration_comparison import MODES, _pin


MAX_PACKET = 24 * 1024
MANIFEST = "PACKET-MANIFEST.json"
TURNS = dict(zip(MODES, (2, 3, 4), strict=True))
UNRESOLVED_SELECTORS = {"auto", "default", "latest", "null", "pending", "tbd", "unknown", "unresolved", "unset", "unspecified"}
RECEIPTS = {
    "custody": "hermes-gd-custody-v1",
    "calibration": "hermes-gd-calibration-v1",
    "quote": "hermes-gd-quote-v1",
}


def _digest(raw):
    return sha256(raw).hexdigest()


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON field")
    return result


def _document(raw, schema, label):
    try:
        value = json.loads(raw, object_pairs_hook=_unique)
        _canonical(value)
    except (TypeError, ValueError, RecursionError) as error:
        raise ValueError(f"invalid {label} JSON") from error
    if not isinstance(value, dict) or value.get("schema") != schema:
        raise ValueError(f"missing or invalid {label}")
    return value


def _time(value):
    try:
        instant = datetime.fromisoformat(value)
    except (TypeError, ValueError) as error:
        raise ValueError("expected a UTC timestamp for expiry and evidence") from error
    if instant.utcoffset() != timedelta(0):
        raise ValueError("expected a UTC timestamp for expiry and evidence")
    return instant


def _text(value):
    return isinstance(value, str) and bool(value.strip()) and value == value.strip()


def _resolved_selector(value):
    if not _text(value):
        return False
    suffix = re.split(r"[-:/@\s]", value.casefold())[-1]
    return bool(suffix) and suffix not in UNRESOLVED_SELECTORS


def _amount(value, minimum=1):
    return type(value) is int and value >= minimum


def _leaf(name):
    return isinstance(name, str) and re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", name) is not None


def _verify_archive(preregistration, packet):
    if not 0 < len(packet) <= MAX_PACKET or (len(packet), _digest(packet)) != (
        preregistration.get("execution_packet_bytes"), preregistration.get("execution_packet_sha256"),
    ):
        raise ValueError("execution packet differs from the frozen preregistration or exceeds 24 KiB")
    try:
        with ZipFile(BytesIO(packet)) as archive:
            infos = archive.infolist()
            names = {info.filename for info in infos}
            if (len(names) != len(infos) or not {MANIFEST, "TASK.md"} <= names
                    or not all(_leaf(info.filename) and stat.S_IFMT(info.external_attr >> 16) in (0, stat.S_IFREG)
                               for info in infos)):
                raise ValueError("execution packet requires unique regular files and its manifest")
            size = sum(info.file_size for info in infos)
            if size > MAX_PACKET or size != preregistration.get("execution_payload_bytes"):
                raise ValueError("execution packet uncompressed size differs from the seal")
            raw = archive.read(MANIFEST)
            manifest = _document(raw, "hermes-t1-execution-packet-v1", "execution packet manifest")
            members = manifest.get("members")
            if (_digest(raw) != preregistration.get("execution_manifest_sha256")
                    or manifest.get("case_id") != preregistration.get("case_id")
                    or not isinstance(members, list) or len(members) != preregistration.get("execution_input_count")):
                raise ValueError("execution packet manifest differs from the seal")
            listed = {}
            for row in members:
                if not isinstance(row, dict) or not _leaf(row.get("path")) or row["path"] in listed:
                    raise ValueError("execution packet manifest contains an invalid member")
                listed[row["path"]] = row
            if set(listed) != names - {MANIFEST}:
                raise ValueError("execution packet contains members outside its manifest")
            for name, row in listed.items():
                data = archive.read(name)
                if (len(data), _digest(data)) != (row.get("bytes"), row.get("sha256")):
                    raise ValueError("execution packet member differs from the manifest")
            if listed["TASK.md"]["sha256"] != preregistration.get("task_sha256"):
                raise ValueError("execution packet task differs from the seal")
    except (BadZipFile, RuntimeError, NotImplementedError) as error:
        raise ValueError("invalid execution packet ZIP") from error


def _configuration(frozen, experiment):
    actual = frozen.get("configuration")
    if (not isinstance(actual, dict)
            or not all(_resolved_selector(actual.get(key)) for key in ("harness", "model", "model_version", "reasoning"))
            or not all(_pin(actual.get(key)) for key in ("tools_sha256", "skills_sha256", "permissions_sha256"))
            or actual.get("new_isolated_sessions") is not True):
        raise ValueError("missing resolved common configuration, tool, skill or permission evidence")
    caps = (experiment.get("maximum_inflight_native_attempts"), actual.get("maximum_inflight_native_attempts"))
    if any(type(cap) is not int or cap != 1 for cap in caps):
        raise ValueError("T1 requires a limit of one in-flight native attempt in the preregistration and configuration")
    configuration = _digest(_canonical(actual))
    if frozen.get("configuration_sha256") != configuration:
        raise ValueError("common configuration digest does not match the resolved configuration")
    return configuration


def _arms(frozen, experiment, configuration):
    original = [{"id": arm, "max_business_turns": cap} for arm, cap in TURNS.items()]
    if (experiment.get("arms") != original or type(experiment.get("samples_per_arm")) is not int
            or experiment["samples_per_arm"] != 1):
        raise ValueError("preregistration does not freeze the expected three-arm turn limits")
    arms = frozen.get("arms")
    if not isinstance(arms, dict) or set(arms) != set(MODES) or not all(isinstance(x, dict) for x in arms.values()):
        raise ValueError("all three arms must share one common budget and resolved configuration")
    budget = arms[MODES[0]].get("max_reported_tokens")
    for arm, cap in TURNS.items():
        row = arms[arm]
        if type(row.get("max_business_turns")) is not int or row["max_business_turns"] != cap:
            raise ValueError("arm differs from its frozen turn limit")
        if not _amount(row.get("max_reported_tokens")) or row["max_reported_tokens"] != budget:
            raise ValueError("arms require one positive common budget")
        if row.get("configuration_sha256") != configuration:
            raise ValueError("arm configuration differs from the frozen resolved configuration")
    return budget


def _custody(receipt, preregistration, identity, executor, frozen):
    commitment = preregistration.get("oracle_commitment")
    if (not isinstance(commitment, dict) or not _pin(commitment.get("value"))
            or any(receipt.get(key) != value for key, value in identity.items())
            or receipt.get("case_id") != preregistration.get("case_id")
            or receipt.get("oracle_commitment") != commitment["value"]
            or receipt.get("input_only_isolation_verified") is not True
            or not _time(preregistration.get("frozen_at_utc")) <= _time(receipt.get("accepted_at_utc")) <= frozen):
        raise ValueError("custody receipt does not bind the frozen packet and blind isolation")
    if not all(_text(receipt.get(key)) and receipt[key] != executor for key in ("custodian", "grader")):
        raise ValueError("independent custody and blind grading must be attributable outside execution")


def _approval(spend, quote, frozen, dispatch):
    if (not isinstance(spend, dict) or not all(_text(spend.get(k)) for k in ("approved_by", "approval_ref"))
            or not all(_amount(spend.get(k)) for k in
                       ("amount_minor", "per_arm_cap_minor", "tail_reserve_minor"))
            or not _amount(spend.get("incremental_cost_cap_minor"), 0)
            or spend["incremental_cost_cap_minor"] > spend["per_arm_cap_minor"]):
        raise ValueError("missing or invalid spend approval and tail reservation")
    currency = spend.get("currency")
    if not isinstance(currency, str) or re.fullmatch(r"[A-Z]{3}", currency) is None or quote.get("currency") != currency:
        raise ValueError("quote currency differs from the spend approval")
    if not (_time(quote.get("issued_at_utc")) <= _time(spend.get("approved_at_utc")) <= frozen < dispatch
            <= min(_time(spend.get("expires_at_utc")), _time(quote.get("expires_at_utc")))):
        raise ValueError("quote or spend expiry does not cover the dispatch window")
    if _time(spend.get("tail_until_utc")) <= dispatch:
        raise ValueError("approved tail must extend beyond the dispatch deadline")
    if len(MODES) * spend["per_arm_cap_minor"] + spend["tail_reserve_minor"] > spend["amount_minor"]:
        raise ValueError("approved spend cannot fund all equal arm caps and tail")
    amounts = quote.get("minimum_path_minor")
    if (not isinstance(amounts, dict) or set(amounts) != set(MODES)
            or not all(_amount(value, 0) and value <= spend["per_arm_cap_minor"] for value in amounts.values())):
        raise ValueError("minimum quoted paths and tail exceed approved spend")
    return amounts


def _minimum_paths(calibration, budget, quote):
    plans = calibration.get("minimum_paths")
    if not isinstance(plans, dict) or set(plans) != set(MODES):
        raise ValueError("missing required path calibration for the three arms")
    measured = {}
    for arm, cap in TURNS.items():
        steps = plans[arm]
        if (not isinstance(steps, list) or not 1 <= len(steps) <= cap
                or not all(isinstance(step, dict) for step in steps)):
            raise ValueError("required path does not fit its frozen turn limit")
        actors = [step.get("actor") for step in steps]
        valid = actors == ["lead"] * len(steps) if arm == "solo" else (
            len(steps) >= 3 and actors[0] == actors[-1] == "lead" and "peer" in actors
            and all(actor in ("lead", "peer") for actor in actors)
        )
        if not valid:
            raise ValueError("required path omits its review, revision or peer participation")
        keys = ("estimated_tokens", "reserved_tokens", "provider_requests")
        for step in steps:
            if (not all(_amount(step.get(key)) for key in keys)
                    or step["estimated_tokens"] > step["reserved_tokens"]):
                raise ValueError("required path calibration needs positive requests, estimates and sufficient reservations")
        totals = {key: sum(step[key] for step in steps) for key in keys}
        if totals["reserved_tokens"] > budget:
            raise ValueError("minimum path and reservations exceed the common budget")
        measured[arm] = dict(totals, business_turns=len(steps), quoted_path_minor=quote[arm])
    return measured


def validate(*, preregistration, packet, contract, custody, calibration, quote, expected_contract_sha256, as_of):
    """Check already recorded inputs. Passing only attests structural readiness for operator review."""
    contract_pin = _digest(contract)
    if contract_pin != expected_contract_sha256:
        raise ValueError("recorded dispatch contract digest differs from the supplied contract")
    frozen = _document(contract, "hermes-gd-dispatch-contract-v1", "dispatch contract")
    sealed = _document(preregistration, "hermes-t1-synthetic-holdout-prereg-v1", "preregistration")
    identity = {"preregistration_sha256": _digest(preregistration), "execution_packet_sha256": _digest(packet)}
    for key, value in identity.items():
        if frozen.get(key) != value:
            raise ValueError(f"contract differs from the sealed {key.replace('_', ' ')}")
    if (not _text(sealed.get("case_id")) or frozen.get("case_id") != sealed["case_id"]
            or not _text(frozen.get("executor"))):
        raise ValueError("dispatch contract does not identify the frozen case and executor")
    _verify_archive(sealed, packet)
    criteria, experiment = sealed.get("criteria"), sealed.get("experiment")
    if (not isinstance(criteria, list) or len(criteria) != 8 or not all(_text(name) for name in criteria)
            or len(set(criteria)) != 8 or not isinstance(experiment, dict)):
        raise ValueError("preregistration lacks eight criteria and the comparison plan")
    receipts = {}
    for name, raw in (("custody", custody), ("calibration", calibration), ("quote", quote)):
        if frozen.get(name + "_sha256") != _digest(raw):
            raise ValueError(f"{name} digest differs from the dispatch contract")
        receipts[name] = _document(raw, RECEIPTS[name], name)
    start, end = (_time(frozen.get(key)) for key in ("frozen_at_utc", "dispatch_until_utc"))
    if (not isinstance(as_of, datetime) or as_of.utcoffset() != timedelta(0) or not start <= as_of < end):
        raise ValueError("dispatch expiry or freeze time excludes the observation time")
    configuration = _configuration(frozen, experiment)
    budget = _arms(frozen, experiment, configuration)
    _custody(receipts["custody"], sealed, identity, frozen["executor"], start)
    measured, priced = receipts["calibration"], receipts["quote"]
    if (any(measured.get(key) != value for key, value in {**identity, "configuration_sha256": configuration}.items())
            or not _pin(measured.get("native_calibration_evidence_sha256"))):
        raise ValueError("calibration does not bind the packet and actual common configuration")
    if (measured.get("quote_sha256") != frozen["quote_sha256"] or priced.get("configuration_sha256") != configuration
            or not _pin(priced.get("source_sha256"))):
        raise ValueError("quote does not bind the calibrated common configuration")
    basis = {key: value for key, value in measured.items() if key != "quote_sha256"}
    if priced.get("calibration_basis_sha256") != _digest(_canonical(basis)):
        raise ValueError("quote does not bind the exact calibration basis")
    measured_at = _time(measured.get("measured_at_utc"))
    if not measured_at <= start < end <= _time(measured.get("expires_at_utc")):
        raise ValueError("calibration expiry does not cover the dispatch window")
    if _time(priced.get("issued_at_utc")) < measured_at:
        raise ValueError("quote predates its minimum-path calibration")
    amounts = _approval(frozen.get("spend"), priced, start, end)
    return {
        "status": "validated_for_operator_review", "contract_sha256": contract_pin,
        "scorer_configuration": {"configuration_sha256": configuration, "max_reported_tokens": budget, "criteria": criteria},
        "minimum_paths": _minimum_paths(measured, budget, amounts),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("preregistration", "packet", "contract", *RECEIPTS):
        parser.add_argument(name, type=Path)
    parser.add_argument("--expected-contract-sha256", required=True)
    args = parser.parse_args()
    try:
        with args.packet.open("rb") as source:
            packet = source.read(MAX_PACKET + 1)
        outcome = validate(
            **{name: getattr(args, name).read_bytes() for name in ("preregistration", "contract", *RECEIPTS)},
            packet=packet, expected_contract_sha256=args.expected_contract_sha256, as_of=datetime.now(UTC),
        )
    except (OSError, ValueError) as error:
        parser.error(str(error))
    print(json.dumps(outcome, indent=2))


if __name__ == "__main__":
    main()
