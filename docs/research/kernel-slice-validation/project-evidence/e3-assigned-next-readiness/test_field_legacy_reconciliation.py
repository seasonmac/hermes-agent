"""Check retained Feishu claims through sealed, isolated ledger snapshots."""

from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3

import pytest


@pytest.fixture
def history(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "integration"))
    from collab_runtime.feishu_bridge import Bridge
    from collab_runtime.store import digest
    from mission_feishu_gateway import GatewayBridge
    from test_private_feishu_service import setup

    config, _ = setup(tmp_path)
    bridge = Bridge(config)
    ledger = Path(config["database"])
    ledger.chmod(0o600)
    mission = "archived-ordinary-mission"
    nonce = "0123456789abcdef"

    def deliver(source, node, trigger, projection):
        bridge.project(source, {"projection_id": projection["projection_id"],
                               "message_id": trigger, "chat_id": projection["chat_id"]})
        receiver = config["nodes"][node]
        packet = dict(message_id=trigger, text=projection["text"], parent_id=None,
                      chat_id=receiver["chat_id"], receiving_app_id=receiver["app_id"],
                      sender_id=config["nodes"][source]["app_id"], sender_callback_id="callback-bot",
                      sender_type="app", mentions=receiver["self_ids"])
        return bridge.inbound(node, dict(packet, delivery_nonce=nonce)), packet

    def outcome(node, turn, trigger, action, body):
        return dict(chat_id=config["nodes"][node]["chat_id"], attempt_id=turn["attempt_id"],
                    kind=action, body=body, trigger_message_id=trigger,
                    native_session_id="session-" + node, native_turn_id="turn-" + trigger)

    start = bridge.prepare_start(mission, "Archive this real continuation shape.", policy="one_round", budget=15, reserve=5)
    lead, _ = deliver("ubuntu", "mac", "om_seed", start)
    request = bridge.result("mac", outcome("mac", lead, "om_seed", "request", "Inspect one item."))["projection"]
    peer, _ = deliver("mac", "ubuntu", "om_request", request)
    reply = bridge.result("ubuntu", outcome("ubuntu", peer, "om_request", "reply", "One item found."))["projection"]
    trigger = "om_original"
    continued, packet = deliver("ubuntu", "mac", trigger, reply)
    attempt = continued["attempt_id"]
    assert continued["kind"] == "continue"
    with bridge.kernel.store.transaction(write=False) as db:
        scope = digest(json.loads(db.execute("SELECT scope FROM feishu_binding").fetchone()[0]))

    def reject_io(*args, **kwargs):
        pytest.fail("audit must never send or call the controller")

    gateway = GatewayBridge(tmp_path, {"chat_id": packet["chat_id"]}, api=reject_io, send=reject_io)
    monkeypatch.setattr(gateway, "start_delivery", reject_io)
    envelope = dict(
        header={"app_id": packet["receiving_app_id"], "event_type": "im.message.receive_v1"},
        event={"sender": {"sender_type": "app", "sender_id": {"open_id": "callback-bot"}},
               "message": {"chat_type": "group", "message_type": "text", "message_id": trigger,
                           "chat_id": packet["chat_id"], "content": json.dumps({"text": "@_user_1 " + packet["text"]}),
                           "mentions": [{"key": "@_user_1", "id": {"open_id": packet["mentions"][0]}}]}},
    )
    with gateway.db() as db:
        db.execute("INSERT INTO observed VALUES(?,?,?,?,1)", (trigger, json.dumps(packet), nonce, json.dumps(envelope)))
        db.execute("INSERT INTO turns(trigger,attempt,kind,request_id,native_session,native_turn) VALUES(?,?,?,?,?,?)",
                   (trigger, attempt, "continue", continued.get("request_id"), "session-mac", "turn-" + trigger))
        db.execute("INSERT INTO projection_answers VALUES(?,?)", (trigger, "A transcript alone is not terminal."))

    def audit(*, reader=None, **overrides):
        from field_legacy_reconciliation import audit_legacy_claim

        raw = {name: path.read_bytes() for name, path in (("controller", ledger), ("gateway", gateway.path))}
        request = {"controller": (ledger, sha256(raw["controller"]).hexdigest()),
                   "gateway": (gateway.path, sha256(raw["gateway"]).hexdigest()),
                   "mission": mission, "attempt": attempt, "trigger": trigger, "node": "mac", "roster_sha256": scope}
        try:
            return (reader or audit_legacy_claim)(**dict(request, **overrides))
        finally:
            assert ledger.read_bytes() == raw["controller"]
            assert gateway.path.read_bytes() == raw["gateway"]

    result = outcome("mac", continued, trigger, "complete", "The original retained continuation.")
    return audit, bridge, gateway, result


def _retain_result(gateway, result):
    with gateway.db() as db:
        db.execute("UPDATE turns SET result=? WHERE trigger=?", (json.dumps(result), result["trigger_message_id"]))


def test_missing_durable_result_keeps_exact_claim_and_held_usage(history):
    audit, _, _, result = history
    proof = audit()
    assert proof["status"] == "unresolved" and proof["reason"] == "gateway_result_missing"
    assert proof["gateway"]["native_turn_bound"] is True
    assert proof["controller"]["state"] == "claimed"
    assert proof["usage"] == {"reserve_units": 5, "recorded_units": 0,
                              "coverage_verified": False, "held_units": 5}
    assert result["body"] not in json.dumps(proof)


def test_exact_retained_result_is_evidence_without_settling_controller_or_fees(history):
    audit, _, gateway, result = history
    _retain_result(gateway, result)
    proof = audit()
    assert proof["status"] == "original_terminal_evidence"
    assert proof["controller"]["state"] == "claimed" and proof["usage"]["held_units"] == 5
    assert proof["gateway"]["result_kind"] == "complete" and proof["gateway"]["result_sha256"]
    assert result["body"] not in json.dumps(proof)


def test_cutover_resolver_reads_only_exact_retained_original_completion(history):
    from field_legacy_reconciliation import read_cutover_result

    audit, bridge, gateway, result = history
    with pytest.raises(ValueError, match="original legacy completion unavailable"):
        audit(reader=read_cutover_result)
    _retain_result(gateway, dict(result, kind="failed"))
    with pytest.raises(ValueError, match="original legacy completion unavailable"):
        audit(reader=read_cutover_result)
    _retain_result(gateway, result)
    assert audit(reader=read_cutover_result) == result
    assert bridge.kernel.attempt(result["attempt_id"]).state == "claimed"
    assert audit()["usage"]["held_units"] == 5
    with pytest.raises(ValueError, match="inconsistent"):
        audit(reader=read_cutover_result, node="ubuntu")


@pytest.mark.parametrize("change", ["trigger", "attempt", "node", "roster", "callback", "result", "seal", "wal"])
def test_foreign_or_changed_original_evidence_cannot_be_credited(history, change):
    audit, _, gateway, result = history
    overrides = {}
    if change in {"trigger", "attempt", "node"}:
        overrides[change] = "unrelated"
    elif change == "roster":
        overrides["roster_sha256"] = "0" * 64
    elif change == "seal":
        overrides["gateway"] = (gateway.path, "0" * 64)
    elif change == "callback":
        with gateway.db() as db:
            db.execute("UPDATE observed SET packet=json_set(packet,'$.receiving_app_id','another-app')")
    elif change == "result":
        result = dict(result, native_turn_id="another-turn")
    _retain_result(gateway, result)
    if change == "wal":
        gateway.path.with_name(gateway.path.name + "-wal").write_bytes(b"unsealed sidecar")
    with pytest.raises(ValueError):
        audit(**overrides)


def test_only_checked_controller_terminal_usage_closes_reservation(history):
    audit, bridge, gateway, result = history
    _retain_result(gateway, result)
    bridge.result("mac", result)
    attempt = result["attempt_id"]
    bridge.kernel.usage(attempt, "exact-use", 2, complete=True)
    proof = audit()
    assert proof["status"] == "controller_terminal_verified"
    assert proof["usage"] == {"reserve_units": 5, "recorded_units": 2,
                              "coverage_verified": True, "held_units": 0}
    with closing(sqlite3.connect(bridge.kernel.store.path)) as db, db:
        db.execute("UPDATE usage SET amount=4 WHERE attempt=?", (attempt,))
    proof = audit()
    assert proof["status"] == "controller_terminal_verified"
    assert proof["usage"] == {"reserve_units": 5, "recorded_units": 0,
                              "coverage_verified": False, "held_units": 5}
    with closing(sqlite3.connect(bridge.kernel.store.path)) as db, db:
        db.execute("UPDATE usage SET amount=2 WHERE attempt=?", (attempt,))
        db.execute("INSERT INTO usage VALUES(?,?,?,0)", (attempt, "unproved-usage", 3))
    proof = audit()
    assert proof["usage"] == {"reserve_units": 5, "recorded_units": 2,
                              "coverage_verified": False, "held_units": 3}


def test_missing_local_gateway_history_is_explicit(history):
    audit, _, gateway, _ = history
    with gateway.db() as db:
        db.execute("DELETE FROM turns")
        db.execute("DELETE FROM observed")
    proof = audit()
    assert proof["status"] == "unresolved" and proof["reason"] == "gateway_callback_missing"
    assert proof["usage"]["held_units"] == 5
