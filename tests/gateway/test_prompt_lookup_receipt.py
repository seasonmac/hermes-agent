"""Receipt recovery uses durable input identity without restoring a session."""
import asyncio
import sqlite3
from hashlib import sha256
from threading import Event
from types import SimpleNamespace

import pytest

from gateway.config import GatewayConfig, Platform
from gateway.session import SessionSource, SessionStore
from gateway.session_admission_lookup import _can_read
from gateway.session_authority import LiveSession, SessionAuthority, admission_row
from gateway.session_contract import SessionRef
from gateway.session_controls import AuthorityConnection
from gateway.session_persistence import authority_persistence
from persistence.conversation.sessions import NewSession
from persistence.sqlite.conversation._store.local import POLICY_PREFIX
from persistence.sqlite.conversation._store.local_migration import LEGACY_PREFIX
from persistence_assembly import open_persistence, profile_scope

ORIGINAL = 'auth:v1:["","","original"]'
CONTROLLER = 'auth:v1:["","","controller"]'


def _authority(tmp_path):
    """A canonical SessionAuthority over a fresh profile store (the conftest ``owner`` pattern)."""
    persistence = open_persistence(profile_scope(home=tmp_path))
    store = SessionStore(config=GatewayConfig(), sessions_dir=tmp_path / 'sessions')
    store._db, store._persistence_beside = persistence, lambda pinned: pinned
    runner = SimpleNamespace(_draining=False, session_store=store)
    authority = SessionAuthority(runner, profile_id='owned', instance_id='current',
                                 epoch=persistence.runtime.begin_epoch(instance_id='current'),
                                 persistence=persistence)
    runner.session_authority = authority
    return authority, persistence


@pytest.mark.asyncio
async def test_lookup_returns_original_retained_receipt_without_reopening_session(tmp_path):
    authority, persistence = _authority(tmp_path)
    try:
        persistence.sessions.create(NewSession(session_id='s', source='test'))
        connection = AuthorityConnection(authority, object(), {'user_id': 'original'})
        text = 'exact input café\n'
        record, _ = persistence.admissions.admit(epoch=authority.epoch, principal_id=ORIGINAL,
                                                 session_id='s', request_id='r', payload={'text': text})
        row = admission_row(record)
        params = {'session_id': 's', 'request_id': 'r', 'principal_id': ORIGINAL,
                  'input_digest': sha256(text.encode()).hexdigest(), 'include_result': True}

        async def lookup(**overrides):
            frame = await connection.dispatch({
                'id': 1, 'method': 'prompt.lookup_receipt', 'params': {**params, **overrides},
            })
            return frame.get('result', frame)

        queued = await lookup()
        assert queued['receipt']['admission_id'] == row['admission_id']
        assert queued['receipt']['status'] == 'queued'
        claimed = persistence.admissions.claim(epoch=authority.epoch, session_id='s')
        assert (await lookup())['receipt']['status'] == 'started'
        result = {'result': {'final_response': 'original answer'}, 'usage': {'total_tokens': 7}}
        persistence.admissions.settle(epoch=authority.epoch, admission_id=row['admission_id'],
                                      generation=claimed.generation, outcome='completed', result=result)
        terminal = await lookup()
        assert terminal['receipt']['status'] == 'terminal'
        assert terminal['receipt']['result'] == result['result']
        assert terminal['receipt']['usage'] == result['usage']
        assert await lookup(input_digest='0' * 64) == {'receipt': None}
        assert (await lookup(input_digest=['invalid']))['error']['data']['reason'] == 'invalid_params'
        assert await lookup(request_id='missing') == {'receipt': None}
        assert 's' not in authority.sessions
        assert not connection.subscriptions
        assert len(persistence.admissions.list(session_id='s', pending_only=False)) == 1
    finally:
        persistence.close()


@pytest.mark.asyncio
async def test_lookup_requires_exact_principal_even_with_session_control(tmp_path):
    authority, persistence = _authority(tmp_path)
    try:
        persistence.sessions.create(NewSession(session_id='s', source='test'))
        authority.sessions['s'] = LiveSession(None, 'route')
        connection = AuthorityConnection(authority, object(), {'user_id': 'controller'})
        text = 'exact input'
        record, _ = persistence.admissions.admit(epoch=authority.epoch, principal_id=ORIGINAL,
                                                 session_id='s', request_id='r', payload={'text': text})
        row = admission_row(record)
        params = {'session_id': 's', 'request_id': 'r', 'principal_id': ORIGINAL,
                  'input_digest': sha256(text.encode()).hexdigest()}

        receipt = await connection.dispatch({
            'id': 1, 'method': 'prompt.receipt', 'params': {
                'session_id': 's', 'admission_id': row['admission_id'],
            },
        })
        assert receipt['result']['status'] == 'queued'
        assert receipt['result']['admission_id'] == row['admission_id']
        for subject in (ORIGINAL, CONTROLLER):
            reply = await connection.dispatch({
                'id': 2, 'method': 'prompt.lookup_receipt', 'params': {**params, 'principal_id': subject},
            })
            assert reply.get('result') == {'receipt': None}

        rejected = await connection.dispatch({
            'id': 3, 'method': 'prompt.submit', 'params': {
                'session_id': 's', 'input_id': 'r', 'text': text, 'submission_principal': ORIGINAL,
            },
        })
        assert rejected['error']['data']['reason'] == 'permission_denied'
        assert len(persistence.admissions.list(session_id='s', pending_only=False)) == 1
    finally:
        persistence.close()


@pytest.mark.parametrize('marker', [POLICY_PREFIX, LEGACY_PREFIX])
def test_local_receipt_read_applies_current_capability_warm_and_cold(tmp_path, marker):
    authority, persistence = _authority(tmp_path)
    try:
        sid = 'retained-cli-session'
        persistence.sessions.create(NewSession(session_id=sid, source='cli', chat_id=sid, user_id=ORIGINAL))
        conn = sqlite3.connect(tmp_path / 'state.db')
        conn.execute('INSERT INTO state_meta(key, value) VALUES(?, ?)', (marker + sid, '{}'))
        conn.commit()
        conn.close()
        ref = SessionRef(authority.profile_id, sid)
        owner = AuthorityConnection(authority, object(), {'user_id': 'original'}).actor
        former_operator = AuthorityConnection(authority, object(), {'user_id': 'controller'}).actor
        operator = AuthorityConnection(authority, object(), {'user_id': 'controller'}, operator=True).actor
        authority.sessions[sid] = LiveSession(SessionSource(Platform.LOCAL, sid, user_id=ORIGINAL), 'route')

        for _ in range(2):
            assert _can_read(authority, owner, ref)
            assert _can_read(authority, operator, ref)
            assert not _can_read(authority, former_operator, ref)
            authority.sessions.clear()
        assert sid not in authority.sessions
    finally:
        persistence.close()


@pytest.mark.asyncio
async def test_lookup_refuses_if_authority_retires_during_read(tmp_path, monkeypatch):
    authority, persistence = _authority(tmp_path)
    try:
        persistence.sessions.create(NewSession(session_id='s', source='test'))
        connection = AuthorityConnection(authority, object(), {'user_id': 'original'})
        text = 'fixture prompt'
        persistence.admissions.admit(epoch=authority.epoch, principal_id=ORIGINAL, session_id='s',
                                     request_id='r', payload={'text': text})
        loop = asyncio.get_running_loop()
        read_finished, resume_read = asyncio.Event(), Event()
        store = authority_persistence(authority)
        find = store.admissions.find

        def finish_after_retirement(**kwargs):
            receipt = find(**kwargs)
            loop.call_soon_threadsafe(read_finished.set)
            assert resume_read.wait(5)
            return receipt

        monkeypatch.setattr(store.admissions, 'find', finish_after_retirement)
        lookup = asyncio.create_task(connection.dispatch({
            'id': 1, 'method': 'prompt.lookup_receipt', 'params': {
                'session_id': 's', 'request_id': 'r', 'principal_id': ORIGINAL,
                'input_digest': sha256(text.encode()).hexdigest(),
            },
        }))
        try:
            await asyncio.wait_for(read_finished.wait(), timeout=5)
            authority.retired = True
        finally:
            resume_read.set()
        reply = await lookup
        assert reply.get('error', {}).get('data', {}).get('reason') == 'runtime_retired'
        assert 's' not in authority.sessions
        assert not connection.subscriptions
    finally:
        persistence.close()