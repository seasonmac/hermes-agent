"""Recover a retained plain prompt using its original authenticated identity."""
import asyncio
from hashlib import sha256
from hmac import compare_digest
import re

from gateway.config import Platform
from gateway.owner_identity import same_owner
from gateway.session_authorities import require_serving
from gateway.session_authority import admission_row
from gateway.session_persistence import authority_persistence
from gateway.session_results import receipt_payload
from persistence.core.errors import AuthorityRefusal


async def lookup_receipt(connection, ref, params):
    authority, actor = connection.authority, connection.actor
    require_serving(authority)
    if actor.profile_id != authority.profile_id or 'session:submit' not in actor.capabilities:
        raise AuthorityRefusal('permission_denied')
    request_id, principal_id, digest = (params[key] for key in ('request_id', 'principal_id', 'input_digest'))
    if (any(not isinstance(value, str) or not value for value in (ref.session_id, request_id, principal_id, digest))
            or not re.fullmatch(r'[0-9a-f]{64}', digest)
            or (params.get('include_result') is not None and type(params['include_result']) is not bool)):
        raise AuthorityRefusal('invalid_params')
    if principal_id != actor.subject:
        return {'receipt': None}
    # Read the durable acceptance below the session restore/attach layer. A normal receipt or
    # resume can adopt old session state. Even a cold lookup must leave the session untouched.
    store = authority_persistence(authority)
    record = await asyncio.to_thread(store.admissions.find, principal_id=actor.subject,
                                     session_id=ref.session_id, request_id=request_id)
    row = admission_row(record) if record is not None else None
    require_serving(authority)
    if row is None or not _matches_plain_input(row, ref, digest):
        return {'receipt': None}
    if not _can_read(authority, actor, ref):
        return {'receipt': None}
    receipt = authority.project_receipt(ref, row)
    return {'receipt': receipt_payload(store, receipt, include_result=params.get('include_result') is True)}


def _can_read(authority, actor, ref):
    operator = 'session:operator' in actor.capabilities
    live = authority.sessions.get(ref.session_id)
    if live is not None:
        from gateway.session_history_mount import is_history_mount
        if is_history_mount(live):
            return False
        source = live.source
        return (source is None or source.platform != Platform.LOCAL
                or operator or same_owner(source.user_id, actor.subject))
    # Adopted local sessions can retain their legacy ID as the chat ID.
    store = authority_persistence(authority)
    record = store.sessions.get(ref.session_id)
    if record is None:
        return False
    marks = store.bindings.binding_marks(ref.session_id)
    local = (marks.policy or marks.legacy
             or str(record.chat_id or '').startswith('local-'))
    return operator or not local or same_owner(record.user_id, actor.subject)


def _matches_plain_input(row, ref, digest):
    payload = row['payload']
    text = payload.get('text')
    if row['intent'] != 'queue' or not isinstance(text, str):
        return False
    # Operator provenance is the only server-generated field on a plain prompt.
    # Attachments, alternate model-facing text and other envelopes require their own identity.
    if 'local_operator_v1' in payload and payload['local_operator_v1'] != {
            'profile_id': ref.profile_id, 'session_id': ref.session_id, 'principal_id': row['principal_id']}:
        return False
    if set(payload) - {'text', 'local_operator_v1'}:
        return False
    actual = sha256(text.encode('utf-8', errors='surrogatepass')).hexdigest()
    return compare_digest(actual, digest)
