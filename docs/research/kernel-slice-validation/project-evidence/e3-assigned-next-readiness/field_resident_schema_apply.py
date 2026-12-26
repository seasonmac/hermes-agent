"""Apply one separately approved v5 gate-table change under the resident switch lock."""

from contextlib import ExitStack, closing
from hashlib import sha256
import json
import os
import re
import sqlite3
from time import time_ns

from activate_controller import _file, _record
from field_cutover_history import LedgerSnapshot
from field_legacy_cutover_guard import _ledger_pin
from field_legacy_reconciliation import _snapshot
from field_resident_cutover import _Cutover, _plan, _read
from field_resident_schema import _schema_gate
from prepare_activation import _plain


_CREATE_SHA256 = "1c8c8bd9c034a0522f7680f99fcc3b589027fa4202254d06753a405b3357ee87"


def _authorized(cutover_plan, rehearsal, approval):
    grant = json.loads(_read(approval))
    if (grant != {"operation": "prepare_e3_resident_schema", "approved": True,
                  "cutover_plan_sha256": cutover_plan[1], "rehearsal_sha256": rehearsal[1]}
            or grant["approved"] is not True):
        raise ValueError("no independent approval for the exact resident schema preparation")
    proof = json.loads(_read(rehearsal))
    statements = proof["executed_sql"]
    before, after = proof["ledger_before_sha256"], proof["ledger_after_sha256"]
    if (proof["status"] != "prepared_clone" or type(proof["schema_version"]) is not int or proof["schema_version"] != 5
            or type(proof["field_rows"]) is not int or proof["field_rows"] != 0
            or not isinstance(statements, list) or len(statements) != 1 or not isinstance(statements[0], str)
            or sha256(statements[0].encode()).hexdigest() != _CREATE_SHA256
            or not all(isinstance(pin, str) and re.fullmatch(r"[0-9a-f]{64}", pin) for pin in (before, after))
            or before == after or proof["ledger_without_gate_sha256"] != before
            or proof["predecessor_before_sha256"] != before
            or proof["predecessor_after_sha256"] != after or proof["candidate_after_sha256"] != after):
        raise ValueError("approved rehearsal differs from the exact compatible v5 schema delta")
    return proof


def _retained(path, expected):
    if not os.path.lexists(path):
        return False
    _plain(path, private=True)
    if json.loads(path.read_bytes()) != expected:
        raise ValueError("retained schema attempt differs from the approved operation")
    return True


def _check_broker(switch, predecessor):
    if switch.supervisor.read(switch.service) != list(predecessor.command) or switch.live.read_bytes() != predecessor.plist:
        raise RuntimeError("registered predecessor changed during schema preparation")
    switch.store.check()


def _observed_pin(snapshot, *, require_gate=False):
    with ExitStack() as stack:
        db = _snapshot(snapshot.reference, stack)
        db.row_factory = None
        if require_gate and (db.execute("PRAGMA user_version").fetchone() != (5,) or not _schema_gate(db)):
            raise ValueError("retained schema settlement has no compatible gate on the original ledger")
        return _ledger_pin(db)


def _checkpoint(switch, predecessor, path, receipt):
    _plain(path, private=True)
    record = json.loads(path.read_bytes())
    pin, stamp = record["prepared_snapshot_sha256"], record["observed_at_ns"]
    if (record != dict(receipt, prepared_snapshot_sha256=pin, observed_at_ns=stamp)
            or type(stamp) is not int or not 0 < stamp < time_ns()):
        raise ValueError("schema checkpoint differs from the approved operation")
    snapshot = LedgerSnapshot((switch.store.snapshots / "schema-prepared.sqlite", pin),
                              switch.store.identity["device"], switch.store.identity["inode"],
                              predecessor.release, stamp)
    if _observed_pin(snapshot, require_gate=True) != receipt["ledger_after_sha256"]:
        raise ValueError("schema checkpoint differs from the independently rehearsed result")
    return snapshot


def _retain_checkpoint(db, switch, predecessor, path, receipt):
    snapshot = switch.store.snapshots / "schema-prepared.sqlite"
    if not os.path.lexists(path):
        if not os.path.lexists(snapshot):
            _file(snapshot, db.serialize(), accept_matching=False)
        _plain(snapshot, private=True)
        pin = sha256(snapshot.read_bytes()).hexdigest()
        _record(path, dict(receipt, prepared_snapshot_sha256=pin, observed_at_ns=time_ns()))
    return _checkpoint(switch, predecessor, path, receipt)


def _apply(switch, predecessor, candidate, snapshot, proof, started, checkpoint, receipt):
    before, after = proof["ledger_before_sha256"], proof["ledger_after_sha256"]
    observed = _observed_pin(snapshot)
    attempted = _retained(started, receipt)
    if observed != before:
        if attempted:
            prepared = _checkpoint(switch, predecessor, checkpoint, receipt)
            if observed == after:
                return None
            if switch.history is not None and switch.plan["legacy_identity"] is not None:
                config = json.loads(_read(switch.plan["config"]))
                if switch.history.identity != switch.plan["legacy_identity"]:
                    raise ValueError("schema recovery path differs from the approved original claim")
                switch.history.check_binding(config, {item.release: item.package for item in (predecessor, candidate)})
                result = switch.history.classify(prepared, snapshot)
                if result.status == "exact_original_completion":
                    return result.receipt_sha256
        raise ValueError("observed ledger differs from the approved schema preparation")

    uri = switch.store.path.as_uri() + "?mode=rw"
    with closing(sqlite3.connect(uri, uri=True, timeout=3)) as db, db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("BEGIN IMMEDIATE")
        _check_broker(switch, predecessor)
        if db.execute("PRAGMA user_version").fetchone() != (5,) or _ledger_pin(db) != observed:
            raise RuntimeError("ledger changed before taking the schema write lock")
        if _schema_gate(db):
            raise ValueError("approved original ledger unexpectedly contains a gate")
        if not attempted:
            _record(started, receipt)
        db.execute(proof["executed_sql"][0])
        if not _schema_gate(db) or _ledger_pin(db) != after:
            raise RuntimeError("schema transaction differs from the independently rehearsed result")
        _retain_checkpoint(db, switch, predecessor, checkpoint, receipt)
        _check_broker(switch, predecessor)
    return None


def apply_resident_schema(cutover_plan, *, cutover_approval, rehearsal, approval, supervisor=None, read_runtime, history=None):
    """Prepare the exact gate table while the sealed predecessor is still running.

    Both approvals and the rehearsal are separate owner-private references.
    No service is stopped or started. A missing settlement can be recovered
    only from the same durable attempt and exact prepared SQLite state or
    the one independently retained original result following that state.
    """
    plan, live = _plan(cutover_plan, cutover_approval)
    proof = _authorized(cutover_plan, rehearsal, approval)
    pin = cutover_plan[1]
    switch = _Cutover(plan, live, pin, supervisor, history, read_runtime, None)
    started = live.parent / (pin + ".schema-started")
    settled = live.parent / (pin + ".schema-settled")
    checkpoint = live.parent / (pin + ".schema-checkpoint")

    with switch.exclusive():
        if _plan(cutover_plan, cutover_approval) != (plan, live) or _authorized(cutover_plan, rehearsal, approval) != proof:
            raise ValueError("approved schema input changed before locking")
        if any(os.path.lexists(path) for path in (switch.started, switch.candidate_started, switch.settled)):
            raise RuntimeError("controller cutover has already been attempted")
        predecessor, candidate = (switch.target(role) for role in ("predecessor", "candidate"))
        if (proof["field_scope_sha256"] != plan["field_scope"][1]
                or proof["predecessor_release_sha256"] != predecessor.release
                or proof["candidate_release_sha256"] != candidate.release
                or predecessor.release == candidate.release):
            raise ValueError("schema rehearsal is outside the approved releases or field scope")
        receipt = {"cutover_plan_sha256": pin, "rehearsal_sha256": rehearsal[1], "approval_sha256": approval[1],
                   "ledger_before_sha256": proof["ledger_before_sha256"], "ledger_after_sha256": proof["ledger_after_sha256"]}
        _check_broker(switch, predecessor)
        snapshot = switch.observed(predecessor)
        if os.path.lexists(settled):
            _plain(settled, private=True)
            result = json.loads(settled.read_bytes())
            late = result.get("verified_late_receipt_sha256")
            if (result != dict(receipt, state="prepared", verified_late_receipt_sha256=late)
                    or late is not None and (not isinstance(late, str) or re.fullmatch(r"[0-9a-f]{64}", late) is None)
                    or not _retained(started, receipt)):
                raise ValueError("schema settlement has no matching retained attempt")
            _checkpoint(switch, predecessor, checkpoint, receipt)
            _observed_pin(snapshot, require_gate=True)
            return result
        late = _apply(switch, predecessor, candidate, snapshot, proof, started, checkpoint, receipt)
        final = dict(receipt, state="prepared", verified_late_receipt_sha256=late)
        _record(settled, final)
        return final
