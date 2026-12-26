"""Reconcile an operator-supplied provider statement with attested wire responses."""
import csv
from decimal import Decimal
from hashlib import sha256
import io
import re


def _load_statement(raw):
    reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig"), newline=""))
    columns = ["provider", "provider_response_id", "currency", "amount"]
    if reader.fieldnames != columns:
        raise ValueError("expected statement columns: " + ",".join(columns))
    lines = {}
    for row in reader:
        if set(row) != set(columns) or not all(isinstance(v, str) and v.strip() == v and v for v in row.values()):
            raise ValueError("incomplete provider statement row")
        currency, value = row["currency"], row["amount"]
        if not re.fullmatch("[A-Z]{3}", currency) or not re.fullmatch(r"-?(0|[1-9][0-9]{0,14})(\.[0-9]{1,9})?", value):
            raise ValueError("expected currency code and decimal net amount")
        key = (row["provider"], row["provider_response_id"])
        if key in lines:
            raise ValueError("duplicate response in provider statement")
        lines[key] = (currency, Decimal(value))
    return sha256(raw).hexdigest(), lines


def reconcile_statement(receipts, path, *, incomplete):
    return reconcile_statement_bytes(receipts, path.read_bytes() if path is not None else None, incomplete=incomplete)


def reconcile_statement_bytes(receipts, raw, *, incomplete):
    expected = set()
    ambiguous = set()
    unkeyed = 0
    for receipt in receipts:
        requests = receipt.get("provider_requests")
        if not isinstance(requests, list):
            incomplete = True
            continue
        for request in requests:
            if not request.get("body_sent"):
                continue
            key = receipt.get("provider"), request.get("provider_response_id")
            if not all(isinstance(i, str) and i.strip() for i in key):
                unkeyed += 1
                continue
            if key in expected:
                ambiguous.add(key)
            expected.add(key)
    result = dict(status="awaiting_statement", identifiable_requests=len(expected - ambiguous),
                  ambiguous_response_ids=len(ambiguous), unkeyed_requests=unkeyed,
                  incomplete_submission_log=incomplete, amounts=None)
    if raw is None:
        return result
    pin, lines = _load_statement(raw)
    matched = (expected - ambiguous) & lines.keys()
    totals = {}
    for key in sorted(matched):
        currency, amount = lines[key]
        totals[currency] = totals.get(currency, Decimal(0)) + amount
    subtotal = {currency: format(amount, "f") for currency, amount in sorted(totals.items())}
    complete = not incomplete and not ambiguous and unkeyed == 0 and matched == expected
    result.update(status="reconciled" if complete else "partial", statement_sha256=pin, matched_requests=len(matched),
                  unmatched_requests=len(expected-matched), unrelated_statement_rows=len(lines.keys()-expected),
                  matched_subtotal=subtotal, amounts=subtotal if complete else None)
    return result
