"""Measure billing evidence coverage for settled, independently exported private window archives."""
from collections import Counter
from hashlib import sha256
import argparse
import json
from pathlib import Path
import sys

# Shared pure ledger logic. Keep the selected archive read-only.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "integration"))
from private_provider_statement import reconcile_statement


def read(path):
    return json.loads(path.read_bytes())


def collect(archive, scorecards, label):
    state = archive / label
    scorecard = read(scorecards / f"{label}-scorecard.json")
    mission = scorecard["mission"]
    report = read(state / f"cold-{mission}.json")
    if report["mission"] != mission or report["controller_failures"] or report["final_group_reply_count"] != 1:
        raise ValueError("expected a settled original window")
    roots = archive / "private-runs"
    receipts = {}
    for root in sorted(roots.glob(mission + "*")):
        if root.name != mission and root.name != mission + ".stop-review":
            continue
        for path in root.rglob("receipts/*.json"):
            if path.is_symlink():
                raise ValueError("linked receipt")
            raw = path.read_bytes()
            checksum = sha256(raw).hexdigest()
            if checksum in receipts:
                raise ValueError("the same native receipt occurred twice")
            receipts[checksum] = json.loads(raw)
    attempts = [a for account in report["ledgers"] for a in account["attempts"]]
    expected = Counter(a["receipt_sha256"] for a in attempts if a["receipt_sha256"])
    if set(expected) != set(receipts) or any(count != 1 for count in expected.values()):
        raise ValueError("raw receipt inventory disagrees with the verified cold export")
    count = tokens = 0
    for attempt in attempts:
        if not attempt["receipt_sha256"]:
            continue
        item = receipts[attempt["receipt_sha256"]]
        usage = item["usage"]
        row_tokens = usage["total_tokens"] if usage is not None else None
        requests = len(item["provider_requests"])
        if requests != attempt["provider_requests"] or row_tokens != attempt["reported_tokens"]:
            raise ValueError("usage summary differs from its original receipt")
        count += requests
        tokens += row_tokens or 0
    if count != scorecard["totals"]["provider_requests"] or tokens != scorecard["totals"]["reported_tokens"]:
        raise ValueError("usage totals differ from the frozen scorecard")
    incomplete = len(expected) != len(attempts)
    coverage = reconcile_statement(list(receipts.values()), None, incomplete=incomplete)
    return (dict(mission=mission, provider_requests=count, reported_tokens=tokens,
                 native_receipts=len(receipts), **coverage), list(receipts.values()), incomplete)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cohort", nargs=2, action="append", type=Path, required=True,
                        metavar=("PRIVATE_ARCHIVE", "FROZEN_SCORECARDS"))
    parser.add_argument("--statement", type=Path)
    args = parser.parse_args()
    windows = [collect(archive, scorecards, label)
               for archive, scorecards in args.cohort for label in ("A", "B")]
    receipts = [receipt for _, group, _ in windows for receipt in group]
    rows = [row for row, _, _ in windows]
    if len({row["mission"] for row in rows}) != len(rows):
        raise ValueError("same Mission supplied twice")
    totals = reconcile_statement(receipts, args.statement,
                                 incomplete=any(incomplete for _, _, incomplete in windows))
    print(json.dumps(dict(windows=rows, combined=dict(
        provider_requests=sum(r["provider_requests"] for r in rows),
        reported_tokens=sum(r["reported_tokens"] for r in rows), **totals)), indent=2))
