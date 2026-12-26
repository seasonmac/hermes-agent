"""Exercise verified local commands with the real collaboration ledger."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from pathlib import Path
from sqlite3 import IntegrityError

import pytest

from collab_runtime.kernel import Kernel
from collab_runtime.store import Rejected, digest
from test_c4_field_boundary import _config, _event
from test_context_subscription import inbox, ledger, publish
from test_work_handoff import planned_work


def operator(member, subject=None):
    from c4_authorized_commands import VerifiedOperator

    return VerifiedOperator(
        "tenant", "app", "chat", subject or f"person-{member}", member
    )


def verified(command, actor, message, *, occurred_at=100):
    from c4_authorized_commands import NativeCommandReceipt, ScopedGrant

    receipt = NativeCommandReceipt(
        actor.tenant,
        actor.app,
        actor.chat,
        actor.subject,
        message,
        digest(asdict(command)),
        digest(["exact-native-message", message]),
        occurred_at=occurred_at,
    )
    grant = ScopedGrant(
        "scoped-grant",
        digest(["trusted-grant", asdict(command)]),
        actor,
        command.mission,
        command.collaboration,
        command.collaboration_version,
        command.action,
        command.target,
        90,
        120,
        enabled=command.enabled,
    )
    return receipt, grant


def transfer(*, action="handoff_propose", **changes):
    from c4_authorized_commands import Command, HandoffTarget

    target = HandoffTarget("phase", 1, "inventory", 1, "worker", "lead", "offer", 1)
    return Command("mission", "inventory-audit", 1, action, replace(target, **changes))


def subscription(action, version, *, enabled=None):
    from c4_authorized_commands import Command, SubscriptionTarget

    target = SubscriptionTarget("sources", "author", "reader", version)
    return Command("mission", "collaboration", 1, action, target, enabled=enabled)


def apply(kernel, command, actor, receipt, grant):
    from c4_authorized_commands import apply_command

    return apply_command(
        kernel, command=command, principal=actor, receipt=receipt, grant=grant
    )


def journal(kernel, event):
    with kernel.store.transaction(write=False) as db:
        return db.execute(
            "SELECT count(*) FROM journal WHERE event=?", (event,)
        ).fetchone()[0]


def dump(kernel):
    with kernel.store.transaction(write=False) as db:
        return tuple(db.iterdump())


def test_verified_counterpart_accepts_original_offer_once_across_restart(planned_work):
    from c4_authorized_commands import HandoffConfirmation

    kernel, _ = planned_work
    kernel.clock = lambda: 100
    owner, successor = operator("worker"), operator("lead")
    command = transfer()
    proposed = apply(kernel, command, owner, *verified(command, owner, "msg-propose"))
    accept = replace(
        transfer(action="handoff_accept"),
        confirmation=HandoffConfirmation(**proposed["confirmation"]),
    )
    accepted_args = verified(accept, successor, "msg-accept")
    before = kernel.status("mission")

    def run():
        return apply(
            Kernel(kernel.store.path, clock=lambda: 100),
            accept,
            successor,
            *accepted_args,
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: run(), range(2)))
    assert results[0] == results[1]
    assert (results[0]["owner"], results[0]["owner_version"]) == ("lead", 2)
    assert run() == results[0]
    assert (
        journal(kernel, "handoff_proposed") == journal(kernel, "handoff_accepted") == 1
    )
    assert journal(kernel, "c4_command_applied") == 2
    after = kernel.status("mission")
    assert (
        before["reserved"] == after["reserved"]
        and before["attempts"] == after["attempts"]
    )
    assert not kernel.messages("mission")
    with kernel.store.transaction(write=False) as db:
        assert (
            db.execute("SELECT owner FROM steps WHERE id='inventory'").fetchone()[0]
            == "lead"
        )


@pytest.mark.parametrize(
    "case",
    [
        "node",
        "other_actor",
        "other_chat",
        "other_mission",
        "changed_body",
        "stale_step",
        "stale_phase",
        "stale_owner",
        "stale_collaboration",
        "expired_grant",
        "revoked_grant",
    ],
)
def test_rejected_native_scope_and_stale_version_leave_same_ledger(planned_work, case):
    kernel, _ = planned_work
    kernel.clock = lambda: 100
    actor, command = operator("worker"), transfer()
    if case in ("stale_step", "stale_phase", "stale_owner"):
        field = {
            "stale_step": "step_revision",
            "stale_phase": "phase_version",
            "stale_owner": "owner_version",
        }[case]
        command = transfer(**{field: 2})
    if case == "stale_collaboration":
        command = replace(command, collaboration_version=2)
    receipt, grant = verified(command, actor, "msg-propose")
    if case == "node":
        actor = "worker"
    if case == "other_actor":
        actor = operator("worker", "unrelated-person")
    if case == "other_chat":
        receipt = replace(receipt, chat="unrelated-chat")
    if case == "other_mission":
        grant = replace(grant, mission="unrelated-mission")
    if case == "changed_body":
        receipt = replace(receipt, command_sha256=digest("some other native command"))
    if case == "expired_grant":
        grant = replace(grant, expires_at=100)
    if case == "revoked_grant":
        grant = replace(grant, revoked=True)
    before = dump(kernel)
    with pytest.raises(Rejected, match="unauthorized_c4_command|revision_conflict"):
        apply(kernel, command, actor, receipt, grant)
    assert dump(kernel) == before


def test_reused_native_event_cannot_authorize_a_new_command(planned_work):
    kernel, _ = planned_work
    kernel.clock = lambda: 100
    actor, first = operator("worker"), transfer()
    apply(kernel, first, actor, *verified(first, actor, "same-event"))
    second = transfer(handoff_id="another-offer")
    before = dump(kernel)
    with pytest.raises(Rejected, match="c4_command_conflict"):
        apply(kernel, second, actor, *verified(second, actor, "same-event"))
    assert dump(kernel) == before


def test_same_native_message_across_receiving_apps_cannot_reapply_or_read_result(
    planned_work,
):
    kernel, _ = planned_work
    kernel.clock = lambda: 100
    actor, command = operator("worker"), transfer()
    original = verified(command, actor, "original-native-message")
    result = apply(kernel, command, actor, *original)
    other_app = replace(actor, app="second-authorized-app")
    alternate = verified(command, other_app, "original-native-message")
    before = dump(kernel)
    with pytest.raises(Rejected, match="c4_command_conflict"):
        apply(kernel, command, other_app, *alternate)
    reopened = Kernel(kernel.store.path, clock=kernel.clock)
    assert apply(reopened, command, actor, *original) == result
    assert journal(reopened, "c4_command_applied") == 1
    assert dump(reopened) == before


def test_command_receipt_failure_rolls_back_original_business_mutation(planned_work):
    from c4_authorized_commands import HandoffConfirmation

    kernel, _ = planned_work
    kernel.clock = lambda: 100
    owner, successor = operator("worker"), operator("lead")
    proposal = transfer()
    offer = apply(kernel, proposal, owner, *verified(proposal, owner, "offer-event"))
    command = replace(
        transfer(action="handoff_accept"),
        confirmation=HandoffConfirmation(**offer["confirmation"]),
    )
    args = verified(command, successor, "accept-event")
    with kernel.store.transaction() as db:
        db.execute("""CREATE TRIGGER fail_command_receipt BEFORE INSERT ON journal
                      WHEN NEW.event='c4_command_applied'
                      BEGIN SELECT RAISE(ABORT, 'fixture receipt error'); END""")
    before = dump(kernel)
    with pytest.raises(IntegrityError, match="fixture receipt error"):
        apply(kernel, command, successor, *args)
    assert dump(kernel) == before
    assert journal(kernel, "handoff_accepted") == 0
    with kernel.store.transaction() as db:
        db.execute("DROP TRIGGER fail_command_receipt")
    assert apply(kernel, command, successor, *args)["owner"] == "lead"


def test_private_group_aggregate_is_denied_by_authoritative_job_table(tmp_path):
    from private_feishu_service import PrivateBridge

    config = _config(tmp_path)
    template = tmp_path / "private.json"
    template.write_bytes(b'{"lead":"lead","slots":8}')
    template.chmod(0o600)
    bridge = PrivateBridge(
        config,
        {
            "template": str(template),
            "mission_prefix": "research-",
            "state_root": str(tmp_path / "private"),
        },
    )
    bridge.kernel.clock = lambda: 100
    assert (
        bridge.inbound("lead", _event("research-private"))["action"] == "private_queued"
    )
    with bridge.kernel.store.transaction(write=False) as db:
        collaboration_id = db.execute(
            "SELECT collaboration FROM missions WHERE id='research-private'"
        ).fetchone()[0]
        job_path = Path(
            db.execute(
                "SELECT directory FROM private_group_storage WHERE mission='research-private'"
            ).fetchone()[0]
        )
    command = subscription("subscription_set", 0, enabled=True)
    command = replace(
        command,
        mission="research-private",
        collaboration=collaboration_id,
        target=replace(command.target, publisher="peer", subscriber="lead"),
    )
    actor = operator("lead")
    before = dump(bridge.kernel)
    with pytest.raises(Rejected, match="private_c4_scope"):
        apply(bridge.kernel, command, actor, *verified(command, actor, "private-msg"))
    assert dump(bridge.kernel) == before
    assert not job_path.exists()


def test_read_stays_read_only_and_replay_never_reveals_revoked_context(ledger):
    kernel, now = ledger
    actor = operator("reader")
    enable = subscription("subscription_set", 0, enabled=True)
    assert apply(kernel, enable, actor, *verified(enable, actor, "msg-enable")) == {
        "version": 1,
        "enabled": True,
    }
    publication = publish(inbox(kernel))
    read = subscription("subscription_read", 1)
    read_args = verified(read, actor, "msg-pull")
    before = dump(kernel)
    assert apply(kernel, read, actor, *read_args) == [publication]
    assert dump(kernel) == before
    now[0] = 110
    assert apply(kernel, read, actor, *read_args) == []
    assert dump(kernel) == before
    revoke = subscription("subscription_set", 1, enabled=False)
    revoke_args = verified(revoke, actor, "msg-revoke")
    assert apply(kernel, revoke, actor, *revoke_args) == {
        "version": 2,
        "enabled": False,
    }
    assert apply(kernel, revoke, actor, *revoke_args) == {
        "version": 2,
        "enabled": False,
    }
    with pytest.raises(Rejected, match="revision_conflict"):
        apply(kernel, read, actor, *read_args)
    assert journal(kernel, "c4_command_applied") == 2
    assert not kernel.messages("mission") and not kernel.status("mission")["attempts"]


@pytest.mark.parametrize("revoked", [False, True])
def test_prior_mutation_receipt_requires_current_grant(planned_work, revoked):
    kernel, _ = planned_work
    now = [100]
    kernel.clock = lambda: now[0]
    actor, command = operator("worker"), transfer()
    receipt, grant = verified(command, actor, "prior-c4-command")
    original = apply(kernel, command, actor, receipt, grant)
    assert original["unresolved_work"]
    now[0] = 110
    before_replay = dump(kernel)
    assert apply(kernel, command, actor, receipt, grant) == original
    with pytest.raises(Rejected, match="c4_command_conflict"):
        apply(kernel, command, actor, replace(receipt, occurred_at=101), grant)
    assert dump(kernel) == before_replay
    if revoked:
        grant = replace(grant, revoked=True)
    else:
        now[0] = grant.expires_at
    before = dump(kernel)
    with pytest.raises(Rejected, match="unauthorized_c4_command"):
        apply(kernel, command, actor, receipt, grant)
    assert dump(kernel) == before


@pytest.mark.parametrize("occurred_at", [89, 101, True, False, 99.5, -1])
def test_native_occurrence_must_be_within_current_grant_and_clock(
    planned_work, occurred_at
):
    kernel, _ = planned_work
    kernel.clock = lambda: 100
    actor, command = operator("worker"), transfer()
    receipt, grant = verified(
        command, actor, "old-native-event", occurred_at=occurred_at
    )
    if type(occurred_at) is bool:
        grant = replace(grant, valid_from=0)
    before = dump(kernel)
    with pytest.raises(Rejected, match="unauthorized_c4_command"):
        apply(kernel, command, actor, receipt, grant)
    assert dump(kernel) == before
    assert (
        journal(kernel, "handoff_proposed")
        == journal(kernel, "c4_command_applied")
        == 0
    )


@pytest.mark.parametrize("occurred_at", [90, 100])
def test_native_occurrence_on_grant_start_or_current_second_is_allowed(
    planned_work, occurred_at
):
    kernel, _ = planned_work
    kernel.clock = lambda: 100
    actor, command = operator("worker"), transfer()
    assert (
        apply(
            kernel,
            command,
            actor,
            *verified(command, actor, "in-grant-event", occurred_at=occurred_at),
        )["handoff_id"]
        == "offer"
    )


def test_subscription_grant_cannot_invert_operation_or_refresh_stale_version(ledger):
    kernel, _ = ledger
    actor, enable = (
        operator("reader"),
        subscription("subscription_set", 0, enabled=True),
    )
    first_receipt, grant = verified(enable, actor, "enable-msg")
    disable = replace(enable, enabled=False)
    forged_receipt, _ = verified(disable, actor, "disable-msg")
    before = dump(kernel)
    with pytest.raises(Rejected, match="unauthorized_c4_command"):
        apply(kernel, disable, actor, forged_receipt, grant)
    assert dump(kernel) == before
    assert apply(kernel, enable, actor, first_receipt, grant)["version"] == 1
    assert apply(kernel, enable, actor, first_receipt, grant)["version"] == 1
    late_receipt, _ = verified(enable, actor, "fresh-msg-with-old-version")
    before = dump(kernel)
    with pytest.raises(Rejected, match="revision_conflict"):
        apply(kernel, enable, actor, late_receipt, grant)
    assert dump(kernel) == before
