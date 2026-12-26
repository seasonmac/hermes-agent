"""Aggregate already corroborated G-D receipts against one frozen comparison configuration."""
import argparse
import json
from pathlib import Path
import re

MODES = ("solo", "review", "peer")


def _pin(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def _not_scored(reason):
    return {"status": reason, "score": None}


def _arm(outcomes, budget, criteria):
    last = None
    previous_sequence, previous_tokens = 0, 0
    for row in outcomes:
        number, tokens = row["sequence"], row["reported_tokens"]
        if type(number) is not int or number <= previous_sequence:
            raise ValueError("receipt sequence must increase within each arm")
        previous_sequence = number
        if row["authorization_error"]:
            return _not_scored("authorization_error")
        if tokens is not None:
            if type(tokens) is not int or tokens < previous_tokens:
                raise ValueError("receipt token total must be cumulative within each arm")
            previous_tokens = tokens
        if not row["completed"] or not row["settled"] or (tokens is not None and tokens > budget):
            continue
        if tokens is None or not row["attributed"]:
            last = _not_scored("cost_unknown")
            continue
        if (not _pin(row["artifact_sha256"]) or len(row["score"]) != len(criteria)
                or any(type(bit) is not bool for bit in row["score"])):
            raise ValueError("expected an artifact digest and one independent decision for each frozen criterion")
        last = dict(status="scored", score=sum(row["score"]), reported_tokens=tokens,
                    receipt_sequence=number, artifact_sha256=row["artifact_sha256"])
    return last or _not_scored("budget_incomplete")


def compare(frozen, arms):
    """Pick the last admissible artifact, preserving missing and over-budget outcomes."""
    configuration, budget, criteria = (frozen[k] for k in ("configuration_sha256", "max_reported_tokens", "criteria"))
    if (not _pin(configuration) or type(budget) is not int or budget <= 0
            or len(criteria) != 8 or any(not isinstance(name, str) or not name.strip() for name in criteria)
            or len(set(criteria)) != 8):
        raise ValueError("freeze an exact configuration, positive common budget and eight criteria")
    if not arms or not arms.keys() <= set(MODES):
        raise ValueError("expected solo, review or peer arms")
    results = {}
    for name in MODES:
        if name not in arms:
            continue
        value = arms[name]
        if configuration != value["configuration_sha256"]:
            raise ValueError("arm differs from frozen configuration")
        results[name] = _arm(value["outcomes"], budget, criteria)
    if results.get("solo", {}).get("score") == len(criteria):
        status = "saturated"
    elif len(results) == len(MODES) and all(row["status"] == "scored" for row in results.values()):
        status = "comparable"
    else:
        status = "inconclusive"
    return dict(status=status, configuration_sha256=configuration, arms=results)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("frozen", type=Path)
    parser.add_argument("corroborated_arms", type=Path)
    args = parser.parse_args()
    print(json.dumps(compare(json.loads(args.frozen.read_bytes()),
                             json.loads(args.corroborated_arms.read_bytes())), indent=2))


if __name__ == "__main__":
    main()
