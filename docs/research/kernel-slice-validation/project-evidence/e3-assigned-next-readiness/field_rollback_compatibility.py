"""Check sealed snapshots before reusing a ledger with an older field controller."""

from contextlib import ExitStack
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3

from field_legacy_reconciliation import _digest, _journal, _snapshot
from prepare_activation import _pinned


# The archived runtimes for these exact releases open v5 and cannot fence
# resident field jobs. A successor requires its own compatibility evidence.
_LEGACY_V5 = {
    "c7ffb979523c3ce9e30f9bece66ae56b985a89aff9eb89ef06e9b9c1313c5b5f",
    "4f21b4e69f41bff64eb81ef56cdfb1075188c7cbad98860f15cec3e19eeb7c99",
}
_FIELD_TABLE = "private_field_admissions"
_FIELD_COLUMNS = (
    "mission", "window_policy", "approval_scope", "template", "projection", "state", "attempt", "trigger", "proof",
)
_SCOPE_PINS = {"goal_sha256", "template_sha256", "approval_scope_sha256", "field_plan_sha256",
               "roster_sha256", "sender_deployment_sha256"}
_RELEASE = "private_field_start_released"
_CLAIM = "private_field_dispatch_claimed"
_SCOPE_SCHEMA = "hermes-e3-rollback-field-scope-v1"


def _sha(value):
    return sha256(value.encode()).hexdigest()


def _pin(value):
    return isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value) is not None


def _unique(fields):
    body = dict(fields)
    if len(body) != len(fields):
        raise ValueError("ambiguous_field_rollback_scope")
    return body


def _original_scope(reference):
    path, pin = reference
    scope = json.loads(_pinned(Path(path), pin, private=True), object_pairs_hook=_unique)
    windows = scope["windows"]
    if (scope.keys() != {"schema", "field_plan_sha256", "windows"} or scope["schema"] != _SCOPE_SCHEMA
            or not _pin(scope["field_plan_sha256"]) or windows.keys() != {"A", "B"}
            or not all(isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]{2,100}", value)
                       for value in windows.values()) or windows["A"] == windows["B"]):
        raise ValueError("invalid_independent_field_rollback_scope")
    return scope["field_plan_sha256"], {mission: label for label, mission in windows.items()}


def _events(db, mission, pattern):
    return db.execute(
        "SELECT seq,event,subject,details FROM journal WHERE mission=? AND event GLOB ? ORDER BY seq",
        (mission, pattern),
    ).fetchall()


def _check_scope(db, row, roster_sha256, plan_sha256, label):
    scope = json.loads(row["window_policy"])
    contract = db.execute("SELECT policy,budget,reserve FROM feishu_contracts WHERE mission=?",
                          (row["mission"],)).fetchone()
    if (scope.keys() != {"mission", "label", "budget", "reserve", *_SCOPE_PINS}
            or not all(_pin(scope[key]) for key in _SCOPE_PINS)
            or not isinstance(row["mission"], str) or not row["mission"]
            or scope["mission"] != row["mission"] or scope["label"] != label
            or scope["field_plan_sha256"] != plan_sha256
            or scope["roster_sha256"] != roster_sha256 or scope["approval_scope_sha256"] != row["approval_scope"]
            or type(scope["budget"]) is not int or type(scope["reserve"]) is not int
            or not 0 < scope["reserve"] <= scope["budget"]
            or contract is None or tuple(contract) != ("agent_directed", scope["budget"], scope["reserve"])
            or not isinstance(json.loads(row["template"]), dict)):
        raise ValueError("invalid_field_rollback_scope")
    return scope


def _check_release(db, row, job, field_events, roster_sha256, plan_sha256, label):
    scope = _check_scope(db, row, roster_sha256, plan_sha256, label)
    envelope = json.loads(row["proof"])
    proof = envelope["proof"]
    projection = db.execute("""SELECT p.mission,p.body,p.kind,p.received,p.platform_message
                              FROM feishu_projections p JOIN feishu_turns t ON t.mission=p.mission
                              JOIN attempts a ON a.id=t.attempt AND a.mission=t.mission
                              WHERE p.id=? AND t.attempt=? AND t.trigger=? AND t.kind='plan'""",
                            (row["projection"], row["attempt"], row["trigger"])).fetchone()
    if (envelope.keys() != {"sender_ack_sha256", "proof"}
            or not _pin(envelope["sender_ack_sha256"])
            or proof["sender_ack_sha256"] != envelope["sender_ack_sha256"]
            or proof["sender_deployment_sha256"] != scope["sender_deployment_sha256"]
            or proof["mission"] != row["mission"] or proof["projection_id"] != row["projection"]
            or proof["trigger_message_id"] != row["trigger"] or proof["contract_sha256"] != _sha(job["contract"])
            or proof["pre_dispatch"] is not True or projection is None
            or (projection["mission"], projection["kind"], projection["received"], projection["platform_message"])
            != (row["mission"], "start", row["trigger"], row["trigger"])
            or _sha(projection["body"]) != scope["goal_sha256"]):
        raise ValueError("invalid_field_rollback_state")
    if ([event["event"] for event in field_events] not in ([_RELEASE], [_RELEASE, _CLAIM])
            or any(event["subject"] != row["attempt"] for event in field_events)
            or json.loads(field_events[0]["details"]) != {"proof": proof}):
        raise ValueError("invalid_field_rollback_release")


def _completed(db, row, job, *, released_at, delivered_at):
    mission, attempt, trigger = (row[key] for key in ("mission", "attempt", "trigger"))
    expected = ("terminal", "feishu_native_result", "private_work_returned", "private_group_reply_delivered")
    timeline = db.execute("""SELECT event,seq FROM journal WHERE mission=? AND subject=?
                              AND event IN (?,?,?,?) ORDER BY seq""", (mission, attempt, *expected)).fetchall()
    if (tuple(event["event"] for event in timeline) != expected
            or not released_at < timeline[0]["seq"] or timeline[-1]["seq"] != delivered_at):
        raise ValueError("invalid_field_rollback_event_order")
    native = db.execute("""SELECT a.state,a.native_id,a.terminal_fingerprint,t.result_hash,
                                  t.request_id,t.projection
                           FROM attempts a JOIN feishu_turns t ON t.attempt=a.id AND t.mission=a.mission
                           WHERE a.id=? AND a.mission=? AND t.trigger=? AND t.kind='plan'""",
                        (attempt, mission, trigger)).fetchone()
    completion = json.loads(job["completion"])
    body, session, turn = (completion[key] for key in ("body", "native_session_id", "native_turn_id"))
    fingerprint = _digest(["completed", {"body": body}, None])
    terminals = _journal(db, mission, attempt, "terminal")
    if (native is None or native["state"] != "completed" or native["native_id"] != turn
            or native["terminal_fingerprint"] != fingerprint or native["projection"] is not None
            or native["result_hash"] != _digest(["complete", body, native["request_id"], session, turn, None])
            or _journal(db, mission, attempt, "feishu_native_result") != [
                {"action": "complete", "trigger": trigger, "native_session_id": session, "native_turn_id": turn}
            ] or len(terminals) != 1 or terminals[0]["outcome"] != "completed" or terminals[0]["result"] != {"body": body}):
        raise ValueError("nonterminal_field_rollback")


def _settled(db, row, field_events, roster_sha256, plan_sha256, label):
    from private_prior_demand import _status

    if row["state"] != "released":
        raise ValueError("nonterminal_field_rollback")
    job = db.execute("SELECT * FROM private_group_jobs WHERE mission=?", (row["mission"],)).fetchone()
    if (job is None or not row["attempt"] or not row["trigger"]
            or (row["attempt"], row["trigger"]) != (job["attempt"], job["trigger"])):
        raise ValueError("invalid_field_rollback_job")
    _check_release(db, row, job, field_events, roster_sha256, plan_sha256, label)
    terminal = [item for item in _events(db, row["mission"], "private_*")
                if item["event"] in {"private_work_blocked", "private_group_reply_delivered"}]
    if len(terminal) != 1 or terminal[0]["seq"] <= field_events[-1]["seq"]:
        raise ValueError("nonterminal_field_rollback")
    if (_status(db, job, terminal[0]["seq"]) != "settled"
            or not re.fullmatch(r"om_[a-zA-Z0-9]+", job["reply_id"])):
        raise ValueError("nonterminal_field_rollback")
    _completed(db, row, job, released_at=field_events[-1]["seq"], delivered_at=terminal[0]["seq"])
    return tuple(row), tuple(terminal[0]), job["completion"], job["reply_id"], job["retry_at"]


def _native_field_missions(db, windows):
    return {mission for mission in windows if db.execute("""SELECT 1 FROM missions WHERE id=?
        UNION ALL SELECT 1 FROM feishu_contracts WHERE mission=?
        UNION ALL SELECT 1 FROM feishu_projections WHERE mission=? AND kind='start'
        UNION ALL SELECT 1 FROM private_group_jobs WHERE mission=? LIMIT 1""", (mission,) * 4).fetchone()}


def _field_state(db, roster_sha256, plan_sha256, windows):
    tables = [tuple(row) for row in db.execute(
        "SELECT type,name FROM sqlite_schema WHERE name GLOB 'private_field_*' ORDER BY name"
    )]
    count = db.execute("SELECT count(*) FROM journal WHERE event GLOB 'private_field_*'").fetchone()[0]
    active = _native_field_missions(db, windows)
    if not tables and not count:
        if active:
            raise ValueError("field_rollback_gate_missing")
        return False, {}
    if tables != [("table", _FIELD_TABLE)] or tuple(
        (row["name"], row["type"], row["hidden"]) for row in db.execute("PRAGMA table_xinfo(private_field_admissions)")
    ) != tuple((name, "TEXT", 0) for name in _FIELD_COLUMNS):
        raise ValueError("unknown_field_rollback_schema")
    records = {}
    for row in db.execute("SELECT * FROM private_field_admissions"):
        if row["mission"] not in windows or row["mission"] in records:
            raise ValueError("unverified_field_rollback_mission")
        events = _events(db, row["mission"], "private_field_*")
        records[row["mission"]] = _settled(db, row, events, roster_sha256, plan_sha256, windows[row["mission"]])
        count -= len(events)
    if active - records.keys():
        raise ValueError("field_rollback_gate_missing")
    if count:
        raise ValueError("orphan_field_rollback_evidence")
    return True, records


def _v5_roster(db):
    if (db.execute("PRAGMA user_version").fetchone()[0] != 5
            or "submission_principal" in {row["name"] for row in db.execute("PRAGMA table_info(bindings)")}):
        raise ValueError("incompatible_predecessor_ledger_schema")
    (scope,) = db.execute("SELECT scope FROM feishu_binding WHERE singleton=1").fetchall()
    return _sha(scope[0])


def verify_rollback_compatibility(*, before, current, predecessor_release_sha256, field_scope):
    """Require an independently selected legacy runtime and sealed snapshot pair.

    Field scope is (owner-private path, independent SHA-256) for a JSON
    approval containing schema, the original field_plan_sha256, and windows
    mapping A and B to their exact original mission IDs. The trusted operator
    derives and checks this approval against the original sealed plan.

    Field work must have an auditable completed original result and a
    delivered original reply. Blocked work and failed original results require
    separate reconciliation even when a technical-stop reply was delivered.

    Checks reuse of the current snapshot only. The operator separately verifies
    the deployed runtime, common ledger lineage, quiescence and exact allowed
    deltas under the cutover lock. This check cannot grant rollback authority.
    """
    if not isinstance(predecessor_release_sha256, str) or predecessor_release_sha256 not in _LEGACY_V5:
        raise ValueError("unverified_predecessor_release")
    try:
        plan_sha256, windows = _original_scope(field_scope)
        with ExitStack() as stack:
            baseline, latest = (_snapshot(item, stack) for item in (before, current))
            roster_sha256 = _v5_roster(baseline)
            if roster_sha256 != _v5_roster(latest):
                raise ValueError("rollback_roster_mismatch")
            old_table, old = _field_state(baseline, roster_sha256, plan_sha256, windows)
            new_table, new = _field_state(latest, roster_sha256, plan_sha256, windows)
            if (old_table and not new_table) or not old.items() <= new.items():
                raise ValueError("field_rollback_history_changed")
    except (AttributeError, IndexError, KeyError, OSError, TypeError, sqlite3.Error) as error:
        raise ValueError("invalid_field_rollback_snapshot") from error
    return {"predecessor_release_sha256": predecessor_release_sha256, "schema_version": 5,
            "settled_field_jobs": len(new), "before_sha256": before[1], "current_sha256": current[1],
            "field_scope_sha256": field_scope[1]}
