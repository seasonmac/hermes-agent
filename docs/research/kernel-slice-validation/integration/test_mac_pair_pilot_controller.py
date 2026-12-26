"""Run the actual isolated pilot executable and sealed gateway HTTP client."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from hashlib import sha256
import importlib.util
import json
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
from threading import Barrier
import time
from urllib.error import HTTPError, URLError
from zipfile import ZipFile

import pytest

from tests.waiting import wait_until


ROOT = Path(__file__).resolve().parent
REPRO = ROOT.parent / "reproducibility"
CONTROLLER = ROOT / "mac_pair_pilot_controller.py"
RELEASE = "c7ffb979523c3ce9e30f9bece66ae56b985a89aff9eb89ef06e9b9c1313c5b5f"
LEAD = "default"
PEER = "reverse-engineering"
ROOM = "oc_fixture"
THREAD = "omt_fixture"
USER = "ou_operator"
MISSION = "pilot-one"
GOAL = "核对两条记录。"


@pytest.fixture(scope="module")
def release(tmp_path_factory):
    stage = tmp_path_factory.mktemp("guarded-pilot") / "build"
    subprocess.run(
        [sys.executable, "-B", str(REPRO / "rebuild.py"), "build",
         "--source", str(REPRO / "releases" / RELEASE[:8]), "--release", RELEASE,
         "--output", str(stage)],
        check=True, capture_output=True, text=True,
    )
    return stage / RELEASE


@pytest.fixture(scope="module")
def bridge_client(tmp_path_factory):
    source = REPRO / "mac-pair/263f8a61"
    lock = json.loads((source / "source-lock.json").read_text())
    archive = source / lock["source_archive"]
    assert sha256(archive.read_bytes()).hexdigest() == lock["source_archive_sha256"]
    with ZipFile(archive) as package:
        raw = package.read(f"{lock['plugin_id']}/__init__.py")
    assert sha256(raw).hexdigest() == lock["plugin_source_sha256"]
    path = tmp_path_factory.mktemp("pilot-gateway-client") / "gateway.py"
    path.write_bytes(raw)
    spec = importlib.util.spec_from_file_location("sealed_pilot_gateway_client", path)
    module = importlib.util.module_from_spec(spec)
    with pytest.MonkeyPatch.context() as patch:
        patch.setitem(sys.modules, spec.name, module)
        spec.loader.exec_module(module)
        yield module.BridgeClient


@pytest.fixture
def settings(tmp_path):
    directory = tmp_path / "state"
    directory.mkdir(mode=0o700)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    return {
        "database": str(directory / "pilot.sqlite"),
        "port": port,
        "lead": LEAD,
        "budget": 20,
        "reserve": 5,
        "nodes": {
            LEAD: {
                "app_id": "cli_lead", "chat_id": ROOM, "token": "lead-fixture-secret" * 3,
                "self_ids": ["ou_lead"], "peer_mention_id": "ou_peer", "peer_sender_ids": ["cli_peer"],
                "operator_ids": [USER],
            },
            PEER: {
                "app_id": "cli_peer", "chat_id": ROOM, "token": "peer-fixture-secret" * 3,
                "self_ids": ["ou_peer"], "peer_mention_id": "ou_lead", "peer_sender_ids": ["cli_lead"],
                "operator_ids": [],
            },
        },
        "pilot": {"mission_id": MISSION, "goal": GOAL, "operator_open_id": USER, "chat_id": ROOM,
                  "thread_id": THREAD, "expires_at": int(time.time()) + 3600},
    }


def _command(release, settings, *, path=None):
    path = path or Path(settings["database"]).with_name("controller.json")
    path.write_text(json.dumps(settings, ensure_ascii=False), encoding="utf-8")
    path.chmod(0o600)
    return [sys.executable, "-I", "-B", str(CONTROLLER), "--release-dir", str(release),
            "--config", str(path), "serve"]


@contextmanager
def _service(release, settings, bridge_client):
    clients = {name: bridge_client({
        "endpoint": f"http://127.0.0.1:{settings['port']}", "token": row["token"],
    }) for name, row in settings["nodes"].items()}
    with subprocess.Popen(_command(release, settings), stdout=subprocess.DEVNULL, stderr=subprocess.PIPE) as process:
        def listening():
            if process.poll() is not None:
                pytest.fail(process.stderr.read().decode())
            try:
                return "projections" in clients[LEAD]("outbox", {})
            except URLError:
                return False

        try:
            wait_until(listening, what="authenticated pilot listener")
            yield clients
        finally:
            if process.poll() is None:
                process.terminate()
                process.communicate(timeout=10)


def _root(**overrides):
    return {
        "chat_id": ROOM, "receiving_app_id": "cli_lead", "mentions": ["ou_lead"],
        "sender_type": "user", "sender_id": USER, "message_id": "om_original",
        "thread_id": THREAD, "parent_id": "om_topicroot",
        "text": f"[Mission {MISSION}] {GOAL}", "directed_output_safe": True,
        "delivery_nonce": "original-native-delivery", **overrides,
    }


def _rows(settings, query):
    with closing(sqlite3.connect(Path(settings["database"]).as_uri() + "?mode=ro", uri=True)) as db:
        return db.execute(query).fetchall()


def _result(decision, trigger, kind, body, **fields):
    return {
        "attempt_id": decision["attempt_id"], "chat_id": ROOM, "trigger_message_id": trigger,
        "kind": kind, "body": body, "native_session_id": f"session-{decision['kind']}",
        "native_turn_id": f"turn-{decision['kind']}", **fields,
    }


def _handoff(sender, projection, message, parent):
    receiver = "peer" if sender == "lead" else "lead"
    return _root(receiving_app_id=f"cli_{receiver}", mentions=[f"ou_{receiver}"], sender_type="app",
                 sender_id=f"cli_{sender}", message_id=message, parent_id=parent, text=projection["text"])


def _record(client, projection, trigger):
    ack = {"projection_id": projection["uuid"], "message_id": trigger, "chat_id": ROOM}
    assert client("project", ack) == client("project", ack) == {"action": "recorded"}


def test_native_replay_keeps_one_root_and_the_original_projection_uuid(release, settings, bridge_client):
    packet = _root()
    with _service(release, settings, bridge_client) as clients:
        lead = clients[LEAD]
        with pytest.raises(HTTPError) as unauthorized:
            bridge_client({"endpoint": lead.url, "token": "fixture-unauthorized"})("inbound", packet)
        assert unauthorized.value.code == 403
        with pytest.raises(HTTPError) as unsupported:
            lead("prepare-start", packet)
        assert unsupported.value.code == 404

        def claim(message):
            simultaneous.wait(timeout=5)
            return lead("inbound", message)

        simultaneous = Barrier(2)
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(claim, packet)
            second = pool.submit(claim, _root(message_id="om_other", text="[Mission pilot-two] New goal."))
            issued, denied = first.result(timeout=10), second.result(timeout=10)
        assert (issued["action"], issued["mission_id"], issued["kind"], issued["remaining_reservations"]) == (
            "turn", MISSION, "plan", 3,
        )
        assert denied == {"action": "ignore"}
        assert lead("inbound", _root(message_id="om_duplicate")) == {"action": "ignore"}

    with _service(release, settings, bridge_client) as clients:
        lead, peer = clients[LEAD], clients[PEER]
        assert lead("inbound", _root(text=packet["text"] + "变更")) == {"action": "ignore"}
        assert lead("inbound", _root(thread_id="omt_wrong")) == {"action": "ignore"}
        assert lead("inbound", _root(delivery_nonce="different-native-delivery")) == {"action": "ignore"}
        assert lead("inbound", packet) == issued
        result = _result(issued, packet["message_id"], "request", "核对第二条记录。")
        projection = lead("result", result)["projection"]
        assert lead("result", result)["projection"] == projection
        assert projection["uuid"] == projection["projection_id"]
        _record(lead, projection, "om_projection")
        handoff = _handoff("lead", projection, "om_projection", packet["message_id"])
        assert peer("inbound", {**handoff, "thread_id": "omt_wrong"}) == {"action": "ignore"}
        assert peer("inbound", {**handoff, "sender_id": "cli_someotherapp"}) == {"action": "ignore"}
        peer_attempt = peer("inbound", handoff)
        assert (peer_attempt["mission_id"], peer_attempt["kind"], peer_attempt["remaining_reservations"]) == (
            MISSION, "peer", 2,
        )
        assert lead("inbound", packet) == {"action": "ignore"}

    assert _rows(settings, "SELECT mission, policy, budget, reserve FROM feishu_contracts") == [
        (MISSION, "agent_directed", 20, 5),
    ]
    assert _rows(settings, "SELECT kind, trigger FROM feishu_turns ORDER BY rowid") == [
        ("plan", "om_original"), ("peer", "om_projection"),
    ]
    assert _rows(settings, "SELECT id, platform_message, received FROM feishu_projections") == [
        (projection["uuid"], "om_projection", "om_projection"),
    ]


def test_approved_topic_permits_fulfillment_and_original_planner_continuation(release, settings, bridge_client):
    with _service(release, settings, bridge_client) as clients:
        lead, peer = clients[LEAD], clients[PEER]
        plan = lead("inbound", _root())
        first = lead("result", _result(plan, "om_original", "request", "Compare the records."))["projection"]
        _record(lead, first, "om_request")
        review = peer("inbound", _handoff("lead", first, "om_request", "om_original"))
        response = _result(review, "om_request", "reply", "I will check.", response_status="accepted")
        accepted = peer("result", response)["projection"]
        _record(peer, accepted, "om_accepted")
        receipt = _handoff("peer", accepted, "om_accepted", "om_request")
        assert lead("inbound", receipt) == {"action": "ignore", "response_status": "accepted"}
        assert lead("fulfill", {**receipt, "thread_id": "omt_wrong"}) == {"projection": None}
        fulfillment = lead("fulfill", receipt)["projection"]
        assert lead("fulfill", receipt) == {"projection": fulfillment}
        _record(lead, fulfillment, "om_fulfill")
        fulfill = peer("inbound", _handoff("lead", fulfillment, "om_fulfill", "om_accepted"))
        result = _result(fulfill, "om_fulfill", "reply", "The records match.", response_status="answered")
        answer = peer("result", result)["projection"]
        _record(peer, answer, "om_answer")
        resumed = lead("inbound", _handoff("peer", answer, "om_answer", "om_fulfill"))
        assert (resumed["mission_id"], resumed["kind"], resumed["remaining_reservations"]) == (MISSION, "continue", 0)
        complete = _result(resumed, "om_answer", "complete", "The records match.", native_session_id="session-plan")
        assert lead("result", complete)["projection"] is None
    assert _rows(settings, "SELECT kind, trigger FROM feishu_turns ORDER BY rowid") == [
        ("plan", "om_original"), ("peer", "om_request"), ("fulfill", "om_fulfill"), ("continue", "om_answer"),
    ]
    assert _rows(settings, "SELECT state FROM attempts") == [("completed",)] * 4


@pytest.mark.parametrize(("changes", "action"), [
    ({"sender_id": "ou_unapproved"}, "ignore"),
    ({"sender_type": "app"}, "ignore"),
    ({"receiving_app_id": "cli_other"}, "pass"),
    ({"chat_id": "oc_other"}, "pass"),
    ({"thread_id": None}, "ignore"),
    ({"text": f"[Mission {MISSION}]  {GOAL}"}, "ignore"),
])
def test_only_exact_user_frame_in_approved_topic_can_open_ledger(
    release, settings, bridge_client, changes, action,
):
    with _service(release, settings, bridge_client) as clients:
        assert clients[LEAD]("inbound", _root(**changes)) == {"action": action}
    assert _rows(settings, "SELECT id FROM missions") == []


def test_expired_grant_cannot_open_ledger(release, settings, bridge_client):
    settings["pilot"]["expires_at"] = int(time.time()) - 1
    with _service(release, settings, bridge_client) as clients:
        assert clients[LEAD]("inbound", _root()) == {"action": "ignore"}
    assert _rows(settings, "SELECT id FROM missions") == []


def test_changed_scope_cannot_reopen_pilot_database(release, settings, bridge_client):
    with _service(release, settings, bridge_client) as clients:
        assert clients[LEAD]("inbound", _root())["action"] == "turn"
    settings["pilot"]["thread_id"] = "omt_other"
    refused = subprocess.run(_command(release, settings), capture_output=True, text=True, timeout=10)
    assert refused.returncode != 0
    assert "pilot contract differs from the existing ledger" in refused.stderr
    assert _rows(settings, "SELECT trigger FROM feishu_turns") == [("om_original",)]


def test_unbound_database_is_never_migrated(release, settings):
    database = Path(settings["database"])
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("CREATE TABLE retained_state (payload TEXT)")
        db.execute("INSERT INTO retained_state VALUES ('original route')")
    database.chmod(0o600)
    original = database.read_bytes()
    refused = subprocess.run(_command(release, settings), capture_output=True, text=True, timeout=10)
    assert refused.returncode != 0
    assert "database does not belong to this pilot" in refused.stderr
    assert database.read_bytes() == original


def test_database_cannot_be_created_outside_pilot_config_directory(release, settings, tmp_path):
    config = Path(settings["database"]).with_name("controller.json")
    other = tmp_path / "other-private-state"
    other.mkdir(mode=0o700)
    database = other / "new.sqlite"
    settings["database"] = str(database)
    with subprocess.Popen(_command(release, settings, path=config), stderr=subprocess.PIPE, text=True) as process:
        try:
            wait_until(lambda: process.poll() is not None or database.exists(), what="pilot launch decision")
            assert not database.exists()
            assert process.poll() != 0
            assert "database must share the dedicated pilot config directory" in process.stderr.read()
        finally:
            if process.poll() is None:
                process.terminate()
