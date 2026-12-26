"""Corroborate a captured Feishu human command before applying its scoped grant.

The controller supplies the route, pinned grant and exact command from trusted
configuration. The event comes from its authenticated SDK capture. The independent
readback must be made by that receiving app. Results go only to the local caller.
Current grant checks share the mission ledger transaction with the command.
"""

from dataclasses import asdict, dataclass
import json
import re

from lark_oapi import AppType, Client
from lark_oapi.api.im.v1 import GetMessageRequest, GetMessageResponse, P2ImMessageReceiveV1
from lark_oapi.core.exception import NoAuthorizationException, ObtainAccessTokenException, UnmarshalException

from collab_runtime import wire
from collab_runtime.store import Rejected, digest
from c4_authorized_commands import (
    Command,
    NativeCommandReceipt,
    ScopedGrant,
    VerifiedOperator,
    _authorize,
    _authorize_mission,
    _require_current_grant,
    apply_registered_command,
)


@dataclass(frozen=True)
class FeishuCommandScope:
    tenant: str
    app: str
    chat: str
    bot_open_id: str


def receiving_app_readback(client):
    """Bind the configured self-built receiving app to one native message readback."""
    if not isinstance(client, Client) or client.config is None or client.config.app_type is not AppType.SELF:
        raise Rejected("feishu_readback_app_unverified")

    def read_message(scope, message_id):
        if client.config.app_id != scope.app:
            raise Rejected("feishu_readback_app_unverified")
        request = GetMessageRequest.builder().message_id(message_id).user_id_type("open_id").build()
        return client.im.v1.message.get(request)

    return read_message


def _milliseconds(value):
    if isinstance(value, str) and re.fullmatch(r"[1-9][0-9]{0,15}", value):
        value = int(value)
    if type(value) is not int or not 0 < value < 10**16:
        raise ValueError("invalid native timestamp")
    return value


def _frame_matches(content, mention_key, command_hash):
    if not isinstance(content, str) or len(content) > 1024:
        return False
    # Object pairs distinguish a single exact field from duplicate keys and arrays.
    fields = json.loads(content, object_pairs_hook=list)
    return fields == [("text", f"{mention_key} [MissionC4 {command_hash}]")]


def _native_evidence(scope, event, principal, command_hash, now):
    if type(event) is not P2ImMessageReceiveV1 or event.schema != "2.0":
        raise Rejected("feishu_native_command_unverified")
    try:
        header = event.header
        message, sender = event.event.message, event.event.sender
        message_ms = _milliseconds(message.create_time)
        event_ms = _milliseconds(header.create_time)
        wire.ids(header.event_id, message.message_id)
        (mention,) = message.mentions
        if (
            (header.event_type, header.tenant_key, header.app_id)
            != ("im.message.receive_v1", scope.tenant, scope.app)
            or (message.chat_id, message.chat_type, message.message_type) != (scope.chat, "group", "text")
            or (sender.sender_type, sender.tenant_key, sender.sender_id.open_id)
            != ("user", scope.tenant, principal.subject)
            or (mention.id.open_id, mention.tenant_key) != (scope.bot_open_id, scope.tenant)
            or not isinstance(mention.key, str) or not re.fullmatch(r"@_user_[1-9][0-9]{0,5}", mention.key)
            or not message_ms <= event_ms or event_ms // 1000 > now
            or not _frame_matches(message.content, mention.key, command_hash)
        ):
            raise ValueError("native command fields differ")
    except (AttributeError, Rejected, TypeError, ValueError) as error:
        raise Rejected("feishu_native_command_unverified") from error
    native_digest = digest([
        scope.tenant, scope.app, scope.chat, header.event_id, event_ms, message.message_id, message_ms,
        principal.subject, scope.bot_open_id, mention.key, message.content,
    ])
    receipt = NativeCommandReceipt(scope.tenant, scope.app, scope.chat, principal.subject,
                                   message.message_id, command_hash, native_digest, message_ms // 1000)
    return receipt, message_ms, mention.key


def _verify_readback(response, scope, receipt, message_ms, mention_key):
    if type(response) is not GetMessageResponse or type(response.code) is not int or not response.success():
        raise Rejected("feishu_readback_unverified")
    try:
        (row,) = response.data.items
        (mention,) = row.mentions
        if (
            (row.message_id, row.chat_id, row.msg_type) != (receipt.message_id, scope.chat, "text")
            or (row.sender.id, row.sender.id_type, row.sender.sender_type, row.sender.tenant_key)
            != (receipt.subject, "open_id", "user", scope.tenant)
            or (mention.key, mention.id, mention.id_type, mention.tenant_key)
            != (mention_key, scope.bot_open_id, "open_id", scope.tenant)
            or _milliseconds(row.create_time) != message_ms
            or row.deleted is not False or row.updated is not False
            or not _frame_matches(row.body.content, mention_key, receipt.command_sha256)
        ):
            raise ValueError("original readback differs")
    except (AttributeError, TypeError, ValueError) as error:
        raise Rejected("feishu_readback_unverified") from error


def apply_feishu_command(kernel, *, scope, event, command, grant, read_message):
    """Read one original scoped message, then apply the current verified command once."""
    if (type(scope) is not FeishuCommandScope or type(command) is not Command or type(grant) is not ScopedGrant
            or type(grant.principal) is not VerifiedOperator):
        raise Rejected("unauthorized_c4_command")
    principal = grant.principal
    wire.ids(scope.tenant, scope.app, scope.chat, scope.bot_open_id)
    if (scope.tenant, scope.app, scope.chat) != (principal.tenant, principal.app, principal.chat):
        raise Rejected("unauthorized_c4_command")
    now = kernel.clock()
    receipt, message_ms, mention_key = _native_evidence(scope, event, principal, digest(asdict(command)), now)
    _authorize(command, principal, receipt, grant, now)
    with kernel.store.transaction(write=False) as db:
        _require_current_grant(db, grant)
        _authorize_mission(db, command, principal, read_only=command.action == "subscription_read")
    try:
        response = read_message(scope, receipt.message_id)
    except (OSError, NoAuthorizationException, ObtainAccessTokenException, UnmarshalException):
        raise Rejected("feishu_readback_unavailable") from None
    _verify_readback(response, scope, receipt, message_ms, mention_key)
    return apply_registered_command(kernel, command=command, principal=principal, receipt=receipt, grant=grant)
