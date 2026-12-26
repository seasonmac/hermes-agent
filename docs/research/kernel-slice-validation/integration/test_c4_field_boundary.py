"""Check the deployed Feishu contract using its sealed controller source and temp DBs."""

import json
from pathlib import Path
import subprocess
import sys
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest


RELEASE = "8bd05353353f4180ea80e75de390cf335d21230390a058616f5c2af7d4b9b675"
HERE = Path(__file__).resolve().parent
REBUILD = HERE.parent / "reproducibility"
RUNTIME = HERE.parents[4] / "collaboration-runtime" / "src"


@pytest.fixture(scope="module")
def sealed_controller(tmp_path_factory):
    root = tmp_path_factory.mktemp("sealed-controller")
    completed = subprocess.run(
        [
            sys.executable,
            "-I",
            "-B",
            REBUILD / "rebuild.py",
            "build",
            "--source",
            REBUILD / "releases" / "8bd05353",
            "--release",
            RELEASE,
            "--output",
            root,
        ],
        capture_output=True,
        text=True,
        check=True,
        timeout=15,
    )
    assert json.loads(completed.stdout)["files"] == 92
    return root / RELEASE


def _scenario(name, package, tmp_path):
    subprocess.run(
        [sys.executable, "-I", "-B", __file__, name, package, tmp_path],
        check=True,
        timeout=15,
    )


@pytest.mark.parametrize("name", ["api_scope", "bound_direct_route", "private_scope"])
def test_sealed_feishu_scope(name, sealed_controller, tmp_path):
    _scenario(name, sealed_controller, tmp_path)


def test_release_rollback_requires_pre_migration_database(sealed_controller, tmp_path):
    _scenario("create_v5", sealed_controller, tmp_path)
    _scenario("migrate_v6", RUNTIME, tmp_path)
    _scenario("old_release_after_migration", sealed_controller, tmp_path)


def _config(scratch):
    nodes = {}
    for name, peer in (("lead", "peer"), ("peer", "lead")):
        nodes[name] = {
            "app_id": "app-" + name,
            "chat_id": "chat-" + name,
            "token": name * 40,
            "self_ids": ["open-" + name],
            "peer_sender_ids": ["app-" + peer],
            "peer_mention_id": "open-" + peer,
            "operator_ids": ["operator-" + name],
        }
    return {"database": str(scratch / "shared.sqlite"), "lead": "lead", "nodes": nodes}


def _event(mission):
    return {
        "directed_output_safe": True,
        "receiving_app_id": "app-lead",
        "chat_id": "chat-lead",
        "sender_id": "operator-lead",
        "sender_type": "user",
        "mentions": ["open-lead"],
        "message_id": "trigger-original",
        "delivery_nonce": "same-native-callback",
        "text": f"[Mission {mission}] Check inventory.",
    }


def _result(attempt):
    return {
        "chat_id": "chat-lead",
        "kind": "request",
        "body": "Count sealed boxes.",
        "native_session_id": "original-session",
        "native_turn_id": "original-turn",
        "attempt_id": attempt,
        "trigger_message_id": "trigger-original",
    }


def _dump(bridge):
    with bridge.kernel.store.transaction(write=False) as db:
        return list(db.iterdump())


def _api_scope(scratch):
    from collab_runtime.feishu_bridge import Bridge, server

    config = _config(scratch)
    bridge = Bridge(config)
    with server(bridge, 0) as httpd:
        thread = Thread(target=httpd.serve_forever)
        thread.start()

        def post(node, route, packet):
            token = config["nodes"].get(node, {}).get("token", "unregistered")
            request = Request(
                f"http://127.0.0.1:{httpd.server_port}/v1/{route}",
                data=json.dumps(packet).encode(),
                headers={"Authorization": f"Bearer {token}"},
            )
            try:
                response = urlopen(request, timeout=3)
            except HTTPError as error:
                response = error
            with response:
                return response.code, json.load(response)

        try:
            assert post("unknown", "inbound", _event("ordinary")) == (
                403,
                {"error": "unauthorized"},
            )
            status, admitted = post("lead", "inbound", _event("ordinary"))
            assert status == 200 and admitted["action"] == "turn"
            attempt = bridge.kernel.attempt(admitted["attempt_id"])
            assert attempt.state == "claimed"
            assert bridge.kernel.native_binding("ordinary", attempt.binding) is None
            before = _dump(bridge)
            original = _result(attempt.attempt_id)
            assert post("peer", "result", {**original, "node": "lead"}) == (
                409,
                {"error": "attempt_scope"},
            )
            assert post("lead", "c4", original) == (404, {"error": "unknown_operation"})
            assert post(
                "lead", "result", {**original, "kind": "router_suggestion"}
            ) == (409, {"error": "action_scope"})
            assert bridge.kernel.attempt(attempt.attempt_id).state == "claimed"
            assert not bridge.kernel.messages("ordinary")
            assert _dump(bridge) == before
        finally:
            httpd.shutdown()
            thread.join(timeout=3)


def _bound_direct_route(scratch):
    from collab_runtime.feishu_bridge import Bridge
    from collab_runtime.store import Rejected
    from request_routing import RequestRouting

    class Trial(Bridge):
        def _transaction_kernel(self, db):
            kernel = super()._transaction_kernel(db)

            def handle(attempt, message, request_id, recipient, body):
                scope = db.execute(
                    """SELECT t.mission,t.node,m.collaboration FROM feishu_turns t
                       JOIN missions m ON m.id=t.mission WHERE t.attempt=?""",
                    (attempt,),
                ).fetchone()
                return RequestRouting(kernel, router_allowances={}).route(
                    scope["mission"],
                    scope["collaboration"],
                    attempt,
                    request_id,
                    message,
                    principal=scope["node"],
                    body=body,
                    mentioned_member=recipient,
                )["request_receipt"]

            kernel.request = handle
            return kernel

    config = _config(scratch)
    bridge = Trial(config)
    authenticated = bridge.authenticate("Bearer " + config["nodes"]["lead"]["token"])
    admitted = bridge.inbound(authenticated, _event("ordinary"))
    packet = _result(admitted["attempt_id"])
    receipt = bridge.result(authenticated, packet)
    assert bridge.result(authenticated, packet) == receipt
    assert receipt["projection"]["text"].endswith(packet["body"])
    (message,) = bridge.kernel.messages("ordinary")
    assert message["message"]["recipient_agent_id"] == "peer"
    assert message["message"]["body"] == packet["body"]
    assert bridge.kernel.step_state("ordinary", "planning") == "waiting_event"
    assert len(bridge.kernel.status("ordinary")["attempts"]) == 1
    with bridge.kernel.store.transaction(write=False) as db:
        scope = db.execute(
            "SELECT collaboration FROM missions WHERE id='ordinary'"
        ).fetchone()[0]
    with pytest.raises(Rejected, match="inactive_sender"):
        RequestRouting(bridge.kernel, router_allowances={}).route(
            "ordinary",
            scope,
            packet["attempt_id"],
            "after-result",
            "after-result",
            principal=authenticated,
            body="Cannot reopen the final callback.",
            mentioned_member="peer",
        )


def _private_scope(scratch):
    from collab_runtime.store import Rejected
    from private_feishu_service import PrivateBridge

    template = scratch / "template.json"
    template.write_text('{"lead":"lead","slots":8}')
    template.chmod(0o600)
    config = _config(scratch)
    bridge = PrivateBridge(
        config,
        {
            "template": str(template),
            "mission_prefix": "research-",
            "state_root": str(scratch / "private"),
        },
    )
    authenticated = bridge.authenticate("Bearer " + config["nodes"]["lead"]["token"])
    result = bridge.inbound(authenticated, _event("research-one"))
    assert result == {"action": "private_queued", "mission_id": "research-one"}
    with bridge.kernel.store.transaction(write=False) as db:
        job = db.execute(
            "SELECT j.attempt,s.directory FROM private_group_jobs j JOIN private_group_storage s USING(mission)"
        ).fetchone()
        assert not db.execute("SELECT 1 FROM workflows").fetchone()
    assert not Path(job["directory"]).exists()
    with pytest.raises(Rejected, match="private_native_result_required"):
        bridge.result(authenticated, _result(job["attempt"]))
    assert bridge.kernel.attempt(job["attempt"]).state == "claimed"


def _ledger_scope(scratch, *, legacy):
    from collab_runtime.kernel import Kernel

    kernel = Kernel(scratch / "shared.sqlite")
    with kernel.store.transaction(write=False) as db:
        column = db.execute(
            "SELECT name FROM pragma_table_info('bindings') WHERE name='submission_principal'"
        ).fetchone()
        assert (column is None) == legacy
    if legacy:
        kernel.bootstrap("ordinary", "scoped", ("lead", "peer"), 10)
    assert kernel.status("ordinary")["budget"] == 10


def _old_release_after_migration(scratch):
    from collab_runtime.kernel import Kernel
    from collab_runtime.store import Rejected

    with pytest.raises(Rejected, match="unsupported_database_version"):
        Kernel(scratch / "shared.sqlite")


if __name__ == "__main__":
    case, package, scratch = sys.argv[1:]
    sys.path[:0] = [package, str(HERE)]
    {
        "api_scope": _api_scope,
        "bound_direct_route": _bound_direct_route,
        "private_scope": _private_scope,
        "create_v5": lambda root: _ledger_scope(root, legacy=True),
        "migrate_v6": lambda root: _ledger_scope(root, legacy=False),
        "old_release_after_migration": _old_release_after_migration,
    }[case](Path(scratch))
