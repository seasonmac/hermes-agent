"""Same-room wire isolation for the separately installed Mission bridge."""

from hashlib import sha256
import json
import shutil
from types import SimpleNamespace
from zipfile import ZipFile

import pytest

from gateway.config import GatewayConfig
from gateway.run_inbound_hooks import GatewayInboundHooksMixin
from hermes_cli import plugins
from tests.plugins.test_mission_feishu_gateway import SETTINGS, SOURCE, incoming


LEGACY = "mission-feishu-gateway"
LOCAL = "mission-feishu-local-pair"
NAMESPACE = "season-pair"
PROJECTION = "eed71ec5-21ca-4b5c-8a1e-5dfaad2b3489"


class _Gateway(GatewayInboundHooksMixin):
    config = GatewayConfig()

    def _room_allow_silence(self, source):
        return False


def _install(home, name, settings):
    directory = home / "plugins" / name
    directory.mkdir(parents=True)
    if name == LEGACY:
        sealed = SOURCE.parents[1] / "reproducibility/ubuntu-sender/48eefdec"
        info = json.loads((sealed / "source-lock.json").read_bytes())
        with ZipFile(sealed / info["source_archive"]) as archive:
            for filename, member in info["members"].items():
                data = archive.read(f"mission_feishu_gateway/{filename}")
                assert sha256(data).hexdigest() == member["sha256"]
                (directory / filename).write_bytes(data)
    else:
        shutil.copyfile(SOURCE / "__init__.py", directory / "__init__.py")
        manifest = (SOURCE / "plugin.yaml").read_text().replace(f"name: {LEGACY}", f"name: {name}")
        (directory / "plugin.yaml").write_text(manifest)
    path = directory / "gateway.json"
    path.write_text(json.dumps(settings))
    path.chmod(0o600)
    return directory


@pytest.fixture
def same_room(tmp_path, monkeypatch, request):
    settings = {
        LOCAL: {**SETTINGS, "endpoint": "http://127.0.0.1:19998", "wire_namespace": NAMESPACE},
    }
    legacy = getattr(request, "param", SETTINGS)
    if legacy:
        settings[LEGACY] = legacy
    directories = {name: _install(tmp_path, name, config) for name, config in settings.items()}
    (tmp_path / "config.yaml").write_text(json.dumps({"plugins": {"enabled": list(settings)}}))
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_BUNDLED_PLUGINS", str(tmp_path / "empty"))
    monkeypatch.setenv("FEISHU_APP_ID", SETTINGS["app_id"])
    monkeypatch.setenv("FEISHU_APP_SECRET", "fixture-secret")
    manager = plugins.get_plugin_manager()
    manager.discover_and_load()
    calls = {name: [] for name in settings}
    bridges = {}
    for name, config in settings.items():
        loaded = manager._plugins[name]
        assert loaded.enabled and not loaded.error
        module = loaded.module
        monkeypatch.setattr(module.BridgeClient, "__call__", _controller(calls[name]))
        monkeypatch.setattr(module.GatewayBridge, "start_delivery", lambda self: None)
        bridges[name] = module.GatewayBridge(directories[name], config)
    return manager, bridges, calls


def _controller(calls):
    def request(self, operation, packet):
        calls.append((operation, packet))
        if operation == "inbound":
            if packet["sender_type"] == "user" and packet["sender_id"] != "ou_operator":
                return {"action": "ignore"}
            return {
                "action": "turn", "kind": "plan",
                "attempt_id": packet["message_id"], "body": packet["text"],
            }

    return request


def _event(message_id, text, *, sender_type="user", sender_id="ou_operator", parent_id=None, thread_id=None):
    event = incoming(text)
    event.message_id = event.raw_message.event.message.message_id = message_id
    event.source.user_id = sender_id
    event.source.is_bot = sender_type == "app"
    event.raw_message.event.sender.sender_type = sender_type
    event.raw_message.event.sender.sender_id.open_id = sender_id
    event.raw_message.event.message.parent_id = parent_id
    event.source.thread_id = event.raw_message.event.message.thread_id = thread_id
    return event


@pytest.mark.asyncio
async def test_namespaced_wire_coexists_with_the_unchanged_legacy_plugin(same_room, monkeypatch):
    manager, bridges, calls = same_room
    gateway = _Gateway()

    async def dispatch(event):
        return await gateway._hm_pre_gateway_dispatch_hook(event, event.source)

    local = _event("om_local", "[Mission:season-pair test] Compare [Mission old] as text.")
    legacy = _event("om_legacy", "[Mission old] Compare [Mission:season-pair test] as text.")
    for event in (legacy, local):
        admitted = await dispatch(event)
        assert admitted is not None and admitted.text != event.text
        assert await dispatch(event) is None
    assert [packet["text"] for _, packet in calls[LEGACY]] == [legacy.text]
    assert [packet["text"] for _, packet in calls[LOCAL]] == ["[Mission test] Compare [Mission old] as text."]
    with bridges[LOCAL].db() as db:
        row = db.execute("SELECT packet,envelope FROM observed WHERE trigger='om_local'").fetchone()
        assert json.loads(row["packet"])["text"].startswith("[Mission test]")
        assert local.text in json.loads(row["envelope"])["event"]["message"]["content"]

    assert await dispatch(_event("om_other", "[Mission:season-pair-extra test] wrong namespace")) is None
    assert await dispatch(_event("om_malformed", "[MissionBridge:season-pair] missing wire argument")) is None
    wrong_app = _event("om_wrongapp", local.text)
    wrong_app.raw_message.header.app_id = "cli_other"
    assert await dispatch(wrong_app) is None
    no_receipt = _event("om_unverified", local.text)
    no_receipt.raw_message = None
    assert await dispatch(no_receipt) is None
    assert len(calls[LEGACY]) == len(calls[LOCAL]) == 1

    unauthorized = _event("om_unauthorized", local.text, sender_id="ou_unenrolled")
    assert await dispatch(unauthorized) is None
    assert await dispatch(unauthorized) is None
    assert len(calls[LOCAL]) == 2
    assert calls[LOCAL][-1][1]["sender_id"] == "ou_unenrolled"

    for name, unit in bridges.items():
        with unit.db() as db:
            db.execute("INSERT INTO outbox(id,projection,native_message,recorded) VALUES(?,?,?,1)",
                       (name, "{}", f"om_{name}"))
        ordinary = _event(f"om_display_{name}", "Ordinary bot display", sender_type="app",
                          parent_id=f"om_{name}")
        assert await dispatch(ordinary) is None

    module = manager._plugins[LOCAL].module
    monkeypatch.setattr(module, "verified_app_author", lambda settings, packet: "cli_peer")
    bridge_text = f"[MissionBridge:season-pair {PROJECTION}]\npeer result"
    assert await dispatch(_event("om_foreign_anchor", bridge_text, sender_type="app",
                                 parent_id=f"om_{LEGACY}")) is None
    assert len(calls[LOCAL]) == 2
    assert await dispatch(_event("om_projection", bridge_text, sender_type="app")) is not None
    assert calls[LOCAL][-1][1]["text"] == f"[MissionBridge {PROJECTION}]\npeer result"
    threaded = _event("om_threaded", bridge_text, sender_type="app",
                      parent_id="om_local", thread_id="omt_local")
    assert (await dispatch(threaded)).source.thread_id == "omt_local"
    ordinary = _event("om_ordinary", "Describe the phrase [Mission:season-pair test].")
    assert (await dispatch(ordinary)).text == ordinary.text


@pytest.mark.asyncio
async def test_unloading_pilot_registrations_preserves_the_legacy_route(same_room):
    manager, _, calls = same_room
    gateway = _Gateway()

    async def dispatch(event):
        return await gateway._hm_pre_gateway_dispatch_hook(event, event.source)

    local = _event("om_pilot_before_unload", "[Mission:season-pair test] Pilot request")
    assert (await dispatch(local)).text != local.text
    assert manager.unload(LOCAL)

    legacy = _event("om_legacy_after_unload", "[Mission legacy] Existing request")
    assert (await dispatch(legacy)).text != legacy.text
    assert len(calls[LOCAL]) == len(calls[LEGACY]) == 1

    late = _event("om_pilot_after_unload", "[Mission:season-pair test] Late request")
    assert await dispatch(late) is late
    assert len(calls[LOCAL]) == len(calls[LEGACY]) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("same_room", [
    None, {**SETTINGS, "chat_id": "oc_another_room"}, {**SETTINGS, "app_id": "cli_anotherapp"},
], indirect=True)
async def test_namespace_only_profile_drops_legacy_frames_without_a_legacy_owner(same_room):
    _, _, calls = same_room
    gateway = _Gateway()
    event = _event("om_legacy", "[Mission old] should not reach the ordinary model")
    assert await gateway._hm_pre_gateway_dispatch_hook(event, event.source) is None
    assert calls[LOCAL] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["pending", "start_delivery"])
async def test_failed_delivery_kick_drops_marked_input_and_leaves_ordinary_traffic(same_room, monkeypatch, operation):
    manager, _, calls = same_room
    unit = manager._plugins[LOCAL].module.GatewayBridge
    gateway = _Gateway()

    def failed(self):
        raise OSError("unavailable outbox")

    monkeypatch.setattr(unit, "pending", lambda self: True)
    monkeypatch.setattr(unit, operation, failed)
    marked = _event("om_marked", "[Mission:season-pair test] This failed.")
    assert await gateway._hm_pre_gateway_dispatch_hook(marked, marked.source) is None
    ordinary = _event("om_ordinary", "Explain the phrase [Mission:season-pair test].")
    assert (await gateway._hm_pre_gateway_dispatch_hook(ordinary, ordinary.source)).text == ordinary.text
    assert calls[LOCAL] == []


def test_namespaced_plugin_requires_a_distinct_manifest(same_room, tmp_path, monkeypatch):
    manager, _, _ = same_room
    module = manager._plugins[LOCAL].module
    directory = tmp_path / "wrong-manifest"
    directory.mkdir()
    (directory / "__init__.py").touch()
    config = directory / "gateway.json"
    config.write_text(json.dumps({**SETTINGS, "wire_namespace": NAMESPACE}))
    config.chmod(0o600)
    monkeypatch.setattr(module, "__file__", str(directory / "__init__.py"))
    ctx = SimpleNamespace(plugin_id=LEGACY, manifest=SimpleNamespace(name=LEGACY),
                          register_hook=lambda *_: None, register_platform_handler=lambda *_: None)
    with pytest.raises(ValueError, match="manifest"):
        module.register(ctx)
    assert not (directory / "gateway.sqlite").exists()


def test_wire_namespace_is_immutable_for_a_journal(same_room, tmp_path):
    manager, _, _ = same_room
    module = manager._plugins[LOCAL].module
    settings = {**SETTINGS, "wire_namespace": NAMESPACE}
    module.GatewayBridge(tmp_path, settings)
    for altered in (SETTINGS, {**settings, "wire_namespace": "other-name"}):
        with pytest.raises(ValueError, match="wire_namespace"):
            module.GatewayBridge(tmp_path, altered)
    module.GatewayBridge(tmp_path, settings)


def test_wire_namespace_requires_an_empty_unbound_legacy_journal(same_room, tmp_path):
    manager, _, _ = same_room
    legacy = manager._plugins[LEGACY].module.GatewayBridge(tmp_path, SETTINGS)
    with legacy.db() as db:
        legacy.queue_projection(db, {"projection_id": PROJECTION})
    module = manager._plugins[LOCAL].module
    with pytest.raises(ValueError, match="wire_namespace"):
        module.GatewayBridge(tmp_path, {**SETTINGS, "wire_namespace": NAMESPACE})
    module.GatewayBridge(tmp_path, SETTINGS)


def test_project_prepared_encodes_only_the_native_wire_header(same_room, monkeypatch):
    manager, bridges, _ = same_room
    module = manager._plugins[LOCAL].module
    unit = bridges[LOCAL]
    canonical = f"[MissionBridge {PROJECTION}]\nKeep [Mission old] in the report."
    projection = dict(projection_id=PROJECTION, uuid=PROJECTION, chat_id=SETTINGS["chat_id"],
                      mention_id=SETTINGS["peer_open_id"], text=canonical)
    controller_calls = []
    sends = []

    def controller(operation, packet):
        controller_calls.append((operation, packet))
        if operation == "outbox":
            return {"projections": [projection]}
        return {"action": "recorded"}

    def create(request):
        sends.append(request)
        return SimpleNamespace(success=lambda: True, data=SimpleNamespace(message_id="om_ack"))

    client = SimpleNamespace(im=SimpleNamespace(v1=SimpleNamespace(message=SimpleNamespace(create=create))))
    monkeypatch.setattr(module, "feishu_client", lambda settings: client)
    unit.api = controller
    receipt = unit.project_prepared(projection)
    assert unit.project_prepared(projection) == receipt
    assert receipt == {"projection_id": PROJECTION, "native_message": "om_ack", "recorded": 1}
    [sent] = sends
    assert sent.request_body.uuid == PROJECTION
    wire = json.loads(sent.request_body.content)["text"]
    assert wire == ('<at user_id="ou_other">协作同伴</at> '
                    f"[MissionBridge:season-pair {PROJECTION}]\nKeep [Mission old] in the report.")
    assert controller_calls == [("outbox", {}), ("project", {
        "projection_id": PROJECTION, "chat_id": SETTINGS["chat_id"], "message_id": "om_ack",
    })]
    with unit.db() as db:
        [saved] = db.execute("SELECT projection FROM outbox").fetchone()
    assert json.loads(saved)["text"] == canonical


@pytest.mark.parametrize("invalid", [None, "", "season pair", "season-pair\n", "Season-pair", "a:b"])
def test_wire_namespace_has_one_exact_ascii_spelling(same_room, tmp_path, invalid):
    manager, _, _ = same_room
    module = manager._plugins[LOCAL].module
    with pytest.raises(ValueError, match="wire_namespace"):
        module.GatewayBridge(tmp_path, {**SETTINGS, "wire_namespace": invalid})
