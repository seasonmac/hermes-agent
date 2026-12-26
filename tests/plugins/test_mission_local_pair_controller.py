"""Two profile journals using one isolated, sealed Mission controller."""

import json
from pathlib import Path
import shutil
import subprocess
import sys
from threading import Thread
from types import SimpleNamespace
from urllib.error import HTTPError
from unittest.mock import Mock

import pytest

from agent.runtime_scope import bind_state, scope_for_profile
from gateway.config import ChannelOverride, GatewayConfig, Platform, PlatformConfig
from gateway.platforms.event import MessageEvent
from gateway.run_config_loaders import GatewayConfigLoadersMixin
from gateway.run_inbound_hooks import GatewayInboundHooksMixin
from gateway.session import SessionSource, SessionStore
from gateway.session_context import clear_session_vars, set_session_vars
from gateway.session_identity import resolve_identity
from hermes_cli import plugins


lark_oapi = pytest.importorskip("lark_oapi")
P2ImMessageReceiveV1 = pytest.importorskip("lark_oapi.api.im.v1").P2ImMessageReceiveV1
EVIDENCE = Path(__file__).resolve().parents[2] / "docs/research/kernel-slice-validation"
PLUGIN = EVIDENCE / "integration/mission_feishu_gateway"
RELEASE = "c7ffb979523c3ce9e30f9bece66ae56b985a89aff9eb89ef06e9b9c1313c5b5f"
CHAT = "oc_disposable"
THREAD = "omt_native"
NAMESPACE = "local-thread"
MISSION = "local-pair-contract"
GOAL = "Compare the two records."
NAMED = "reverse-engineering"


def _profile(home, credentials):
    return bind_state(scope_for_profile(home), secrets=credentials, terminal=False)


def _nodes():
    result = {}
    for name, peer in (("default", "reverse"), ("reverse", "default")):
        profile_name = "default" if name == "default" else NAMED
        result[profile_name] = dict(
            app_id=f"cli_{name}", chat_id=CHAT, token=name * 12, self_ids=[f"ou_{name}"],
            peer_mention_id=f"ou_{peer}", peer_sender_ids=[f"cli_{peer}"], operator_ids=["ou_operator"],
        )
    return result


@pytest.fixture(scope="module")
def sealed_controller(tmp_path_factory):
    source = EVIDENCE / "reproducibility"
    build = tmp_path_factory.mktemp("sealed-controller") / "build"
    subprocess.run([sys.executable, "-B", str(source / "rebuild.py"), "build",
                    "--source", str(source / "releases/c7ffb979"), "--release", RELEASE,
                    "--output", str(build)], check=True, capture_output=True, text=True)
    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.syspath_prepend(str(build / RELEASE))
        from collab_runtime import feishu_bridge

    assert Path(feishu_bridge.__file__).is_relative_to(build / RELEASE)
    return feishu_bridge


@pytest.fixture
def controller(tmp_path, sealed_controller):
    nodes = _nodes()
    database = tmp_path / "controller.sqlite"
    bridge = sealed_controller.Bridge(dict(database=str(database), nodes=nodes, lead="default", budget=20, reserve=5))
    with sealed_controller.server(bridge, 0) as http:
        thread = Thread(target=http.serve_forever, daemon=True)
        thread.start()
        try:
            yield bridge, f"http://127.0.0.1:{http.server_address[1]}", nodes
        finally:
            http.shutdown()
            thread.join(timeout=5)


def _callback(node, message_id, body, gateway, *, is_bot=False, thread_id=None, parent_id=None):
    sender = f"ou_{node.name.replace('-', '')}_peer_view" if is_bot else "ou_operator"
    source = SessionSource(platform=Platform.FEISHU, chat_id=CHAT, chat_type="group",
                           user_id=sender, profile=node.name, is_bot=is_bot, thread_id=thread_id)
    resolve_identity(source, runner=gateway, transport_profile=node.name, primary_home=gateway.primary_home)
    raw = P2ImMessageReceiveV1({
        "header": {"app_id": node.route["app_id"], "event_type": "im.message.receive_v1"},
        "event": {
            "sender": {"sender_id": {"open_id": sender}, "sender_type": "app" if is_bot else "user"},
            "message": {"chat_id": CHAT, "chat_type": "group", "message_type": "text", "message_id": message_id,
                        "thread_id": thread_id, "parent_id": parent_id,
                        "content": json.dumps({"text": "@_user_1 " + body}),
                        "mentions": [{"key": "@_user_1", "id": {"open_id": node.route["self_ids"][0]}}]},
        },
    })
    return MessageEvent(source=source, text=body, message_id=message_id, raw_message=raw)


class _Gateway(GatewayConfigLoadersMixin, GatewayInboundHooksMixin):
    def __init__(self, homes):
        self.homes = homes
        self.primary_home = homes["default"]
        self._primary_profile_name = "default"
        self._profile_configs = {NAMED: GatewayConfig()}
        self.config = GatewayConfig(multiplex_profiles=True, platforms={
            Platform.FEISHU: PlatformConfig(channel_overrides={CHAT: ChannelOverride(allow_silence=True)}),
        })

    def _transport_owner(self, source):
        return None  # The fixture supplies the receiving transport explicitly for every callback.

    def _resolve_profile_home_for_source(self, source):
        return self.homes[source.profile]


class _LocalLark:
    """Run the real SDK request builders and emulate native create/get receipts."""

    def __init__(self):
        self.nodes = {}
        self.sent = {}
        self.human_messages = {}
        self.reply_attempts = []
        self.lose_next_reply_ack = False

    def builder(self):
        builder = Mock()
        builder.app_id.return_value = builder.app_secret.return_value = builder

        def build():
            settings, credentials = self.nodes[builder.app_id.call_args.args[0]]
            assert builder.app_secret.call_args.args[0] == credentials["FEISHU_APP_SECRET"]
            return self.for_node(settings)

        builder.build.side_effect = build
        return builder

    def for_node(self, settings):
        def project(body, *, thread_id=None, parent_id=None):
            mention = f'<at user_id="{settings["peer_open_id"]}">协作同伴</at> '
            text = json.loads(body.content)["text"]
            assert text.startswith(mention)
            text = text.removeprefix(mention)
            for row in self.sent.values():
                if row.uuid == body.uuid:
                    assert (row.thread_id, row.parent_id, row.text, row.sender.id) == (
                        thread_id, parent_id, text, settings["app_id"])
                    return SimpleNamespace(success=lambda: True, data=row)
            message_id = f"om_projection{len(self.sent) + 1}"
            row = SimpleNamespace(
                message_id=message_id, chat_id=CHAT, uuid=body.uuid, text=text,
                thread_id=thread_id, parent_id=parent_id,
                sender=SimpleNamespace(id=settings["app_id"], sender_type="app", id_type="app_id"),
            )
            self.sent[message_id] = row
            return SimpleNamespace(success=lambda: True, data=row)

        def create(request):
            assert request.receive_id_type == "chat_id" and request.request_body.receive_id == CHAT
            return project(request.request_body)

        def reply(request):
            assert request.request_body.reply_in_thread is True
            parent = (self.sent | self.human_messages)[request.message_id]
            assert parent.thread_id == THREAD
            self.reply_attempts.append((request.request_body.uuid, request.message_id))
            response = project(request.request_body, thread_id=parent.thread_id, parent_id=request.message_id)
            if self.lose_next_reply_ack:
                self.lose_next_reply_ack = False
                raise TimeoutError("fixture lost the reply ACK after Feishu accepted the UUID")
            return response

        def get(request):
            row = self.sent[request.message_id]
            assert row.sender.id != settings["app_id"]
            return SimpleNamespace(success=lambda: True, data=SimpleNamespace(items=[row]))

        return SimpleNamespace(im=SimpleNamespace(v1=SimpleNamespace(
            message=SimpleNamespace(create=create, get=get, reply=reply))))


def _load(home, settings, credentials, monkeypatch):
    legacy_name = "mission-feishu-gateway"
    plugin_name = "mission-feishu-local-pair" if settings.get("wire_namespace") else legacy_name
    directory = home / "plugins" / plugin_name
    directory.mkdir(parents=True)
    shutil.copyfile(PLUGIN / "__init__.py", directory / "__init__.py")
    manifest = (PLUGIN / "plugin.yaml").read_text(encoding="utf-8")
    (directory / "plugin.yaml").write_text(
        manifest.replace(f"name: {legacy_name}\n", f"name: {plugin_name}\n", 1), encoding="utf-8",
    )
    config = directory / "gateway.json"
    config.write_text(json.dumps(settings), encoding="utf-8")
    config.chmod(0o600)
    (home / "config.yaml").write_text(json.dumps({
        "plugins": {"enabled": [plugin_name]},
        "display": {"platforms": {"feishu": {"interim_assistant_messages": False}}},
    }), encoding="utf-8")
    with _profile(home, credentials):
        manager = plugins.get_plugin_manager()
        manager.discover_and_load()
    plugin = manager._plugins[plugin_name]
    assert plugin.enabled and not plugin.error
    module = plugin.module
    monkeypatch.setattr(module.GatewayBridge, "start_delivery", lambda self: None)
    return manager, module, directory


async def _receive(node, event, gateway, action):
    with _profile(node.home, node.credentials):
        result = await gateway._hm_pre_gateway_dispatch_hook(event, event.source)
    if action == "skip":
        assert result is None
        return None
    assert result is not None and result.text != event.text
    assert result.source is event.source and result.message_id == event.message_id
    return result


def _complete(node, event, gateway, turn_name, decision):
    with _profile(node.home, node.credentials):
        entry = gateway.session_store.get_or_create_session(event.source)
        if node.session is None:
            node.session = entry.session_id
        assert entry.session_id == node.session
        context = set_session_vars(platform="feishu", chat_id=CHAT, message_id=event.message_id,
                                   session_id=entry.session_id)
        ids = {"session_id": entry.session_id, "turn_id": turn_name}
        try:
            plugins.invoke_hook("pre_llm_call", **ids)
            [visible] = plugins.invoke_hook("transform_llm_output", **ids, response_text=json.dumps(decision))
            assert visible == (decision["body"] if decision["action"] == "complete" else "[SILENT]")
            plugins.invoke_hook("post_llm_call", **ids, assistant_response=visible)
            plugins.invoke_hook("on_session_end", **ids, completed=True, failed=False, interrupted=False)
        finally:
            clear_session_vars(context)


@pytest.mark.asyncio
@pytest.mark.parametrize("human_origin", [False, True], ids=["prepared-bot-start", "native-human-thread"])
async def test_sealed_controller_completes_a_directed_local_pair_with_callback_replays(
    tmp_path, monkeypatch, controller, request, human_origin,
):
    bridge, endpoint, nodes = controller
    empty = tmp_path / "empty-bundled-plugins"
    empty.mkdir()
    launch = tmp_path / ".hermes"
    homes = {"default": launch, NAMED: launch / "profiles" / NAMED}
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("HERMES_HOME", str(launch))
    monkeypatch.setenv("HERMES_BUNDLED_PLUGINS", str(empty))
    monkeypatch.setenv("FEISHU_APP_ID", nodes["default"]["app_id"])
    monkeypatch.setenv("FEISHU_APP_SECRET", "fixture-ambient")
    lark = _LocalLark()
    monkeypatch.setattr(lark_oapi.Client, "builder", lark.builder)
    profiles = {}
    for name, route in nodes.items():
        home = homes[name]
        settings = dict(endpoint=endpoint, token=route["token"], app_id=route["app_id"], chat_id=CHAT,
                        own_open_id=route["self_ids"][0], peer_open_id=route["peer_mention_id"])
        if human_origin:
            settings["wire_namespace"] = NAMESPACE
        credentials = {"FEISHU_APP_ID": settings["app_id"], "FEISHU_APP_SECRET": f"fixture-{name}"}
        lark.nodes[settings["app_id"]] = settings, credentials
        manager, module, directory = _load(home, settings, credentials, monkeypatch)
        profiles[name] = SimpleNamespace(name=name, home=home, manager=manager, module=module, route=route,
                                         credentials=credentials, directory=directory, session=None)
    lead, peer = profiles["default"], profiles[NAMED]
    assert lead.manager is not peer.manager
    assert Path(lead.module.__file__).parent != Path(peer.module.__file__).parent
    gateway = _Gateway(homes)
    with _profile(lead.home, lead.credentials):
        gateway.session_store = SessionStore(launch / "sessions", gateway.config)
    request.addfinalizer(gateway.session_store.close_all_db_handles)

    settings = json.loads((lead.directory / "gateway.json").read_text(encoding="utf-8"))
    with pytest.raises(HTTPError) as wrong_bearer:
        lead.module.BridgeClient({**settings, "token": "invalid"})("outbox", {})
    assert wrong_bearer.value.code == 403

    async def deliver(number, target, action, *, foreign=None):
        message_id = f"om_projection{number}"
        sent = lark.sent[message_id]
        event = _callback(target, message_id, sent.text, gateway, is_bot=True,
                          thread_id=sent.thread_id, parent_id=sent.parent_id)
        if foreign is not None:
            await _receive(foreign, event, gateway, "skip")
        with monkeypatch.context() as scoped:
            if target is peer:
                scoped.setattr(gateway.config.streaming, "enabled", True)
            admitted = await _receive(target, event, gateway, action)
            await _receive(target, event, gateway, "skip")
        return message_id, admitted

    def flush(node):
        with _profile(node.home, node.credentials):
            node.module.configured(node.directory).flush()

    marker = f"Mission:{NAMESPACE}" if human_origin else "Mission"
    human_body = f"[{marker} {MISSION}] {GOAL}"
    top_level = _callback(lead, "om_top", human_body, gateway)
    top_level_peer = _callback(lead, "om_toppeer", human_body, gateway, is_bot=True)
    assert gateway.config.group_sessions_per_user is True
    assert gateway.session_store._generate_session_key(top_level.source) != (
        gateway.session_store._generate_session_key(top_level_peer.source))

    if human_origin:
        root_id = "om_human"
        human = _callback(lead, root_id, human_body, gateway, thread_id=THREAD, parent_id="om_topic")
        lark.human_messages[root_id] = SimpleNamespace(thread_id=THREAD)
        await _receive(peer, human, gateway, "skip")
        root = await _receive(lead, human, gateway, "rewrite")
        await _receive(lead, human, gateway, "skip")
        first_projection = 1
    else:
        prepared = bridge.prepare_start(MISSION, GOAL)
        with _profile(peer.home, peer.credentials):
            sender = peer.module.configured(peer.directory)
            expected_ack = {"projection_id": prepared["projection_id"], "native_message": "om_projection1", "recorded": 1}
            assert sender.project_prepared(prepared) == expected_ack
            assert sender.project_prepared(prepared) == expected_ack
        root_id, root = await deliver(1, lead, "rewrite", foreign=peer)
        first_projection = 2

    assert GOAL in root.text
    _complete(lead, root, gateway, "original-plan", {"action": "request", "body": "Check the second record."})
    flush(lead)

    request_id, peer_request = await deliver(first_projection, peer, "rewrite")
    if human_origin:
        assert peer_request.source.thread_id == THREAD
    _complete(peer, peer_request, gateway, "acknowledgement",
              {"action": "reply", "response_status": "accepted", "body": "I will check."})
    flush(peer)

    accepted, _ = await deliver(first_projection + 1, lead, "skip")
    if human_origin:
        lark.lose_next_reply_ack = True
        with pytest.raises(TimeoutError, match="lost the reply ACK"):
            flush(lead)
    flush(lead)
    fulfill_id, fulfillment = await deliver(first_projection + 2, peer, "rewrite")
    assert "Check the second record." in fulfillment.text
    _complete(peer, fulfillment, gateway, "fulfillment",
              {"action": "reply", "response_status": "answered", "body": "The records agree."})
    flush(peer)

    answer_id, answer = await deliver(first_projection + 3, lead, "rewrite")
    assert GOAL in answer.text and "The records agree." in answer.text
    _complete(lead, answer, gateway, "planner-resumed", {"action": "complete", "body": "Both records agree."})
    assert lead.session != peer.session
    if human_origin:
        split = _callback(lead, "om_split", f"[{marker} split-mission] {GOAL}", gateway, thread_id=THREAD)
        with monkeypatch.context() as scoped:
            scoped.setattr(gateway.config, "thread_sessions_per_user", True)
            await _receive(lead, split, gateway, "skip")
        mismatch = _callback(lead, "om_mismatch", f"[{marker} bad-mission] {GOAL}", gateway, thread_id=THREAD)
        mismatch.raw_message.event.message.thread_id = "omt_other"
        await _receive(lead, mismatch, gateway, "skip")

    expected = {
        "default": {root_id: ("plan", "original-plan"), answer_id: ("continue", "planner-resumed")},
        NAMED: {request_id: ("peer", "acknowledgement"), fulfill_id: ("fulfill", "fulfillment")},
    }
    for name, profile in profiles.items():
        reopened = profile.module.configured(profile.directory)
        with _profile(profile.home, profile.credentials):
            reopened.flush()
            reopened.flush()
        assert not reopened.pending()
        with reopened.db() as db:
            assert {row["trigger"]: (row["kind"], row["native_turn"]) for row in db.execute(
                "SELECT * FROM turns WHERE registered=1 AND native_session=?", (profile.session,)
            )} == expected[name]
            triggers = set(expected[name]) | ({accepted} if profile is lead else set())
            assert {row["trigger"] for row in db.execute("SELECT trigger FROM observed")} == triggers

    with bridge.kernel.store.transaction(write=False) as db:
        rows = db.execute("SELECT node,trigger,kind,attempt,result_hash FROM feishu_turns ORDER BY rowid").fetchall()
        assert [(row["node"], row["trigger"], row["kind"]) for row in rows] == [
            ("default", root_id, "plan"), (NAMED, request_id, "peer"),
            (NAMED, fulfill_id, "fulfill"), ("default", answer_id, "continue"),
        ]
        assert len({row["attempt"] for row in rows if row["result_hash"]}) == 4
        assert {tuple(row) for row in db.execute("SELECT platform_message,received FROM feishu_projections")} == {
            (message, message) for message in lark.sent
        }
        assert db.execute("SELECT count(*) FROM feishu_claims").fetchone()[0] == 4
        continuation = db.execute("SELECT previous_attempt_id,attempt_id FROM planning_continuations").fetchall()
        assert [tuple(row) for row in continuation] == [(rows[0]["attempt"], rows[-1]["attempt"])]
        settled = {row["subject"]: json.loads(row["details"]) for row in db.execute(
            "SELECT subject,details FROM journal WHERE event='feishu_native_result'"
        )}
        assert len(settled) == 4
        for row in rows:
            profile = profiles[row["node"]]
            result = settled[row["attempt"]]
            assert result["native_session_id"] == profile.session and result["trigger"] == row["trigger"]
            assert result["native_turn_id"] == expected[row["node"]][row["trigger"]][1]
        assert settled[rows[-1]["attempt"]]["action"] == "complete"
        assert db.execute("PRAGMA user_version").fetchone()[0] == 5
    if human_origin:
        assert root.source.user_id == "ou_operator" and not root.source.is_bot
        assert answer.source.user_id != root.source.user_id and answer.source.is_bot
        assert [(row.thread_id, row.parent_id) for row in lark.sent.values()] == [
            (THREAD, parent) for parent in (root_id, request_id, accepted, fulfill_id)]
        assert all(row.text.startswith(f"[MissionBridge:{NAMESPACE} ") for row in lark.sent.values())
        retry = (lark.sent[fulfill_id].uuid, accepted)
        assert lark.reply_attempts[2:4] == [retry, retry]
    else:
        assert len(lark.sent) == 5
