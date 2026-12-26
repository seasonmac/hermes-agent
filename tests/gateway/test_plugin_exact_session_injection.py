"""The Gateway's plugin FIFO can pin a keyed injection to an exact messaging session."""

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
import pytest_asyncio

from tests.waiting import async_wait_until


pytestmark = pytest.mark.usefixtures("authority_cwd_in_tmp")


@pytest_asyncio.fixture
async def injection(monkeypatch, request):
    import hermes_yaml as yaml
    from gateway.config import GatewayConfig, Platform, PlatformConfig
    from gateway.platforms.base import SendResult
    from gateway.platforms.event import MessageEvent
    from gateway.run import GatewayRunner
    from gateway.session_authority import initialize_session_authority
    from gateway.session_persistence import authority_persistence
    from gateway.session_results import execution_result
    from hermes_cli.plugins import PluginContext, PluginManager, PluginManifest
    from hermes_constants import get_hermes_home
    scenario = getattr(request, "param", "discord")
    if scenario == "telegram":
        from plugins.platforms.telegram.adapter import TelegramAdapter as Adapter
        platform, thread_id = Platform.TELEGRAM, "123"
    else:
        from plugins.platforms.discord.adapter import DiscordAdapter as Adapter
        platform, thread_id = Platform.DISCORD, None
    monkeypatch.setenv(f"{platform.value.upper()}_ALLOWED_USERS", "42,43")
    shared = scenario == "shared"
    runner = GatewayRunner(GatewayConfig(group_sessions_per_user=not shared))
    adapter = Adapter(PlatformConfig(enabled=True, token="fixture-token", typing_indicator=False))
    runner.adapters = {platform: adapter}
    authority = await initialize_session_authority(runner, profile_id="default", instance_id="owner")
    if thread_id is not None:
        authority_persistence(authority).routing.enable_topic_mode(chat_id="42", user_id="42")
    runner._wire_adapter_handlers(adapter)
    turns = []

    async def send(chat_id, content, reply_to=None, metadata=None):
        return SendResult(success=True, message_id="sent")

    async def prepare(event, source, entry, *args):
        turns.append((event.text, source.user_id, entry.session_id))
        execution_result.get()["result"] = {"final_response": "ok", "messages": []}
        return None, None

    monkeypatch.setattr(adapter, "send", send)
    monkeypatch.setattr(runner, "_hmwa_prepare_turn", prepare)
    home = get_hermes_home()
    (home / "config.yaml").write_text(yaml.safe_dump({
        "plugins": {"entries": {"desk": {"allow_gateway_injection": True}}},
    }), encoding="utf-8")
    manager = PluginManager(scope_key=str(home))
    ctx = PluginContext(PluginManifest(name="desk", key="desk", source="user"), manager)
    runner._gateway_loop = asyncio.get_running_loop()
    runner._running = True
    manager.set_gateway_message_injector(runner, runner._schedule_plugin_message_injection)
    source = adapter.build_source(chat_id="900" if shared else "42", chat_type="group" if shared else "dm",
                                  user_id="42", thread_id=thread_id)
    store = runner.session_store
    key = store._generate_session_key(source)
    await adapter.handle_message(MessageEvent(text="initial input", source=source, message_id="initial"))
    await async_wait_until(lambda: turns, timeout=10, what="the original human turn")
    session_id = store.peek_session_id(key)
    owner = authority.logical_owner(session_id)
    live = authority.sessions[owner]
    def enqueue():
        return ctx.inject_message("injected", session_key=key, expected_session_id=session_id)

    return SimpleNamespace(enqueue=enqueue, runner=runner, store=store, key=key, session_id=session_id,
                           authority=authority, db=authority_persistence(authority), owner=owner, live=live, turns=turns,
                           adapter=adapter, source=source)


def _injection_row(injection):
    from gateway.session_authority import admission_row

    rows = [admission_row(r) for r in injection.db.admissions.list(session_id=injection.owner, pending_only=False)]
    return next((row for row in rows if row["payload"]["text"] == "injected"), None)


async def _settled_injection(case):
    def terminal():
        row = _injection_row(case)
        return row if row and row["status"] == "terminal" else None

    return await async_wait_until(terminal, what="the plugin input's settlement")


def _assert_no_injected_turn(case, replacement):
    assert case.turns == [("initial input", "42", case.session_id)]
    assert replacement != case.session_id and case.store.peek_session_id(case.key) == replacement
    assert not case.db.admissions.list(session_id=replacement, pending_only=False)


def _advance_compression(case):
    from persistence.conversation.sessions import NewSession

    replacement = "compressed-tip"
    case.db.sessions.create(NewSession(session_id=replacement, source="discord", parent_session_id=case.session_id))
    case.db.sessions.end(case.session_id, "compression")
    assert case.store.advance_compression_session(case.key, case.session_id, replacement) is not None
    return replacement


@pytest.mark.asyncio
@pytest.mark.parametrize("injection", ["discord", "telegram"], indirect=True)
async def test_exact_keyed_injection_runs_on_the_pinned_human_session(injection):
    case = injection
    assert case.enqueue() is True
    settled = await _settled_injection(case)
    assert case.turns[-1] == ("injected", "42", case.session_id)
    assert settled["target_session_id"] == case.owner and settled["outcome"] == "completed"


@pytest.mark.asyncio
@pytest.mark.parametrize("rotate_before_schedule", [True, False])
async def test_exact_keyed_injection_refuses_rotation_before_dispatch(injection, rotate_before_schedule):
    case = injection
    tasks = set(case.runner._background_tasks)
    if not rotate_before_schedule:
        assert case.enqueue() is True
    replacement = case.store.reset_session(case.key).session_id  # same loop, before dispatch runs
    if rotate_before_schedule:
        assert case.enqueue() is False
    await asyncio.gather(*(case.runner._background_tasks - tasks))
    assert _injection_row(case) is None
    _assert_no_injected_turn(case, replacement)


@pytest.mark.asyncio
async def test_exact_keyed_injection_refuses_rotation_while_admission_waits(injection, monkeypatch):
    from gateway import session_automation

    case = injection
    ready = asyncio.Event()
    snapshot = session_automation.snapshot_automation

    def observed_snapshot(*args):
        result = snapshot(*args)
        ready.set()
        return result

    monkeypatch.setattr(session_automation, "snapshot_automation", observed_snapshot)
    tasks = set(case.runner._background_tasks)
    async with case.authority._ordered_writes:
        assert case.enqueue() is True
        await asyncio.wait_for(ready.wait(), timeout=10)
        replacement = case.store.reset_session(case.key).session_id
    await asyncio.gather(*(case.runner._background_tasks - tasks))
    assert _injection_row(case) is None
    _assert_no_injected_turn(case, replacement)


@pytest.mark.asyncio
async def test_exact_keyed_injection_does_not_readopt_a_changed_dispatch_entry(injection, monkeypatch):
    case = injection

    @asynccontextmanager
    async def rotate_before_scope(_source):
        _advance_compression(case)  # compression changes the route entry in place
        yield

    monkeypatch.setattr(case.runner, "_plugin_injection_scope", rotate_before_scope)
    tasks = set(case.runner._background_tasks)
    assert case.enqueue() is True
    await asyncio.gather(*(case.runner._background_tasks - tasks))
    assert _injection_row(case) is None
    _assert_no_injected_turn(case, "compressed-tip")


@pytest.mark.asyncio
async def test_exact_keyed_injection_refuses_rotation_before_claim(injection):
    case = injection
    async with case.live.claim_gate:
        assert case.enqueue() is True
        await async_wait_until(lambda: _injection_row(case), what="the queued plugin input")
        replacement = case.store.reset_session(case.key).session_id
    settled = await _settled_injection(case)
    assert settled["outcome"] == "cancelled"
    _assert_no_injected_turn(case, replacement)


@pytest.mark.asyncio
async def test_exact_keyed_injection_checks_authorization_at_claim(injection, monkeypatch):
    case = injection
    async with case.live.claim_gate:
        assert case.enqueue() is True
        await async_wait_until(lambda: _injection_row(case), what="the queued plugin input")
        monkeypatch.setenv("DISCORD_ALLOWED_USERS", "43")
    settled = await _settled_injection(case)
    assert settled["outcome"] == "cancelled"
    assert case.turns == [("initial input", "42", case.session_id)]


@pytest.mark.asyncio
async def test_exact_keyed_injection_does_not_follow_compression_after_claim(injection, monkeypatch):
    case = injection
    started, release = asyncio.Event(), asyncio.Event()
    resolve = case.runner._hmwa_resolve_session

    async def hold_resolution(event, source):
        if event.text == "injected":
            started.set()
            await release.wait()
        return await resolve(event, source)

    monkeypatch.setattr(case.runner, "_hmwa_resolve_session", hold_resolution)
    assert case.enqueue() is True
    try:
        await asyncio.wait_for(started.wait(), timeout=10)
        replacement = _advance_compression(case)
    finally:
        release.set()
    settled = await _settled_injection(case)
    assert settled["outcome"] == "failed"
    _assert_no_injected_turn(case, replacement)


@pytest.mark.asyncio
@pytest.mark.parametrize("injection", ["shared"], indirect=True)
async def test_exact_keyed_injection_keeps_the_human_origin_in_a_shared_route(injection):
    from gateway.platforms.event import MessageEvent

    case = injection
    other = case.adapter.build_source(chat_id=case.source.chat_id, chat_type="group", user_id="43")
    await case.adapter.handle_message(MessageEvent(text="different member", source=other, message_id="other"))
    await async_wait_until(lambda: len(case.turns) == 2, what="the other member's turn")
    assert case.turns[-1] == ("different member", "43", case.session_id)
    assert case.enqueue() is True
    await _settled_injection(case)
    assert case.turns[-1] == ("injected", "42", case.session_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("injection", ["telegram"], indirect=True)
async def test_exact_injection_does_not_adopt_a_different_telegram_topic_binding(injection):
    case = injection
    from persistence.conversation.sessions import NewSession

    case.db.sessions.create(NewSession(session_id="another-topic-session", source="telegram", user_id="42"))
    case.db.routing.bind_topic(chat_id="42", thread_id="123", user_id="42", session_key=case.key,
                               session_id="another-topic-session")
    assert case.enqueue() is True
    settled = await _settled_injection(case)
    assert settled["outcome"] == "failed"
    assert case.turns == [("initial input", "42", case.session_id)]
    assert case.store.peek_session_id(case.key) == case.session_id


@pytest.mark.asyncio
async def test_native_recovery_leaves_an_expired_exact_injection_for_the_fifo_to_cancel(injection, monkeypatch):
    case = injection
    if case.live.task is not None:
        await asyncio.wait_for(asyncio.shield(case.live.task), timeout=10)
    # Leave the durable input queued without its old live lane, as after a restart.
    with monkeypatch.context() as patch:
        patch.setattr(case.authority, "_schedule_admitted", lambda *_args: None)
        assert case.enqueue() is True
        await async_wait_until(lambda: _injection_row(case), what="the queued plugin input")
    replacement = _advance_compression(case)
    case.authority.sessions.pop(case.owner)
    verdict = await case.authority.recover_native_sessions([(case.owner, case.source, case.adapter)])
    assert verdict == {case.owner: "ready"}
    settled = await _settled_injection(case)
    assert settled["outcome"] == "cancelled"
    _assert_no_injected_turn(case, replacement)
