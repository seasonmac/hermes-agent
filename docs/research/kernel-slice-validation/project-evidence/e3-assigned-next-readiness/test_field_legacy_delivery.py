"""Retry one sealed legacy completion through the ordinary authenticated result endpoint."""

from contextlib import contextmanager
from dataclasses import replace
import socket
from threading import Thread

import pytest

from test_field_legacy_reconciliation import _retain_result, history


@pytest.fixture
def archives(history, tmp_path):
    audit, bridge, gateway, result = history
    _retain_result(gateway, result)

    def preserve(**evidence):
        frozen = dict(evidence)
        for kind in ("controller", "gateway"):
            original, pin = evidence[kind]
            copy = tmp_path / f"sealed-{kind}.sqlite"
            copy.write_bytes(original.read_bytes())
            copy.chmod(0o400)
            frozen[kind] = (copy, pin)
        return frozen

    return audit(reader=preserve), audit, bridge, gateway, result


@contextmanager
def serve(bridge, port, *, lose_ack=False):
    from collab_runtime.feishu_bridge import server

    with server(bridge, port) as http:
        if lose_ack:
            def respond(handler, status, body):
                assert handler.path == "/v1/result" and status == 200 and body == {"projection": None}
                handler.connection.shutdown(socket.SHUT_RDWR)
                handler.close_connection = True

            http.RequestHandlerClass.respond = respond
        process = Thread(target=http.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        process.start()
        try:
            yield
        finally:
            http.shutdown()
            process.join(timeout=5)
            assert not process.is_alive()


def test_exact_retry_survives_listener_gap_and_lost_ack_then_cold_readback(archives):
    from collab_runtime.feishu_bridge import Bridge, server
    from mission_feishu_gateway import BridgeClient
    from field_legacy_delivery import LegacyResultRoute, deliver_original_result
    from field_legacy_reconciliation import _digest

    evidence, audit, bridge, gateway, original = archives
    frozen = {name: evidence[name][0].read_bytes() for name in ("controller", "gateway")}
    initial = audit()

    def side_effect_counts():
        with bridge.kernel.store.transaction(write=False) as db:
            return tuple(db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                         for table in ("attempts", "messages", "feishu_projections", "usage"))

    initial_counts = side_effect_counts()
    with server(bridge, 0) as unused:
        port = unused.server_address[1]
    client = BridgeClient({"endpoint": f"http://127.0.0.1:{port}", "token": bridge.nodes[evidence["node"]]["token"]})
    attempts = []

    def post(operation, packet):
        assert operation == "result" and packet == original
        attempts.append(_digest(packet))
        return client(operation, packet)

    route = LegacyResultRoute(evidence["node"], evidence["roster_sha256"], post)
    with pytest.raises(ConnectionError, match="legacy_result_ack_unknown"):
        deliver_original_result(route=route, **evidence)
    assert audit()["controller"]["state"] == "claimed"

    with serve(bridge, port, lose_ack=True):
        with pytest.raises(ConnectionError, match="legacy_result_ack_unknown"):
            deliver_original_result(route=route, **evidence)
    after_loss = audit()
    assert after_loss["status"] == "controller_terminal_verified"
    assert after_loss["usage"]["held_units"] == 5 and after_loss["usage"]["coverage_verified"] is False
    assert after_loss["usage"] == initial["usage"]
    assert side_effect_counts() == initial_counts

    with bridge.kernel.store.transaction(write=False) as db:
        committed = tuple(db.iterdump())
    with serve(Bridge(bridge.config), port):
        report = deliver_original_result(route=route, **evidence)
    assert report == {"status": "original_result_acknowledged", "receipt_sha256": _digest(original)}
    with bridge.kernel.store.transaction(write=False) as db:
        assert tuple(db.iterdump()) == committed
    assert attempts == [_digest(original)] * 3
    assert all(evidence[name][0].read_bytes() == raw for name, raw in frozen.items())
    with gateway.db() as db:
        assert db.execute("SELECT registered FROM turns WHERE attempt=?", (evidence["attempt"],)).fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM outbox").fetchone()[0] == 0


def test_actual_controller_refuses_other_node_even_with_original_scope_asserted(archives):
    from collab_runtime.feishu_bridge import server
    from mission_feishu_gateway import BridgeClient
    from field_legacy_delivery import LegacyResultRoute, deliver_original_result

    evidence, audit, bridge, *_ = archives
    with server(bridge, 0) as unused:
        port = unused.server_address[1]
    wrong_node = BridgeClient({"endpoint": f"http://127.0.0.1:{port}", "token": bridge.nodes[bridge.peer]["token"]})
    route = LegacyResultRoute(evidence["node"], evidence["roster_sha256"], wrong_node)
    before = audit()
    with serve(bridge, port), pytest.raises(ValueError, match="legacy_result_not_acknowledged"):
        deliver_original_result(route=route, **evidence)
    assert audit() == before


@pytest.mark.parametrize("damage", ["foreign-node", "foreign-roster", "source-seal", "source-sidecar"])
def test_unsealed_or_wrong_scope_result_produces_zero_transport(archives, damage):
    from field_legacy_delivery import LegacyResultRoute, deliver_original_result

    evidence, *_ = archives
    route = LegacyResultRoute(evidence["node"], evidence["roster_sha256"],
                              lambda *_: pytest.fail("the unverified result reached transport"))
    if damage == "foreign-node":
        route = replace(route, node="other")
    elif damage == "foreign-roster":
        route = replace(route, roster_sha256="0" * 64)
    elif damage == "source-seal":
        evidence["gateway"] = (evidence["gateway"][0], "0" * 64)
    else:
        snapshot = evidence["gateway"][0]
        snapshot.with_name(snapshot.name + "-wal").touch()
    with pytest.raises(ValueError):
        deliver_original_result(route=route, **evidence)


@pytest.mark.parametrize("response", [None, {}, {"projection": {}}, {"projection": None, "outcome": "failed"}])
def test_response_must_be_exact_no_projection_ack(archives, response):
    from field_legacy_delivery import LegacyResultRoute, deliver_original_result

    evidence, _, _, _, original = archives
    seen = []

    def request(operation, packet):
        seen.append((operation, packet))
        return response

    with pytest.raises(ValueError, match="legacy_result_ack_invalid"):
        deliver_original_result(route=LegacyResultRoute(evidence["node"], evidence["roster_sha256"], request), **evidence)
    assert seen == [("result", original)]
