"""Contracts of the external integration plugin under docs/research."""
from contextlib import contextmanager
import io
import json
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID

import pytest

from gateway.config import Platform
from gateway.platforms.event import MessageEvent
from gateway.session import SessionSource
from gateway.session_context import clear_session_vars, set_session_vars
from hermes_cli.plugins import PluginManager
P2ImMessageReceiveV1 = pytest.importorskip("lark_oapi.api.im.v1").P2ImMessageReceiveV1


SOURCE = (Path(__file__).resolve().parents[2] / "docs/research/kernel-slice-validation/integration"
          / "mission_feishu_gateway")
SETTINGS = {"endpoint": "http://127.0.0.1:19999", "token": "x"*32, "app_id": "cli_me",
            "chat_id": "oc_group", "own_open_id": "ou_self", "peer_open_id": "ou_other"}


def incoming(message):
    raw = P2ImMessageReceiveV1({
        "header": {"app_id": "cli_me", "event_type": "im.message.receive_v1"},
        "event": {"sender": {"sender_id": {"open_id": "ou_other"}, "sender_type": "app"},
                  "message": {"chat_id": "oc_group", "chat_type": "group", "message_type": "text",
                              "message_id": "om_x", "content": json.dumps({"text": "@_user_1 " + message}),
                              "mentions": [{"key": "@_user_1", "id": {"open_id": "ou_self"}}]}}})
    return MessageEvent(source=SessionSource(platform=Platform.FEISHU, chat_id="oc_group"),
                        text=message, message_id="om_x", raw_message=raw)


@pytest.fixture
def loaded(tmp_path, monkeypatch):
    dst = tmp_path / "plugins/mission-feishu-gateway"
    shutil.copytree(SOURCE, dst, ignore=shutil.ignore_patterns("__pycache__"))
    config = dst / "gateway.json"
    config.write_text(json.dumps(SETTINGS))
    config.chmod(0o600)
    (tmp_path / "config.yaml").write_text("plugins:\n  enabled: [mission-feishu-gateway]\n")
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_BUNDLED_PLUGINS", str(empty))
    manager = PluginManager()
    manager.discover_and_load()
    plugin = manager._plugins["mission-feishu-gateway"]
    assert plugin.enabled and not plugin.error
    native_author = SimpleNamespace(sender_type="app", id_type="app_id", id="cli_peer")
    native_row = SimpleNamespace(message_id="om_x", chat_id="oc_group", sender=native_author)
    native_response = SimpleNamespace(success=lambda: True, data=SimpleNamespace(items=[native_row]))
    client = Mock()
    client.im.v1.message.get.return_value = native_response
    monkeypatch.setattr(plugin.module, "feishu_client", lambda settings: client)
    return plugin.module, manager, dst


@pytest.mark.asyncio
async def test_native_callback_and_native_turn_are_both_required(loaded, monkeypatch):
    module, manager, dst = loaded
    projection = {"projection_id": "p", "chat_id": "oc_group"}
    admissions = {"action": "turn", "kind": "peer", "request_id": "rq", "attempt_id": "a", "body": "peer task"}
    api = Mock(side_effect=[admissions, {"projection": projection}, TimeoutError(), {"action": "recorded"}])
    monkeypatch.setattr(module.BridgeClient, "__call__", lambda self, op, data: api(op, data))
    monkeypatch.setattr(module.GatewayBridge, "start_delivery", lambda self: None)
    source = incoming("[MissionBridge UUID]\npeer task")

    async def inbound(event):
        return await manager.ainvoke_hook("pre_gateway_dispatch", event=event)
    assert not any(await inbound(incoming("ordinary text")))
    fake = incoming(source.text)
    fake.raw_message = SimpleNamespace(**vars(fake.raw_message))
    assert (await inbound(fake))[0]["action"] == "skip"
    assert not api.called
    assert "peer task" in (await inbound(source))[0]["text"]
    assert (await inbound(source))[0]["action"] == "skip"
    packet = api.call_args.args[1]
    assert packet["mentions"] == ["ou_self"] and packet["sender_id"] == "cli_peer" and packet["sender_callback_id"] == "ou_other"
    assert packet["text"] == source.text and packet["delivery_nonce"]

    tokens = set_session_vars(platform="feishu", chat_id="oc_group", session_id="native", message_id="om_x")
    try:
        manager.invoke_hook("pre_llm_call", session_id="native", turn_id="sub", parent_session_id="parent")
        manager.invoke_hook("post_llm_call", session_id="native", turn_id="sub", assistant_response="untrusted")
        manager.invoke_hook("pre_llm_call", session_id="native", turn_id="actual", parent_session_id="")
        manager.invoke_hook("post_llm_call", session_id="native", turn_id="wrong", assistant_response="wrong")
        projected = manager.invoke_hook("transform_llm_output", session_id="native", turn_id="actual", response_text="answer")
        from gateway.response_filters import is_intentional_silence_agent_result
        assert projected == ["[SILENT]"]
        assert is_intentional_silence_agent_result({"completed": True}, projected[0])
        manager.invoke_hook("post_llm_call", session_id="native", turn_id="actual", assistant_response=projected[0])
    finally:
        clear_session_vars(tokens)
    send = Mock(return_value="om_ack")
    with pytest.raises(TimeoutError):
        module.GatewayBridge(dst, SETTINGS, api=api, send=send).flush()
    module.GatewayBridge(dst, SETTINGS, api=api, send=send).flush()
    send.assert_called_once()
    display = incoming("ordinary gateway display @peer")
    display.raw_message.event.message.parent_id = "om_ack"
    assert (await inbound(display))[0]["action"] == "skip"
    result = api.call_args_list[1].args[1]
    assert result["body"] == "answer" and result["kind"] == "reply" and result["request_id"] == "rq"
    assert result["native_session_id"] == "native" and result["native_turn_id"] == "actual"
    assert api.call_args_list[-2] == api.call_args_list[-1]


@pytest.mark.asyncio
async def test_ack_race_retries_the_same_observed_native_message(loaded, monkeypatch):
    module, _, dst = loaded
    api = Mock(side_effect=[{"action": "retry"}, {"action": "ignore"}])
    bridge = module.GatewayBridge(dst, SETTINGS, api=api)
    event = incoming("[MissionBridge id]\nbody")
    assert (await bridge.ingress(event))["action"] == "skip"
    assert api.call_args_list[0] == api.call_args_list[1]
    with bridge.db() as db:
        assert db.execute("SELECT ready FROM observed").fetchone()[0]
        assert not db.execute("SELECT 1 FROM turns").fetchone()


@pytest.mark.asyncio
async def test_lookup_must_match_the_same_native_message(loaded):
    module, _, dst = loaded
    event = incoming("[MissionBridge id]\nbody")
    event.message_id = event.raw_message.event.message.message_id = "om_different"
    api = Mock()
    bridge = module.GatewayBridge(dst, SETTINGS, api=api)
    assert (await bridge.ingress(event))["action"] == "skip"
    api.assert_not_called()


@pytest.mark.asyncio
async def test_directed_native_decisions_control_two_rounds(loaded, monkeypatch):
    from gateway.config import GatewayConfig

    module, manager, dst = loaded
    client = module.feishu_client(SETTINGS)
    gateway = SimpleNamespace(config=GatewayConfig())
    monkeypatch.setattr(module.GatewayBridge, "start_delivery", lambda self: None)
    phases = [
        ("plan", {"action": "request", "body": "look up the initial count"}),
        ("peer", {"action": "reply", "body": "need the date", "response_status": "needs_evidence"}),
        ("continue", {"action": "request", "body": "use yesterday"}),
        ("peer", {"action": "reply", "body": "the count is four", "response_status": "answered"}),
        ("continue", {"action": "complete", "body": "yesterday's count was four"}),
        ("plan", {"action": "complete", "body": "a direct answer without peer work"}),
    ]
    index = 0
    results = []

    def api(route, packet):
        if route == "inbound":
            assert packet["directed_output_safe"] is True
            return {"action": "turn", "policy": "agent_directed", "kind": phases[index][0],
                    "attempt_id": f"attempt-{index}", "goal": "find the count",
                    "body": results[-1]["body"] if results else "find the count",
                    "response_status": results[-1].get("response_status") if results else None,
                    "request_id": f"request-{index // 2}", "remaining_reservations": 8-index}
        assert route == "result"
        results.append(packet)
        return {"projection": None}

    monkeypatch.setattr(module.BridgeClient, "__call__", lambda self, route, packet: api(route, packet))
    seed_text = "[MissionBridge nonce]\nneutral body"
    unit = module.GatewayBridge(dst, SETTINGS, api=api)
    for index, (phase, model) in enumerate(phases):
        message_id = f"om_{index}"
        event = incoming(seed_text)
        event.source.is_bot = True
        event.message_id = event.raw_message.event.message.message_id = message_id
        client.im.v1.message.get.return_value.data.items[0].message_id = message_id
        [admitted] = await manager.ainvoke_hook("pre_gateway_dispatch", event=event, gateway=gateway)
        assert admitted["action"] == "rewrite" and "JSON" in admitted["text"]
        if index == 2:
            assert "needs_evidence" in admitted["text"]
        native = {"session_id": "session", "turn_id": f"turn-{index}"}
        bound = set_session_vars(platform="feishu", chat_id="oc_group", message_id=message_id, session_id="session")
        try:
            manager.invoke_hook("pre_llm_call", **native)
            raw = json.dumps(model)
            [visible] = manager.invoke_hook("transform_llm_output", **native, response_text=raw)
            assert visible == (model["body"] if model["action"] == "complete" else "[SILENT]")
            manager.invoke_hook("post_llm_call", **native, assistant_response="mismatched terminal response")
            with unit.db() as db:
                assert db.execute("SELECT native_output FROM directed_turns WHERE trigger=?", (message_id,)).fetchone()[0] is None
            manager.invoke_hook("post_llm_call", **native, assistant_response=visible)
            manager.invoke_hook("post_llm_call", **native, assistant_response=visible)
            with unit.db() as db:
                assert not db.execute("SELECT result FROM turns WHERE trigger=?", (message_id,)).fetchone()[0]
            manager.invoke_hook("on_session_end", **native, completed=True, failed=False, interrupted=False)
        finally:
            clear_session_vars(bound)
        unit.flush()
        assert len(results) == index + 1
        assert results[-1]["body"] == model["body"] and results[-1]["kind"] == model["action"]
        assert results[-1].get("response_status") == model.get("response_status")
        with unit.db() as db:
            assert db.execute("SELECT native_output FROM directed_turns WHERE trigger=?", (message_id,)).fetchone()[0] == raw


@pytest.mark.parametrize("status", ["accepted", "answered", "declined", "needs_evidence"])
def test_directed_peer_status_is_explicit(loaded, status):
    module, _, _ = loaded
    decision = {"action": "reply", "response_status": status, "body": "peer decision"}
    assert module.parse_decision("peer", json.dumps(decision)) == decision


@pytest.mark.parametrize("kind,text", [
    ("plan", '{"action":"request","action":"complete","body":"duplicated"}'),
    ("peer", '{"action":"reply","body":"missing status"}'),
    ("peer", '{"action":"reply","response_status":"success","body":"wrong status"}'),
    ("peer", '{"action":"complete","body":"wrong owner"}'),
    ("continue", '{"action":"request","body":"hi","recipient":"another group"}'),
    ("plan", 'Here is the decision: {"action":"complete","body":"data"}'),
    ("plan", '{"action":"complete","body":"[SILENT]"}'),
    ("plan", '{"action":"complete","body":["data"]}'),
])
def test_invalid_directive_fails_closed(loaded, kind, text):
    module, _, _ = loaded
    with pytest.raises(ValueError):
        module.parse_decision(kind, text)


@pytest.mark.asyncio
async def test_malformed_successful_turn_reports_failure_without_projection(loaded, monkeypatch):
    from gateway.config import GatewayConfig

    module, manager, dst = loaded
    monkeypatch.setattr(module.GatewayBridge, "start_delivery", lambda self: None)
    api = Mock(side_effect=[{"action": "turn", "policy": "agent_directed", "kind": "plan",
                             "attempt_id": "attempt", "body": "goal", "remaining_reservations": 4}, {"projection": None}])
    monkeypatch.setattr(module.BridgeClient, "__call__", lambda self, op, data: api(op, data))
    event = incoming("[MissionBridge test]\ngoal")
    event.source.is_bot = True
    gw = SimpleNamespace(config=GatewayConfig())
    assert (await manager.ainvoke_hook("pre_gateway_dispatch", event=event, gateway=gw))[0]["action"] == "rewrite"
    ctx = set_session_vars(platform="feishu", chat_id="oc_group", message_id="om_x", session_id="native")
    try:
        native = {"session_id": "native", "turn_id": "turn"}
        manager.invoke_hook("pre_llm_call", **native)
        [rendered] = manager.invoke_hook("transform_llm_output", **native, response_text='{"action":"instrument"}')
        assert rendered == module.INVALID
        send = Mock()
        unit = module.GatewayBridge(dst, SETTINGS, api=api, send=send)
        unit.flush()
        assert api.call_count == 1
        manager.invoke_hook("post_llm_call", **native, assistant_response=rendered)
        manager.invoke_hook("on_session_end", **native, completed=True, failed=False, interrupted=False)
        unit.flush()
        assert api.call_args.args[1]["kind"] == "failed"
        assert "instrument" not in api.call_args.args[1]["body"]
        send.assert_not_called()
    finally:
        clear_session_vars(ctx)


def test_structured_delivery_refuses_streaming_and_unscoped_previews(loaded, monkeypatch):
    from gateway.config import GatewayConfig
    from hermes_cli import config as config_module

    module, _, _ = loaded
    event = incoming("[MissionBridge test]\ngoal")
    event.source.is_bot = True
    gateway = SimpleNamespace(config=GatewayConfig())
    monkeypatch.setattr(config_module, "load_config_readonly", lambda: {"display": {}})
    assert module.directed_output_safe(gateway, event)
    gateway.config.streaming.enabled = True
    assert not module.directed_output_safe(gateway, event)
    event.source.is_bot = False
    gateway.config.streaming.enabled = False
    assert not module.directed_output_safe(gateway, event)


@pytest.mark.asyncio
async def test_standalone_feishu_traffic_wakes_a_saved_outbox_ack(loaded, monkeypatch):
    from gateway.config import GatewayConfig
    from tests.waiting import async_wait_until

    module, manager, directory = loaded
    api = Mock(return_value={"action": "recorded"})
    monkeypatch.setattr(module.BridgeClient, "__call__", lambda self, operation, payload: api(operation, payload))
    bridge = module.GatewayBridge(directory, SETTINGS)
    projection_id = "eed71ec5-21ca-4b5c-8a1e-5dfaad2b3489"
    with bridge.db() as db:
        bridge.queue_projection(db, {"projection_id": projection_id, "chat_id": SETTINGS["chat_id"]})
        db.execute("UPDATE outbox SET native_message=? WHERE id=?", ("om_sent", projection_id))

    event = MessageEvent(source=SessionSource(platform=Platform.FEISHU, chat_id="oc_other"), text="ordinary message")
    gateway = SimpleNamespace(config=GatewayConfig(multiplex_profiles=False))
    assert await manager.ainvoke_hook("pre_gateway_dispatch", event=event, gateway=gateway) == []
    await async_wait_until(lambda: not bridge.pending(), timeout=3, what="saved standalone Feishu ACK recorded")
    api.assert_called_once_with("project", {"projection_id": projection_id, "chat_id": SETTINGS["chat_id"],
                                            "message_id": "om_sent"})


@pytest.mark.asyncio
async def test_multiplexed_mission_uses_its_own_app_route_and_journal(tmp_path, monkeypatch):
    from agent.runtime_scope import bind_state, scope_for_profile
    from gateway.config import GatewayConfig, StreamingConfig
    from gateway.session_identity import resolve_identity
    from hermes_cli import plugins
    import lark_oapi
    from tests.waiting import async_wait_until

    launch = tmp_path / ".hermes"
    homes = {"default": launch, "secondary": launch / "profiles/secondary"}
    settings = {
        "default": SETTINGS,
        "secondary": {**SETTINGS, "endpoint": "http://127.0.0.1:19998", "app_id": "cli_second",
                      "own_open_id": "ou_second", "peer_open_id": "ou_peer_second"},
    }
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("HERMES_HOME", str(launch))
    monkeypatch.setenv("HERMES_BUNDLED_PLUGINS", str(tmp_path / "empty"))
    monkeypatch.setenv("FEISHU_APP_ID", settings["default"]["app_id"])
    monkeypatch.setenv("FEISHU_APP_SECRET", "secret-default")
    config = GatewayConfig(multiplex_profiles=True)
    gateway = SimpleNamespace(config=config, _primary_profile_name="default", _transport_owner=lambda _: None,
                              _profile_name_for_source=lambda *_a, **_k: None,
                              _resolve_profile_home_for_source=lambda source: homes[source.profile],
                              _profile_configs={"secondary": GatewayConfig()})
    journals = {}
    api_calls = []
    sdk_calls = []

    def api(client, route, packet):
        api_calls.append((client.url, route, packet))
        if route == "inbound":
            return {"action": "turn", "policy": "agent_directed", "kind": "plan", "attempt_id": "same-attempt",
                    "body": "goal", "remaining_reservations": 4} if packet["directed_output_safe"] else {"action": "ignore"}
        if route == "result":
            return {"projection": None}
        return {"action": "recorded"}

    clients = {cfg["app_id"]: Mock() for cfg in settings.values()}
    for app_id, client in clients.items():
        author = SimpleNamespace(sender_type="app", id_type="app_id", id="cli_peer")
        receipt = SimpleNamespace(message_id="om_x", chat_id=SETTINGS["chat_id"], sender=author)
        client.im.v1.message.get.return_value = SimpleNamespace(
            success=lambda: True, data=SimpleNamespace(items=[receipt]))
        client.im.v1.message.create.return_value = SimpleNamespace(
            success=lambda: True, data=SimpleNamespace(message_id="om_sent"))

    def sdk_builder():
        builder = Mock()
        builder.app_id.return_value = builder.app_secret.return_value = builder
        def build():
            app_id = builder.app_id.call_args.args[0]
            secret = builder.app_secret.call_args.args[0]
            sdk_calls.append((app_id, secret))
            return clients[app_id]
        builder.build.side_effect = build
        return builder

    monkeypatch.setattr(lark_oapi.Client, "builder", sdk_builder)
    for name, home in homes.items():
        plugin_home = home / "plugins/mission-feishu-gateway"
        shutil.copytree(SOURCE, plugin_home, ignore=shutil.ignore_patterns("__pycache__"))
        settings_path = plugin_home / "gateway.json"
        settings_path.write_text(json.dumps(settings[name]))
        settings_path.chmod(0o600)
        (home / "config.yaml").write_text("plugins:\n  enabled: [mission-feishu-gateway]\n")
        journals[name] = plugin_home

    def callback(app, transport, *, runtime=None):
        event = incoming("[MissionBridge id]\nbody")
        event.raw_message.header.app_id = settings[app]["app_id"]
        event.raw_message.event.message.mentions[0].id.open_id = settings[app]["own_open_id"]
        event.source.profile = runtime
        event.source.is_bot = True
        resolve_identity(event.source, runner=gateway, transport_profile=transport, primary_home=launch)
        return event

    plugins._reset_plugin_managers_for_tests()
    try:
        for name, home in homes.items():
            credentials = {"FEISHU_APP_ID": settings[name]["app_id"], "FEISHU_APP_SECRET": f"secret-{name}"}
            with bind_state(scope_for_profile(home), secrets=credentials, terminal=False):
                manager = plugins.get_plugin_manager()
                manager.discover_and_load()
                module = manager._plugins["mission-feishu-gateway"].module
                monkeypatch.setattr(module.BridgeClient, "__call__", api)
                bridge = module.GatewayBridge(journals[name], settings[name])
                if name == "secondary":
                    projection_id = "eed71ec5-21ca-4b5c-8a1e-5dfaad2b3489"
                    with bridge.db() as db:
                        bridge.queue_projection(db, {
                            "projection_id": projection_id, "uuid": projection_id,
                            "text": f"[MissionBridge {projection_id}]\npending own work",
                            "chat_id": settings[name]["chat_id"], "mention_id": settings[name]["peer_open_id"],
                        })
                    before = len(api_calls), len(sdk_calls)
                    wake = Mock()
                    with monkeypatch.context() as invalid_ingress:
                        invalid_ingress.setattr(module.GatewayBridge, "start_delivery", wake)
                        for wrong in (callback("default", "secondary"),
                                      callback("secondary", "default", runtime="secondary")):
                            results = await plugins.ainvoke_hook("pre_gateway_dispatch", event=wrong, gateway=gateway)
                            assert results == [module.SKIP]
                    wake.assert_not_called()
                    with bridge.db() as db:
                        assert not db.execute("SELECT 1 FROM observed").fetchone()
                        assert db.execute("SELECT first_send FROM outbox").fetchone()[0] is None
                    assert before == (len(api_calls), len(sdk_calls))

                if name == "secondary":
                    # The launch profile permits streaming, the receiving runtime does not.
                    config.streaming = StreamingConfig(enabled=True)
                event = callback(name, name)
                assert (await plugins.ainvoke_hook("pre_gateway_dispatch", event=event, gateway=gateway))[0]["action"] == "rewrite"
                native = {"session_id": f"session-{name}", "turn_id": "turn"}
                bound = set_session_vars(platform="feishu", chat_id="oc_group", message_id="om_x",
                                         session_id=native["session_id"])
                try:
                    plugins.invoke_hook("pre_llm_call", **native)
                    [rendered] = plugins.invoke_hook("transform_llm_output", **native,
                                                     response_text='{"action":"complete","body":"answer"}')
                    plugins.invoke_hook("post_llm_call", **native, assistant_response=rendered)
                    plugins.invoke_hook("on_session_end", **native, completed=True, failed=False, interrupted=False)
                finally:
                    clear_session_vars(bound)
                await async_wait_until(lambda: not bridge.pending(), what=f"{name} journal settled")
                with bridge.db() as db:
                    assert tuple(db.execute("SELECT native_session,registered FROM turns").fetchone()) == (
                        native["session_id"], 1)
    finally:
        plugins._reset_plugin_managers_for_tests()

    assert sdk_calls == [("cli_me", "secret-default"), ("cli_second", "secret-secondary"),
                         ("cli_second", "secret-secondary")]
    assert [(url, route) for url, route, _ in api_calls if route != "project"] == [
        (settings[name]["endpoint"], route) for name in homes for route in ("inbound", "result")]
    [projection_ack] = [(url, packet) for url, route, packet in api_calls if route == "project"]
    assert projection_ack == (settings["secondary"]["endpoint"], {
        "projection_id": projection_id, "chat_id": "oc_group", "message_id": "om_sent",
    })


def test_multiplexed_mission_never_reuses_ambient_secret_on_scoped_miss(loaded, monkeypatch, tmp_path):
    from agent.runtime_scope import bind_state, scope_for_profile

    module, _, _ = loaded
    monkeypatch.setenv("FEISHU_APP_ID", SETTINGS["app_id"])
    monkeypatch.setenv("FEISHU_APP_SECRET", "ambient-launch-secret")
    profile = tmp_path / "secondary"
    with bind_state(scope_for_profile(profile), secrets={"FEISHU_APP_ID": SETTINGS["app_id"]}, terminal=False):
        with pytest.raises(ValueError, match="credentials"):
            module.require_feishu_credentials(SETTINGS)


def test_human_mission_uses_the_named_profiles_final_only_policy(loaded, tmp_path):
    from agent.runtime_scope import bind_state, scope_for_profile
    from gateway.config import GatewayConfig
    from gateway.run_config_loaders import GatewayConfigLoadersMixin

    module, _, _ = loaded
    secondary = tmp_path / "secondary"
    secondary.mkdir()
    event = incoming("[Mission test] a human goal")
    event.source.profile = "secondary"
    gateway = GatewayConfigLoadersMixin()
    gateway.config = GatewayConfig(multiplex_profiles=True)
    gateway._profile_configs = {"secondary": GatewayConfig()}
    gateway._resolve_profile_home_for_source = lambda source: secondary
    config_path = secondary / "config.yaml"
    with bind_state(scope_for_profile(secondary), secrets={}, terminal=False):
        for interim, silence, expected in ((True, True, False), (False, False, False), (False, True, True)):
            config_path.write_text(json.dumps({
                "display": {"platforms": {"feishu": {"interim_assistant_messages": interim}}},
                "platforms": {"feishu": {"channel_overrides": {"oc_group": {"allow_silence": silence}}}},
            }))
            assert module.directed_output_safe(gateway, event) is expected
        gateway._profile_configs["secondary"].streaming.enabled = True
        assert not module.directed_output_safe(gateway, event)


@pytest.mark.asyncio
@pytest.mark.parametrize("terminal", [
    {"completed": False, "failed": True, "interrupted": False},
    {"completed": False, "failed": False, "interrupted": True},
    {},
])
async def test_unconfirmed_native_outcome_cannot_commit_a_directed_result(loaded, terminal):
    from gateway.config import GatewayConfig

    module, _, dst = loaded
    api = Mock(return_value={"action": "turn", "kind": "plan", "policy": "agent_directed",
                             "attempt_id": "a", "remaining_reservations": 4, "body": "goal"})
    bridge = module.GatewayBridge(dst, SETTINGS, api=api, send=Mock())
    event = incoming("[MissionBridge id]\ngoal")
    event.source.is_bot = True
    assert (await bridge.ingress(event, gateway=SimpleNamespace(config=GatewayConfig())))["action"] == "rewrite"
    bound = set_session_vars(platform="feishu", chat_id="oc_group", message_id="om_x", session_id="native")
    try:
        ids = {"session_id": "native", "turn_id": "t"}
        bridge.begin(**ids)
        visible = bridge.project_only(**ids, response_text='{"action":"request","body":"ask"}')
        bridge.finish(**ids, assistant_response=visible)
        bridge.settle(**ids, **terminal)
        bridge.settle(**ids, completed=True, interrupted=False, failed=False)
        assert not bridge.pending()
        with bridge.db() as db:
            assert db.execute("SELECT native_output FROM directed_turns").fetchone()[0] is None
    finally:
        clear_session_vars(bound)


def test_existing_one_round_database_keeps_pending_result_on_upgrade(loaded, tmp_path):
    import sqlite3

    module, _, _ = loaded
    old = tmp_path / "existing-gateway"
    old.mkdir()
    previous = {"body": "existing plain result", "kind": "complete", "attempt_id": "old"}
    with sqlite3.connect(old / "gateway.sqlite") as db:
        db.execute("""CREATE TABLE turns(trigger TEXT PRIMARY KEY, attempt TEXT NOT NULL UNIQUE,
                      kind TEXT NOT NULL, request_id TEXT, native_session TEXT, native_turn TEXT,
                      result TEXT, registered INTEGER NOT NULL DEFAULT 0)""")
        db.execute("INSERT INTO turns(trigger,attempt,kind,result) VALUES(?,?,?,?)",
                   ("message", "old", "continue", json.dumps(previous)))
    api = Mock(return_value={"projection": None})
    bridge = module.GatewayBridge(old, SETTINGS, api=api)
    bridge.flush()
    api.assert_called_once_with("result", previous)
    with bridge.db() as db:
        assert not db.execute("SELECT 1 FROM directed_turns").fetchone()
        assert db.execute("SELECT registered FROM turns").fetchone()[0] == 1


@pytest.mark.asyncio
async def test_native_acceptance_dispatches_from_the_journal_after_restart(loaded, monkeypatch):
    module, _, directory = loaded
    monkeypatch.setattr(module.GatewayBridge, "start_delivery", lambda self: None)
    projection = {"projection_id": "wake", "chat_id": SETTINGS["chat_id"]}
    calls = []
    ack = incoming("[MissionBridge original]\nI accept")

    def api(route, packet):
        calls.append((route, packet))
        if route == "inbound":
            return {"action": "ignore", "response_status": "accepted"}
        if route == "fulfill":
            assert packet["message_id"] == "om_x" and packet["text"] == ack.text
            return {"projection": projection}
        assert route == "project"
        return {"action": "recorded"}

    send = Mock(return_value="om_wakeup")
    bridge = module.GatewayBridge(directory, SETTINGS, api=api, send=send)
    assert (await bridge.ingress(ack))["action"] == "skip"
    assert bridge.pending()
    restarted = module.GatewayBridge(directory, SETTINGS, api=api, send=send)
    restarted.flush()
    restarted.flush()
    assert [route for route, _ in calls] == ["inbound", "fulfill", "project"]
    send.assert_called_once_with(SETTINGS, projection)
    assert not restarted.pending()
    raw = '{"action":"reply","response_status":"answered","body":"four"}'
    assert module.parse_decision("fulfill", raw) == json.loads(raw)
    with pytest.raises(ValueError):
        module.parse_decision("fulfill", '{"action":"reply","response_status":"accepted","body":"later"}')


def test_cold_recovery_requires_matching_feishu_credentials(loaded, monkeypatch):
    module, _, directory = loaded
    api = Mock()
    bridge = module.GatewayBridge(directory, SETTINGS, api=api, send=Mock())
    monkeypatch.delenv("FEISHU_APP_SECRET", raising=False)
    monkeypatch.setenv("FEISHU_APP_ID", SETTINGS["app_id"])
    with pytest.raises(ValueError, match="credentials"):
        bridge.recover()
    monkeypatch.setenv("FEISHU_APP_SECRET", "test-only")
    monkeypatch.setenv("FEISHU_APP_ID", "cli_another")
    with pytest.raises(ValueError, match="credentials"):
        bridge.recover()
    api.assert_not_called()


def test_only_the_own_connected_feishu_adapter_starts_recovery(loaded, monkeypatch):
    module, manager, _ = loaded
    recovery = Mock()
    monkeypatch.setattr(module.GatewayBridge, "start_recovery", recovery, raising=False)
    handlers = manager.get_platform_handler_factories("feishu")
    assert len(handlers) == 1
    connect, _ = handlers[0]
    monkeypatch.setenv("FEISHU_APP_SECRET", "private-fixture")
    monkeypatch.setenv("FEISHU_APP_ID", SETTINGS["app_id"])
    connect(None, SimpleNamespace(_app_id=SETTINGS["app_id"]))
    connect(object(), SimpleNamespace(_app_id="cli_other"))
    recovery.assert_not_called()
    connect(object(), SimpleNamespace(_app_id=SETTINGS["app_id"]))
    recovery.assert_called_once()


def test_cold_recovery_rechecks_old_native_ack_without_running_a_model(loaded, monkeypatch):
    module, _, directory = loaded
    monkeypatch.setenv("FEISHU_APP_ID", SETTINGS["app_id"])
    monkeypatch.setenv("FEISHU_APP_SECRET", "fixture-secret")
    wake = {"projection_id": "historical", "chat_id": SETTINGS["chat_id"]}
    api = Mock(side_effect=[{"projection": wake}, {"action": "recorded"}])
    send = Mock(return_value="om_wake")
    unit = module.GatewayBridge(directory, SETTINGS, api=api, send=send)
    event = incoming("[MissionBridge existing]\nI accept")
    packet = module.native_packet(event, SETTINGS)
    packet.update(sender_callback_id=packet["sender_id"], sender_id="cli_peer")
    unit.journal(packet, event.raw_message)
    with unit.db() as db:
        db.execute("UPDATE observed SET ready=1")
    client = module.feishu_client(SETTINGS)
    author = client.im.v1.message.get.return_value.data.items[0].sender
    author.id = "cli_other"
    unit.recover()
    api.assert_not_called()
    author.id = "cli_peer"
    unit.recover()
    unit.recover()
    assert api.call_args_list[0].args == ("fulfill", packet)
    send.assert_called_once_with(SETTINGS, wake)
    with unit.db() as db:
        assert not db.execute("SELECT 1 FROM turns").fetchone()


def prepared_projection(n, body="Test projection"):
    projection_id = str(UUID(int=n))
    return {
        "projection_id": projection_id,
        "uuid": projection_id,
        "chat_id": SETTINGS["chat_id"],
        "mention_id": SETTINGS["peer_open_id"],
        "text": f"[MissionBridge {projection_id}]\n{body}",
    }


@pytest.mark.parametrize("command", ["project-prepared", "recover"])
@pytest.mark.parametrize("leased", [False, True], ids=["direct", "stale"])
def test_standalone_sender_rejects_before_opening_its_journal(tmp_path, monkeypatch, command, leased):
    source = tmp_path / "__init__.py"
    shutil.copyfile(SOURCE / source.name, source)
    config = tmp_path / "gateway.json"
    config.write_text(json.dumps(SETTINGS))
    config.chmod(0o600)
    projection = tmp_path / "projection.json"
    projection.write_text(json.dumps(prepared_projection(1)))
    monkeypatch.setattr(sys, "argv", [str(source), command] + ([str(projection)] if command == "project-prepared" else []))
    monkeypatch.setattr("urllib.request.build_opener", lambda *_: pytest.fail("unleased CLI opened a controller client"))

    def refuse(folder):
        assert folder == tmp_path
        raise ValueError("fixture settlement is stale")

    with pytest.raises(ValueError if leased else SystemExit, match="fixture settlement" if leased else None):
        runpy.run_path(str(source), run_name="__main__",
                       init_globals={"_e3_ubuntu_sender_lease": refuse} if leased else None)
    assert not (tmp_path / "gateway.sqlite").exists()
    assert not (tmp_path / "gateway-delivery-lock.sqlite").exists()


def test_standalone_sender_help_does_not_require_a_journal(tmp_path, monkeypatch, capsys):
    directory = tmp_path / "sender"
    directory.mkdir()
    source = directory / "__init__.py"
    shutil.copyfile(SOURCE / source.name, source)
    monkeypatch.setattr(sys, "argv", [str(source), "--help"])
    with pytest.raises(SystemExit) as stopped:
        runpy.run_path(str(source), run_name="__main__")
    assert stopped.value.code == 0
    assert "{recover,project-prepared}" in capsys.readouterr().out
    assert list(directory.iterdir()) == [source]


def prepared_cli(directory, tmp_path, monkeypatch, projection, *, pending, project=None):
    import lark_oapi

    calls, sends = [], []

    def http(request, *, timeout):
        assert request.full_url.startswith(SETTINGS["endpoint"] + "/v1/")
        assert request.get_header("Authorization") == "Bearer " + SETTINGS["token"]
        op, data = request.full_url.rsplit("/", 1)[1], json.loads(request.data)
        calls.append((op, data))
        if op == "outbox":
            result = {"projections": pending}
        elif op == "project":
            result = project(data) if project else {"action": "recorded"}
        else:
            result = {"projection": None}
        return io.BytesIO(json.dumps(result).encode())

    def send(request):
        sends.append(request.request_body.uuid)
        return SimpleNamespace(success=lambda: True, data=SimpleNamespace(message_id="om_fixture"))

    client = Mock()
    client.im.v1.message.create.side_effect = send
    builder = Mock()
    builder.app_id.return_value = builder
    builder.app_secret.return_value = builder
    builder.build.return_value = client
    monkeypatch.setattr(lark_oapi.Client, "builder", lambda: builder)
    monkeypatch.setattr("urllib.request.build_opener", lambda *_: SimpleNamespace(open=http))
    monkeypatch.setenv("FEISHU_APP_ID", SETTINGS["app_id"])
    monkeypatch.setenv("FEISHU_APP_SECRET", "fixture-secret")
    path = tmp_path / "prepared.json"
    path.write_text(json.dumps(projection))
    monkeypatch.setattr(sys, "argv", [str(directory / "__init__.py"), "project-prepared", str(path)])

    @contextmanager
    def lease(folder):
        assert folder == directory
        yield

    def invoke():
        runpy.run_path(str(directory / "__init__.py"), run_name="__main__",
                       init_globals={"_e3_ubuntu_sender_lease": lease})

    return invoke, calls, sends


def test_project_prepared_cli_sends_one_projection_and_preserves_unrelated_work(loaded, tmp_path, monkeypatch, capsys):
    module, _, directory = loaded
    target, unrelated = prepared_projection(1), prepared_projection(2)
    bridge = module.GatewayBridge(directory, SETTINGS)
    with bridge.db() as db:
        db.execute("INSERT INTO observed VALUES('other', '{}', 'nonce', '{}', 1)")
        db.execute("INSERT INTO accepted_work VALUES('other', 'pending')")
        db.execute("INSERT INTO turns(trigger,attempt,kind,result) VALUES('turn','attempt','plan','{}')")
        bridge.queue_projection(db, unrelated)
        before = tuple(db.iterdump())
    invoke, calls, sends = prepared_cli(
        directory, tmp_path, monkeypatch, target, pending=[dict(target, created_at=900)],
    )
    invoke()
    projection_id = target["projection_id"]
    assert sends == [projection_id]
    assert calls == [
        ("outbox", {}),
        ("project", {"projection_id": projection_id, "chat_id": SETTINGS["chat_id"], "message_id": "om_fixture"}),
    ]
    assert json.loads(capsys.readouterr().out) == {
        "projection_id": projection_id, "native_message": "om_fixture", "recorded": 1,
    }
    with bridge.db() as db:
        assert db.execute("SELECT native_message,recorded FROM outbox WHERE id=?", (projection_id,)).fetchone()[:] == (
            "om_fixture", 1,
        )
        assert tuple(row for row in db.iterdump() if projection_id not in row) == before


@pytest.mark.parametrize("failure", ["absent", "controller-body", "local-conflict"])
def test_project_prepared_refuses_unbound_or_conflicting_bytes_before_sdk(loaded, tmp_path, monkeypatch, failure):
    module, _, directory = loaded
    target = prepared_projection(1)
    different = prepared_projection(1, "Different body")
    if failure == "local-conflict":
        bridge = module.GatewayBridge(directory, SETTINGS)
        with bridge.db() as db:
            bridge.queue_projection(db, different)
    pending = [] if failure == "absent" else [
        dict(different if failure == "controller-body" else target, created_at=900),
    ]
    invoke, calls, sends = prepared_cli(directory, tmp_path, monkeypatch, target, pending=pending)
    with pytest.raises(ValueError, match="projection"):
        invoke()
    assert not sends and all(route == "outbox" for route, _ in calls)


@pytest.mark.parametrize("failure", ["timeout", "wrong-ack"])
def test_project_prepared_recovers_same_native_ack_without_another_send(loaded, tmp_path, monkeypatch, capsys, failure):
    module, _, directory = loaded
    target = prepared_projection(1)
    projection_id = target["projection_id"]
    pending = [dict(target, created_at=900)]

    def project(_):
        if pending:
            pending.clear()
            if failure == "timeout":
                raise TimeoutError("fixture ACK response vanished")
            return {"action": "ignored"}
        return {"action": "recorded"}

    invoke, calls, sends = prepared_cli(
        directory, tmp_path, monkeypatch, target, pending=pending, project=project,
    )
    with pytest.raises((TimeoutError, ValueError)):
        invoke()
    assert not capsys.readouterr().out
    bridge = module.GatewayBridge(directory, SETTINGS)
    with bridge.db() as db:
        first_send, native, recorded = db.execute(
            "SELECT first_send,native_message,recorded FROM outbox WHERE id=?", (projection_id,),
        ).fetchone()
    assert first_send and native == "om_fixture" and recorded == 0
    expected = {"projection_id": projection_id, "native_message": native, "recorded": 1}
    invoke()
    assert json.loads(capsys.readouterr().out) == expected
    invoke()
    assert json.loads(capsys.readouterr().out) == expected
    assert sends == [projection_id]
    assert [route for route, _ in calls] == ["outbox", "project", "project"]
    assert calls[-2] == calls[-1]
    with bridge.db() as db:
        assert db.execute(
            "SELECT first_send,native_message,recorded FROM outbox WHERE id=?", (projection_id,),
        ).fetchone()[:] == (first_send, native, 1)


def test_project_prepared_unknown_native_receipt_keeps_original_retry_window(loaded, tmp_path, monkeypatch):
    module, _, directory = loaded
    target = prepared_projection(1)
    bridge = module.GatewayBridge(directory, SETTINGS)
    with bridge.db() as db:
        bridge.queue_projection(db, target)
        db.execute("UPDATE outbox SET first_send=1.0 WHERE id=?", (target["projection_id"],))
    invoke, calls, sends = prepared_cli(directory, tmp_path, monkeypatch, target, pending=[dict(target, created_at=1)])
    with pytest.raises(RuntimeError, match="outside the UUID retry window"):
        invoke()
    assert sends == [] and calls == [("outbox", {})]
    with bridge.db() as db:
        assert db.execute(
            "SELECT first_send,native_message,recorded FROM outbox WHERE id=?", (target["projection_id"],),
        ).fetchone()[:] == (1.0, None, 0)


def test_prepared_cli_and_ordinary_flush_share_cross_process_delivery_lock(loaded):
    module, _, directory = loaded
    target = prepared_projection(1)
    projection_id = target["projection_id"]
    child_code = """
import json
import runpy
import sqlite3
import sys
from pathlib import Path

directory = Path(sys.argv[1])
settings = json.loads(sys.argv[2])
module = runpy.run_path(str(directory / "__init__.py"))

def unexpected(*_):
    raise AssertionError("second process entered the SDK or registered a duplicate ACK")

bridge = module["GatewayBridge"](directory, settings, api=unexpected, send=unexpected)
try:
    bridge.flush()
except sqlite3.OperationalError as error:
    if error.sqlite_errorcode != sqlite3.SQLITE_BUSY:
        raise
    print("busy")
else:
    print("settled")
"""

    def flush_from_other_process():
        return subprocess.run(
            [sys.executable, "-I", "-B", "-c", child_code, str(directory), json.dumps(SETTINGS)],
            capture_output=True, check=True, text=True, timeout=15,
        ).stdout.strip()

    def send(settings, projection):
        assert settings == SETTINGS and projection == target
        assert flush_from_other_process() == "busy"
        return "om_fixture"

    api = Mock(side_effect=[{"projections": [dict(target, created_at=900)]}, {"action": "recorded"}])
    bridge = module.GatewayBridge(directory, SETTINGS, api=api, send=send)
    assert bridge.project_prepared(target) == {
        "projection_id": projection_id, "native_message": "om_fixture", "recorded": 1,
    }
    assert [call.args[0] for call in api.call_args_list] == ["outbox", "project"]
    assert flush_from_other_process() == "settled"
