"""Prove permanent field admission through the ordinary PrivateBridge transaction."""

from contextlib import closing
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace

import pytest


def pin(raw):
    return sha256(raw).hexdigest()


@pytest.fixture
def field(tmp_path, monkeypatch):
    runtime = Path(__file__).resolve().parents[5] / "collaboration-runtime" / "src"
    monkeypatch.syspath_prepend(str(runtime))
    from collab_runtime.store import Rejected
    from private_feishu_service import PrivateBridge
    from test_private_feishu_service import event, setup
    import private_field_admission as intake

    config, policy = setup(tmp_path)
    goal = "【测试】Use the frozen native input."
    templates = {
        label: json.dumps(dict(lead="mac", group_demand_alignment_v1=True, field_window=label)).encode()
        for label in ("A", "B")
    }
    field_policy = {}
    gos = {}
    approval = tmp_path / "approval"
    approval.mkdir(mode=0o700)
    for label in ("A", "B"):
        scope = pin(label.encode())
        raw = (scope + "\n").encode()
        go = approval / label
        go.write_bytes(raw)
        go.chmod(0o400)
        marker = approval / (scope + ".launch-started")
        marker.write_bytes(raw)
        marker.chmod(0o400)
        gos[label] = (go, pin(raw))
        field_policy[label] = dict(mission=f"field-window-{label}", goal_sha256=pin(goal.encode()),
                                   template_sha256=pin(templates[label]), approval_scope_sha256=scope)

    pins = {"field_plan_sha256": pin(b"original frozen field plan"),
            "roster_sha256": intake.roster_sha256(config),
            "sender_deployment_sha256": pin(b"exact authorized sender deployment")}
    policy["field_admission_v1"] = dict(pins, budget=1000000, reserve=10000, windows=field_policy)
    bridge = PrivateBridge(config, policy)
    sender_db = tmp_path / "independent-sender.sqlite"
    with closing(sqlite3.connect(sender_db)) as db, db:
        db.execute("CREATE TABLE outbox(id TEXT PRIMARY KEY, projection TEXT, native_message TEXT, recorded INTEGER)")

    def arm(label, current=None, **overrides):
        args = dict(goal=goal, template_bytes=templates[label], original_go=gos[label])
        return intake.arm_field_window(current or bridge, label, **(args | overrides))

    def packet(prepared, label="A"):
        return event(prepared["text"], sender_type="app", sender_id="cli-ubuntu", message_id=f"om_{label}123")

    def ack(prepared, label="A"):
        native = packet(prepared, label)["message_id"]
        return dict(projection_id=prepared["projection_id"], native_message=native, recorded=1)

    def sender_ack(prepared, label="A"):
        data = ack(prepared, label)
        sender = bridge.authenticate("Bearer " + config["nodes"]["ubuntu"]["token"])
        with closing(sqlite3.connect(sender_db)) as db, db:
            db.execute("INSERT INTO outbox VALUES(?,?,?,0)",
                       (prepared["projection_id"], json.dumps(prepared), data["native_message"]))
        return bridge.project(sender, dict(projection_id=data["projection_id"],
                                           chat_id="oc-ubuntu", message_id=data["native_message"]))

    def record_sender(prepared):
        with closing(sqlite3.connect(sender_db)) as db, db:
            db.execute("UPDATE outbox SET recorded=1 WHERE id=?", (prepared["projection_id"],))

    def resolve_ack(**requested):
        assert {key: requested[key] for key in pins} == pins
        with closing(sqlite3.connect(sender_db.as_uri() + "?mode=ro", uri=True)) as db:
            row = db.execute("SELECT projection,native_message,recorded FROM outbox WHERE id=?",
                             (requested["projection"]["projection_id"],)).fetchone()
        if row is None:
            return None
        projection, native, recorded = row
        return intake.OriginalSenderAck(json.loads(projection), native, recorded, **pins)

    def release(label, current=None, *, resolver=resolve_ack):
        return intake.release_field_window(current or bridge, label, resolve_original_ack=resolver)

    def snapshot():
        with bridge.kernel.store.transaction(write=False) as db:
            return tuple(db.iterdump())

    return SimpleNamespace(bridge=bridge, arm=arm, ack=ack, packet=packet, sender_ack=sender_ack,
                           policy=policy, config=config, intake=intake, snapshot=snapshot, event=event,
                           Rejected=Rejected, PrivateBridge=PrivateBridge, go=gos, release=release,
                           record_sender=record_sender, resolve_ack=resolve_ack)


def test_original_ack_and_proof_gate_the_normal_dispatcher_after_restart(field, monkeypatch):
    import private_feishu_service

    with pytest.raises(field.Rejected):
        field.arm("B")
    prepared = field.arm("A")
    again = field.snapshot()
    with pytest.raises(field.Rejected):
        field.arm("A")
    assert field.snapshot() == again

    def before_ack(*_):
        pytest.fail("an armed window without an original job must not run or send")

    field.bridge.process("field-window-A", before_ack, before_ack)
    with pytest.raises(field.Rejected, match="not_found"):
        field.bridge.process("ordinary-missing", before_ack, before_ack)
    assert field.snapshot() == again
    assert not (field.bridge.root / "field-window-A").exists()

    packet = field.packet(prepared)
    assert field.bridge.inbound("mac", packet) == {"action": "retry"}
    with pytest.raises(field.Rejected):
        field.release("A")
    assert field.sender_ack(prepared) == {"action": "recorded"}
    assert field.bridge.inbound("mac", packet) == {"action": "private_queued", "mission_id": "field-window-A"}

    restarted = field.PrivateBridge(field.config, field.policy)
    assert restarted.inbound("mac", packet) == {"action": "private_queued", "mission_id": "field-window-A"}
    assert not (restarted.root / "field-window-A").exists()
    work = []
    replies = []

    def run(_, contract):
        work.append(contract)
        return dict(body="private test result", native_session_id="s", native_turn_id="summary", evidence_sha256="a" * 64)

    def reply(delivery):
        replies.append(delivery)
        return "om_testReply"

    class StopAfterOnePoll:
        def clear(self):
            pass

        def set(self):
            pass

        def wait(self, _):
            raise StopIteration

    restarted.wake = StopAfterOnePoll()
    monkeypatch.setattr(private_feishu_service, "run_private", run)
    before = field.snapshot()
    restarted.process("field-window-A", run, reply)
    with pytest.raises(StopIteration):
        restarted.serve_jobs(reply)
    assert field.snapshot() == before and not work and not replies

    with pytest.raises(field.Rejected, match="field_sender_ack_unverified"):
        field.release("A", restarted)
    field.record_sender(prepared)
    with pytest.raises(field.Rejected, match="field_sender_ack_unverified"):
        field.release("A", restarted, resolver=lambda **scope: replace(field.resolve_ack(**scope), native_message="om_foreign"))
    assert field.snapshot() == before
    proof = field.release("A", restarted)
    assert proof["projection_id"] == prepared["projection_id"] and proof["trigger_message_id"] == "om_A123"
    after = field.snapshot()
    assert field.release("A", restarted) == proof
    assert field.snapshot() == after
    with pytest.raises(field.Rejected):
        field.arm("B")

    with pytest.raises(StopIteration):
        restarted.serve_jobs(reply)
    assert len(work) == len(replies) == 1 and work[0]["field_window"] == "A"
    assert field.arm("B", current=restarted)["projection_id"] != prepared["projection_id"]


def test_held_start_survives_disabled_policy_and_normal_callbacks_continue(field):
    prepared = field.arm("A")
    field.sender_ack(prepared)
    lead = field.bridge.authenticate("Bearer " + field.config["nodes"]["mac"]["token"])
    field.bridge.inbound(lead, field.packet(prepared))
    ordinary = field.PrivateBridge(field.config, {key: value for key, value in field.policy.items()
                                                  if key != "field_admission_v1"})

    def forbidden(*_):
        pytest.fail("a durable held job must not run or send")

    before = field.snapshot()
    ordinary.process("field-window-A", forbidden, forbidden)
    with pytest.raises(field.Rejected, match="field_start_not_armed"):
        ordinary.inbound(lead, field.packet(prepared))
    assert field.snapshot() == before
    unrelated = field.event("[Mission private-other] An unrelated authorized start.")
    assert ordinary.inbound(lead, unrelated)["action"] == "private_queued"
    with ordinary.kernel.store.transaction(write=False) as db:
        assert [row["mission"] for row in field.intake.due_jobs(db, 10**10)] == ["private-other"]


def test_private_field_writes_need_original_retained_approval_and_reserved_bot_projection(field):
    before = field.snapshot()
    with pytest.raises(field.Rejected):
        field.arm("A", original_go=field.go["B"])
    with pytest.raises(field.Rejected):
        field.arm("A", template_bytes=b'{"lead":"mac"}')
    with pytest.raises(field.Rejected):
        field.bridge.prepare_start("field-window-A", "unscoped start")
    with pytest.raises(field.Rejected):
        field.bridge.inbound("mac", field.event("[Mission field-window-A] Wrong human path."))
    assert field.snapshot() == before


def test_controller_ack_alone_cannot_open_held_job(field):
    prepared = field.arm("A")
    field.sender_ack(prepared)
    field.bridge.inbound("mac", field.packet(prepared))
    before = field.snapshot()
    with pytest.raises(TypeError):
        field.intake.release_field_window(field.bridge, "A", ack=field.ack(prepared))
    with pytest.raises(field.Rejected, match="field_sender_ack_unverified"):
        field.release("A")
    assert field.snapshot() == before


@pytest.mark.parametrize("changed", ["roster", "budget", "reserve"])
def test_existing_go_cannot_arm_with_changed_runtime_scope(field, changed):
    if changed == "roster":
        field.bridge.config["nodes"]["ubuntu"]["chat_id"] = "oc_other"
    else:
        field.bridge.config[changed] = 20_000
    before = field.snapshot()
    with pytest.raises(field.Rejected):
        field.arm("A")
    assert field.snapshot() == before


def test_durable_contract_is_rechecked_after_the_independent_read(field):
    prepared = field.arm("A")
    field.sender_ack(prepared)
    field.bridge.inbound("mac", field.packet(prepared))
    field.record_sender(prepared)

    def conflicting_read(**scope):
        proof = field.resolve_ack(**scope)
        with field.bridge.kernel.store.transaction() as db:
            db.execute("UPDATE feishu_contracts SET budget=budget+1 WHERE mission='field-window-A'")
        return proof

    with pytest.raises(field.Rejected, match="field_budget_mismatch"):
        field.release("A", resolver=conflicting_read)
    with field.bridge.kernel.store.transaction(write=False) as db:
        assert db.execute("SELECT state FROM private_field_admissions").fetchone()[0] == "held"
        assert not field.intake.due_jobs(db, 10**10)


def test_cold_reconciliation_uses_only_retained_original_callback_after_sender_ack(field):
    prepared = field.arm("A")
    packet = field.packet(prepared)
    assert field.bridge.inbound("mac", packet) == {"action": "retry"}
    field.sender_ack(prepared)
    field.record_sender(prepared)
    restarted = field.PrivateBridge(field.config, field.policy)
    assert restarted.held("mac", {}) == {"events": [packet]}
    before = field.resolve_ack(
        projection=prepared, native_message=packet["message_id"],
        **{key: field.policy["field_admission_v1"][key]
           for key in ("field_plan_sha256", "roster_sha256", "sender_deployment_sha256")},
    )

    proof = field.release("A", restarted)
    assert proof["trigger_message_id"] == packet["message_id"]
    assert restarted.held("mac", {}) == {"events": []}
    committed = field.snapshot()
    assert field.release("A", restarted) == proof
    assert field.snapshot() == committed
    assert before.recorded == 1
    assert not (restarted.root / "field-window-A").exists()


def test_recorded_sender_without_an_original_retained_callback_cannot_reconcile(field):
    prepared = field.arm("A")
    field.sender_ack(prepared)
    field.record_sender(prepared)
    before = field.snapshot()

    def unexpected(**_scope):
        pytest.fail("a missing original callback cannot drive the sender resolver")

    with pytest.raises(field.Rejected):
        field.release("A", resolver=unexpected)
    assert field.snapshot() == before


@pytest.mark.parametrize("stop", ["pause", "close"])
def test_collaboration_control_during_sender_readback_keeps_original_held(field, stop):
    prepared = field.arm("A")
    field.sender_ack(prepared)
    field.bridge.inbound("mac", field.packet(prepared))
    field.record_sender(prepared)

    def stop_while_reading(**scope):
        receipt = field.resolve_ack(**scope)
        kernel = field.bridge.kernel
        if stop == "pause":
            kernel.control("field-window-A", "pause", 1)
        else:
            kernel.close_collaboration("field-window-A", "operator", 1)
        return receipt

    with pytest.raises(field.Rejected, match="field_dispatch_control_changed"):
        field.release("A", resolver=stop_while_reading)
    with field.bridge.kernel.store.transaction(write=False) as db:
        assert db.execute("SELECT state FROM private_field_admissions").fetchone()[0] == "held"
        assert db.execute("SELECT cancel_requested FROM attempts").fetchone()[0] == 1
        assert not field.intake.due_jobs(db, 10**10)


def test_pause_after_release_and_while_acquiring_dispatch_lock_blocks_new_work(field, monkeypatch):
    import private_feishu_service

    prepared = field.arm("A")
    field.sender_ack(prepared)
    field.bridge.inbound("mac", field.packet(prepared))
    field.record_sender(prepared)
    field.release("A")
    real_flock = private_feishu_service.fcntl.flock

    def pause_under_lock(file, operation):
        real_flock(file, operation)
        field.bridge.kernel.control("field-window-A", "pause", 1)

    def forbidden(*_):
        pytest.fail("new provider work must stay behind the current mission control fence")

    monkeypatch.setattr(private_feishu_service.fcntl, "flock", pause_under_lock)
    field.bridge.process("field-window-A", forbidden, forbidden)
    with field.bridge.kernel.store.transaction(write=False) as db:
        assert not field.intake.due_jobs(db, 10**10)
        assert not db.execute("SELECT 1 FROM journal WHERE event='private_field_dispatch_claimed'").fetchone()
    field.bridge.kernel.control("field-window-A", "resume", 2)
    with field.bridge.kernel.store.transaction(write=False) as db:
        assert not field.intake.due_jobs(db, 10**10)


def test_already_settled_original_reply_can_deliver_after_pause(field):
    prepared = field.arm("A")
    field.sender_ack(prepared)
    field.bridge.inbound("mac", field.packet(prepared))
    field.record_sender(prepared)
    field.release("A")
    delivered = []

    def run(*_):
        return dict(body="exact private result", native_session_id="s", native_turn_id="summary", evidence_sha256="a" * 64)

    def lose_ack(delivery):
        delivered.append(delivery)
        raise OSError("first reply ACK unavailable")

    with pytest.raises(OSError):
        field.bridge.process("field-window-A", run, lose_ack)
    field.bridge.kernel.control("field-window-A", "pause", 1)

    def forbidden(*_):
        pytest.fail("a saved completion must not rerun the original turn")

    def reply(delivery):
        delivered.append(delivery)
        return "om_testReply"

    with field.bridge.kernel.store.transaction(write=False) as db:
        assert [row["mission"] for row in field.intake.due_jobs(db, 10**10)] == ["field-window-A"]
    field.bridge.process("field-window-A", forbidden, reply)
    assert len(delivered) == 2 and delivered[0] == delivered[1]
    with field.bridge.kernel.store.transaction(write=False) as db:
        assert db.execute("SELECT count(*) FROM journal WHERE event='private_field_dispatch_claimed'").fetchone()[0] == 1
        assert not field.intake.due_jobs(db, 10**10)
