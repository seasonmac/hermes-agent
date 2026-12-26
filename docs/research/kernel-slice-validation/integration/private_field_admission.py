"""Hold one approved native field start in the running PrivateBridge until it is proved."""

from dataclasses import asdict, dataclass
from copy import copy
from datetime import UTC, datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat

from collab_runtime.feishu_bridge import FRAME, START
from collab_runtime.store import MAX_SQLITE_INTEGER, Rejected, canonical, digest, record


@dataclass(frozen=True)
class OriginalSenderAck:
    """Exact recorded row from the authenticated sender's original journal."""

    projection: dict
    native_message: str
    recorded: int
    field_plan_sha256: str
    roster_sha256: str
    sender_deployment_sha256: str


_CURRENT_ATTEMPT = """SELECT a.control_version FROM attempts a JOIN missions m ON m.id=a.mission
    WHERE a.state='claimed' AND a.cancel_requested=0 AND a.disposed=0
      AND m.paused=0 AND m.collaboration_closed=0 AND a.control_version=m.control_version"""

_BLOCKED_FIELD_JOB = f"""SELECT 1 FROM private_field_admissions f WHERE f.mission=j.mission
    AND NOT (f.state='released' AND f.attempt=j.attempt AND f.trigger=j.trigger
             AND (j.completion IS NOT NULL OR EXISTS({_CURRENT_ATTEMPT} AND a.id=f.attempt AND a.mission=f.mission)))"""


def _require(condition, reason):
    if not condition:
        raise Rejected(reason)


def _pin(raw):
    return sha256(raw).hexdigest()


def _sha256(value):
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value) is not None


def _exists(db):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='private_field_admissions'").fetchone() is not None


def policy(config):
    if "field_admission_v1" not in config:
        return {}
    plan = config["field_admission_v1"]
    pins = {"field_plan_sha256", "roster_sha256", "sender_deployment_sha256"}
    _require(isinstance(plan, dict) and plan.keys() == {"windows", "budget", "reserve", *pins}
             and all(_sha256(plan[key]) for key in pins)
             and type(plan["budget"]) is type(plan["reserve"]) is int
             and 0 < plan["reserve"] <= plan["budget"] <= MAX_SQLITE_INTEGER, "invalid_field_policy")
    windows = plan["windows"]
    _require(isinstance(windows, dict) and windows.keys() == {"A", "B"}, "invalid_field_policy")
    pins = {"goal_sha256", "template_sha256", "approval_scope_sha256"}
    for window in windows.values():
        _require(isinstance(window, dict) and window.keys() == {"mission", *pins}
                 and isinstance(window["mission"], str) and re.fullmatch(r"[A-Za-z0-9_-]{2,100}", window["mission"])
                 and all(_sha256(window[key]) for key in pins), "invalid_field_policy")
    _require(windows["A"]["mission"] != windows["B"]["mission"]
             and windows["A"]["approval_scope_sha256"] != windows["B"]["approval_scope_sha256"]
             and windows["A"]["goal_sha256"] == windows["B"]["goal_sha256"], "invalid_field_policy")
    bound = {key: value for key, value in plan.items() if key != "windows"}
    return {window["mission"]: dict(window, label=label, **bound) for label, window in windows.items()}


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS private_field_admissions (
        mission TEXT PRIMARY KEY, window_policy TEXT NOT NULL, approval_scope TEXT UNIQUE NOT NULL,
        template TEXT NOT NULL, projection TEXT UNIQUE NOT NULL REFERENCES feishu_projections(id),
        state TEXT NOT NULL CHECK(state IN ('armed','held','released')),
        attempt TEXT UNIQUE REFERENCES attempts(id), trigger TEXT UNIQUE, proof TEXT
    )""")


def _window(bridge, label):
    for window in bridge.field_windows.values():
        if window["label"] == label:
            return window
    raise Rejected("field_window_unavailable")


def roster_sha256(config):
    """Hash the same token-free scope frozen by Bridge in feishu_binding."""
    nodes = {name: {key: value for key, value in node.items() if key != "token"}
             for name, node in config["nodes"].items()}
    return digest([config["lead"], nodes])


def _runtime(db, bridge, window):
    row = db.execute("SELECT scope FROM feishu_binding WHERE singleton=1").fetchone()
    _require(row is not None and _pin(row["scope"].encode()) == window["roster_sha256"] == roster_sha256(bridge.config),
             "field_roster_mismatch")
    budget, reserve = bridge.config.get("budget", 1000000), bridge.config.get("reserve", 10000)
    _require(type(budget) is type(reserve) is int and (budget, reserve) == (window["budget"], window["reserve"]),
             "field_budget_mismatch")


def _contract(db, mission, window):
    bound = db.execute("SELECT policy,budget,reserve FROM feishu_contracts WHERE mission=?", (mission,)).fetchone()
    _require(bound is not None and tuple(bound) == ("agent_directed", window["budget"], window["reserve"]),
             "field_budget_mismatch")


def _retained_file(path):
    mode = path.lstat()
    _require(stat.S_ISREG(mode.st_mode) and mode.st_uid == os.getuid() and not mode.st_mode & 0o077,
             "field_approval_unverified")
    with path.open("rb") as file:
        raw = file.read(257)
    _require(len(raw) <= 256, "field_approval_unverified")
    return raw


def _approval(window, original_go):
    try:
        path, expected = original_go
        path = Path(path)
        directory = path.parent.resolve(strict=True)
        mode = directory.stat()
        _require(stat.S_ISDIR(mode.st_mode) and mode.st_uid == os.getuid() and not mode.st_mode & 0o077,
                 "field_approval_unverified")
        scope = window["approval_scope_sha256"]
        go = _retained_file(directory / path.name)
        marker = _retained_file(directory / (scope + ".launch-started"))
        _require(_sha256(expected) and _pin(go) == expected and go.decode().strip() == scope
                 and marker == (scope + "\n").encode(), "field_approval_unverified")
    except (OSError, TypeError, ValueError) as error:
        raise Rejected("field_approval_unverified") from error


def _unique(fields):
    obj = dict(fields)
    _require(len(fields) == len(obj), "field_template_unverified")
    return obj


def _prior_terminal(db, bridge, window):
    if window["label"] == "A":
        return
    from private_prior_demand import _status

    prior = _window(bridge, "A")
    row = db.execute("""SELECT j.* FROM private_field_admissions f JOIN private_group_jobs j USING(mission)
                        WHERE f.mission=? AND f.state='released' AND f.window_policy=?
                          AND f.attempt=j.attempt AND f.trigger=j.trigger""",
                     (prior["mission"], canonical(prior))).fetchone()
    _require(row is not None and (row["reply_id"] or row["retry_at"] < 0), "field_predecessor_not_terminal")
    cutoff = db.execute("SELECT max(seq) FROM journal").fetchone()[0]
    expected = "settled" if row["reply_id"] else "blocked"
    _require(_status(db, row, cutoff) == expected, "field_predecessor_not_terminal")


def reserved(bridge, db, mission):
    return mission in bridge.field_windows or (_exists(db) and db.execute(
        "SELECT 1 FROM private_field_admissions WHERE mission=?", (mission,),
    ).fetchone() is not None)


def arm_field_window(bridge, label, *, goal, template_bytes, original_go):
    """Consume the original window's retained GO binding and prepare its one peer projection."""
    window = _window(bridge, label)
    _approval(window, original_go)
    _require(isinstance(goal, str) and goal.startswith("【测试】") and _pin(goal.encode()) == window["goal_sha256"]
             and isinstance(template_bytes, bytes) and _pin(template_bytes) == window["template_sha256"],
             "field_template_unverified")
    template = json.loads(template_bytes, object_pairs_hook=_unique)
    _require(isinstance(template, dict) and template.get("lead") == bridge.lead
             and template.get("group_demand_alignment_v1") is True and not {"mission", "goal"} & template.keys(),
             "field_template_unverified")
    mission = window["mission"]
    with bridge.kernel.store.transaction() as db:
        _runtime(db, bridge, window)
        _prior_terminal(db, bridge, window)
        _require(not db.execute("""SELECT 1 FROM private_field_admissions WHERE mission=? OR approval_scope=?
                      UNION ALL SELECT 1 FROM feishu_contracts WHERE mission=?
                      UNION ALL SELECT 1 FROM feishu_projections WHERE mission=?
                      UNION ALL SELECT 1 FROM private_human_grants WHERE grant_hash=?
                      UNION ALL SELECT 1 FROM missions WHERE id=?""",
                    (mission, window["approval_scope_sha256"], mission, mission, digest(mission), mission)).fetchone()
                 and not os.path.lexists(bridge.root / mission), "field_start_already_exists")
        bridge._contract(db, mission, policy="agent_directed", budget=window["budget"], reserve=window["reserve"])
        projection = bridge._projection(db, mission, "start", bridge.peer, bridge.lead, goal)
        db.execute("""INSERT INTO private_field_admissions(mission,window_policy,approval_scope,template,projection,state)
                      VALUES(?,?,?,?,?,'armed')""",
                   (mission, canonical(window), window["approval_scope_sha256"], canonical(template), projection["id"]))
        return bridge._outbox(projection)


def incoming(bridge, db, data):
    """Fence only original field-start projections before the ordinary Bridge receiver."""
    if not bridge.field_windows and not _exists(db):
        return None
    text = data.get("text")
    if not isinstance(text, str):
        return None
    if human := START.match(text.strip()):
        _require(not reserved(bridge, db, human[1]), "field_start_requires_original_projection")
    frame = FRAME.match(text.strip())
    if frame is None:
        return None
    projection = db.execute("SELECT mission,kind FROM feishu_projections WHERE id=?", (frame[1],)).fetchone()
    if projection is None or projection["kind"] != "start" or not reserved(bridge, db, projection["mission"]):
        return None
    mission = projection["mission"]
    gate = db.execute("SELECT * FROM private_field_admissions WHERE projection=?", (frame[1],)).fetchone()
    window = bridge.field_windows.get(mission)
    _require(window is not None and gate is not None and gate["mission"] == mission
             and gate["window_policy"] == canonical(window), "field_start_not_armed")
    _runtime(db, bridge, window)
    _contract(db, mission, window)
    if gate["state"] == "armed":
        _prior_terminal(db, bridge, window)
    return gate


def hold(db, gate, mission, attempt, trigger):
    changed = db.execute("""UPDATE private_field_admissions SET state='held', attempt=?, trigger=?
                            WHERE state='armed' AND mission=? AND projection=?""",
                         (attempt, trigger, mission, gate["projection"])).rowcount
    _require(changed == 1, "field_start_not_armed")


def _release_proof(bridge, db, window, gate):
    from private_prior_demand import SNAPSHOT, audit_snapshot

    mission, projection, trigger = gate["mission"], gate["projection"], gate["trigger"]
    control = db.execute(_CURRENT_ATTEMPT + " AND a.mission=? AND a.id=?", (mission, gate["attempt"])).fetchone()
    _require(control is not None, "field_dispatch_control_changed")
    job = db.execute("""SELECT j.*, s.directory FROM private_group_jobs j JOIN private_group_storage s USING(mission)
                        WHERE j.mission=? AND j.attempt=? AND j.trigger=?""", (mission, gate["attempt"], trigger)).fetchone()
    native = db.execute("""SELECT p.source,p.target,p.body,p.platform_message,p.received,t.kind,t.node,t.trigger,i.node
                           FROM feishu_projections p JOIN feishu_turns t ON t.mission=p.mission AND t.attempt=?
                           JOIN feishu_inputs i ON i.mission=p.mission AND i.attempt=t.attempt AND i.message_id=t.trigger
                           JOIN attempts a ON a.id=t.attempt AND a.mission=p.mission
                           JOIN missions m ON m.id=p.mission
                           JOIN feishu_contracts c ON c.mission=p.mission AND c.reserve=a.reserve
                           WHERE p.id=? AND p.mission=? AND p.kind='start' AND m.budget=c.budget
                             AND a.state='claimed' AND a.native_id IS NULL AND a.terminal_fingerprint IS NULL
                             AND a.disposed=0 AND NOT EXISTS(SELECT 1 FROM usage WHERE attempt=a.id)""",
                        (gate["attempt"], projection, mission)).fetchall()
    _require(job is not None and str(bridge.root / mission) == job["directory"] and len(native) == 1
             and tuple(native[0]) == (bridge.peer, bridge.lead, native[0]["body"], trigger, trigger,
                                      "plan", bridge.lead, trigger, bridge.lead)
             and _pin(native[0]["body"].encode()) == window["goal_sha256"], "field_original_mismatch")
    contract = json.loads(job["contract"])
    audit_snapshot(db, contract)
    snapshot = contract.pop(SNAPSHOT, None)
    expected = dict(json.loads(gate["template"]), mission=mission, goal=native[0]["body"])
    row = db.execute("SELECT sha256,body FROM private_demand_snapshots WHERE mission=?", (mission,)).fetchone()
    _require(contract == expected and isinstance(snapshot, dict) and snapshot.get("origin") == mission
             and row is not None and snapshot.get("sha256") == row["sha256"], "field_original_mismatch")
    body = json.loads(row["body"])
    _require(body["entries"] == [] and body["round_counts"] == {} and digest(body) == row["sha256"]
             and not os.path.lexists(bridge.root / mission), "field_original_mismatch")
    return {"mission": mission, "received_at": datetime.now(UTC).isoformat(),
            "projection_id": projection, "trigger_message_id": trigger,
            "contract_sha256": _pin(job["contract"].encode()), "prior_entries": 0, "prior_rounds": 0, "pre_dispatch": True}


def _early_callback(db, bridge, native):
    rows = db.execute("""SELECT platform_message,callback FROM feishu_early_receipts
                         WHERE projection=? AND node=? AND (? IS NULL OR platform_message=?) LIMIT 2""",
                      (native["id"], bridge.lead, native["platform_message"], native["platform_message"])).fetchall()
    _require(native["received"] is None and len(rows) == 1, "field_original_callback_unverified")
    return rows[0]


def _original_scope(db, bridge, window):
    mission = window["mission"]
    _runtime(db, bridge, window)
    gate = db.execute("SELECT * FROM private_field_admissions WHERE mission=?", (mission,)).fetchone()
    _require(gate is not None and gate["window_policy"] == canonical(window), "field_original_not_held")
    _contract(db, mission, window)
    trigger = gate["trigger"]
    native = db.execute("SELECT * FROM feishu_projections WHERE id=?", (gate["projection"],)).fetchone()
    _require(native is not None
             and (native["mission"], native["kind"], native["source"], native["target"])
             == (mission, "start", bridge.peer, bridge.lead)
             and _pin(native["body"].encode()) == window["goal_sha256"], "field_original_mismatch")
    early = None
    if gate["state"] == "armed":
        early = _early_callback(db, bridge, native)
        trigger = native["platform_message"]
    else:
        _require(isinstance(trigger, str) and native["platform_message"] == native["received"] == trigger,
                 "field_original_mismatch")
    _require(trigger is None or re.fullmatch(r"om_[a-zA-Z0-9]+", trigger) is not None, "field_original_mismatch")
    scope = {key: window[key] for key in ("field_plan_sha256", "roster_sha256", "sender_deployment_sha256")}
    return gate, dict(scope, projection=bridge._outbox(native), native_message=trigger), early


def _reconcile_callback(db, bridge, gate, early, trigger):
    _require(early is not None and early["platform_message"] == trigger, "field_original_callback_unverified")
    callback = json.loads(early["callback"])
    _require(isinstance(callback, dict) and callback.get("message_id") == trigger, "field_original_callback_unverified")
    # The original authenticated callback was retained by Bridge.inbound. Re-enter its
    # ordinary admission with the same write transaction and no transport side effect.
    scoped = copy(bridge)
    scoped.kernel = bridge._transaction_kernel(db)
    decision = scoped.inbound(bridge.lead, callback)
    _require(decision == {"action": "private_queued", "mission_id": gate["mission"]}, "field_original_callback_unverified")


def release_field_window(bridge, label, *, resolve_original_ack):
    """Verify the independent sender journal through the trusted query-only resolver."""
    window = _window(bridge, label)
    _require(callable(resolve_original_ack), "field_sender_ack_unverified")
    with bridge.kernel.store.transaction(write=False) as db:
        _, scope, _ = _original_scope(db, bridge, window)
    ack = resolve_original_ack(**dict(scope, projection=dict(scope["projection"])))
    _require(type(ack) is OriginalSenderAck and type(ack.recorded) is int and ack.recorded == 1
             and isinstance(ack.native_message, str) and re.fullmatch(r"om_[a-zA-Z0-9]+", ack.native_message) is not None
             and scope["native_message"] in (None, ack.native_message)
             and asdict(ack) == dict(scope, native_message=ack.native_message, recorded=1), "field_sender_ack_unverified")
    ack_sha256 = digest(asdict(ack))
    bound = dict(scope, native_message=ack.native_message)
    with bridge.kernel.store.transaction() as db:
        gate, current, early = _original_scope(db, bridge, window)
        _require(current == bound, "field_original_mismatch")
        if gate["state"] == "released":
            saved = json.loads(gate["proof"])
            _require(saved["sender_ack_sha256"] == ack_sha256, "field_sender_ack_unverified")
            return saved["proof"]
        _prior_terminal(db, bridge, window)
        if gate["state"] == "armed":
            _reconcile_callback(db, bridge, gate, early, ack.native_message)
            gate, current, _ = _original_scope(db, bridge, window)
            _require(gate["state"] == "held" and current == bound, "field_original_callback_unverified")
        proof = dict(_release_proof(bridge, db, window, gate), sender_ack_sha256=ack_sha256,
                     sender_deployment_sha256=window["sender_deployment_sha256"])
        db.execute("UPDATE private_field_admissions SET state='released', proof=? WHERE mission=?",
                   (canonical({"sender_ack_sha256": ack_sha256, "proof": proof}), gate["mission"]))
        record(db, gate["mission"], "private_field_start_released", gate["attempt"], proof=proof)
    bridge.wake.set()
    return proof


def can_dispatch(db, mission):
    return not has_dispatch_gate(db, mission) or db.execute(
        f"SELECT 1 FROM private_group_jobs j WHERE j.mission=? AND NOT EXISTS({_BLOCKED_FIELD_JOB})", (mission,),
    ).fetchone() is not None


def has_dispatch_gate(db, mission):
    return _exists(db) and db.execute("SELECT 1 FROM private_field_admissions WHERE mission=?", (mission,)).fetchone() is not None


def claim_dispatch(kernel, job):
    """Serialize the dispatch decision with Mission pause/close under the caller's job lock."""
    mission, attempt = job["mission"], job["attempt"]
    with kernel.store.transaction() as db:
        bound = db.execute("""SELECT 1 FROM private_field_admissions f JOIN private_group_jobs j USING(mission)
                             WHERE f.mission=? AND f.state='released' AND f.attempt=? AND f.attempt=j.attempt
                               AND f.trigger=? AND f.trigger=j.trigger AND j.completion IS NULL AND j.reply_id IS NULL""",
                           (mission, attempt, job["trigger"])).fetchone()
        version = db.execute(_CURRENT_ATTEMPT + " AND a.mission=? AND a.id=?", (mission, attempt)).fetchone()
        if bound is None or version is None:
            return False
        prior = db.execute("""SELECT 1 FROM journal WHERE mission=? AND subject=?
                             AND event='private_field_dispatch_claimed'""", (mission, attempt)).fetchone()
        if prior is None:
            record(db, mission, "private_field_dispatch_claimed", attempt, control_version=version[0])
    return True


def due_jobs(db, now):
    pending = "SELECT j.mission FROM private_group_jobs j WHERE j.reply_id IS NULL AND j.retry_at>=0 AND j.retry_at<=?"
    if _exists(db):
        pending += f" AND NOT EXISTS({_BLOCKED_FIELD_JOB})"
    return db.execute(pending + " ORDER BY j.rowid", (now,)).fetchall()
