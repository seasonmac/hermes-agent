"""Inspect one original, legacy Feishu continuation in separately sealed SQLite snapshots."""

from contextlib import ExitStack, closing
import json
from pathlib import Path
import sqlite3

from field_admission import _canonical, _require, _sha
from prepare_activation import _pinned


def _digest(value):
    return _sha(_canonical(value))


def _snapshot(ref, stack):
    path, pin = ref
    path = Path(path)
    for suffix in ("-wal", "-journal"):
        try:
            path.with_name(path.name + suffix).lstat()
        except FileNotFoundError:
            continue
        raise ValueError("legacy audit requires a sealed standalone SQLite snapshot")
    raw = _pinned(path, pin, private=True)
    db = stack.enter_context(closing(sqlite3.connect(":memory:")))
    db.deserialize(raw)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA trusted_schema=OFF")
    db.execute("PRAGMA query_only=ON")
    return db


def _journal(db, mission, attempt, event):
    return [json.loads(row[0]) for row in db.execute(
        "SELECT details FROM journal WHERE mission=? AND subject=? AND event=? ORDER BY seq",
        (mission, attempt, event),
    )]


def _controller_claim(db, mission, attempt, trigger, node, roster_sha256):
    (binding,) = db.execute("SELECT scope FROM feishu_binding").fetchall()
    lead, nodes = scope = json.loads(binding["scope"])
    _require(_digest(scope) == roster_sha256 and node == lead and len(nodes) == 2,
             "legacy controller route differs from the sealed roster")
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='private_group_jobs'").fetchone():
        _require(db.execute("SELECT 1 FROM private_group_jobs WHERE mission=?", (mission,)).fetchone() is None,
                 "legacy audit cannot inspect the private aggregate")
    (claim,) = db.execute(
        """SELECT a.*, b.node AS bound_node,b.agent,b.harness,t.kind,t.request_id,t.result_hash,t.projection,
                  p.id AS reply_projection,p.body AS reply_body,p.source AS reply_source,p.request_id AS reply_request,
                  i.fingerprint,c.nonce,c.decision,f.policy,f.reserve AS contract_reserve
           FROM attempts a JOIN bindings b ON b.id=a.binding AND b.mission=a.mission
           JOIN feishu_turns t ON t.attempt=a.id AND t.mission=a.mission
           JOIN feishu_inputs i ON i.attempt=a.id AND i.mission=a.mission AND i.node=t.node AND i.message_id=t.trigger
           JOIN feishu_claims c ON c.attempt=a.id JOIN feishu_contracts f ON f.mission=a.mission
           JOIN planning_continuations x ON x.mission=a.mission AND x.attempt_id=a.id
           JOIN feishu_projections p ON p.mission=a.mission AND p.kind='reply'
               AND p.target=t.node AND p.platform_message=t.trigger AND p.received=t.trigger
           WHERE a.mission=? AND a.id=? AND t.trigger=? AND t.node=?""",
        (mission, attempt, trigger, node),
    ).fetchall()
    node_route, peer = nodes[node], nodes[claim["reply_source"]]
    decision = json.loads(claim["decision"])
    _require(claim["bound_node"] == claim["agent"] == node and claim["harness"] == "hermes-feishu"
             and claim["kind"] == "continue" and claim["policy"] == "one_round"
             and not claim["disposed"] and claim["state"] in ("claimed", "running", "unknown", "completed", "failed")
             and claim["reserve"] == claim["contract_reserve"] and claim["reserve"] > 0
             and claim["terminal_wait_for"] is None and claim["projection"] is None
             and claim["payload_hash"] == _digest(json.loads(claim["payload"]))
             and claim["request_id"] == claim["reply_request"] == decision["request_id"]
             and decision["action"] == "turn" and decision["kind"] == claim["kind"]
             and decision.get("policy", "one_round") == claim["policy"]
             and decision["mission_id"] == mission and decision["attempt_id"] == attempt
             and decision["body"] == claim["reply_body"] and decision["peer"] == claim["reply_source"]
             and claim["reply_source"] != node and peer["app_id"] in node_route["peer_sender_ids"],
             "legacy controller claim differs from the sealed continuation")
    expected = {"node": node, "platform_message": trigger, "sender": peer["app_id"],
                "chat": node_route["chat_id"], "receiving_app": node_route["app_id"]}
    _require(_journal(db, mission, attempt, "feishu_turn_dispatched") == [expected],
             "legacy controller has no exact original dispatch")
    return claim, node_route, peer["app_id"]


def _callback_matches(row, claim, trigger, node_route, sender_app):
    packet = json.loads(row["packet"])
    envelope = json.loads(row["envelope"])
    header, event = envelope["header"], envelope["event"]
    message, sender = event["message"], event["sender"]
    text = json.loads(message["content"])["text"]
    mentions = []
    for mention in message.get("mentions") or []:
        ids = mention["id"]
        mention_id = ids.get("open_id") or ids.get("user_id")
        if mention_id:
            mentions.append(mention_id)
        key = mention.get("key")
        if key and text.lstrip().startswith(key):
            text = text.lstrip()[len(key):].lstrip()
    sender_ids = sender["sender_id"]
    callback_id = sender_ids.get("open_id") or sender_ids.get("user_id")
    expected_text = f"[MissionBridge {claim['reply_projection']}]\n{claim['reply_body']}"
    _require(row["nonce"] == claim["nonce"] and row["ready"] in (0, 1)
             and packet["message_id"] == message["message_id"] == trigger
             and packet["chat_id"] == message["chat_id"] == node_route["chat_id"]
             and packet["receiving_app_id"] == header["app_id"] == node_route["app_id"]
             and header["event_type"] == "im.message.receive_v1"
             and message["chat_type"] == "group" and message["message_type"] == "text"
             and bool(callback_id) and packet["sender_callback_id"] == callback_id
             and packet["sender_type"] == sender["sender_type"] and packet["sender_type"] in ("app", "bot")
             and packet["sender_id"] == sender_app and packet["mentions"] == mentions
             and any(item in node_route["self_ids"] for item in mentions)
             and packet.get("parent_id") == message.get("parent_id")
             and packet["text"].strip() == text.strip() == expected_text.strip(),
             "retained Feishu callback differs from the original identity")
    original = [packet["chat_id"], sender_app, packet["sender_type"], sorted(set(mentions)),
                text.strip(), packet.get("parent_id")]
    _require(_digest(original) == claim["fingerprint"], "Feishu input fingerprint differs")


def _gateway_result(db, claim, trigger, node_route, sender_app):
    observed = db.execute("SELECT * FROM observed WHERE trigger=?", (trigger,)).fetchone()
    turns = db.execute("SELECT * FROM turns WHERE trigger=? OR attempt=?", (trigger, claim["id"])).fetchall()
    facts = {"callback_retained": observed is not None, "turn_retained": bool(turns), "native_turn_bound": False}
    if observed is None:
        _require(not turns, "retained gateway turn has no original callback")
        return None, facts, "gateway_callback_missing"
    _callback_matches(observed, claim, trigger, node_route, sender_app)
    if not turns:
        return None, facts, "gateway_turn_missing"
    (turn,) = turns
    session, native = turn["native_session"], turn["native_turn"]
    _require(observed["ready"] == 1 and turn["trigger"] == trigger and turn["attempt"] == claim["id"]
             and turn["kind"] == claim["kind"] and turn["request_id"] == claim["request_id"]
             and turn["registered"] in (0, 1) and bool(session) == bool(native)
             and claim["native_id"] in (None, native), "retained gateway turn differs from the original claim")
    facts["native_turn_bound"] = bool(native)
    facts["registered"] = bool(turn["registered"])
    if turn["result"] is None:
        _require(not turn["registered"], "gateway registration has no retained result")
        return None, facts, "gateway_result_missing"
    result = json.loads(turn["result"])
    body, kind = result["body"], result["kind"]
    _require(all(isinstance(value, str) and value.strip() and len(value) <= 512 for value in (session, native))
             and isinstance(body, str) and body.strip() and len(body) <= 65536
             and kind in ("complete", "failed") and result == {
                 "attempt_id": claim["id"], "chat_id": node_route["chat_id"], "trigger_message_id": trigger,
                 "native_session_id": session, "native_turn_id": native, "kind": kind, "body": body,
             }, "gateway result differs from the original bound native turn")
    facts.update(result_kind=kind, result_sha256=_digest(result))
    return result, facts, None


def _terminal_matches(db, claim, result, trigger):
    mission, attempt = claim["mission"], claim["id"]
    native_journal = _journal(db, mission, attempt, "feishu_native_result")
    terminals = _journal(db, mission, attempt, "terminal")
    if claim["state"] not in ("completed", "failed"):
        _require(not claim["result_hash"] and not claim["terminal_fingerprint"]
                 and not native_journal and not terminals, "unsettled claim has conflicting terminal state")
        return False
    if result is None:
        return False
    session, native, kind, body = (result[key] for key in ("native_session_id", "native_turn_id", "kind", "body"))
    outcome = "completed" if kind == "complete" else "failed"
    expected_result = {"body": body} if kind == "complete" else None
    _require(claim["state"] == outcome and claim["native_id"] == native
             and claim["result_hash"] == _digest([kind, body, claim["request_id"], session, native])
             and claim["terminal_fingerprint"] == _digest([outcome, expected_result, None])
             and native_journal == [{"action": kind, "trigger": trigger, "native_session_id": session,
                                     "native_turn_id": native}]
             and len(terminals) == 1 and terminals[0]["outcome"] == outcome
             and terminals[0]["result"] == expected_result,
             "controller terminal differs from the original gateway result")
    return True


def _usage(db, claim, terminal):
    reserve = claim["reserve"]
    attempt = claim["id"]
    events = _journal(db, claim["mission"], attempt, "usage")
    valid_events = [event for event in events if isinstance(event, dict)
                    and type(event.get("amount")) is int and type(event.get("complete")) is bool]
    rows = db.execute("SELECT id,amount,complete FROM usage WHERE attempt=?", (attempt,)).fetchall()
    matched = []
    for event_id, amount, complete in rows:
        expected = {"usage_id": event_id, "amount": amount, "complete": bool(complete)}
        if type(amount) is int and amount >= 0 and complete in (0, 1) and valid_events.count(expected) == 1:
            matched.append(expected)
    units = sum(event["amount"] for event in matched)
    coverage = (terminal and claim["coverage_complete"] == 1 and len(matched) == len(rows) == len(events)
                and bool(events) and events[-1]["complete"] is True)
    return {"reserve_units": reserve, "recorded_units": units, "coverage_verified": coverage,
            "held_units": 0 if coverage else max(reserve - units, 0)}


def read_cutover_result(*, controller, gateway, mission, attempt, trigger, node, roster_sha256):
    """Return the validated original payload only to the trusted cutover verifier."""
    try:
        with ExitStack() as stack:
            db = _snapshot(controller, stack)
            native = _snapshot(gateway, stack)
            claim, route, sender = _controller_claim(db, mission, attempt, trigger, node, roster_sha256)
            result, _, _ = _gateway_result(native, claim, trigger, route, sender)
            _terminal_matches(db, claim, result, trigger)
    except (AttributeError, KeyError, OSError, TypeError, ValueError, sqlite3.Error) as error:
        raise ValueError("missing or inconsistent sealed legacy Feishu evidence") from error
    if result is None or result["kind"] != "complete":
        raise ValueError("original legacy completion unavailable")
    return result


def audit_legacy_claim(*, controller, gateway, mission, attempt, trigger, node, roster_sha256):
    """Read caller-authorized owner-private snapshots referenced as (path, SHA-256).

    Only the original gateway result proves terminal evidence. That evidence can
    precede a controller write or usage closure. Raw identifiers and result body
    stay in the original archives.
    """
    try:
        with ExitStack() as stack:
            db = _snapshot(controller, stack)
            native = _snapshot(gateway, stack)
            claim, route, sender = _controller_claim(db, mission, attempt, trigger, node, roster_sha256)
            result, facts, reason = _gateway_result(native, claim, trigger, route, sender)
            terminal = _terminal_matches(db, claim, result, trigger)
            usage = _usage(db, claim, terminal)
            state = claim["state"]
            native_bound = claim["native_id"] is not None
        status = "controller_terminal_verified" if terminal else (
            "original_terminal_evidence" if result is not None else "unresolved"
        )
        return {"schema": "hermes-legacy-feishu-reconciliation-audit-v1", "status": status, "reason": reason,
                "mission_sha256": _digest(mission), "attempt_sha256": _digest(attempt), "trigger_sha256": _digest(trigger),
                "controller": {"state": state, "native_id_present": native_bound},
                "gateway": facts, "usage": usage,
                "source_sha256": {"controller": controller[1], "gateway": gateway[1], "roster": roster_sha256}}
    except (AttributeError, KeyError, OSError, TypeError, ValueError, sqlite3.Error) as error:
        raise ValueError("missing or inconsistent sealed legacy Feishu evidence") from error
