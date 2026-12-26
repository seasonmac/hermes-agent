"""Verify native Feishu intake with the pinned SDK models and an ordinary v6 ledger."""

from dataclasses import asdict, replace
import json
from pathlib import Path
from types import SimpleNamespace

import pytest


NOW = 1_800_000_001
MESSAGE_MS = (NOW - 1) * 1000 + 321


@pytest.fixture
def unregistered_intake(tmp_path, monkeypatch):
    sdk = pytest.importorskip("lark_oapi.api.im.v1")
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[5] / "collaboration-runtime" / "src"))
    from collab_runtime.kernel import Kernel
    from collab_runtime.store import Rejected, digest
    from c4_authorized_commands import Command, ScopedGrant, SubscriptionTarget, VerifiedOperator
    import c4_feishu_command_intake as entry

    kernel = Kernel(tmp_path / "ledger.sqlite", clock=lambda: NOW)
    kernel.bootstrap("mission", "collaboration", ("author", "reader"), 20)
    scope = entry.FeishuCommandScope("tenant", "cli_command", "oc_group", "ou_own_bot")
    principal = VerifiedOperator(scope.tenant, scope.app, scope.chat, "ou_human", "reader")
    target = SubscriptionTarget("sources", "author", "reader", 0)
    command = Command("mission", "collaboration", 1, "subscription_set", target, enabled=True)
    grant = ScopedGrant("grant", digest("trusted-grant"), principal, command.mission, command.collaboration,
                        1, command.action, target, NOW - 2, NOW + 2, enabled=True)
    content = json.dumps({"text": "@_user_1 [MissionC4 " + digest(asdict(command)) + "]"})
    event = sdk.P2ImMessageReceiveV1({
        "schema": "2.0", "header": {"app_id": scope.app, "tenant_key": scope.tenant, "event_id": "event-native",
                                        "event_type": "im.message.receive_v1", "create_time": str(MESSAGE_MS + 42)},
        "event": {"sender": {"sender_id": {"open_id": principal.subject}, "sender_type": "user", "tenant_key": scope.tenant},
                  "message": {"chat_id": scope.chat, "chat_type": "group", "message_type": "text", "message_id": "om_original",
                              "content": content, "create_time": str(MESSAGE_MS),
                              "mentions": [{"key": "@_user_1", "id": {"open_id": scope.bot_open_id}, "tenant_key": scope.tenant}]}},
    })
    response = sdk.GetMessageResponse({
        "code": 0, "data": {"items": [{
            "message_id": "om_original", "chat_id": scope.chat, "msg_type": "text", "create_time": MESSAGE_MS,
            "deleted": False, "updated": False, "body": {"content": content},
            "sender": {"id": principal.subject, "id_type": "open_id", "sender_type": "user", "tenant_key": scope.tenant},
            "mentions": [{"key": "@_user_1", "id": scope.bot_open_id, "id_type": "open_id", "tenant_key": scope.tenant}],
        }]},
    })
    calls = []

    def read_message(receiving, message_id):
        calls.append((receiving, message_id))
        return response

    def apply(**overrides):
        arguments = dict(scope=scope, event=event, command=command, grant=grant, read_message=read_message)
        return entry.apply_feishu_command(kernel, **{**arguments, **overrides})

    def snapshot():
        with kernel.store.transaction(write=False) as db:
            return tuple(db.iterdump())

    return SimpleNamespace(entry=entry, kernel=kernel, scope=scope, event=event, response=response, command=command,
                           grant=grant, apply=apply, snapshot=snapshot, calls=calls, Rejected=Rejected)


def register(intake, grant=None, *, authority=None):
    from c4_authorized_commands import register_individual_grant
    from collab_runtime.store import digest

    grant = intake.grant if grant is None else grant
    register_individual_grant(
        intake.kernel, grant=grant, expected_authorization_sha256=(
            intake.grant.authorization_sha256 if authority is None else authority),
        expected_grant_sha256=digest(asdict(grant)),
    )


def revoke(intake):
    from c4_authorized_commands import revoke_individual_grant

    revoke_individual_grant(intake.kernel, grant_id=intake.grant.grant_id,
                            expected_authorization_sha256=intake.grant.authorization_sha256)


@pytest.fixture
def intake(unregistered_intake):
    register(unregistered_intake)
    return unregistered_intake


def test_unregistered_typed_grant_does_not_read_native_message(unregistered_intake):
    intake = unregistered_intake
    before = intake.snapshot()
    with pytest.raises(intake.Rejected, match="unauthorized_c4_command"):
        intake.apply()
    assert intake.calls == [] and intake.snapshot() == before


def test_revocation_inside_native_readback_cannot_commit_subscription(intake):
    after_revocation = []

    def readback(_scope, _message):
        revoke(intake)
        after_revocation.append(intake.snapshot())
        return intake.response

    with pytest.raises(intake.Rejected, match="unauthorized_c4_command"):
        intake.apply(read_message=readback)
    assert after_revocation == [intake.snapshot()]


@pytest.mark.parametrize("already_applied", [False, True])
def test_persisted_revocation_denies_fresh_command_and_exact_receipt_replay(intake, already_applied):
    if already_applied:
        assert intake.apply() == {"version": 1, "enabled": True}
    revoke(intake)
    before = intake.snapshot()
    with pytest.raises(intake.Rejected, match="unauthorized_c4_command"):
        intake.apply()
    assert len(intake.calls) == int(already_applied)
    assert intake.snapshot() == before


def test_registry_requires_independent_approval_and_never_rebinds_or_reactivates(unregistered_intake):
    intake = unregistered_intake
    before = intake.snapshot()
    with pytest.raises(intake.Rejected):
        register(intake, authority="0" * 64)
    assert intake.snapshot() == before
    register(intake)
    active = intake.snapshot()
    register(intake)
    assert intake.snapshot() == active
    with pytest.raises(intake.Rejected):
        register(intake, replace(intake.grant, expires_at=intake.grant.expires_at + 1))
    assert intake.snapshot() == active
    revoke(intake)
    after_revocation = intake.snapshot()
    revoke(intake)
    with pytest.raises(intake.Rejected):
        register(intake)
    assert intake.snapshot() == after_revocation


@pytest.mark.parametrize("change", ["id", "expiry", "subject", "revoked"])
def test_approval_is_permanently_reserved_to_original_grant_scope(intake, change):
    if change == "revoked":
        revoke(intake)
    alternate = replace(intake.grant, grant_id="alternate-grant")
    if change == "expiry":
        alternate = replace(alternate, expires_at=alternate.expires_at + 1)
    if change == "subject":
        alternate = replace(alternate, principal=replace(alternate.principal, subject="ou_other_human"))
    before = intake.snapshot()
    with pytest.raises(intake.Rejected):
        register(intake, alternate)
    assert intake.snapshot() == before


def test_registration_rejects_mismatched_independent_normalized_pin(unregistered_intake):
    from c4_authorized_commands import register_individual_grant

    intake = unregistered_intake
    before = intake.snapshot()
    with pytest.raises(intake.Rejected):
        register_individual_grant(intake.kernel, grant=intake.grant,
                                  expected_authorization_sha256=intake.grant.authorization_sha256,
                                  expected_grant_sha256="0" * 64)
    assert intake.snapshot() == before


@pytest.mark.parametrize("registry_enabled", [False, True])
def test_legacy_command_cannot_bypass_revocation_when_registry_enabled(unregistered_intake, registry_enabled):
    from c4_authorized_commands import apply_command
    from collab_runtime.store import digest

    intake = unregistered_intake
    if registry_enabled:
        register(intake)
        assert intake.apply() == {"version": 1, "enabled": True}
        revoke(intake)
    grant, command = intake.grant, intake.command
    receipt, _, _ = intake.entry._native_evidence(
        intake.scope, intake.event, grant.principal, digest(asdict(command)), NOW)
    if registry_enabled:
        before = intake.snapshot()
        with pytest.raises(intake.Rejected, match="unauthorized_c4_command"):
            apply_command(intake.kernel, command=command, principal=grant.principal, receipt=receipt, grant=grant)
        assert intake.snapshot() == before
    else:
        assert apply_command(intake.kernel, command=command, principal=grant.principal,
                             receipt=receipt, grant=grant) == {"version": 1, "enabled": True}


def test_exact_native_message_applies_once_and_replays_one_immutable_result(intake):
    result = intake.apply()
    assert result == {"version": 1, "enabled": True}
    after = intake.snapshot()
    assert intake.apply() == result
    assert intake.snapshot() == after
    assert intake.calls == [(intake.scope, "om_original")] * 2
    assert intake.kernel.messages("mission") == []


def test_readback_json_formatting_does_not_change_exact_authored_text(intake):
    body = intake.response.data.items[0].body
    original = body.content
    body.content = json.dumps(json.loads(original), separators=(",", ":"))
    assert body.content != original
    assert intake.apply() == {"version": 1, "enabled": True}

    # The independently read envelope still requires exactly one text field.
    after = intake.snapshot()
    body.content = '{"text":"an alternate value",' + original[1:]
    with pytest.raises(intake.Rejected, match="feishu_readback_unverified"):
        intake.apply()
    assert intake.snapshot() == after


@pytest.mark.parametrize("changed", ["event_id", "tenant", "sender", "bot", "time", "body", "revoked"])
def test_invalid_original_and_grant_do_not_look_up_or_mutate(intake, changed):
    original = intake.snapshot()
    overrides = {}
    event = intake.event
    if changed == "event_id":
        event.header.event_id = None
    elif changed == "tenant":
        event.header.tenant_key = "foreign"
    elif changed == "sender":
        event.event.sender.sender_id.open_id = "ou_other_human"
    elif changed == "bot":
        event.event.message.mentions[0].id.open_id = "ou_other_bot"
    elif changed == "time":
        event.event.message.create_time = str((NOW - 3) * 1000)
    elif changed == "body":
        event.event.message.content = '{"text":"wrong","text":"[MissionC4 forged]"}'
    else:
        overrides["grant"] = replace(intake.grant, revoked=True)
    with pytest.raises(intake.Rejected):
        intake.apply(**overrides)
    assert not intake.calls
    assert intake.snapshot() == original


@pytest.mark.parametrize("changed", ["message", "group", "author", "time", "content", "mention", "edited"])
def test_readback_must_independently_confirm_the_exact_unchanged_original(intake, changed):
    original = intake.snapshot()
    row = intake.response.data.items[0]
    changed_field = {
        "message": (row, "message_id", "om_else"),
        "group": (row, "chat_id", "oc_else"),
        "author": (row.sender, "id", "ou_else"),
        "time": (row, "create_time", MESSAGE_MS + 1),
        "content": (row.body, "content", '{"text":"other"}'),
        "mention": (row.mentions[0], "id", "ou_other_bot"),
        "edited": (row, "updated", True),
    }
    target, key, value = changed_field[changed]
    setattr(target, key, value)
    with pytest.raises(intake.Rejected, match="feishu_readback_unverified"):
        intake.apply()
    assert intake.calls == [(intake.scope, "om_original")]
    assert intake.snapshot() == original


def test_receive_sdk_request_is_bound_to_configured_app_before_lookup(intake, monkeypatch):
    from lark_oapi import Client
    from lark_oapi.api.im.v1 import GetMessageRequest

    client = Client.builder().app_id(intake.scope.app).app_secret("offline-test-only").build()
    requests = []

    def get(request):
        requests.append(request)
        return intake.response

    monkeypatch.setattr(client.im.v1.message, "get", get)
    readback = intake.entry.receiving_app_readback(client)
    with pytest.raises(intake.Rejected, match="feishu_readback_app_unverified"):
        readback(replace(intake.scope, app="cli_foreign"), "om_original")
    assert not requests
    assert intake.apply(read_message=readback) == {"version": 1, "enabled": True}
    (request,) = requests
    assert type(request) is GetMessageRequest
    assert (request.message_id, request.user_id_type) == ("om_original", "open_id")


def test_authorization_expiring_during_readback_does_not_commit(intake):
    original = intake.snapshot()

    def readback(_scope, _message):
        intake.kernel.clock = lambda: intake.grant.expires_at
        return intake.response

    with pytest.raises(intake.Rejected, match="unauthorized_c4_command"):
        intake.apply(read_message=readback)
    assert intake.snapshot() == original


@pytest.mark.parametrize(("name", "args"), [
    ("NoAuthorizationException", ("synthetic authorization details",)),
    ("ObtainAccessTokenException", ("token failure", 40001, "synthetic token details")),
    ("UnmarshalException", ("response object", "invalid response", "data")),
])
def test_sdk_auth_or_response_failure_returns_bounded_refusal_without_commit(intake, name, args):
    from lark_oapi.core import exception

    before = intake.snapshot()

    def readback(_scope, _message):
        raise getattr(exception, name)(*args)

    with pytest.raises(intake.Rejected, match="^feishu_readback_unavailable$"):
        intake.apply(read_message=readback)
    assert intake.snapshot() == before


def test_receiving_client_requires_the_supported_self_built_app(intake):
    from lark_oapi import AppType, Client

    client = Client.builder().app_id(intake.scope.app).app_secret("offline-test-only").app_type(AppType.ISV).build()
    with pytest.raises(intake.Rejected, match="^feishu_readback_app_unverified$"):
        intake.entry.receiving_app_readback(client)
